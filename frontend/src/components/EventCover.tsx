import { Anchor, Text } from '@mantine/core'
import { useState } from 'react'
import type { Cover } from '../api/catalogue'
import { coverImageUrl, isUnsplashImage, isUnsplashPage, UNSPLASH_HOME } from '../lib/unsplash'
import classes from './EventCover.module.css'
import { MosaicCover } from './MosaicCover'

interface EventCoverProps {
  /** Seeds the generated mosaic shown when there's no photo (or it fails to load). */
  eventId: string
  cover?: Cover | null
  /** CSS size of the cover box. */
  width: number | string
  height: number
  /**
   * Width / height of a photo (e.g. 21 / 9). The photo box then keeps this shape at any width,
   * and `height` applies only to the mosaic fallback.
   */
  aspectRatio?: number
  /** CSS pixel width to request from the CDN when `width` isn't a number (e.g. '100%'). */
  imageWidth?: number
  radius?: number | string
  muted?: boolean
  /** Mosaic grid used for the fallback. */
  cols?: number
  rows?: number
  /** Show the photographer credit on the photo (required where photos are shown large). */
  credit?: boolean
  /** Describe the photo to screen readers (off for thumbnails next to the event title). */
  describe?: boolean
}

/**
 * An event's cover: its Unsplash photo if it has one, otherwise (or if the image can't be
 * loaded) the generated mosaic. The photo's dominant colour fills the box while it loads.
 */
export function EventCover({
  eventId,
  cover,
  width,
  height,
  aspectRatio,
  imageWidth,
  radius = 'var(--mantine-radius-md)',
  muted = false,
  cols,
  rows,
  credit = false,
  describe = false,
}: EventCoverProps) {
  // Remembers which URL failed, so a different photo later gets its own chance.
  const [failedUrl, setFailedUrl] = useState<string | null>(null)
  const photo = cover && isUnsplashImage(cover.url) && failedUrl !== cover.url ? cover : null

  if (!photo) {
    return (
      <MosaicCover seed={eventId} cols={cols} rows={rows} width={width} height={height} radius={radius} muted={muted} />
    )
  }
  const requestWidth = typeof width === 'number' ? width : (imageWidth ?? 800)
  // Ask the CDN for the box's exact shape, so the photo is cropped once (centred), not twice.
  const requestHeight = aspectRatio ? requestWidth / aspectRatio : height
  const size = aspectRatio ? { width, aspectRatio } : { width, height }
  return (
    <div
      className={classes.cover}
      data-testid="photo-cover"
      style={{ ...size, borderRadius: radius, backgroundColor: photo.color }}
    >
      <img
        className={classes.image}
        src={coverImageUrl(photo.url, requestWidth, requestHeight)}
        alt={describe ? photo.alt || 'Event cover photo' : ''}
        loading="lazy"
        decoding="async"
        data-muted={muted || undefined}
        onError={() => setFailedUrl(photo.url)}
      />
      {credit && (
        <div className={classes.credit}>
          <CoverCredit cover={photo} />
        </div>
      )}
    </div>
  )
}

/** "Photo by <name> on Unsplash", both linked, as Unsplash's attribution rules ask. */
export function CoverCredit({ cover, c }: { cover: Cover; c?: string }) {
  const link = { target: '_blank', rel: 'noopener noreferrer', inherit: true, underline: 'always' } as const
  return (
    <Text fz="xs" c={c} lh={1.3}>
      Photo by{' '}
      {isUnsplashPage(cover.photographerUrl) ? (
        <Anchor href={cover.photographerUrl} {...link}>
          {cover.photographerName}
        </Anchor>
      ) : (
        cover.photographerName
      )}{' '}
      on{' '}
      <Anchor href={UNSPLASH_HOME} {...link}>
        Unsplash
      </Anchor>
    </Text>
  )
}
