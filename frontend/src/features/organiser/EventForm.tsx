import {
  Alert,
  Button,
  Group,
  NumberInput,
  Select,
  SimpleGrid,
  Stack,
  Switch,
  Text,
  Textarea,
  TextInput,
  Title,
  Tooltip,
} from '@mantine/core'
import { DateTimePicker } from '@mantine/dates'
import { useForm } from '@mantine/form'
import { useDisclosure } from '@mantine/hooks'
import { notifications } from '@mantine/notifications'
import { IconLock, IconPhoto, IconPhotoOff } from '@tabler/icons-react'
import dayjs from 'dayjs'
import { useCallback, useState } from 'react'
import { ApiRequestError, type Cover, type Currency, type Event } from '../../api/catalogue'
import { EventCover } from '../../components/EventCover'
import { HERO_ASPECT_RATIO, HERO_MAX_WIDTH } from '../../components/coverSizes'
import { CURRENCIES, fractionDigits, fromMinorUnits, rememberCurrency } from '../../lib/money'
import { EventStatusBadge } from '../events/EventStatusBadge'
import { CoverPicker } from './CoverPicker'
import { fieldError, type FormValues, toCreateBody, toFormValues, toUpdateBody } from './formMapping'
import { PublishDialog } from './PublishDialog'
import { useCreateEvent, useUpdateEvent } from './queries'
import { SaveErrorAlert } from './SaveErrorAlert'
import { UnsavedChangesGuard } from './UnsavedChangesGuard'

interface EventFormProps {
  /** null = create a new draft. */
  event: Event | null
  onClose: () => void
  /** After a draft is created: the page selects it (ready to publish). */
  onCreated: (event: Event) => void
  /** After a conflict: reload the latest server copy into the form. */
  onReload: () => void
}

/**
 * Create / edit form in the organiser's detail pane. Client-side validation mirrors the API
 * for quick feedback; the server validates everything again and its answer is final.
 */
