/**
 * The organiser's own events and the writes on them (TanStack Query).
 *
 * The whole list is loaded up front (organisers have tens of events), so status counts,
 * filters and search are exact. Writes wait for the server; on success the organiser list,
 * the public Browse lists and the event's own cache entry are refreshed.
 */
import { type QueryClient, useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { type CoverSearchPage, type Event, type EventCreate, type EventUpdate, unwrap } from '../../api/catalogue'
import { useCatalogue } from '../../api/context'
import { retryUnlessClientError } from '../events/queries'

export const MY_EVENTS_KEY = ['my-events'] as const
const PAGE_SIZE = 100
export const MAX_EVENTS = 1000

export interface MyEvents {
  events: Event[]
  /** True if the organiser has more than MAX_EVENTS events (only the first are shown). */
  truncated: boolean
}

export function useMyEvents() {
  const client = useCatalogue()
  return useQuery({
    queryKey: MY_EVENTS_KEY,
    queryFn: async ({ signal }): Promise<MyEvents> => {
      const events: Event[] = []
      let nextToken: string | undefined
      do {
        const page = await unwrap(
          client.GET('/v1/organisers/me/events', {
            params: { query: { limit: PAGE_SIZE, ...(nextToken && { nextToken }) } },
            signal,
          }),
        )
        events.push(...page.items)
        nextToken = page.nextToken ?? undefined
      } while (nextToken && events.length < MAX_EVENTS)
      return { events, truncated: Boolean(nextToken) }
    },
    retry: retryUnlessClientError,
  })
}

/** Put the server's copy into the organiser list straight away, then refresh related caches. */
function applySaved(queryClient: QueryClient, saved: Event) {
  queryClient.setQueryData<MyEvents>(MY_EVENTS_KEY, (current) => {
    if (!current) return current
    const others = current.events.filter((e) => e.eventId !== saved.eventId)
    return { ...current, events: [...others, saved].sort((a, b) => a.startsAt.localeCompare(b.startsAt)) }
  })
  queryClient.setQueryData(['event', saved.eventId], saved)
  void queryClient.invalidateQueries({ queryKey: ['events'] }) // public Browse lists
  void queryClient.invalidateQueries({ queryKey: MY_EVENTS_KEY })
}

export function useCreateEvent() {
  const client = useCatalogue()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (body: EventCreate) => unwrap(client.POST('/v1/events', { body })),
    onSuccess: (saved) => applySaved(queryClient, saved),
  })
}

export function useUpdateEvent(eventId: string) {
  const client = useCatalogue()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (body: EventUpdate) =>
      unwrap(client.PATCH('/v1/events/{event_id}', { params: { path: { event_id: eventId } }, body })),
    onSuccess: (saved) => applySaved(queryClient, saved),
  })
}

export function usePublishEvent(eventId: string) {
  const client = useCatalogue()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: () =>
      unwrap(client.POST('/v1/events/{event_id}/publish', { params: { path: { event_id: eventId } } })),
    onSuccess: (saved) => applySaved(queryClient, saved),
  })
}

const COVER_SEARCH_MAX_PAGE = 50 // the API's limit
const TEN_MINUTES = 10 * 60 * 1000

/**
 * Unsplash photos for the cover picker, via the Catalogue API's organiser-only proxy.
 * Unsplash allows the app only 50 requests an hour, so results are kept for 10 minutes (like
 * the server's cache) and failures aren't retried: a 503 usually means the limit is used up.
 */
export function useCoverSearch(query: string) {
  const client = useCatalogue()
  return useInfiniteQuery({
    queryKey: ['cover-photos', query.toLowerCase()],
    queryFn: ({ pageParam, signal }): Promise<CoverSearchPage> =>
      unwrap(client.GET('/v1/cover-photos', { params: { query: { query, page: pageParam } }, signal })),
    initialPageParam: 1,
    getNextPageParam: (last) =>
      last.page < Math.min(last.totalPages, COVER_SEARCH_MAX_PAGE) ? last.page + 1 : undefined,
    enabled: query.length > 0,
    staleTime: TEN_MINUTES,
    gcTime: TEN_MINUTES,
    retry: false,
  })
}