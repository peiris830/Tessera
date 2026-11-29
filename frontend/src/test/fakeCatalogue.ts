/**
 * An in-memory stand-in for the Catalogue API's public routes, used through the real typed
 * client (createCatalogueClient with a custom fetch). It mimics the API's rules: only
 * PUBLISHED events are listed, sorted by start time, filtered by `to`, paged with nextToken;
 * single reads see PUBLISHED and CANCELLED events, anything else is a 404 error body.
 */
import { type CatalogueClient, createCatalogueClient, type Event } from '../api/catalogue'

export interface FakeCatalogue {
  client: CatalogueClient
  requests: Request[]
  /** Make every following request fail with this status (e.g. 500), or stop failing (null). */
  failWith: (status: number | null) => void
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

export function fakeCatalogue(events: Event[]): FakeCatalogue {
  const requests: Request[] = []
  let failure: number | null = null

  async function handle(request: Request): Promise<Response> {
    requests.push(request)
    if (failure) return errorBody(failure, 'INTERNAL_ERROR', 'Internal server error')
    const url = new URL(request.url)

    if (url.pathname === '/v1/events') {
      const limit = Number(url.searchParams.get('limit') ?? 20)
      const to = url.searchParams.get('to')
      const start = Number(url.searchParams.get('nextToken') ?? 0)
      const matching = events
        .filter((e) => e.status === 'PUBLISHED' && (!to || e.startsAt <= to))
        .sort((a, b) => a.startsAt.localeCompare(b.startsAt))
      const items = matching.slice(start, start + limit)
      const more = start + limit < matching.length
      return json(200, { items, nextToken: more ? String(start + limit) : null })
    }

    const one = url.pathname.match(/^\/v1\/events\/([^/]+)$/)
    if (one) {
      const event = events.find((e) => e.eventId === decodeURIComponent(one[1]!))
      if (event && event.status !== 'DRAFT') return json(200, event)
      return errorBody(404, 'EVENT_NOT_FOUND', 'Event not found')
    }
    return errorBody(404, 'NOT_FOUND', 'No such route in the fake API')
  }

  return {
    client: createCatalogueClient('https://api.example.test', { fetch: handle }),
    requests,
    failWith: (status) => {
      failure = status
    },
  }
}
