/**
 * Typed client for the Catalogue API.
 *
 * `catalogue.schema.ts` is generated from services/catalogue/openapi.yaml (`npm run gen:api`),
 * so paths, parameters, request bodies and responses are checked by the TypeScript compiler:
 * if the backend's spec changes, code using an outdated shape stops compiling.
 */
import createClient, { type Middleware } from 'openapi-fetch'
import type { components, paths } from './catalogue.schema'

export type Event = components['schemas']['EventOut']
export type EventCreate = components['schemas']['EventCreate']
export type EventUpdate = components['schemas']['EventUpdate']
export type EventPage = components['schemas']['EventPage']
export type Cover = components['schemas']['Cover']
export type Price = components['schemas']['Price']
export type Currency = components['schemas']['Currency']
export type CoverSearchPage = components['schemas']['CoverSearchPage']
export type ApiError = components['schemas']['ErrorResponse']['error']

/** Adds a fresh X-Correlation-Id to every request, so its log lines can be found later. */
export const correlationId: Middleware = {
  onRequest({ request }) {
    request.headers.set('X-Correlation-Id', crypto.randomUUID())
    return request
  },
}

/**
 * Adds `Authorization: Bearer <access token>` when someone is signed in. Public routes
 * (browsing) work without it; API Gateway's JWT authorizer checks it on protected routes.
 * The token is read per request, so a silently refreshed token is picked up immediately.
 */
export function bearerToken(getAccessToken: () => Promise<string | undefined>): Middleware {
  return {
    async onRequest({ request }) {
      const token = await getAccessToken()
      if (token) request.headers.set('Authorization', `Bearer ${token}`)
      return request
    },
  }
}

export interface ClientOptions {
  middleware?: Middleware[]
  /** Replaces the browser's fetch (tests use an in-memory fake API). */
  fetch?: (request: Request) => Promise<Response>
}

export function createCatalogueClient(baseUrl: string, { middleware = [], fetch }: ClientOptions = {}) {
  const client = createClient<paths>({ baseUrl, ...(fetch && { fetch }) })
  client.use(correlationId, ...middleware)
  return client
}

export type CatalogueClient = ReturnType<typeof createCatalogueClient>

/**
 * A failed API call, with what's needed to show it and to find its log lines: the API's
 * error code and message, the HTTP status and the correlation ID.
 */
export class ApiRequestError extends Error {
  readonly status: number
  readonly code: string
  readonly correlationId?: string

  constructor(status: number, code: string, message: string, correlationId?: string) {
    super(message)
    this.name = 'ApiRequestError'
    this.status = status
    this.code = code
    this.correlationId = correlationId
  }
}

interface FetchResult<T> {
  data?: T
  error?: unknown
  response: Response
}

/** Returns the data of a successful call, or throws ApiRequestError (TanStack Query shows it). */
export async function unwrap<T>(call: Promise<FetchResult<T>>): Promise<T> {
  const { data, error, response } = await call
  if (response.ok && data !== undefined) return data
  const body = (error as { error?: Partial<ApiError> } | undefined)?.error
  throw new ApiRequestError(
    response.status,
    body?.code ?? `HTTP_${response.status}`,
    body?.message ?? response.statusText ?? 'Request failed',
    body?.correlationId ?? response.headers.get('x-correlation-id') ?? undefined,
  )
}
