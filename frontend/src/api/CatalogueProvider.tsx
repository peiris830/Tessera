import { type ReactNode, useState } from 'react'
import { useSession } from '../auth/session'
import { bearerToken, createCatalogueClient } from './catalogue'
import { CatalogueContext } from './context'

/**
 * Creates the Catalogue client once. Every request gets a correlation ID and, when someone is
 * signed in, their current access token (read per request, so refreshed tokens are used).
 */
export function CatalogueProvider({ baseUrl, children }: { baseUrl: string; children: ReactNode }) {
  const { getAccessToken } = useSession()
  const [client] = useState(() =>
    createCatalogueClient(baseUrl, { middleware: [bearerToken(() => getAccessToken())] }),
  )
  return <CatalogueContext.Provider value={client}>{children}</CatalogueContext.Provider>
}
