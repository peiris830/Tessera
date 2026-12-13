import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { Event } from '../../api/catalogue'
import App from '../../app/App'
import { fakeCatalogue } from '../../test/fakeCatalogue'
import { fakeSession, renderAt } from '../../test/render'

const DAY = 86_400_000

function events(count: number, firstInDays = 1): Event[] {
  return Array.from({ length: count }, (_, i) => ({
    eventId: `evt-${String(i).padStart(3, '0')}`,
    title: `Generated Event ${i}`,
    description: '',
    venue: { name: 'Test Hall', city: 'Testville' },
    startsAt: new Date(Date.now() + (firstInDays + i) * DAY).toISOString(),
    capacity: 100,
    price: { amountMinor: 1000, currency: 'GBP' },
    status: 'PUBLISHED',
  }))
}

test('pages of events load with "Load more" until everything is shown', async () => {
  const user = userEvent.setup()
  renderAt(<App />, '/events', fakeSession(), fakeCatalogue(events(25)))

  expect(await screen.findByRole('button', { name: /Generated Event 19/ })).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /Generated Event 20/ })).not.toBeInTheDocument()

  await user.click(screen.getByRole('button', { name: 'Load more' }))

  expect(await screen.findByRole('button', { name: /Generated Event 24/ })).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Load more' })).not.toBeInTheDocument()
  expect(screen.getByText("That's everything")).toBeInTheDocument()
})

test('the date range is sent to the API as `to`, so paging stays correct', async () => {
  const user = userEvent.setup()
  const { catalogue } = renderAt(<App />, '/events', fakeSession(), fakeCatalogue(events(20)))
  await screen.findByRole('button', { name: /Generated Event 10/ })

  await user.click(screen.getByText('This week'))

  expect(await screen.findByRole('button', { name: /Generated Event 5/ })).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /Generated Event 10/ })).not.toBeInTheDocument()
  const lastUrl = new URL(catalogue.requests.at(-1)!.url)
  const to = Date.parse(lastUrl.searchParams.get('to')!)
  expect(to - Date.now()).toBeGreaterThan(6.9 * DAY)
  expect(to - Date.now()).toBeLessThanOrEqual(7 * DAY)
})

test('search filters loaded events and says how many were searched', async () => {
  const user = userEvent.setup()
  renderAt(<App />, '/events', fakeSession(), fakeCatalogue(events(25)))
  await screen.findByRole('button', { name: /Generated Event 3/ })

  await user.type(screen.getByLabelText('Search events'), 'Event 12')

  expect(screen.getByRole('button', { name: /Generated Event 12/ })).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /Generated Event 3\b/ })).not.toBeInTheDocument()
  expect(screen.getByText(/Searching 20 loaded events · load more to search further/)).toBeInTheDocument()
})

test('no matches offers to clear the filters', async () => {
  const user = userEvent.setup()
  renderAt(<App />, '/events')
  await screen.findByRole('button', { name: /Summer Jazz Night/ })

  await user.type(screen.getByLabelText('Search events'), 'zzz')
  await user.click(screen.getByRole('button', { name: 'Clear filters' }))

  expect(screen.getByRole('button', { name: /Summer Jazz Night/ })).toBeInTheDocument()
})

test('an empty catalogue says so instead of showing a blank list', async () => {
  renderAt(<App />, '/events', fakeSession(), fakeCatalogue([]))

  expect(await screen.findByText('No upcoming events yet. Check back soon.')).toBeInTheDocument()
})

test('a failed load shows the reference and can be retried', async () => {
  const user = userEvent.setup()
  const catalogue = fakeCatalogue(events(3))
  catalogue.failWith(500)
  renderAt(<App />, '/events', fakeSession(), catalogue)

  // One automatic retry first (server errors may be temporary), about a second later.
  expect(await screen.findByText("Couldn't load events", {}, { timeout: 4000 })).toBeInTheDocument()
  expect(screen.getByText('Reference: test-correlation-id')).toBeInTheDocument()

  catalogue.failWith(null)
  await user.click(screen.getByRole('button', { name: 'Retry' }))
  expect(await screen.findByRole('button', { name: /Generated Event 0/ })).toBeInTheDocument()
})

test('a shared link to an event loads it on its own', async () => {
  renderAt(<App />, '/events/sample-1')

  expect(await screen.findByRole('heading', { name: 'Summer Jazz Night', level: 1 })).toBeInTheDocument()
})

test('a link to a draft or missing event shows "Event not found"', async () => {
  renderAt(<App />, '/events/does-not-exist')

  expect(await screen.findByRole('heading', { name: 'Event not found' })).toBeInTheDocument()
})


test('prices show in the list and on the detail pane', async () => {
  const user = userEvent.setup()
  const [paid, free, legacy] = events(3)
  const list = [
    { ...paid!, title: 'Paid gig', price: { amountMinor: 2550, currency: 'GBP' as const } },
    { ...free!, title: 'Open meetup', price: { amountMinor: 0, currency: 'EUR' as const } },
    { ...legacy!, title: 'Old event', price: null }, // created before prices existed
  ]
  renderAt(<App />, '/events', fakeSession(), fakeCatalogue(list))

  const paidRow = await screen.findByRole('button', { name: /Paid gig/ })
  expect(paidRow).toHaveTextContent('£25.50')
  expect(screen.getByRole('button', { name: /Open meetup/ })).toHaveTextContent('Free')
  expect(screen.getByRole('button', { name: /Old event/ })).toHaveTextContent('Price not set')

  await user.click(paidRow)
  expect(await screen.findByRole('heading', { level: 1, name: 'Paid gig' })).toBeInTheDocument()
  expect(screen.getAllByText('£25.50')).toHaveLength(2) // list row + detail
})
