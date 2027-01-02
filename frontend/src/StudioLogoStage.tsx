import { useEffect, useRef, useState } from 'react'
import { placedLogo, shownPart, STAGE, treatPixels } from './logoLook.mjs'
import type { AppearanceRow } from './filmVersions.mjs'

type Picture = { pixels: Uint8ClampedArray; width: number; height: number }

// 5.5 (R240, R241): the logo as it will look, drawn in this browser while the owner edits. Nothing is sent.
export function StudioLogoStage({ file, how, row, onClear }: { file: File; how: { remove_background: boolean; white: boolean }; row: AppearanceRow; onClear: (clear: boolean) => void }) {
  const [picture, setPicture] = useState<Picture | null | 'unreadable'>(null)
  const stage = useRef<HTMLCanvasElement>(null), tell = useRef(onClear)
  useEffect(() => { tell.current = onClear })
  useEffect(() => {
    let gone = false
    void createImageBitmap(file).then(image => {
      const scale = Math.min(1, STAGE.width / image.width, STAGE.height / image.height), canvas = document.createElement('canvas')
      canvas.width = Math.max(1, Math.round(image.width * scale))
      canvas.height = Math.max(1, Math.round(image.height * scale))
      const draw = canvas.getContext('2d', { willReadFrequently: true })!
      draw.drawImage(image, 0, 0, canvas.width, canvas.height)
      image.close()
      if (gone) return
      const pixels = draw.getImageData(0, 0, canvas.width, canvas.height).data
      setPicture({ pixels, width: canvas.width, height: canvas.height })
      tell.current(treatPixels(pixels, canvas.width, canvas.height, { remove_background: false, white: false }).clear)
    }).catch(() => { if (!gone) setPicture('unreadable') })
    return () => { gone = true }
  }, [file])
  const ready = picture && picture !== 'unreadable' ? picture : null
  const look = ready && treatPixels(ready.pixels, ready.width, ready.height, how)
  useEffect(() => {
    const canvas = stage.current, draw = canvas?.getContext('2d')
    if (!canvas || !draw) return
    draw.fillStyle = '#26364f'
    draw.fillRect(0, 0, canvas.width, canvas.height)
    draw.fillStyle = '#1b2941'
    for (let y = 0; y < 18; y++) for (let x = y % 2; x < 32; x += 2) draw.fillRect(x * 40, y * 40, 40, 40)
    if (!ready || !look) return
    const part = shownPart(look.pixels, ready.width, ready.height), at = part && placedLogo(part, Number(row.size), row.position)
    if (!part || !at) return
    const small = document.createElement('canvas')
    small.width = ready.width
    small.height = ready.height
    small.getContext('2d')!.putImageData(new ImageData(look.pixels, ready.width, ready.height), 0, 0)
    draw.drawImage(small, part.x, part.y, part.width, part.height, at.x, at.y, at.width, at.height)
  })
  if (picture === 'unreadable') return null
  return <>
    <canvas ref={stage} className="studio-stage" width={STAGE.width} height={STAGE.height} role="img" aria-label="Your logo as it will look, in the picture" />
    {how.remove_background && look?.clear && <p role="status">This logo already has no background, so nothing is taken away.</p>}
    {how.remove_background && look?.busy && <p role="alert">The background is not one plain color, so it cannot be removed.</p>}
    {look?.box && <p role="alert">In white this logo would be a plain white box, because it has a background. Remove the background first, or do not make it white.</p>}
  </>
}
