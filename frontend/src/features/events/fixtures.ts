/**
 * Synthetic sample events for tests (served by src/test/fakeCatalogue.ts). The app itself
 * reads the Catalogue API; dev data comes from scripts/seed_events.py.
 */
import type { Cover, Event } from '../../api/catalogue'

const inDays = (days: number, hour: number, minute = 0) => {
  const d = new Date()
  d.setUTCDate(d.getUTCDate() + days)
  d.setUTCHours(hour, minute, 0, 0)
  return d.toISOString().replace(/\.\d{3}Z$/, 'Z')
}

/** Synthetic Unsplash-shaped photos (the URLs are never fetched in tests). */
export const SAMPLE_COVERS: Cover[] = Array.from({ length: 30 }, (_, i) => ({
  photoId: `photo-${i + 1}`,
  url: `https://images.unsplash.com/photo-test-${i + 1}?ixid=test`,
  alt: `Synthetic stage photo ${i + 1}`,
  color: '#405060',
  photographerName: `Photographer ${i + 1}`,
  photographerUrl: `https://unsplash.com/@photographer${i + 1}?utm_source=tessera&utm_medium=referral`,
}))

export const SAMPLE_EVENTS: Event[] = [
  {
    eventId: 'sample-1',
    title: 'Summer Jazz Night',
    description:
      'An evening of acoustic quintet jazz in the main auditorium. Doors open 45 minutes before the performance, with unreserved seating across the stalls and balcony.\n\nTwo 50-minute sets with a 20-minute interval. Step-free seating on the ground level.',
    venue: { name: 'Test Hall', city: 'Testville' },
    startsAt: inDays(3, 14),
    capacity: 500,
    price: { amountMinor: 2500, currency: 'GBP' },
    status: 'PUBLISHED',
  },
  {
    eventId: 'sample-2',
    title: 'String Quartet in the Courtyard',
    description: 'Haydn and Shostakovich under the arches. Bring a cushion; seating is on stone steps.',
    venue: { name: 'Atrium Stage', city: 'Old Quarter' },
    startsAt: inDays(6, 14, 30),
    capacity: 180,
    price: { amountMinor: 1800, currency: 'EUR' },
    status: 'PUBLISHED',
  },
  {
    eventId: 'sample-3',
    title: 'Civic Design & Architecture Forum',
    description: 'Talks and a panel on public spaces, followed by a networking reception.',
    venue: { name: 'Forum Auditorium', city: 'Riverport' },
    startsAt: inDays(18, 13),
    capacity: 850,
    price: { amountMinor: 0, currency: 'USD' },
    status: 'PUBLISHED',
  },
  {
    eventId: 'sample-4',
    title: 'Late Night Electronic Showcase',
    description: 'Four local producers, one long night.',
    venue: { name: 'Foundry Annex', city: 'Milltown' },
    startsAt: inDays(40, 15, 30),
    capacity: 420,
    price: { amountMinor: 4500, currency: 'JPY' },
    status: 'PUBLISHED',
  },
  {
    eventId: 'sample-5',
    title: 'Autumn Chamber Recital',
    description: 'Draft: programme still being finalised.',
    venue: { name: 'Civic Conservatory', city: 'Northbridge' },
    startsAt: inDays(75, 14, 30),
    capacity: 320,
    price: { amountMinor: 3000, currency: 'GBP' },
    status: 'DRAFT',
  },
  {
    eventId: 'sample-6',
    title: 'Winter Choral Gala',
    description: '',
    venue: { name: 'St. Jude Hall', city: 'Riverport' },
    startsAt: inDays(120, 13, 30),
    capacity: 640,
    price: { amountMinor: 4200, currency: 'AUD' },
    status: 'DRAFT',
  },
  {
    eventId: 'sample-7',
    title: 'Spring Brass Matinee',
    description: 'Cancelled due to venue works.',
    venue: { name: 'Bandstand Pavilion', city: 'Milltown' },
    startsAt: inDays(30, 9),
    capacity: 220,
    price: { amountMinor: 1200, currency: 'GBP' },
    status: 'CANCELLED',
  },
]
