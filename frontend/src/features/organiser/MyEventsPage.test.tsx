import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import dayjs from 'dayjs'
import type { Event } from '../../api/catalogue'
import App from '../../app/App'
import { SAMPLE_COVERS, SAMPLE_EVENTS } from '../events/fixtures'
import { fakeCatalogue } from '../../test/fakeCatalogue'
import { organiser, renderAt } from '../../test/render'

type User = ReturnType<typeof userEvent.setup>

function renderConsole(route = '/organiser/events', events: Event[] = SAMPLE_EVENTS) {
  return renderAt(<App />, route, organiser(), fakeCatalogue(events))
}

async function lastBody(requests: Request[], method: string) {
  const request = requests.filter((r) => r.method === method).at(-1)!
  return { url: new URL(request.url).pathname, body: await request.json() }
}

/** Pick the 15th of next month, 00:00 local time, in the date-time picker. */
async function pickStartDate(user: User) {
  await user.click(screen.getByLabelText(/Starts at/))
  await user.click(document.querySelector<HTMLElement>('[data-direction="next"]')!)
  await user.click(screen.getByRole('button', { name: dayjs().add(1, 'month').date(15).format('D MMMM YYYY') }))
  await user.click(document.querySelector<HTMLElement>('.mantine-DateTimePicker-submitButton')!)
}

test("all of the organiser's events load (over several pages), so counts are exact", async () => {
  const many: Event[] = Array.from({ length: 150 }, (_, i) => ({
    ...SAMPLE_EVENTS[0]!,
    eventId: `bulk-${i}`,
    title: `Bulk ${i}`,
    status: i < 30 ? 'DRAFT' : 'PUBLISHED',
  }))
  renderConsole('/organiser/events', many)

  expect(await screen.findByText('All 150')).toBeInTheDocument()
  expect(screen.getByText('Drafts 30')).toBeInTheDocument()
})

test('creating a draft sends it to the API and lands on the new draft, ready to publish', async () => {
  const user = userEvent.setup()
  const { catalogue } = renderConsole('/organiser/events/new')

  await user.type(await screen.findByLabelText(/^Title/), 'Harbour Lights Comedy Night')
  await user.type(screen.getByLabelText(/^Venue name/), 'The Copper Room')
  await user.type(screen.getByLabelText(/^City/), 'Dublin')
  await user.type(screen.getByLabelText(/^Capacity/, { selector: 'input' }), '180')
  await user.type(screen.getByLabelText(/^Price per place/, { selector: 'input' }), '12.5')
  await pickStartDate(user)
  await user.click(screen.getByRole('button', { name: 'Create draft' }))

  expect(await screen.findByRole('heading', { name: 'Edit event' })).toBeInTheDocument()
  expect(screen.getByText('Draft created')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Publish…' })).toBeEnabled()
  const { url, body } = await lastBody(catalogue.requests, 'POST')
  expect(url).toBe('/v1/events')
  expect(body).toMatchObject({
    title: 'Harbour Lights Comedy Night',
    venue: { name: 'The Copper Room', city: 'Dublin' },
    capacity: 180,
    price: { amountMinor: 1250, currency: 'GBP' }, // 12.50 in pence
  })
  expect(body.startsAt).toMatch(/Z$/) // an exact UTC instant
})

test('saving an edit sends only the changed fields', async () => {
  const user = userEvent.setup()
  const { catalogue } = renderConsole('/organiser/events/sample-1')

  const title = await screen.findByLabelText(/^Title/)
  await user.clear(title)
  await user.type(title, 'Summer Jazz Night: Encore')
  await user.click(screen.getByRole('button', { name: 'Save changes' }))

  expect(await screen.findByText('Changes saved')).toBeInTheDocument()
  expect(await lastBody(catalogue.requests, 'PATCH')).toEqual({
    url: '/v1/events/sample-1',
    body: { title: 'Summer Jazz Night: Encore' },
  })
  expect(within(screen.getByRole('table')).getByText('Summer Jazz Night: Encore')).toBeInTheDocument()
})

test('publishing a draft from the form asks first, then marks it published', async () => {
  const user = userEvent.setup()
  const { catalogue } = renderConsole('/organiser/events/sample-6')

  await user.click(await screen.findByRole('button', { name: 'Publish…' }))
  await user.click(screen.getByRole('button', { name: 'Publish event' }))

  expect(await screen.findByText('Published')).toBeInTheDocument()
  expect(catalogue.events().find((e) => e.eventId === 'sample-6')!.status).toBe('PUBLISHED')
})

test('a draft can be published straight from its table row', async () => {
  const user = userEvent.setup()
  const { catalogue } = renderConsole()

  await user.click(await screen.findByRole('button', { name: 'Publish Winter Choral Gala' }))
  await user.click(screen.getByRole('button', { name: 'Publish event' }))

  await waitFor(() => expect(catalogue.events().find((e) => e.title === 'Winter Choral Gala')!.status).toBe('PUBLISHED'))
})

test('Publish waits until unsaved changes are saved', async () => {
  const user = userEvent.setup()
  renderConsole('/organiser/events/sample-6')

  await user.type(await screen.findByLabelText(/^Title/), '!')

  expect(screen.getByRole('button', { name: 'Publish…' })).toBeDisabled()
})

test("the server's validation message appears under the right field", async () => {
  const user = userEvent.setup()
  const { catalogue } = renderConsole('/organiser/events/sample-1')

  await user.type(await screen.findByLabelText(/^City/), 'x')
  catalogue.failNextWith(422, 'VALIDATION_ERROR', 'body.venue.city: String should have at least 1 character')
  await user.click(screen.getByRole('button', { name: 'Save changes' }))

  expect(await screen.findByText('String should have at least 1 character')).toBeInTheDocument()
  expect(screen.queryByText('Not saved')).not.toBeInTheDocument()
})

test('a conflict explains itself and offers to reload the latest version', async () => {
  const user = userEvent.setup()
  const { catalogue } = renderConsole('/organiser/events/sample-1')

  await user.type(await screen.findByLabelText(/^Title/), '!')
  catalogue.failNextWith(409, 'EVENT_STATE_CONFLICT', 'The event changed meanwhile; reload and retry')
  await user.click(screen.getByRole('button', { name: 'Save changes' }))

  expect(await screen.findByText(/changed somewhere else/)).toBeInTheDocument()
  expect(screen.getByText('Reference: test-correlation-id')).toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: 'Reload the latest version' }))
  await waitFor(() => expect(screen.getByLabelText(/^Title/)).toHaveValue('Summer Jazz Night'))
})