export function EventForm({ event, onClose, onCreated, onReload }: EventFormProps) {
  const isPublished = event?.status === 'PUBLISHED'
  const [publishOpen, publishDialog] = useDisclosure(false)
  const [dirty, setDirty] = useState(false)
  const [saveError, setSaveError] = useState<unknown>(null)
  const [pickerOpen, setPickerOpen] = useState(false)
  // The form is uncontrolled (no re-render per keystroke), so the cover preview keeps a copy.
  const [cover, setCover] = useState<Cover | null>(event?.cover ?? null)
  const [price, setPrice] = useState(() => {
    const { currency, free } = toFormValues(event)
    return { currency, free }
  })
  const create = useCreateEvent()
  const update = useUpdateEvent(event?.eventId ?? '')
  const saving = create.isPending || update.isPending

  const form = useForm<FormValues>({
    mode: 'uncontrolled',
    initialValues: toFormValues(event),
    onValuesChange: (values) => {
      setDirty(form.isDirty())
      setCover(values.cover)
      setPrice({ currency: values.currency, free: values.free })
    },
    validate: {
      title: (v) => (v.trim() ? null : 'Title is required'),
      venueName: (v) => (v.trim() ? null : 'Venue name is required'),
      city: (v) => (v.trim() ? null : 'City is required'),
      startsAt: (v) => (v && dayjs(v).isAfter(dayjs()) ? null : 'Start date and time must be in the future'),
      capacity: (v) =>
        Number.isInteger(v) && Number(v) >= 1 && Number(v) <= 1_000_000 ? null : 'Whole number between 1 and 1,000,000',
      priceAmount: (v, values) => {
        if (values.free) return null
        const max = fromMinorUnits(100_000_000, values.currency)
        return typeof v === 'number' && v > 0 && v <= max ? null : 'Enter a price, or switch on Free'
      },
    },
  })
  const isDirty = useCallback(() => form.isDirty(), [form])

  /** The server copy becomes the form's new "clean" state (so the guard stays quiet). */
  const markSaved = (saved: Event) => {
    const values = toFormValues(saved)
    form.setInitialValues(values)
    form.setValues(values)
    form.resetDirty(values)
    setDirty(false)
  }

  const showError = (error: unknown) => {
    const onField = error instanceof ApiRequestError && error.status === 422 ? fieldError(error.message) : null
    if (onField) form.setFieldError(onField.field, onField.message)
    else setSaveError(error)
  }

  const chooseCover = (picked: Cover | null) => {
    form.setFieldValue('cover', picked)
    form.clearFieldError('cover')
    setPickerOpen(false)
  }

  const submit = (values: FormValues) => {
    setSaveError(null)
    if (event === null) {
      create.mutate(toCreateBody(values), {
        onSuccess: (saved) => {
          rememberCurrency(values.currency)
          markSaved(saved)
          notifications.show({ color: 'teal', title: 'Draft created', message: 'Only you can see it until you publish it.' })
          onCreated(saved)
        },
        onError: showError,
      })
      return
    }
    const changes = toUpdateBody(event, values)
    if (changes === null) {
      notifications.show({ title: 'Nothing to save', message: 'No fields were changed.' })
      return
    }
    update.mutate(changes, {
      onSuccess: (saved) => {
        markSaved(saved)
        notifications.show({ color: 'teal', title: 'Changes saved', message: saved.title })
      },
      onError: showError,
    })
  }

  return (
    <form onSubmit={form.onSubmit(submit)} noValidate>
      <UnsavedChangesGuard isDirty={isDirty} />
      <Stack gap="lg">
        <Group justify="space-between">
          <Title order={2}>{event ? 'Edit event' : 'Create event'}</Title>
          <EventStatusBadge status={event?.status ?? 'DRAFT'} />
        </Group>

        {saveError !== null && <SaveErrorAlert error={saveError} onReload={onReload} />}

        {/* The cover as attendees will see it, with its controls on top. */}
        <Stack gap={4}>
          <div style={{ position: 'relative' }}>
            <EventCover
              eventId={event?.eventId ?? 'new-event'}
              cover={cover}
              cols={16}
              rows={3}
              width={cover ? `min(100%, ${HERO_MAX_WIDTH}px)` : '100%'}
              height={120}
              aspectRatio={HERO_ASPECT_RATIO}
              imageWidth={HERO_MAX_WIDTH}
              credit
              describe
            />
            <Group gap="xs" style={{ position: 'absolute', left: 'var(--mantine-spacing-xs)', bottom: 'var(--mantine-spacing-xs)' }}>
              <Button size="xs" variant="white" leftSection={<IconPhoto size={14} />} onClick={() => setPickerOpen(true)}>
                {cover ? 'Change photo' : 'Choose photo'}
              </Button>
              {cover && (
                <Button size="xs" variant="white" color="red" leftSection={<IconPhotoOff size={14} />} onClick={() => chooseCover(null)}>
                  Remove photo
                </Button>
              )}
            </Group>
          </div>
          {form.errors.cover ? (
            <Text fz="xs" c="red">
              {form.errors.cover}
            </Text>
          ) : (
            !cover && (
              <Text fz="xs" c="dimmed">
                No photo: attendees see this generated mosaic.
              </Text>
            )
          )}
        </Stack>

        <TextInput
          label="Title"
          placeholder="e.g. Summer Jazz Night"
          withAsterisk
          maxLength={200}
          key={form.key('title')}
          {...form.getInputProps('title')}
        />
        <Textarea
          label="Description"
          description="Optional: programme, doors-open time, accessibility notes"
          autosize
          minRows={3}
          maxRows={8}
          maxLength={5000}
          key={form.key('description')}
          {...form.getInputProps('description')}
        />
        <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="md">
          <TextInput label="Venue name" withAsterisk maxLength={200} key={form.key('venueName')} {...form.getInputProps('venueName')} />
          <TextInput label="City" withAsterisk maxLength={100} key={form.key('city')} {...form.getInputProps('city')} />
          <DateTimePicker
            label="Starts at (your local time)"
            withAsterisk
            valueFormat="DD MMM YYYY, HH:mm"
            key={form.key('startsAt')}
            {...form.getInputProps('startsAt')}
          />
          <NumberInput
            label="Capacity"
            withAsterisk
            min={1}
            max={1_000_000}
            allowDecimal={false}
            thousandSeparator=","
            disabled={isPublished}
            rightSection={
              isPublished ? (
                <Tooltip label="Capacity can't change after publishing: reservations rely on it">
                  <IconLock size={16} aria-label="Capacity locked" />
                </Tooltip>
              ) : undefined
            }
            key={form.key('capacity')}
            {...form.getInputProps('capacity')}
          />
        </SimpleGrid>

        <SimpleGrid cols={{ base: 1, sm: 3 }} spacing="md">
          <Select
            label="Currency"
            data={CURRENCIES}
            allowDeselect={false}
            disabled={isPublished}
            key={form.key('currency')}
            {...form.getInputProps('currency')}
            onChange={(value) => value && form.setFieldValue('currency', value as Currency)}
          />
          <NumberInput
            label="Price per place"
            description={price.free ? 'Free events skip payment' : undefined}
            withAsterisk={!price.free}
            min={0}
            decimalScale={fractionDigits(price.currency)}
            thousandSeparator=","
            disabled={isPublished || price.free}
            rightSection={
              isPublished ? (
                <Tooltip label="The price can't change after publishing: reservations rely on it">
                  <IconLock size={16} aria-label="Price locked" />
                </Tooltip>
              ) : undefined
            }
            key={form.key('priceAmount')}
            {...form.getInputProps('priceAmount')}
          />
          <Switch
            label="Free event"
            mt={{ sm: 32 }}
            disabled={isPublished}
            key={form.key('free')}
            {...form.getInputProps('free', { type: 'checkbox' })}
          />
        </SimpleGrid>

        {isPublished && (
          <Alert variant="light" color="aegean">
            This event is live: changes are visible to attendees immediately.
          </Alert>
        )}

        <Group justify="flex-end" gap="sm">
          <Button variant="default" onClick={onClose} disabled={saving}>
            {event ? 'Close' : 'Cancel'}
          </Button>
          {event?.status === 'DRAFT' && (
            <Tooltip label="Save your changes first" disabled={!dirty}>
              <Button variant="light" onClick={publishDialog.open} disabled={dirty || saving}>
                Publish…
              </Button>
            </Tooltip>
          )}
          <Button type="submit" loading={saving}>
            {event ? 'Save changes' : 'Create draft'}
          </Button>
        </Group>
      </Stack>

      {event?.status === 'DRAFT' && <PublishDialog event={event} opened={publishOpen} onClose={publishDialog.close} />}
      {pickerOpen && (
        <CoverPicker initialQuery={form.getValues().title} onPick={chooseCover} onClose={() => setPickerOpen(false)} />
      )}
    </form>
  )
}
