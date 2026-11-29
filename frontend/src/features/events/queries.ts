/**
 * Server data for browsing, via TanStack Query (caching, loading/error state, retries).
 * Query keys: ['events', 'upcoming', {to}] for list pages, ['event', id] for one event.
 */
import { type InfiniteData, useInfiniteQuery, useQuery, useQueryClient } from '@tanstack/react-query'
import { ApiRequestError, type Event, type EventPage, unwrap } from '../../api/catalogue'
import { useCatalogue } from '../../api/context'

export const PAGE_SIZE = 20

/** Don't retry what retrying can't fix (404, 400...); retry once on 5xx or network errors. */
export function retryUnlessClientError(failures: number, error: unknown): boolean {
  if (error instanceof ApiRequestError && error.status < 500) return false
  return failures < 1
}

/** Upcoming published events, page by page ("Load more"), optionally only up to `to`. */
export function useUpcomingEvents(to?: string) {
  const client = useCatalogue()
  return useInfiniteQuery({
    queryKey: ['events', 'upcoming', { to }],
    queryFn: ({ pageParam, signal }) =>
      unwrap(
        client.GET('/v1/events', {
          params: { query: { limit: PAGE_SIZE, ...(to && { to }), ...(pageParam && { nextToken: pageParam }) } },
          signal,
        }),
      ),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.nextToken ?? undefined,
    retry: retryUnlessClientError,
  })
}

/** One event. Shows the copy already in a loaded list at once, then refreshes it. */
export function useEvent(eventId: string | undefined) {
  const client = useCatalogue()
  const queryClient = useQueryClient()
  return useQuery<Event>({
    queryKey: ['event', eventId],
    queryFn: ({ signal }) =>
      unwrap(client.GET('/v1/events/{event_id}', { params: { path: { event_id: eventId! } }, signal })),
    enabled: Boolean(eventId),
    retry: retryUnlessClientError,
    placeholderData: () => findLoadedEvent(queryClient.getQueriesData<InfiniteData<EventPage>>({ queryKey: ['events'] }), eventId),
  })
}

function findLoadedEvent(
  lists: [unknown, InfiniteData<EventPage> | undefined][],
  eventId: string | undefined,
): Event | undefined {
  for (const [, data] of lists) {
    for (const page of data?.pages ?? []) {
      const found = page.items.find((e) => e.eventId === eventId)
      if (found) return found
    }
  }
  return undefined
}
