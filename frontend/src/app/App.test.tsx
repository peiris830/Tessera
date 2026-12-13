import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { SAMPLE_COVERS, SAMPLE_EVENTS } from '../features/events/fixtures'
import { fakeCatalogue } from '../test/fakeCatalogue'
import { organiser, renderAt } from '../test/render'
import App from './App'

test('the home page redirects to upcoming events with a useful placeholder pane', async () => {
  renderAt(<App />, '/')
  expect(await screen.findByRole('heading', { name: 'Upcoming events' })).toBeInTheDocument()
  expect(await screen.findByRole('heading', { name: /upcoming events$/, level: 2 })).toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'Tessera home' })).toBeInTheDocument()
})

test('selecting an event shows its details in the split view', async () => {
  const user = userEvent.setup()
  renderAt(<App />, '/events')
  await user.click(await screen.findByRole('button', { name: /Summer Jazz Night/ }))
  expect(await screen.findByRole('heading', { name: 'Summer Jazz Night', level: 1 })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: /Reserve/ })).toBeDisabled()
})

test('an event with a cover photo shows it as a banner with the photographer credit', async () => {
  const events = SAMPLE_EVENTS.map((e) => (e.eventId === 'sample-1' ? { ...e, cover: SAMPLE_COVERS[0]! } : e))
  renderAt(<App />, '/events/sample-1', undefined, fakeCatalogue(events))

  expect(await screen.findByRole('img', { name: 'Synthetic stage photo 1' })).toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'Photographer 1' })).toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'Unsplash' })).toBeInTheDocument()
})

test('search filters the event list', async () => {
  const user = userEvent.setup()
  renderAt(<App />, '/events')
  await screen.findByRole('button', { name: /String Quartet/ })
  await user.type(screen.getByLabelText('Search events'), 'quartet')
  expect(screen.getByRole('button', { name: /String Quartet/ })).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /Summer Jazz Night/ })).not.toBeInTheDocument()
})

test('organisers cannot edit cancelled events and can only publish drafts', async () => {
  renderAt(<App />, '/organiser/events', organiser())
  const cancelled = (await screen.findByText('Spring Brass Matinee')).closest('tr')!
  expect(within(cancelled).queryByRole('button', { name: /Edit/ })).not.toBeInTheDocument()
  const published = screen.getByText('Summer Jazz Night').closest('tr')!
  expect(within(published).queryByRole('button', { name: /Publish/ })).not.toBeInTheDocument()
  const draft = screen.getByText('Winter Choral Gala').closest('tr')!
  expect(within(draft).getByRole('button', { name: /Publish/ })).toBeInTheDocument()
})

test('editing a published event locks capacity and price', async () => {
  renderAt(<App />, '/organiser/events/sample-1', organiser())
  expect(await screen.findByRole('heading', { name: 'Edit event' })).toBeInTheDocument()
  expect(screen.getByLabelText(/^Capacity/, { selector: 'input' })).toBeDisabled()
  expect(screen.getByLabelText('Capacity locked')).toBeInTheDocument()
  expect(screen.getByLabelText(/^Price per place/, { selector: 'input' })).toBeDisabled()
  expect(screen.getByLabelText('Price locked')).toBeInTheDocument()
})

test('the create form asks for a price unless the event is free', async () => {
  const user = userEvent.setup()
  renderAt(<App />, '/organiser/events/new', organiser())
  await user.click(await screen.findByRole('button', { name: 'Create draft' }))
  expect(screen.getByText('Enter a price, or switch on Free')).toBeInTheDocument()

  await user.click(screen.getByLabelText('Free event'))
  await user.click(screen.getByRole('button', { name: 'Create draft' }))
  expect(screen.queryByText('Enter a price, or switch on Free')).not.toBeInTheDocument()
})

test('the create form reports invalid input', async () => {
  const user = userEvent.setup()
  renderAt(<App />, '/organiser/events/new', organiser())
  await user.click(await screen.findByRole('button', { name: 'Create draft' }))
  expect(screen.getByText('Title is required')).toBeInTheDocument()
  expect(screen.getByText('Start date and time must be in the future')).toBeInTheDocument()
})

test('unknown routes show a 404 page', () => {
  renderAt(<App />, '/no/such/page')
  expect(screen.getByRole('heading', { name: 'Page not found' })).toBeInTheDocument()
})
