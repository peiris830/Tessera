import {
  Alert,
  Button,
  Group,
  SegmentedControl,
  Skeleton,
  Stack,
  Text,
  TextInput,
  ThemeIcon,
  Title,
  UnstyledButton,
} from '@mantine/core'
import { IconAlertTriangle, IconCalendarEvent, IconChevronRight, IconSearch } from '@tabler/icons-react'
import { useMemo, useState } from 'react'
import { useNavigate, useParams } from 'react-router'
import { ApiRequestError, type Event } from '../../api/catalogue'
import { EventCover } from '../../components/EventCover'
import { SplitView } from '../../components/SplitView'
import { formatEventDateShort, formatEventDateTime } from '../../lib/datetime'
import { formatPrice } from '../../lib/money'
import classes from './BrowseEventsPage.module.css'
import { EventDetail } from './EventDetail'
import { useEvent, useUpcomingEvents } from './queries'

type Range = 'week' | 'month' | 'all'
const RANGE_DAYS: Record<Exclude<Range, 'all'>, number> = { week: 7, month: 31 }

/** Attendee home: upcoming published events (list) + the selected event (detail pane). */
export function BrowseEventsPage() {
  const { eventId } = useParams()
  const navigate = useNavigate()
  const [query, setQuery] = useState('')
  const [range, setRange] = useState<Range>('all')
  // The API's `to` bound is computed when the filter changes (an event handler), not during
  // render; the server filters by date, so paging stays correct.
  const [to, setTo] = useState<string | undefined>(undefined)
  const changeRange = (next: Range) => {
    setRange(next)
    setTo(next === 'all' ? undefined : new Date(Date.now() + RANGE_DAYS[next] * 86_400_000).toISOString())
  }
  const clearFilters = () => {
    setQuery('')
    changeRange('all')
  }

  const upcoming = useUpcomingEvents(to)
  const loaded = useMemo(() => upcoming.data?.pages.flatMap((p) => p.items) ?? [], [upcoming.data])
  // Search filters the events already loaded: DynamoDB can't search text efficiently, and a
  // search service (OpenSearch) would cost money. "Load more" widens what's searched.
  const visible = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q) return loaded
    return loaded.filter((e) => `${e.title} ${e.venue.name} ${e.venue.city}`.toLowerCase().includes(q))
  }, [loaded, query])

  const selected = useEvent(eventId)

  const list = (
    <Stack gap="md">
      <Title order={1}>Upcoming events</Title>
      <TextInput
        placeholder="Search by title, venue or city"
        leftSection={<IconSearch size={16} />}
        value={query}
        onChange={(e) => setQuery(e.currentTarget.value)}
        aria-label="Search events"
      />
      <SegmentedControl
        size="xs"
        value={range}
        onChange={(v) => changeRange(v as Range)}
        data={[
          { label: 'This week', value: 'week' },
          { label: 'This month', value: 'month' },
          { label: 'All upcoming', value: 'all' },
        ]}
        aria-label="Date range"
      />

      {upcoming.isPending ? (
        <ListSkeleton />
      ) : upcoming.isError ? (
        <LoadError error={upcoming.error} onRetry={() => void upcoming.refetch()} />
      ) : (
        <>
          {query.trim() && (
            <Text fz="xs" c="dimmed">
              Searching {loaded.length} loaded events{upcoming.hasNextPage && ' · load more to search further'}
            </Text>
          )}
          <Stack gap={6} component="ul" style={{ listStyle: 'none', padding: 0, margin: 0 }}>
            {visible.map((event) => (
              <li key={event.eventId}>
                <EventListItem
                  event={event}
                  selected={event.eventId === eventId}
                  onSelect={() => navigate(`/events/${event.eventId}`)}
                />
              </li>
            ))}
          </Stack>
          {visible.length === 0 && (
            <Stack align="center" gap="xs" py="xl">
              <Text c="dimmed" ta="center">
                {loaded.length === 0 && range === 'all' && !query
                  ? 'No upcoming events yet. Check back soon.'
                  : 'No events match. Try another search or date range.'}
              </Text>
              {(query || range !== 'all') && (
                <Button variant="subtle" size="xs" onClick={clearFilters}>
                  Clear filters
                </Button>
              )}
            </Stack>
          )}
          {upcoming.hasNextPage ? (
            <Button
              variant="default"
              onClick={() => void upcoming.fetchNextPage()}
              loading={upcoming.isFetchingNextPage}
            >
              Load more
            </Button>
          ) : (
            loaded.length > 0 && (
              <Text fz="xs" c="dimmed" ta="center">
                That's everything
              </Text>
            )
          )}
        </>
      )}
    </Stack>
  )

  const next = loaded[0]
  const placeholder = (
    <Stack align="center" justify="center" gap="md" mih={320} ta="center">
      <ThemeIcon size={48} variant="light" radius="xl">
        <IconCalendarEvent size={24} />
      </ThemeIcon>
      <Title order={2}>
        {upcoming.isPending ? 'Loading events…' : `${loaded.length}${upcoming.hasNextPage ? '+' : ''} upcoming events`}
      </Title>
      {next && (
        <Text c="dimmed">
          Next up: <b>{next.title}</b>, {formatEventDateTime(next.startsAt)}
        </Text>
      )}
      <Text c="dimmed" fz="sm">
        Select an event on the left to see its details here.
      </Text>
    </Stack>
  )

  let detail = null
  if (eventId) {
    if (selected.data) detail = <EventDetail event={selected.data} />
    else if (selected.isError) detail = <EventUnavailable error={selected.error} onBack={() => navigate('/events')} />
    else detail = <DetailSkeleton />
  }

  return <SplitView list={list} detail={detail} placeholder={placeholder} />
}

