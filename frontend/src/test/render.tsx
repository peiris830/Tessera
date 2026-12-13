import { render } from '@testing-library/react'
import type { ReactElement } from 'react'
import { createMemoryRouter, RouterProvider } from 'react-router'
import { CatalogueContext } from '../api/context'
import { AppProviders } from '../app/AppProviders'
import { type Role, type Session, SessionContext } from '../auth/session'
import { SAMPLE_EVENTS } from '../features/events/fixtures'
import { type FakeCatalogue, fakeCatalogue } from './fakeCatalogue'

/** A session for tests: signed out unless `as` gives roles. Callbacks are spies. */
export function fakeSession(as?: { email?: string; roles: Role[] }, status?: Session['status']): Session {
  return {
    status: status ?? (as ? 'signedIn' : 'signedOut'),
    user: as ? { email: as.email ?? 'user@example.com', roles: as.roles } : undefined,
    signIn: vi.fn(),
    signOut: vi.fn(),
    getAccessToken: vi.fn(async () => (as ? 'test-access-token' : undefined)),
  }
}

export const organiser = () => fakeSession({ email: 'maya.patel@example.com', roles: ['organiser'] })
export const attendee = () => fakeSession({ email: 'amara.okafor@example.com', roles: ['attendee'] })

/**
 * Render with the real providers, a session, a fake Catalogue API (sample events by default)
 * and an in-memory router starting at `route`.
 */
export function renderAt(
  ui: ReactElement,
  route = '/',
  session: Session = fakeSession(),
  catalogue: FakeCatalogue = fakeCatalogue(SAMPLE_EVENTS),
) {
  // Same shape as main.tsx: a data router (so useBlocker works) around the app's own <Routes>.
  const router = createMemoryRouter([{ path: '*', element: ui }], { initialEntries: [route] })
  const result = render(
    <AppProviders env="test">
      <SessionContext.Provider value={session}>
        <CatalogueContext.Provider value={catalogue.client}>
          <RouterProvider router={router} />
        </CatalogueContext.Provider>
      </SessionContext.Provider>
    </AppProviders>,
  )
  return { ...result, session, catalogue, router }
}
