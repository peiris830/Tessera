import dayjs from 'dayjs'
import type { Event } from '../../api/catalogue'
import { fieldError, toCreateBody, toFormValues, toUpdateBody } from './formMapping'

const draft: Event = {
  eventId: 'evt-1',
  title: 'Summer Jazz Night',
  description: 'Standards and originals.',
  venue: { name: 'Blue Room', city: 'London' },
  startsAt: '2027-07-12T18:30:00Z',
  capacity: 120,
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
  })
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

test.each([
  ['body.venue.city: String should have at least 1 character', 'city', 'String should have at least 1 character'],
  ['body.startsAt: Value error, must be in the future', 'startsAt', 'Must be in the future'],
  ['body.capacity: Input should be greater than 0', 'capacity', 'Input should be greater than 0'],
])('the API validation message "%s" lands on its field', (message, field, text) => {
  expect(fieldError(message)).toEqual({ field, message: text })
})

test('messages that are not about a form field are left for the form-level alert', () => {
  expect(fieldError("'to' must not be before 'from'")).toBeNull()
  expect(fieldError('body: fields cannot be set to null')).toBeNull()
})
