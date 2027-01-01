// Release 5.5 (R240, R241): how a logo will look, worked out in this browser while the owner edits. It sends and costs
// nothing. The rules are the ones of backend/film_logo.py, which alone decides what is used.
const WIDTH = 1280, HEIGHT = 720, INSET = 51
export const STAGE = Object.freeze({ width: WIDTH, height: HEIGHT })

/** ``pixels``: RGBA bytes. Gives the changed pixels, and what the owner should know about them:
 *  ``clear``: it has no background already; ``busy``: its background is not one plain color; ``box``: it would be a plain box. */
export function treatPixels(pixels, width, height, { remove_background, white }) {
  const out = new Uint8ClampedArray(pixels), corners = [0, width - 1, (height - 1) * width, height * width - 1].map(i => pixels.slice(i * 4, i * 4 + 4))
  let none = 0
  for (let i = 3; i < pixels.length; i += 4) if (pixels[i] < 16) none++
  const clear = corners.some(c => c[3] < 250) || none * 100 >= width * height
  const [r, g, b] = corners[0], busy = !clear && corners.some(c => Math.max(Math.abs(c[0] - r), Math.abs(c[1] - g), Math.abs(c[2] - b)) > 24)
  if (remove_background && !clear && !busy) {
    for (let i = 0; i < out.length; i += 4) {
      const far = Math.max(Math.abs(out[i] - r), Math.abs(out[i + 1] - g), Math.abs(out[i + 2] - b))
      out[i + 3] = Math.trunc(out[i + 3] * Math.max(0, Math.min(255, (far - 24) * 4)) / 255)
    }
  }
  if (white) for (let i = 0; i < out.length; i += 4) out[i] = out[i + 1] = out[i + 2] = 255
  return { pixels: out, clear, busy, box: !!white && !clear && !(remove_background && !busy) }
}

/** The part that shows: {x, y, width, height}, or null when nothing does. */
export function shownPart(pixels, width, height) {
  let left = width, right = -1, top = height, bottom = -1
  for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) if (pixels[(y * width + x) * 4 + 3]) {
    if (x < left) left = x
    if (x > right) right = x
    if (y < top) top = y
    bottom = y
  }
  return right < 0 ? null : { x: left, y: top, width: right - left + 1, height: bottom - top + 1 }
}

const even = n => Math.trunc(n / 2) * 2
/** Where the logo stands in the 1280 x 720 picture, as the server places it, or null when it would be too tall. */
export function placedLogo(logo, percent, position) {
  const width = even(Math.trunc(WIDTH * percent / 100)), height = Math.max(2, Math.round(width * logo.height / logo.width / 2) * 2)
  if (!(percent >= 5 && percent <= 80) || height > HEIGHT - 2 * INSET) return null
  if (position === 'center') return { x: Math.trunc((WIDTH - width) / 2), y: Math.trunc((HEIGHT - height) / 2), width, height }
  const [down, side] = position.split('-')
  return { x: side === 'left' ? INSET : WIDTH - INSET - width, y: down === 'top' ? INSET : HEIGHT - INSET - height, width, height }
}
