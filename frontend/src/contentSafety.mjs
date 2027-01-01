// Release 5.5 (R257): what the content check says, in words. The refused text itself is never repeated.
import { LANGUAGES } from './filmVersions.mjs'

const CATEGORY = { sexual: 'sexual content', hate: 'hate', self_harm: 'self-harm', violence: 'violence' }, LEVEL = { 2: 'low', 4: 'medium', 6: 'high' }
export const SAFETY_CODES = Object.freeze(['content_refused', 'content_unchecked', 'safety_unavailable', 'safety_limit_reached'])
const place = r => r?.field === 'look' ? 'Look and style' : r?.field === 'shot' ? `Shot ${r.number}, the prompt` : r?.field === 'picture' ? `Shot ${r.number}, a reference image`
  : r?.field === 'description' ? 'Your description' : r?.field === 'line' ? `${LANGUAGES[r.language] ?? 'The script'}${Number.isInteger(r.number) ? `, line ${r.number}` : ''}` : null

/** Each field once, with its worst finding, in the order they came. */
function fields(where) {
  const out = new Map()
  for (const r of Array.isArray(where) ? where : []) {
    const at = place(r)
    if (at && (!out.has(at) || (r.level ?? 0) > (out.get(at).level ?? 0))) out.set(at, r)
  }
  return [...out]
}

/** The message for a refusal of the content check, or null when it is about something else. */
export function safetyText(cause) {
  const found = fields(cause?.where), named = found.slice(0, 12), more = found.length > named.length ? ` And ${found.length - named.length} more.` : ''
  switch (cause?.code) {
    case 'content_refused':
      return `Not allowed by the content check. ${named.map(([at, r]) => `${at}: ${CATEGORY[r.category] ?? 'not allowed'}${LEVEL[r.level] ? `, ${LEVEL[r.level]}` : ''}.`).join(' ')}${more} Change it, then try again. Nothing was made or charged.`
    case 'content_unchecked':
      return `Could not be checked, so nothing was made or charged. ${named.map(([at]) => at).join('; ')}${named.length ? '.' : ''}${more} This does not mean that anything is wrong with it. Try again in a minute.`
    case 'safety_unavailable': return 'The content check is not available, so nothing was made or charged. Try again later. If it stays, tell the administrator.'
    case 'safety_limit_reached': return 'Today’s limit for content checks is used up, so nothing was made or charged. It starts again at midnight UTC.'
    default: return null
  }
}
