import { MantineProvider } from '@mantine/core'
import { fireEvent, render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import type { Cover } from '../api/catalogue'
import { coverImageUrl } from '../lib/unsplash'
import { EventCover } from './EventCover'

const cover: Cover = {
  photoId: 'abc',
  url: 'https://images.unsplash.com/photo-abc?ixid=xyz',
  alt: 'crowd at a concert',
  color: '#26402a',
  photographerName: 'Ana R.',
  photographerUrl: 'https://unsplash.com/@ana?utm_source=tessera&utm_medium=referral',
}

const wrapper = ({ children }: { children: ReactNode }) => <MantineProvider env="test">{children}</MantineProvider>
const renderCover = (ui: ReactNode) => render(ui, { wrapper })

test('without a photo the generated mosaic is shown', () => {
  renderCover(<EventCover eventId="e1" cover={null} width={64} height={64} />)

  expect(screen.getByTestId('mosaic-cover')).toBeInTheDocument()
  expect(screen.queryByRole('img')).not.toBeInTheDocument()
})

test('a photo is requested at its display size from the CDN, on its dominant colour', () => {
  renderCover(<EventCover eventId="e1" cover={cover} width={64} height={64} />)

  const img = screen.getByTestId('photo-cover').querySelector('img')!
  const src = new URL(img.src)
  expect(src.hostname).toBe('images.unsplash.com')
  expect(src.searchParams.get('ixid')).toBe('xyz') // Unsplash's own parameters are kept
  expect(src.searchParams.get('w')).toBe('128') // 2x for high-DPI screens
  expect(src.searchParams.get('h')).toBe('128')
  expect(src.searchParams.get('fit')).toBe('crop')
  expect(img).toHaveAttribute('alt', '') // thumbnails are decorative by default
  expect(screen.getByTestId('photo-cover').style.backgroundColor).toBe('rgb(38, 64, 42)')
})

test('a banner keeps its shape at any width and is requested in exactly that shape', () => {
  renderCover(<EventCover eventId="e1" cover={cover} width="min(100%, 1100px)" height={120} aspectRatio={21 / 9} imageWidth={1100} />)

  const box = screen.getByTestId('photo-cover')
  expect(box.style.aspectRatio).not.toBe('')
  expect(box.style.height).toBe('') // the shape sets the height, not the mosaic's 120px
  const src = new URL(box.querySelector('img')!.src)
  expect(src.searchParams.get('w')).toBe('2200')
  expect(src.searchParams.get('h')).toBe('943') // 2200 / (21 / 9), so the CDN crop matches the box
})

test('if the photo fails to load, the mosaic takes its place', () => {
  renderCover(<EventCover eventId="e1" cover={cover} width={64} height={64} />)

  fireEvent.error(screen.getByTestId('photo-cover').querySelector('img')!)

  expect(screen.getByTestId('mosaic-cover')).toBeInTheDocument()
})

test('images from anywhere but Unsplash are never shown', () => {
  renderCover(<EventCover eventId="e1" cover={{ ...cover, url: 'https://evil.example/x.jpg' }} width={64} height={64} />)

  expect(screen.getByTestId('mosaic-cover')).toBeInTheDocument()
})

test('the credit links the photographer and Unsplash with referral parameters', () => {
  renderCover(<EventCover eventId="e1" cover={cover} width="100%" height={220} credit describe />)

  expect(screen.getByRole('img', { name: 'crowd at a concert' })).toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'Ana R.' })).toHaveAttribute('href', cover.photographerUrl)
  const unsplash = new URL(screen.getByRole('link', { name: 'Unsplash' }).getAttribute('href')!)
  expect(unsplash.hostname).toBe('unsplash.com')
  expect(unsplash.searchParams.get('utm_source')).toBe('tessera')
  expect(unsplash.searchParams.get('utm_medium')).toBe('referral')
})

test('a credit URL that is not on unsplash.com is shown as plain text, not a link', () => {
  renderCover(
    <EventCover eventId="e1" cover={{ ...cover, photographerUrl: 'javascript:alert(1)' }} width={64} height={64} credit />,
  )

  expect(screen.getByText(/Ana R\./)).toBeInTheDocument()
  expect(screen.queryByRole('link', { name: 'Ana R.' })).not.toBeInTheDocument()
})

test('coverImageUrl asks for a cropped, compressed, auto-format image', () => {
  const url = new URL(coverImageUrl(cover.url, 300, 200))

  expect(Object.fromEntries(url.searchParams)).toEqual({
    ixid: 'xyz',
    w: '600',
    h: '400',
    fit: 'crop',
    auto: 'format',
    q: '70',
  })
})
