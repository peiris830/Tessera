/**
 * An in-memory stand-in for the Catalogue API, used through the real typed client
 * (createCatalogueClient with a custom fetch). It mimics the API's rules:
 *  - public: only PUBLISHED events are listed (sorted, `to` filter, nextToken paging); single
 *    reads see PUBLISHED and CANCELLED events;
 *  - organiser: the caller owns every event here; create makes a DRAFT, PATCH refuses
 *    cancelled events and capacity changes after publishing, publish needs a future DRAFT.
 * Errors use the API's error body. Writes change the fake's state, so tests see their effect.
 */
import { type CatalogueClient, createCatalogueClient, type Event } from '../api/catalogue'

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
    if (method === 'POST' && path === '/v1/events') {
      const body = (await request.json()) as Omit<Event, 'eventId' | 'status'>
      if (Date.parse(body.startsAt) <= Date.now()) {
        return errorBody(422, 'VALIDATION_ERROR', 'body.startsAt: Value error, must be in the future')
      }
      created += 1
      const event: Event = { ...body, eventId: `new-${created}`, status: 'DRAFT' }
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
      const changes = (await request.json()) as Partial<Event>
      if (event.status === 'CANCELLED') {
        return errorBody(409, 'EVENT_NOT_EDITABLE', "Cancelled events can't be changed")
      }
      if (event.status === 'PUBLISHED' && changes.capacity !== undefined) {
        return errorBody(409, 'CAPACITY_LOCKED', "Capacity can't change after publishing")
      }
      Object.assign(event, changes)
      return json(200, event)
    }
    if (match && event && method === 'POST' && match[2]) {
      if (event.status !== 'DRAFT') return errorBody(409, 'EVENT_NOT_DRAFT', 'Only draft events can be published')
      if (Date.parse(event.startsAt) <= Date.now()) {
        return errorBody(409, 'EVENT_IN_PAST', "Events that have already started can't be published")
      }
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
