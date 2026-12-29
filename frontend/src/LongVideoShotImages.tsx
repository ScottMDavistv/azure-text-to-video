import { useRef, useState } from 'react'
import { IMAGE_TYPES, MAX_IMAGE_BYTES, MAX_SHOT_IMAGES, type StoredImage } from './longVideoDraft.mjs'
import { VideoApiError } from './secureJourney.mjs'

export type PickedImage = StoredImage & { name: string }
export type AddImage = (file: File, signal: AbortSignal) => Promise<StoredImage>

const REASONS: Record<string, string> = {
  image_invalid: 'This file could not be read as a picture. Use a PNG, JPEG or WebP.',
  image_too_large: 'This picture is too large. Use one of up to 10 MB and 8,000 pixels a side.',
  image_too_small: 'This picture is too small. Use one of at least 64 pixels a side.',
}

function problem(cause: unknown) {
  if (cause instanceof VideoApiError) {
    if (cause.code && REASONS[cause.code]) return REASONS[cause.code]
    if (cause.status === 413) return REASONS.image_too_large
    if (cause.status === 404) return 'Reference images are not turned on yet.'
    return 'The picture was not saved. Try again.'
  }
  return cause instanceof Error ? cause.message : 'The picture was not saved. Try again.'
}

// Release 5.4: up to four pictures that guide one shot. Each is saved privately when it is chosen; nothing is sent
// to Fal until the video is approved and this shot is made.
export function LongVideoShotImages({ label, images, add, onImages }: {
  label: string
  images: readonly PickedImage[]
  add: AddImage
  onImages: (change: (now: readonly PickedImage[]) => PickedImage[]) => void
}) {
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const picker = useRef<HTMLInputElement>(null)
  async function choose(files: FileList | null) {
    if (!files?.length || busy) return
    setBusy(true)
    setNotice('')
    try {
      for (const file of [...files].slice(0, MAX_SHOT_IMAGES - images.length)) {
        if (!IMAGE_TYPES.includes(file.type) || file.size > MAX_IMAGE_BYTES) throw new Error('Use a PNG, JPEG or WebP picture of up to 10 MB.')
        const stored = await add(file, new AbortController().signal)
        onImages(now => now.length >= MAX_SHOT_IMAGES || now.some(x => x.image === stored.image) ? [...now] : [...now, { ...stored, name: file.name }])
      }
      if (files.length > MAX_SHOT_IMAGES - images.length) setNotice('A shot can have up to 4 images, so not all were added.')
    } catch (cause) {
      setNotice(problem(cause))
    } finally {
      setBusy(false)
      if (picker.current) picker.current.value = ''
    }
  }
  return <div className="long-video-shot-images">
    <span id={`images-${label}`}>{label} reference images (optional)</span>
    {images.length > 0 && <ol aria-labelledby={`images-${label}`}>
      {images.map((image, i) => <li key={image.image}>{image.name} ({image.width} × {image.height}){' '}
        <button type="button" className="secondary" aria-label={`Remove ${image.name} from ${label}`}
          onClick={() => onImages(now => now.filter((_, at) => at !== i))}>Remove</button></li>)}
    </ol>}
    {images.length < MAX_SHOT_IMAGES && <label className="long-video-add-image">{busy ? 'Saving the picture…' : 'Add image'}{' '}
      <input ref={picker} type="file" multiple accept={IMAGE_TYPES.join(',')} disabled={busy} aria-label={`Add image to ${label}`}
        onChange={event => void choose(event.target.files)} /></label>}
    <p className="muted">The image is sent to Fal to make this shot. Fal may keep a copy.</p>
    {notice && <p role="alert">{notice}</p>}
  </div>
}
