// Release 5.5 (R257): what the content check says, in words. The refused text itself is never repeated.
import { LANGUAGES } from './filmVersions.mjs'

const CATEGORY = { sexual: 'sexual content', hate: 'hate', self_harm: 'self-harm', violence: 'violence' }, LEVEL = { 2: 'low', 4: 'medium', 6: 'high' }
export const SAFETY_CODES = Object.freeze(['content_refused', 'content_unchecked', 'picture_too_large_to_check', 'safety_unavailable', 'safety_limit_reached'])
const at = n => `${Math.floor((n - 1) / 60)}:${String((n - 1) % 60).padStart(2, '0')}`
const place = r => r?.field === 'frame' ? (Number.isInteger(r.number) ? r.to > r.number ? `Picture from ${at(r.number)} to ${at(r.to)}` : `Picture at ${at(r.number)}` : 'A picture') : r?.field === 'sound' ? (r.language ? `Sound, ${LANGUAGES[r.language]}` : 'Sound') : r?.field === 'look' ? 'Look and style' : r?.field === 'logo' ? 'The logo' : r?.field === 'shot' ? `Shot ${r.number}, the prompt` : r?.field === 'picture' ? `Shot ${r.number}, a reference image`
  : r?.field === 'description' ? 'Your description' : r?.field === 'line' ? `${LANGUAGES[r.language] ?? 'The script'}${Number.isInteger(r.number) ? `, line ${r.number}` : ''}` : null

/** Seconds in a row with the same category and level are one finding: "Picture from 0:07 to 0:12". */
function runs(where) {
  const out = [], open = new Map()
  for (const r of where) {
    if (r?.field !== 'frame' || !Number.isInteger(r.number)) { out.push(r); continue }
    const key = r.category + r.level, last = open.get(key)
    if (last && (r.number === last.to + 1 || r.number === last.to)) last.to = r.number
    else { const mine = { ...r, to: r.number }; open.set(key, mine); out.push(mine) }
  }
  return out
}

/** Each field once, with its worst finding, in the order they came. */
function fields(where) {
  const out = new Map()
  for (const r of runs(Array.isArray(where) ? where : [])) {
    const at = place(r)
    if (at && (!out.has(at) || (r.level ?? 0) > (out.get(at).level ?? 0))) out.set(at, r)
  }
  return [...out]
}

/** R259: the refused texts and pictures that the server lets ADMIN release, by the place a person sees. */
export function heldItems(cause) {
  const out = new Map()
  for (const r of cause?.code === 'content_refused' && Array.isArray(cause.where) ? cause.where : []) {
    const at = place(r)
    if (!at || !/^[0-9a-f]{64}$/.test(r.item ?? '') || !['text', 'image'].includes(r.kind)) continue
    const have = out.get(at) ?? []
    if (!have.some(x => x.item === r.item)) out.set(at, [...have, { kind: r.kind, item: r.item }])
  }
  // a place with anything that cannot be released stays refused, so releasing the rest would not help
  for (const r of cause?.where ?? []) if (!r.item) out.delete(place(r))
  return [...out].map(([at, items]) => ({ place: at, items }))
}

/** Milliseconds until the private look ends. Counted from the moment this page asked for it, so it never lasts longer than the
 *  server's own twenty minutes, and a wrong clock on this computer changes nothing. */
export const timeLeft = (askedAt, now) => now >= askedAt ? Math.max(0, askedAt + 20 * 60 * 1000 - now) : 0

