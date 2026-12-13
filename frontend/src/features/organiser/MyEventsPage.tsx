import {
  ActionIcon,
  Alert,
  Button,
  Group,
  SegmentedControl,
  Skeleton,
  Stack,
  Table,
  Text,
  TextInput,
  ThemeIcon,
  Title,
  Tooltip,
} from '@mantine/core'
import { IconAlertTriangle, IconEdit, IconPlus, IconSearch, IconSend, IconSparkles } from '@tabler/icons-react'
import { useMemo, useState } from 'react'
import { useLocation, useNavigate, useParams } from 'react-router'
import type { Event } from '../../api/catalogue'
import { EventCover } from '../../components/EventCover'
import { SplitView } from '../../components/SplitView'
import { formatEventDateShort } from '../../lib/datetime'
import { formatPrice } from '../../lib/money'
import { EventDetail } from '../events/EventDetail'
import { EventStatusBadge } from '../events/EventStatusBadge'
import { EventForm } from './EventForm'
import classes from './MyEventsPage.module.css'
import { PublishDialog } from './PublishDialog'
import { MAX_EVENTS, useMyEvents } from './queries'

type StatusFilter = 'ALL' | Event['status']
const BASE = '/organiser/events'

/** Organiser console: own events (table with filters) + edit/create form in the detail pane. */
export function MyEventsPage() {
  const { eventId } = useParams()
  const creating = useLocation().pathname === `${BASE}/new`
  const navigate = useNavigate()
  const [status, setStatus] = useState<StatusFilter>('ALL')
  const [query, setQuery] = useState('')

  const myEvents = useMyEvents()
  const events = useMemo(() => myEvents.data?.events ?? [], [myEvents.data])
  // Bumped after a conflict to reload the form with the server's latest copy.
  const [formVersion, setFormVersion] = useState(0)
  const [publishing, setPublishing] = useState<Event | null>(null)
  const counts = useMemo(() => {
    const c = { ALL: events.length, DRAFT: 0, PUBLISHED: 0, CANCELLED: 0 }
    for (const e of events) c[e.status] += 1
    return c
  }, [events])
  const visible = events.filter(
    (e) =>
      (status === 'ALL' || e.status === status) &&
      e.title.toLowerCase().includes(query.trim().toLowerCase()),
  )
  const selected = events.find((e) => e.eventId === eventId) ?? null
  const close = () => navigate(BASE)

  const list = (
    <Stack gap="md">
      <Group justify="space-between">
        <Group gap="sm">
          <Title order={1}>My events</Title>
        </Group>
        <Button leftSection={<IconPlus size={16} />} onClick={() => navigate(`${BASE}/new`)}>
          New event
        </Button>
      </Group>

      <Group gap="sm" wrap="wrap">
        <SegmentedControl
          size="xs"
          value={status}
          onChange={(v) => setStatus(v as StatusFilter)}
          aria-label="Filter by status"
          data={[
            { label: `All ${counts.ALL}`, value: 'ALL' },
            { label: `Drafts ${counts.DRAFT}`, value: 'DRAFT' },
            { label: `Published ${counts.PUBLISHED}`, value: 'PUBLISHED' },
            { label: `Cancelled ${counts.CANCELLED}`, value: 'CANCELLED' },
          ]}
        />
        <TextInput
          size="xs"
          placeholder="Filter by title"
          leftSection={<IconSearch size={14} />}
          value={query}
          onChange={(e) => setQuery(e.currentTarget.value)}
          aria-label="Filter by title"
          style={{ flex: 1, minWidth: 160 }}
        />
      </Group>

      {myEvents.data?.truncated && (
        <Alert color="yellow" variant="light">
          Showing your first {MAX_EVENTS} events.
        </Alert>
      )}
      {myEvents.isPending ? (
        <Stack gap="xs" aria-label="Loading your events">
          {Array.from({ length: 6 }, (_, i) => (
            <Skeleton key={i} height={44} radius="sm" />
          ))}
        </Stack>
      ) : myEvents.isError ? (
        <Alert color="red" icon={<IconAlertTriangle size={18} />} title="Couldn't load your events">
          <Button size="xs" variant="light" color="red" onClick={() => void myEvents.refetch()}>
            Retry
          </Button>
        </Alert>
      ) : (
      <Table striped highlightOnHover verticalSpacing="sm" stickyHeader>
        <Table.Thead>
          <Table.Tr>
            <Table.Th>Event</Table.Th>
            <Table.Th>Starts</Table.Th>
            <Table.Th ta="right">Cap.</Table.Th>
            <Table.Th ta="right">Price</Table.Th>
            <Table.Th>Status</Table.Th>
            <Table.Th aria-label="Actions" />
          </Table.Tr>
        </Table.Thead>
        <Table.Tbody>
          {visible.map((e) => (
            <Table.Tr
              key={e.eventId}
              className={classes.row}
              data-selected={e.eventId === eventId || undefined}
              onClick={() => navigate(`${BASE}/${e.eventId}`)}
            >
              <Table.Td>
                <Group gap="sm" wrap="nowrap">
                  <EventCover
                    eventId={e.eventId}
                    cover={e.cover}
                    cols={3}
                    rows={3}
                    width={32}
                    height={32}
                    radius="var(--mantine-radius-sm)"
                    muted={e.status === 'CANCELLED'}
                  />
                  <div style={{ minWidth: 0 }}>
                    <Text fw={600} fz="sm" lineClamp={1}>
                      {e.title}
                    </Text>
                    <Text fz="xs" c="dimmed" lineClamp={1}>
                      {e.venue.name}, {e.venue.city}
                    </Text>
                  </div>
                </Group>
              </Table.Td>
              <Table.Td ff="monospace" fz="xs" style={{ whiteSpace: 'nowrap' }}>
                {formatEventDateShort(e.startsAt)}
              </Table.Td>
              <Table.Td ff="monospace" fz="xs" ta="right">
                {e.capacity}
              </Table.Td>
              <Table.Td ff="monospace" fz="xs" ta="right" style={{ whiteSpace: 'nowrap' }}>
                {formatPrice(e.price)}
              </Table.Td>
              <Table.Td>
                <EventStatusBadge status={e.status} />
              </Table.Td>
              <Table.Td>
                {/* Row actions appear on hover/focus (always shown on touch screens). */}
                <Group gap={4} wrap="nowrap" justify="flex-end" className={classes.actions}>
                  {e.status !== 'CANCELLED' && (
                    <Tooltip label="Edit">
                      <ActionIcon
                        variant="subtle"
                        aria-label={`Edit ${e.title}`}
                        onClick={(click) => {
                          click.stopPropagation()
                          navigate(`${BASE}/${e.eventId}`)
                        }}
                      >
                        <IconEdit size={16} />
                      </ActionIcon>
                    </Tooltip>
                  )}
                  {e.status === 'DRAFT' && (
                    <Tooltip label="Publish">
                      <ActionIcon
                        variant="subtle"
                        aria-label={`Publish ${e.title}`}
                        onClick={(click) => {
                          click.stopPropagation()
                          setPublishing(e)
                        }}
                      >
                        <IconSend size={16} />
                      </ActionIcon>
                    </Tooltip>
                  )}
                </Group>
              </Table.Td>
            </Table.Tr>
          ))}
        </Table.Tbody>
      </Table>
      )}
      {myEvents.isSuccess && visible.length === 0 && (
        <Text c="dimmed" ta="center" py="lg">
          {events.length === 0 ? 'No events yet. Create your first one.' : 'No events match this filter.'}
        </Text>
      )}
      {publishing && <PublishDialog event={publishing} opened onClose={() => setPublishing(null)} />}
    </Stack>
  )

  const reload = () => {
    void myEvents.refetch().then(() => setFormVersion((v) => v + 1))
  }
  const openCreated = (saved: Event) => navigate(`${BASE}/${saved.eventId}`)
  let detail = null
  if (creating) {
    detail = <EventForm key="new" event={null} onClose={close} onCreated={openCreated} onReload={reload} />
  } else if (eventId && myEvents.isSuccess && !selected) {
    detail = (
      <Stack align="center" justify="center" gap="sm" mih={320} ta="center">
        <Title order={2}>Event not found</Title>
        <Text c="dimmed" fz="sm">
          It isn't one of your events, or the link is wrong.
        </Text>
        <Button variant="light" size="xs" onClick={close}>
          Back to my events
        </Button>
      </Stack>
    )
  } else if (selected?.status === 'CANCELLED') {
    detail = <EventDetail event={selected} />
  } else if (selected) {
    detail = (
      <EventForm
        key={`${selected.eventId}:${formVersion}`}
        event={selected}
        onClose={close}
        onCreated={openCreated}
        onReload={reload}
      />
    )
  } else if (eventId) {
    detail = <Skeleton height={320} radius="md" aria-label="Loading event" />
  }

  const placeholder = (
    <Stack align="center" justify="center" gap="md" mih={320} ta="center">
      <ThemeIcon size={48} variant="light" radius="xl">
        <IconSparkles size={24} />
      </ThemeIcon>
      <Title order={2}>
        {counts.DRAFT} drafts · {counts.PUBLISHED} published
      </Title>
      <Text c="dimmed" fz="sm" maw={360}>
        Select an event to edit it here, or create a new one. Drafts are only visible to you
        until you publish them.
      </Text>
      <Button variant="light" leftSection={<IconPlus size={16} />} onClick={() => navigate(`${BASE}/new`)}>
        New event
      </Button>
    </Stack>
  )

  return <SplitView list={list} detail={detail} placeholder={placeholder} listWidth="minmax(520px, 55%)" />
}