test('other refusals show the API message, e.g. capacity locked', async () => {
  const user = userEvent.setup()
  const { catalogue } = renderConsole('/organiser/events/sample-1')

  await user.type(await screen.findByLabelText(/^Title/), '!')
  catalogue.failNextWith(409, 'CAPACITY_LOCKED', "Capacity can't change after publishing")
  await user.click(screen.getByRole('button', { name: 'Save changes' }))

  expect(await screen.findByText("Capacity can't change after publishing")).toBeInTheDocument()
})

test('an expired session offers sign-in instead of failing silently', async () => {
  const user = userEvent.setup()
  const { catalogue, session } = renderConsole('/organiser/events/sample-1')

  await user.type(await screen.findByLabelText(/^Title/), '!')
  catalogue.failNextWith(401, 'UNAUTHORIZED', 'Unauthorized')
  await user.click(screen.getByRole('button', { name: 'Save changes' }))

  expect(await screen.findByText('Your session has expired')).toBeInTheDocument()
  await user.click(screen.getAllByRole('button', { name: 'Sign in' }).at(-1)!)
  expect(session.signIn).toHaveBeenCalled()
})

test('leaving with unsaved changes asks first', async () => {
  const user = userEvent.setup()
  const { router } = renderConsole('/organiser/events/sample-1')

  await user.type(await screen.findByLabelText(/^Title/), ' (moved)')
  await user.click(screen.getByText('String Quartet in the Courtyard'))

  expect(await screen.findByText('Discard unsaved changes?')).toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: 'Keep editing' }))
  expect(router.state.location.pathname).toBe('/organiser/events/sample-1')

  await user.click(screen.getByText('String Quartet in the Courtyard'))
  await user.click(await screen.findByRole('button', { name: 'Discard changes' }))
  await waitFor(() => expect(router.state.location.pathname).not.toBe('/organiser/events/sample-1'))
})

test('a link to an event that is not yours shows "Event not found"', async () => {
  renderConsole('/organiser/events/someone-elses')

  expect(await screen.findByRole('heading', { name: 'Event not found' })).toBeInTheDocument()
})

// ---------- cover photos ----------