/** The message for a refusal of the content check, or null when it is about something else. */
export function safetyText(cause) {
  const found = fields(cause?.where), named = found.slice(0, 12), more = found.length > named.length ? ` And ${found.length - named.length} more.` : ''
  const what = () => named.map(([at, r]) => `${at}: ${CATEGORY[r.category] ?? 'could not be checked'}${LEVEL[r.level] ? `, ${LEVEL[r.level]}` : ''}.`).join(' ')
  switch (cause?.code) {
    case 'content_held': return `Held back by the content check.${named.length ? ' ' + what() : ''}${more} It cannot be played, downloaded or used. Nothing was deleted.`
    case 'content_not_checked': return 'This video has not passed the content check yet, so it cannot be played, downloaded or used. Open it on the Watch page to see where the check is.'
    case 'content_refused':
      return `Not allowed by the content check. ${what()}${more} Change it, then try again. Nothing was made or charged.`
    case 'content_unchecked':
      return `Could not be checked, so nothing was made or charged. ${named.map(([at]) => at).join('; ')}${named.length ? '.' : ''}${more} This does not mean that anything is wrong with it. Try again in a minute.`
    case 'picture_too_large_to_check': return `${named.map(([at]) => at).join('; ') || 'A reference image'}: too large to be checked (more than 4 MB after Studio prepared it). Use a smaller picture, about 1280 pixels wide. Nothing was made or charged.`
    case 'safety_unavailable': return 'The content check is not available, so nothing was made or charged. Try again later. If it stays, tell the administrator.'
    case 'safety_limit_reached': return 'Today’s limit for content checks is used up, so nothing was made or charged. It starts again at midnight UTC.'
    default: return null
  }
}

// ---- finished videos (R197 to R199): Studio asks for the check by itself and shows where it is
const STATES = ['before', 'checking', 'passed', 'released', 'refused', 'unchecked'], FREE = ['before', 'passed', 'released']
export function readFilmCheck(d, quoteId, versionId) {
  if (d?.quote_id !== quoteId || (d.version_id ?? null) !== versionId || !STATES.includes(d.state) || !Array.isArray(d.findings) || !(d.may_release ?? []).every(m => /^[0-9a-f]{64}$/.test(m?.item ?? '')) || !d.findings.every(r => place(r) && CATEGORY[r.category] && LEVEL[r.level])) throw new Error('The answer could not be read.')
  return { state: d.state, findings: d.findings, mayRelease: d.may_release ?? [], incomplete: d.incomplete === true }
}
/** May it be played and saved? Without an answer: no. */
export const mayBeSeen = check => FREE.includes(check?.state)

/** The state in words, or null when there is nothing to say. */
export function checkText(check) {
  switch (check?.state) {
    case 'passed': return null
    case 'before': return 'Made before the content check began, so it was not checked.'
    case 'released': return 'The content check held this back, and the administrator released it.'
    case 'refused': return safetyText({ code: 'content_held', where: check.findings })
    case 'unchecked': return 'This video could not be checked, so it stays private. This does not mean that anything is wrong with it. You can check it again after 30 minutes. Checking again renders nothing and has no text to video charge.'
    case 'waiting': return 'Studio could not ask about the content check just now and will ask again by itself. The video plays if it has passed already.'
    default: return 'Studio is checking this video. It can be played when it has passed. This usually takes a few minutes, and you can close this page.'
  }
}

/** ``feed(items)``: every finished video and version ({ key, quote, version }). Each is asked about until its state is final
 *  for this page; then only when ``again`` is pressed. Asking twice never makes a second check. */
export function createFilmChecks({ check, publish, setTimer = (f, ms) => setTimeout(f, ms), clearTimer = id => clearTimeout(id), visible = () => true, wait = 20000 }) {
  const known = new Map(), ask = new Set(), task = new AbortController()
  let items = [], closed = false, busy = false, more = false, timer = null
  const open = x => ask.has(x.key) || ['checking', 'waiting', undefined].includes(known.get(x.key)?.state)
  async function run() {
    if (closed) return
    if (busy) { more = true; return }
    clearTimer(timer)
    busy = true
    for (const x of items.filter(open)) {
      const again = ask.delete(x.key)
      let got
      try { got = await check(x.quote, x.version, again, task.signal) } catch { got = { state: 'waiting', findings: [] } }          // one press asks once: a lost answer is only asked about
      if (closed) return
      if (JSON.stringify(known.get(x.key)) !== JSON.stringify(got)) { known.set(x.key, got); publish(new Map(known)) }
    }
    busy = false
    if (more) { more = false; void run() } else if (items.some(open)) timer = setTimer(function tick() { if (visible()) void run(); else timer = setTimer(tick, wait) }, wait)
  }
  return {
    feed(next) { const isNew = next.some(x => !items.some(y => y.key === x.key)); items = next; if (isNew) void run() },
    again(key) { ask.add(key); known.set(key, { state: 'checking', findings: [] }); publish(new Map(known)); void run() },
    close() { closed = true; clearTimer(timer); task.abort() },
  }
}