function EventListItem({ event, selected, onSelect }: { event: Event; selected: boolean; onSelect: () => void }) {
  return (
    <UnstyledButton
      className={classes.item}
      data-selected={selected || undefined}
      onClick={onSelect}
      aria-current={selected ? 'true' : undefined}
    >
      <Group gap="md" wrap="nowrap">
        <EventCover eventId={event.eventId} cover={event.cover} cols={4} rows={4} width={64} height={64} muted={event.status === 'CANCELLED'} />
        <Stack gap={2} style={{ flex: 1, minWidth: 0 }}>
          <Text ff="monospace" fz="xs" c="aegean.6">
            {formatEventDateShort(event.startsAt)}
          </Text>
          <Text fw={600} truncate>
            {event.title}
          </Text>
          <Text fz="sm" c="dimmed">
            {event.venue.name}, {event.venue.city} ·{' '}
            <Text span ff="monospace" fz="xs">
              {event.capacity}
            </Text>{' '}
            places
          </Text>
        </Stack>
        <Text ff="monospace" fz="sm" fw={600} style={{ whiteSpace: 'nowrap' }}>
          {formatPrice(event.price)}
        </Text>
        <IconChevronRight size={16} className={classes.chevron} />
      </Group>
    </UnstyledButton>
  )
}

function ListSkeleton() {
  return (
    <Stack gap={6} aria-label="Loading events">
      {Array.from({ length: 5 }, (_, i) => (
        <Group key={i} gap="md" wrap="nowrap" p={8}>
          <Skeleton height={64} width={64} radius="sm" />
          <Stack gap={6} style={{ flex: 1 }}>
            <Skeleton height={10} width="30%" />
            <Skeleton height={14} width="80%" />
            <Skeleton height={10} width="60%" />
          </Stack>
        </Group>
      ))}
    </Stack>
  )
}

function DetailSkeleton() {
  return (
    <Stack gap="lg" aria-label="Loading event">
      <Skeleton height={160} radius="md" />
      <Skeleton height={28} width="60%" />
      <Skeleton height={14} width="90%" />
      <Skeleton height={14} width="75%" />
    </Stack>
  )
}

function describe(error: unknown): { message: string; correlationId?: string } {
  if (error instanceof ApiRequestError) {
    return { message: error.message, correlationId: error.correlationId }
  }
  return { message: "Can't reach the events service. Check your connection." }
}

function LoadError({ error, onRetry }: { error: unknown; onRetry: () => void }) {
  const { message, correlationId } = describe(error)
  return (
    <Alert color="red" icon={<IconAlertTriangle size={18} />} title="Couldn't load events">
      <Stack gap="xs" align="flex-start">
        <Text size="sm">{message}</Text>
        {correlationId && (
          <Text size="xs" c="dimmed" ff="monospace">
            Reference: {correlationId}
          </Text>
        )}
        <Button size="xs" variant="light" color="red" onClick={onRetry}>
          Retry
        </Button>
      </Stack>
    </Alert>
  )
}

function EventUnavailable({ error, onBack }: { error: unknown; onBack: () => void }) {
  const notFound = error instanceof ApiRequestError && error.status === 404
  const { message, correlationId } = describe(error)
  return (
    <Stack align="center" justify="center" gap="sm" mih={320} ta="center">
      <ThemeIcon size={48} variant="light" color={notFound ? 'gray' : 'red'} radius="xl">
        <IconCalendarEvent size={24} />
      </ThemeIcon>
      <Title order={2}>{notFound ? 'Event not found' : "Couldn't load this event"}</Title>
      <Text c="dimmed" fz="sm">
        {notFound ? 'It may have been removed, or the link is wrong.' : message}
      </Text>
      {!notFound && correlationId && (
        <Text size="xs" c="dimmed" ff="monospace">
          Reference: {correlationId}
        </Text>
      )}
      <Button variant="light" size="xs" onClick={onBack}>
        Back to events
      </Button>
    </Stack>
  )
}
