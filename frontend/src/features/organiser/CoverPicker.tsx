import {
  Alert,
  Button,
  Group,
  Modal,
  SimpleGrid,
  Skeleton,
  Stack,
  Text,
  TextInput,
  UnstyledButton,
} from '@mantine/core'
import { IconAlertTriangle, IconCheck, IconPhotoSearch, IconSearch } from '@tabler/icons-react'
import { useState } from 'react'
import { ApiRequestError, type Cover } from '../../api/catalogue'
import { CoverCredit } from '../../components/EventCover'
import { coverImageUrl, isUnsplashImage } from '../../lib/unsplash'
import classes from './CoverPicker.module.css'
import { useCoverSearch } from './queries'

interface CoverPickerProps {
  /** Searched straight away (usually the event title); the organiser can change it. */
  initialQuery: string
  onPick: (cover: Cover) => void
  onClose: () => void
}

const THUMB = { width: 180, height: 120 }

/** Modal photo search on Unsplash (through our API). Mount it only while it's open. */
export function CoverPicker({ initialQuery, onPick, onClose }: CoverPickerProps) {
  const [input, setInput] = useState(initialQuery.trim())
  const [query, setQuery] = useState(initialQuery.trim())
  const [selected, setSelected] = useState<Cover | null>(null)
  const search = useCoverSearch(query)
  const photos = (search.data?.pages.flatMap((p) => p.items) ?? []).filter((p) => isUnsplashImage(p.url))

  const submit = () => {
    setQuery(input.trim())
    setSelected(null)
  }

  return (
    <Modal opened onClose={onClose} title="Choose a cover photo" size="xl">
      <Stack gap="md">
        <form
          onSubmit={(e) => {
            e.preventDefault()
            submit()
          }}
        >
          <Group gap="sm" wrap="nowrap">
            <TextInput
              data-autofocus
              aria-label="Search photos"
              placeholder="e.g. jazz club, food market, theatre stage"
              leftSection={<IconSearch size={16} />}
              value={input}
              onChange={(e) => setInput(e.currentTarget.value)}
              maxLength={100}
              style={{ flex: 1 }}
            />
            <Button type="submit" variant="light" disabled={!input.trim()}>
              Search
            </Button>
          </Group>
        </form>

        {!query ? (
          <Stack align="center" gap="xs" py="xl" c="dimmed">
            <IconPhotoSearch size={32} />
            <Text fz="sm">Search Unsplash for a photo that fits your event.</Text>
          </Stack>
        ) : search.isPending ? (
          <SimpleGrid cols={{ base: 2, sm: 4 }} spacing="xs" aria-label="Loading photos">
            {Array.from({ length: 8 }, (_, i) => (
              <Skeleton key={i} h={THUMB.height} radius="sm" />
            ))}
          </SimpleGrid>
        ) : search.isError ? (
          <SearchError error={search.error} />
        ) : photos.length === 0 ? (
          <Text c="dimmed" ta="center" py="xl">
            No photos found. Try a broader word, like "concert" or "market".
          </Text>
        ) : (
          <SimpleGrid cols={{ base: 2, sm: 4 }} spacing="xs">
            {photos.map((photo) => {
              const isSelected = selected?.photoId === photo.photoId
              return (
                <UnstyledButton
                  key={photo.photoId}
                  className={classes.thumb}
                  style={{ backgroundColor: photo.color }}
                  aria-pressed={isSelected}
                  aria-label={`${photo.alt || 'Photo'} by ${photo.photographerName}`}
                  data-selected={isSelected || undefined}
                  onClick={() => setSelected(photo)}
                  onDoubleClick={() => onPick(photo)}
                >
                  <img src={coverImageUrl(photo.url, THUMB.width, THUMB.height)} alt="" loading="lazy" />
                  <span className={classes.byline}>{photo.photographerName}</span>
                  {isSelected && <IconCheck className={classes.check} size={20} aria-hidden />}
                </UnstyledButton>
              )
            })}
          </SimpleGrid>
        )}

        {search.hasNextPage && (
          <Group justify="center">
            <Button variant="subtle" size="xs" loading={search.isFetchingNextPage} onClick={() => void search.fetchNextPage()}>
              Load more
            </Button>
          </Group>
        )}

        <Group justify="space-between" align="center" gap="sm">
          <div style={{ minWidth: 0, flex: 1 }}>
            {selected ? (
              <CoverCredit cover={selected} c="dimmed" />
            ) : (
              <Text fz="xs" c="dimmed">
                Photos from Unsplash, free to use with credit to the photographer.
              </Text>
            )}
          </div>
          <Group gap="sm">
            <Button variant="default" onClick={onClose}>
              Cancel
            </Button>
            <Button disabled={!selected} onClick={() => selected && onPick(selected)}>
              Use photo
            </Button>
          </Group>
        </Group>
      </Stack>
    </Modal>
  )
}

function SearchError({ error }: { error: unknown }) {
  const unavailable = error instanceof ApiRequestError && error.status === 503
  return (
    <Alert color={unavailable ? 'yellow' : 'red'} icon={<IconAlertTriangle size={18} />} title={
      unavailable ? 'Cover photos are unavailable right now' : "Couldn't search photos"
    }>
      <Text fz="sm">
        {unavailable
          ? 'Unsplash may be busy or our hourly limit is used up. Try again later; the event keeps its generated cover meanwhile.'
          : 'Something went wrong. Try again in a moment.'}
      </Text>
      {error instanceof ApiRequestError && error.correlationId && (
        <Text fz="xs" c="dimmed" mt={4}>
          Reference: {error.correlationId}
        </Text>
      )}
    </Alert>
  )
}
