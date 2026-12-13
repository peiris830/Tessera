/**
 * Converting between the event form and the Catalogue API (pure functions, unit-tested).
 */
import dayjs from 'dayjs'
import type { Cover, Currency, Event, EventCreate, EventUpdate, Price } from '../../api/catalogue'
import { fromMinorUnits, lastUsedCurrency, toMinorUnits } from '../../lib/money'

export interface FormValues {
  title: string
  description: string
  venueName: string
  city: string
  /** Local date-time as the date picker gives it ("YYYY-MM-DD HH:mm:ss"), or null. */
  startsAt: string | null
  capacity: number | string
  /** In the currency's normal unit (25.50, or 4500 for yen); ignored when `free`. */
  priceAmount: number | string
  currency: Currency
  free: boolean
  /** The chosen Unsplash photo (kept whole for the preview); only its ID is sent. */
  cover: Cover | null
}

export function toFormValues(event: Event | null): FormValues {
  return {
    title: event?.title ?? '',
    description: event?.description ?? '',
    venueName: event?.venue.name ?? '',
    city: event?.venue.city ?? '',
    startsAt: event ? dayjs(event.startsAt).format('YYYY-MM-DD HH:mm:ss') : null,
    capacity: event?.capacity ?? '',
    priceAmount: event?.price && event.price.amountMinor > 0 ? fromMinorUnits(event.price.amountMinor, event.price.currency) : '',
    currency: event?.price?.currency ?? lastUsedCurrency(),
    free: event?.price?.amountMinor === 0,
    cover: event?.cover ?? null,
  }
}

/** The picker's local time → an exact instant in UTC, e.g. "2027-07-12T18:30:00.000Z". */
const toInstant = (local: string) => dayjs(local).toISOString()

export function toCreateBody(values: FormValues): EventCreate {
  return {
    title: values.title.trim(),
    description: values.description.trim(),
    venue: { name: values.venueName.trim(), city: values.city.trim() },
    startsAt: toInstant(values.startsAt!),
    capacity: Number(values.capacity),
    price: toPrice(values),
    ...(values.cover && { coverPhotoId: values.cover.photoId }),
  }
}

function toPrice(values: FormValues): Price {
  const amountMinor = values.free ? 0 : toMinorUnits(Number(values.priceAmount), values.currency)
  return { amountMinor, currency: values.currency }
}

/**
 * Only the fields that changed (PATCH semantics), so a stale copy in this tab can't overwrite
 * fields someone else changed. The API replaces the venue as a whole, so a change to either
 * part sends both. Returns null when nothing changed.
 */
export function toUpdateBody(original: Event, values: FormValues): EventUpdate | null {
  const next = toCreateBody(values)
  const body: EventUpdate = {}
  if (next.title !== original.title) body.title = next.title
  if (next.description !== original.description) body.description = next.description
  if (next.venue.name !== original.venue.name || next.venue.city !== original.venue.city) {
    body.venue = next.venue
  }
  if (!dayjs(next.startsAt).isSame(original.startsAt)) body.startsAt = next.startsAt
  if (original.status !== 'PUBLISHED' && next.capacity !== original.capacity) {
    body.capacity = next.capacity // locked once published (the API would answer 409)
  }
  const samePrice =
    next.price.amountMinor === original.price?.amountMinor && next.price.currency === original.price?.currency
  if (original.status !== 'PUBLISHED' && !samePrice) body.price = next.price // locked too
  const photoId = values.cover?.photoId ?? null
  if (photoId !== (original.cover?.photoId ?? null)) body.coverPhotoId = photoId // null removes it
  return Object.keys(body).length > 0 ? body : null
}

const FIELD_BY_API_PATH: Record<string, keyof FormValues> = {
  title: 'title',
  description: 'description',
  'venue.name': 'venueName',
  'venue.city': 'city',
  venue: 'venueName',
  startsAt: 'startsAt',
  starts_at: 'startsAt',
  capacity: 'capacity',
  price: 'priceAmount',
  'price.amountMinor': 'priceAmount',
  'price.amount_minor': 'priceAmount',
  'price.currency': 'currency',
  coverPhotoId: 'cover',
}

/**
 * The API's 422 message looks like "body.venue.city: String should have at least 1 character".
 * Returns the form field it belongs to and a readable message, or null if it isn't about a field.
 */
export function fieldError(message: string): { field: keyof FormValues; message: string } | null {
  const match = message.match(/^body\.([\w.]+): (.+)$/)
  const field = match && FIELD_BY_API_PATH[match[1]!]
  if (!match || !field) return null
  const reason = match[2]!.replace(/^Value error, /, '')
  return { field, message: reason.charAt(0).toUpperCase() + reason.slice(1) }
}
