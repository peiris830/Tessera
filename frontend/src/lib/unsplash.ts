/**
 * Unsplash helpers. Cover photos are hotlinked from Unsplash's image CDN (as their API terms
 * require); loading images there doesn't count against the API rate limit.
 */

const IMAGE_HOST = 'images.unsplash.com'
const REFERRAL = { utm_source: 'tessera', utm_medium: 'referral' }

/** Unsplash's home page with the referral parameters their attribution rules ask for. */
export const UNSPLASH_HOME = withReferral('https://unsplash.com/')

export function withReferral(href: string): string {
  const url = new URL(href)
  for (const [key, value] of Object.entries(REFERRAL)) url.searchParams.set(key, value)
  return url.toString()
}

function isHttpsOn(href: string, host: string): boolean {
  try {
    const url = new URL(href)
    return url.protocol === 'https:' && url.hostname === host
  } catch {
    return false
  }
}

/** Only images served by Unsplash's CDN are shown (the API guarantees it; this double-checks). */
export const isUnsplashImage = (href: string) => isHttpsOn(href, IMAGE_HOST)

/** Credit links must point at unsplash.com (never e.g. a `javascript:` URL). */
export const isUnsplashPage = (href: string) => isHttpsOn(href, 'unsplash.com')

/**
 * The image at the size it's shown: Unsplash's CDN resizes and crops on the fly (`w`, `h`,
 * `fit=crop`), picks WebP/AVIF when the browser supports it (`auto=format`) and compresses
 * (`q`). Width and height are CSS pixels; twice that is requested for sharp high-DPI screens.
 */
export function coverImageUrl(raw: string, width: number, height: number): string {
  const url = new URL(raw)
  url.searchParams.set('w', String(Math.round(width * 2)))
  url.searchParams.set('h', String(Math.round(height * 2)))
  url.searchParams.set('fit', 'crop')
  url.searchParams.set('auto', 'format')
  url.searchParams.set('q', '70')
  return url.toString()
}