test('choosing a cover searches the title, previews the photo with credit, and saves only its ID', async () => {
  const user = userEvent.setup()
  const { catalogue } = renderConsole('/organiser/events/sample-6')

  await user.click(await screen.findByRole('button', { name: 'Choose photo' }))
  const photo = await screen.findByRole('button', { name: 'Synthetic stage photo 2 by Photographer 2' })
  const search = catalogue.requests.find((r) => r.url.includes('/v1/cover-photos'))!
  expect(new URL(search.url).searchParams.get('query')).toBe('Winter Choral Gala')

  await user.click(photo)
  await user.click(screen.getByRole('button', { name: 'Use photo' }))

  expect(screen.queryByText('Choose a cover photo')).not.toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'Photographer 2' })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Publish…' })).toBeDisabled() // unsaved change
  await user.click(screen.getByRole('button', { name: 'Save changes' }))

  expect(await screen.findByText('Changes saved')).toBeInTheDocument()
  expect((await lastBody(catalogue.requests, 'PATCH')).body).toEqual({ coverPhotoId: 'photo-2' })
  expect(catalogue.events().find((e) => e.eventId === 'sample-6')!.cover?.photoId).toBe('photo-2')
})

test('a new search replaces the results and Load more adds the next page', async () => {
  const user = userEvent.setup()
  const { catalogue } = renderConsole('/organiser/events/sample-6')

  await user.click(await screen.findByRole('button', { name: 'Choose photo' }))
  await screen.findByRole('button', { name: /Synthetic stage photo 24 by/ })
  expect(screen.queryByRole('button', { name: /Synthetic stage photo 25 by/ })).not.toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: 'Load more' }))
  expect(await screen.findByRole('button', { name: /Synthetic stage photo 30 by/ })).toBeInTheDocument()

  const box = screen.getByLabelText('Search photos')
  await user.clear(box)
  await user.type(box, 'choir{Enter}')
  await waitFor(() =>
    expect(catalogue.requests.some((r) => new URL(r.url).searchParams.get('query') === 'choir')).toBe(true),
  )
})

test('removing the photo sends null and shows the generated mosaic again', async () => {
  const user = userEvent.setup()
  const withCover = SAMPLE_EVENTS.map((e) => (e.eventId === 'sample-1' ? { ...e, cover: SAMPLE_COVERS[0]! } : e))
  const { catalogue } = renderConsole('/organiser/events/sample-1', withCover)

  await user.click(await screen.findByRole('button', { name: 'Remove photo' }))
  expect(screen.getByText('No photo: attendees see this generated mosaic.')).toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: 'Save changes' }))

  expect(await screen.findByText('Changes saved')).toBeInTheDocument()
  expect((await lastBody(catalogue.requests, 'PATCH')).body).toEqual({ coverPhotoId: null })
})

test('the picker explains when Unsplash is unavailable, and the form still works', async () => {
  const user = userEvent.setup()
  const { catalogue } = renderConsole('/organiser/events/sample-6')

  await screen.findByRole('button', { name: 'Choose photo' })
  catalogue.failNextWith(503, 'COVER_SERVICE_UNAVAILABLE', 'Cover photos are unavailable right now')
  await user.click(screen.getByRole('button', { name: 'Choose photo' }))

  expect(await screen.findByText('Cover photos are unavailable right now')).toBeInTheDocument()
  expect(screen.getByText('Reference: test-correlation-id')).toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: 'Cancel' }))
  expect(screen.getByRole('button', { name: 'Save changes' })).toBeEnabled()
})

test('a new event can be created with a cover photo', async () => {
  const user = userEvent.setup()
  const { catalogue } = renderConsole('/organiser/events/new')

  await user.type(await screen.findByLabelText(/^Title/), 'Harbour Lights Comedy Night')
  await user.type(screen.getByLabelText(/^Venue name/), 'The Copper Room')
  await user.type(screen.getByLabelText(/^City/), 'Dublin')
  await user.type(screen.getByLabelText(/^Capacity/, { selector: 'input' }), '180')
  await user.click(screen.getByLabelText('Free event'))
  await pickStartDate(user)
  await user.click(screen.getByRole('button', { name: 'Choose photo' }))
  await user.click(await screen.findByRole('button', { name: /Synthetic stage photo 1 by/ }))
  await user.click(screen.getByRole('button', { name: 'Use photo' }))
  await user.click(screen.getByRole('button', { name: 'Create draft' }))

  expect(await screen.findByRole('heading', { name: 'Edit event' })).toBeInTheDocument()
  const { body } = await lastBody(catalogue.requests, 'POST')
  expect(body.coverPhotoId).toBe('photo-1')
  expect(body.price).toEqual({ amountMinor: 0, currency: 'GBP' }) // free
  expect(screen.getByRole('link', { name: 'Photographer 1' })).toBeInTheDocument()
})