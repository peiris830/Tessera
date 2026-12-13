import dayjs from 'dayjs'
import type { Cover, Event } from '../../api/catalogue'
import { fieldError, toCreateBody, toFormValues, toUpdateBody } from './formMapping'

const draft: Event = {
  eventId: 'evt-1',
  title: 'Summer Jazz Night',
  description: 'Standards and originals.',
  venue: { name: 'Blue Room', city: 'London' },
  startsAt: '2027-07-12T18:30:00Z',
  capacity: 120,
  price: { amountMinor: 2550, currency: 'GBP' },
  status: 'DRAFT',
}

test('form values round-trip to an API body with an exact UTC instant', () => {
  const body = toCreateBody({ ...toFormValues(draft), title: '  Summer Jazz Night  ' })

  expect(body).toEqual({
    title: 'Summer Jazz Night',
    description: 'Standards and originals.',
    venue: { name: 'Blue Room', city: 'London' },
    startsAt: '2027-07-12T18:30:00.000Z',
    capacity: 120,
    price: { amountMinor: 2550, currency: 'GBP' },
  })
})

const photo = (photoId: string): Cover => ({
  photoId,
  url: `https://images.unsplash.com/${photoId}`,
  alt: '',
  color: '#000000',
  photographerName: 'P',
  photographerUrl: 'https://unsplash.com/@p',
})

test('a chosen cover is sent as its photo ID only', () => {
  const body = toCreateBody({ ...toFormValues(draft), cover: photo('abc') })

  expect(body.coverPhotoId).toBe('abc')
  expect(body).not.toHaveProperty('cover')
  expect(toCreateBody(toFormValues(draft))).not.toHaveProperty('coverPhotoId')
})

test('cover changes are sent as coverPhotoId; removing sends null; unchanged sends nothing', () => {
  const withCover = { ...draft, cover: photo('abc') }

  expect(toUpdateBody(draft, { ...toFormValues(draft), cover: photo('abc') })).toEqual({ coverPhotoId: 'abc' })
  expect(toUpdateBody(withCover, { ...toFormValues(withCover), cover: photo('def') })).toEqual({ coverPhotoId: 'def' })
  expect(toUpdateBody(withCover, { ...toFormValues(withCover), cover: null })).toEqual({ coverPhotoId: null })
  expect(toUpdateBody(withCover, toFormValues(withCover))).toBeNull()
})

test('an unchanged form produces no update at all', () => {
  expect(toUpdateBody(draft, toFormValues(draft))).toBeNull()
})

test('only changed fields are sent; the venue is sent whole', () => {
  const values = { ...toFormValues(draft), title: 'Late Jazz', city: 'Leeds' }

  expect(toUpdateBody(draft, values)).toEqual({
    title: 'Late Jazz',
    venue: { name: 'Blue Room', city: 'Leeds' },
  })
})

test('a new start time is sent as UTC', () => {
  const later = dayjs(draft.startsAt).add(1, 'hour').format('YYYY-MM-DD HH:mm:ss')

  expect(toUpdateBody(draft, { ...toFormValues(draft), startsAt: later })).toEqual({
    startsAt: '2027-07-12T19:30:00.000Z',
  })
})

test('capacity is never sent for a published event', () => {
  const published = { ...draft, status: 'PUBLISHED' as const }

  expect(toUpdateBody(published, { ...toFormValues(published), capacity: 999 })).toBeNull()
  expect(toUpdateBody(draft, { ...toFormValues(draft), capacity: 999 })).toEqual({ capacity: 999 })
})

test('prices are shown in normal units and sent in smallest units', () => {
  const values = toFormValues(draft)
  expect(values).toMatchObject({ priceAmount: 25.5, currency: 'GBP', free: false })

  expect(toCreateBody({ ...values, priceAmount: 4500, currency: 'JPY' }).price).toEqual({ amountMinor: 4500, currency: 'JPY' })
  expect(toCreateBody({ ...values, free: true }).price).toEqual({ amountMinor: 0, currency: 'GBP' })
})

test('a free event opens with the Free switch on and no amount', () => {
  const free = { ...draft, price: { amountMinor: 0, currency: 'EUR' as const } }

  expect(toFormValues(free)).toMatchObject({ priceAmount: '', currency: 'EUR', free: true })
})

test('a new event starts in the last currency used', () => {
  localStorage.setItem('tessera.lastCurrency', 'AUD')

  expect(toFormValues(null).currency).toBe('AUD')
  localStorage.clear()
})

test('a changed price is sent for drafts only', () => {
  const published = { ...draft, status: 'PUBLISHED' as const }
  const cheaper = (event: Event) => ({ ...toFormValues(event), priceAmount: 20 })

  expect(toUpdateBody(draft, cheaper(draft))).toEqual({ price: { amountMinor: 2000, currency: 'GBP' } })
  expect(toUpdateBody(draft, { ...toFormValues(draft), currency: 'EUR' })).toEqual({
    price: { amountMinor: 2550, currency: 'EUR' },
  })
  expect(toUpdateBody(published, cheaper(published))).toBeNull()
})

test.each([
  ['body.venue.city: String should have at least 1 character', 'city', 'String should have at least 1 character'],
  ['body.startsAt: Value error, must be in the future', 'startsAt', 'Must be in the future'],
  ['body.capacity: Input should be greater than 0', 'capacity', 'Input should be greater than 0'],
  ['body.price.amountMinor: Input should be greater than or equal to 0', 'priceAmount', 'Input should be greater than or equal to 0'],
  ['body.price.currency: Input should be \'GBP\', \'EUR\'', 'currency', "Input should be 'GBP', 'EUR'"],
  ['body.coverPhotoId: Unsplash has no photo with this ID', 'cover', 'Unsplash has no photo with this ID'],
])('the API validation message "%s" lands on its field', (message, field, text) => {
  expect(fieldError(message)).toEqual({ field, message: text })
})

test('messages that are not about a form field are left for the form-level alert', () => {
  expect(fieldError("'to' must not be before 'from'")).toBeNull()
  expect(fieldError('body: fields cannot be set to null')).toBeNull()
})
