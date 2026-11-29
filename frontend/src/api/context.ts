import { createContext, useContext } from 'react'
import type { CatalogueClient } from './catalogue'

/** The app's one Catalogue client (provided in main.tsx; tests provide a fake-backed one). */
export const CatalogueContext = createContext<CatalogueClient | null>(null)

export function useCatalogue(): CatalogueClient {
  const client = useContext(CatalogueContext)
  if (client === null) throw new Error('useCatalogue() needs a CatalogueProvider above it')
  return client
}
