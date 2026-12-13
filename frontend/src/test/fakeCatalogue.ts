/**
 * An in-memory stand-in for the Catalogue API, used through the real typed client
 * (createCatalogueClient with a custom fetch). It mimics the API's rules:
 *  - public: only PUBLISHED events are listed (sorted, `to` filter, nextToken paging); single
 *    reads see PUBLISHED and CANCELLED events;
 *  - organiser: the caller owns every event here; create makes a DRAFT, PATCH refuses
 *    cancelled events and capacity or price changes after publishing, publish needs a future
 *    DRAFT with a price;
 *  - cover photos: search over SAMPLE_COVERS (24 per page); `coverPhotoId` on create/PATCH
 *    must be one of them (else 422 on the field), null removes the cover.
 * Errors use the API's error body. Writes change the fake's state, so tests see their effect.
 */
import { type CatalogueClient, type Cover, createCatalogueClient, type Event } from '../api/catalogue'
import { SAMPLE_COVERS } from '../features/events/fixtures'

export interface FakeCatalogue {
  client: CatalogueClient
  requests: Request[]
  /** The fake's current events (after any writes). */
  events: () => Event[]
  /** Make every following request fail with this status (e.g. 500), or stop failing (null). */
  failWith: (status: number | null) => void
  /** Make only the next request fail with this exact API error. */
  failNextWith: (status: number, code: string, message: string) => void
}

function json(status: number, body: unknown) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json', 'x-correlation-id': 'test-correlation-id' },
  })
}

function errorBody(status: number, code: string, message: string) {
  return json(status, { error: { code, message, correlationId: 'test-correlation-id' } })
}

function page(events: Event[], url: URL) {
  const limit = Number(url.searchParams.get('limit') ?? 20)
  const start = Number(url.searchParams.get('nextToken') ?? 0)
  const items = events.slice(start, start + limit)
  return json(200, { items, nextToken: start + limit < events.length ? String(start + limit) : null })
}

const byStart = (a: Event, b: Event) => a.startsAt.localeCompare(b.startsAt)
const COVER_PAGE_SIZE = 24

/** Applies `coverPhotoId` like the API: a known photo, null to remove, else a 422. */
function resolveCover(body: { coverPhotoId?: string | null }): Cover | null | Response | undefined {
  if (!('coverPhotoId' in body)) return undefined
  if (body.coverPhotoId === null || body.coverPhotoId === undefined) return null
  return (
    SAMPLE_COVERS.find((c) => c.photoId === body.coverPhotoId) ??
    errorBody(422, 'VALIDATION_ERROR', 'body.coverPhotoId: Unsplash has no photo with this ID')
  )
}

export function fakeCatalogue(initial: Event[]): FakeCatalogue {
  const store: Event[] = initial.map((e) => ({ ...e, venue: { ...e.venue } }))
  const requests: Request[] = []
  let failure: number | null = null
  let nextFailure: Response | null = null
  let created = 0

  async function handle(request: Request): Promise<Response> {
    requests.push(request.clone()) // a copy, so tests can read bodies the fake has consumed
    if (nextFailure) {
      const response = nextFailure
      nextFailure = null
      return response
    }
    if (failure) return errorBody(failure, 'INTERNAL_ERROR', 'Internal server error')
    const url = new URL(request.url)
    const path = url.pathname
    const method = request.method

    if (method === 'GET' && path === '/v1/events') {
      const to = url.searchParams.get('to')
      return page(store.filter((e) => e.status === 'PUBLISHED' && (!to || e.startsAt <= to)).sort(byStart), url)
    }
    if (method === 'GET' && path === '/v1/organisers/me/events') {
      return page([...store].sort(byStart), url)
    }
    if (method === 'GET' && path === '/v1/cover-photos') {
      const pageNo = Number(url.searchParams.get('page') ?? 1)
      const start = (pageNo - 1) * COVER_PAGE_SIZE
      return json(200, {
        items: SAMPLE_COVERS.slice(start, start + COVER_PAGE_SIZE),
        page: pageNo,
        totalPages: Math.ceil(SAMPLE_COVERS.length / COVER_PAGE_SIZE),
      })
    }
    if (method === 'POST' && path === '/v1/events') {
      const { coverPhotoId, ...body } = (await request.json()) as Omit<Event, 'eventId' | 'status'> & {
        coverPhotoId?: string
      }
      if (Date.parse(body.startsAt) <= Date.now()) {
        return errorBody(422, 'VALIDATION_ERROR', 'body.startsAt: Value error, must be in the future')
      }
      const cover = resolveCover({ coverPhotoId })
      if (cover instanceof Response) return cover
      created += 1
      const event: Event = { ...body, cover: cover ?? null, eventId: `new-${created}`, status: 'DRAFT' }
      store.push(event)
      return json(201, event)
    }

    const match = path.match(/^\/v1\/events\/([^/]+)(\/publish)?$/)
    const event = match ? store.find((e) => e.eventId === decodeURIComponent(match[1]!)) : undefined
    if (match && method === 'GET' && !match[2]) {
      if (event && event.status !== 'DRAFT') return json(200, event)
      return errorBody(404, 'EVENT_NOT_FOUND', 'Event not found')
    }
    if (match && !event) return errorBody(404, 'EVENT_NOT_FOUND', 'Event not found')
    if (match && event && method === 'PATCH' && !match[2]) {
      const { coverPhotoId, ...changes } = (await request.json()) as Partial<Event> & {
        coverPhotoId?: string | null
      }
      if (event.status === 'CANCELLED') {
        return errorBody(409, 'EVENT_NOT_EDITABLE', "Cancelled events can't be changed")
      }
      if (event.status === 'PUBLISHED' && changes.capacity !== undefined) {
        return errorBody(409, 'CAPACITY_LOCKED', "Capacity can't change after publishing")
      }
      if (event.status === 'PUBLISHED' && changes.price !== undefined) {
        return errorBody(409, 'PRICE_LOCKED', "The price can't change after publishing")
      }
      const cover = resolveCover(coverPhotoId === undefined ? {} : { coverPhotoId })
      if (cover instanceof Response) return cover
      Object.assign(event, changes, cover === undefined ? {} : { cover })
      return json(200, event)
    }
    if (match && event && method === 'POST' && match[2]) {
      if (event.status !== 'DRAFT') return errorBody(409, 'EVENT_NOT_DRAFT', 'Only draft events can be published')
      if (Date.parse(event.startsAt) <= Date.now()) {
        return errorBody(409, 'EVENT_IN_PAST', "Events that have already started can't be published")
      }
      if (!event.price) return errorBody(409, 'PRICE_REQUIRED', 'Set a price before publishing')
      event.status = 'PUBLISHED'
      return json(200, event)
    }
    return errorBody(404, 'NOT_FOUND', 'No such route in the fake API')
  }

  return {
    client: createCatalogueClient('https://api.example.test', { fetch: handle }),
    requests,
    events: () => store.map((e) => ({ ...e })),
    failWith: (status) => {
      failure = status
    },
    failNextWith: (status, code, message) => {
      nextFailure = errorBody(status, code, message)
    },
  }
}
