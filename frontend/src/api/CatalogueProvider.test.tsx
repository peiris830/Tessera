import { render, waitFor } from '@testing-library/react'
import { useEffect } from 'react'
import { SessionContext } from '../auth/session'
import { fakeSession } from '../test/render'
import { CatalogueProvider } from './CatalogueProvider'
import { useCatalogue } from './context'

function CallsHealth() {
  const client = useCatalogue()
  useEffect(() => {
    void client.GET('/v1/health')
  }, [client])
  return null
}

async function authorizationSent(session: ReturnType<typeof fakeSession>) {
  const fetchSpy = vi.fn(async () => new Response('{"status":"ok","service":"catalogue"}'))
  vi.stubGlobal('fetch', fetchSpy)
  render(
    <SessionContext.Provider value={session}>
      <CatalogueProvider baseUrl="https://api.example.test">
        <CallsHealth />
      </CatalogueProvider>
    </SessionContext.Provider>,
  )
  await waitFor(() => expect(fetchSpy).toHaveBeenCalled())
  vi.unstubAllGlobals()
  const request = (fetchSpy.mock.calls[0] as unknown as [Request])[0]
  return request.headers.get('Authorization')
}

test('the app client sends the access token when signed in', async () => {
  expect(await authorizationSent(fakeSession({ roles: ['attendee'] }))).toBe('Bearer test-access-token')
})

test('the app client sends no token when signed out', async () => {
  expect(await authorizationSent(fakeSession())).toBeNull()
})
