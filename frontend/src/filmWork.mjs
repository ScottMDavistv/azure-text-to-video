// Release 5.4.4: what the voice-over and logo pages work with before anything is sent: a file with all translations, the
// draft of a voice-over, times from shots, and a reading that tries again. Nothing here approves or pays.
import { LANGUAGES, showClock, TONES } from './filmVersions.mjs'

// ---- one file with the script and its translations
const CODES = Object.keys(LANGUAGES)
const NAMES = new Map([...CODES.map(c => [LANGUAGES[c].toLowerCase(), c]), ...CODES.map(c => [c, c]), ['chinese', 'zh']])
const clean = text => Array.from(text, c => { const n = c.codePointAt(0); return n < 32 || (n >= 0x7f && n < 0xa0) || n === 0x2028 || n === 0x2029 ? ' ' : c }).join('').split(/\s+/).filter(Boolean).join(' ')
/** "French", "French:", "== French ==", "## French" or "fr:" alone on a line. */
function heading(raw) {
  const m = /^[\s#=*[-]*([\p{L}]+)[\s\]=*:-]*$/u.exec(raw)
  if (!m) return null
  const word = m[1].toLowerCase(), code = NAMES.get(word)
  return code && (word.length > 2 || /[:\]=#*]/.test(raw)) ? code : null       // "it" or "de" alone is a word, not a heading
}
const wrong = message => Object.assign(new Error(message), { file: true })

/** The languages of a file: {code: [{ mark: 'shot' | 'line', n, text }]}, or null when it names no language: then it is a script. */
export function readLanguageFile(text) {
  const found = new Map()
  let rows = null, row = null
  for (const raw of String(text).replace(/^\uFEFF/, '').split(/\r\n|\n|\r/)) {
    const code = heading(raw)
    if (code) {
      if (found.has(code)) throw wrong(`${LANGUAGES[code]} is in the file twice. Nothing was changed.`)
      found.set(code, rows = [])
      row = null
      continue
    }
    if (!raw.trim()) continue
    const m = /^\s*(shot|line)\s+(\d{1,3})\s*:(.*)$/i.exec(raw)
    if (!rows) {
      if (found.size === 0) { row = 'before'; continue }
    } else if (m) rows.push(row = { mark: m[1].toLowerCase(), n: Number(m[2]), text: m[3] })
    else if (row) row.text += ' ' + raw
    else throw wrong(`${LANGUAGES[[...found.keys()].at(-1)]}: start every text with “Shot 1:” or “Line 1:”. Nothing was changed.`)
  }
  if (!found.size) return null
  if (row === 'before' || startsBefore(text)) throw wrong('The file has text before its first language name. Put the language, like “French”, above it. Nothing was changed.')
  return Object.fromEntries([...found].map(([code, all]) => [code, all.map(r => ({ ...r, text: clean(r.text) }))]))
}
const startsBefore = text => { const first = String(text).replace(/^\uFEFF/, '').split(/\r\n|\n|\r/).find(l => l.trim()); return first !== undefined && !heading(first) }

const list = numbers => numbers.length > 6 ? numbers.slice(0, 6).join(', ') + ` and ${numbers.length - 6} more` : numbers.join(', ')
/** Every language's texts in the order of the script's lines. One missing, extra, repeated or empty text refuses the whole file. */
export function matchLanguages(file, lines, source) {
  const out = {}, problems = []
  for (const [code, rows] of Object.entries(file)) {
    if (code === source) continue
    const name = LANGUAGES[code], got = new Map(), extra = []
    for (const r of rows) {
      const at = r.mark === 'line' ? r.n - 1 : lines.findIndex(l => l.shot === r.n), label = `${r.mark === 'line' ? 'line' : 'shot'} ${r.n}`
      if (at < 0 || at >= lines.length) extra.push(label)
      else if (got.has(at)) problems.push(`${name}: ${label} is there twice.`)
      else got.set(at, r.text)
    }
    if (extra.length) problems.push(`${name}: the script has no ${list(extra)}.`)
    const missing = lines.flatMap((l, i) => got.get(i) ? [] : [l.shot === null ? `line ${i + 1}` : `shot ${l.shot}`])
    if (missing.length) problems.push(`${name}: no text for ${list(missing)}.`)
    out[code] = lines.map((_, i) => got.get(i) ?? '')
  }
  if (!problems.length && !Object.keys(out).length) problems.push('The file has no translation, only the script.')
  if (problems.length) throw wrong(problems.join(' ') + ' Nothing was changed.')
  return out
}
/** The script inside a file with languages, as text for the server to read. */
export const scriptOf = (file, source) => file[source]?.length ? file[source].map(r => (r.mark === 'shot' ? `Shot ${r.n}: ` : '') + r.text).join('\n\n') : null
/** The same file, written: for somebody who corrects it. */
export const writeLanguageFile = (lines, codes) => codes.map(c => [LANGUAGES[c], ...lines.map((l, i) => `${l.shot === null ? 'Line ' + (i + 1) : 'Shot ' + l.shot}: ${l.text[c] ?? ''}`)].join('\r\n')).join('\r\n\r\n') + '\r\n'

// ---- the draft of a voice-over: in this tab only, for this account, project and video, until it is sent or the tab is closed
const DRAFT = 'studio.voice-draft.', DRAFT_OF = 'studio.voice-drafts-of', SIGNED_OUT = 'studio.signed-out-at', MAX_DRAFT = 1_000_000
const codeOk = c => Object.hasOwn(LANGUAGES, c)
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/
function draftOk(d) {
  const codes = v => Array.isArray(v) && v.every(codeOk) && new Set(v).size === v.length
  return !!d && typeof d.script === 'string' && codeOk(d.source) && codes(d.chosen) && !d.chosen.includes(d.source) && codes(d.approved) && ['female', 'male'].includes(d.speaker) &&
    (d.tone === undefined || d.tone === '' || Object.hasOwn(TONES, d.tone)) && Number.isInteger(d.scene) && d.scene >= 0 && d.scene <= 100 && typeof d.captions === 'boolean' &&
    (d.lines === null || (Array.isArray(d.lines) && d.lines.length > 0 && d.lines.every(l => (l?.shot === null || Number.isInteger(l?.shot)) && l.text && typeof l.text === 'object' &&
      Object.entries(l.text).every(([c, t]) => codeOk(c) && typeof t === 'string') && typeof l.text[d.source] === 'string'))) &&
    (d.task === null || (UUID.test(d.task?.id ?? '') && codes(d.task.to) && Number.isFinite(d.task.at) && Array.isArray(d.task.of?.source) && d.task.to.every(c => Array.isArray(d.task.of.texts?.[c]))))
}
/** What a translation is asked for: the script's lines with their shots, and what stood in every language then. */
export const askedOf = (lines, source, to) => ({ source: lines.map(l => [l.shot, l.text[source] ?? '']), texts: Object.fromEntries(to.map(c => [c, lines.map(l => l.text[c] ?? '')])) })
/** A translation that arrives. It belongs to the exact script it was asked for, else it is thrown away. A language whose text
 *  was written, filled in or changed since keeps that text. Returns the lines, and which languages were filled: nobody has
 *  read those yet, whatever was approved before. */
export function withTranslation(lines, source, task, words) {
  const now = lines && askedOf(lines, source, task.to), same = (a, b) => JSON.stringify(a) === JSON.stringify(b)
  if (!now || !same(now.source, task.of.source)) return { lines, filled: [], left: [...task.to] }
  const filled = task.to.filter(c => same(now.texts[c], task.of.texts[c]) && words[c]?.length === lines.length)
  return { filled, left: task.to.filter(c => !filled.includes(c)), lines: filled.length ? lines.map((l, i) => ({ ...l, text: { ...l.text, ...Object.fromEntries(filled.map(c => [c, words[c][i]])) } })) : lines }
}
let signOuts = 0                                                   // a page from before a sign-out never writes again, however late
export function voiceDraft({ storage, owner, project, video }) {
  const born = signOuts
  const key = DRAFT + [owner, project, video].join('.')
  return {
    read() { try { const d = JSON.parse(storage().getItem(key) ?? 'null'); return draftOk(d) ? d : null } catch { return null } },
    /** False: this browser keeps nothing, and the page says so. */
    works() { try { storage().setItem(key + '.try', '1'); storage().removeItem(key + '.try'); return true } catch { return false } },
    write(d) { if (born !== signOuts) return; try { const text = JSON.stringify(d); if (text.length <= MAX_DRAFT) storage().setItem(key, text); else storage().removeItem(key) } catch { /* only this page then */ } },
    clear() { try { storage().removeItem(key) } catch { /* nothing was kept */ } },
  }
}
/** At a sign-out or another account: no text of anybody stays behind in this tab. */
export function forgetDrafts(storage) {
  signOuts++
  try { const s = storage(); for (const k of Array.from({ length: s.length }, (_, i) => s.key(i))) if (k?.startsWith(DRAFT)) s.removeItem(k) } catch { /* nothing was kept */ }
}

// ---- whose drafts this tab may hold
/** ``saw(account)``: after every look at who is signed in (null: nobody). Sign-in lives in this page's memory alone, so right after
 *  every reload nobody is signed in, and that says nothing about a sign-out. What does: a mark that every sign-out leaves for
 *  all tabs, also those that were closed or loading then. Without one the drafts wait ``WAIT_MS`` from the last moment their
 *  owner was seen here, and stay only for that same account. Any later change and any sign-out clear them in every tab. */
export const WAIT_MS = 15 * 60 * 1000, SEEN_MS = 20 * 1000
export function draftGuard({ storage, shared = () => window.localStorage, channel = () => new BroadcastChannel('studio.sign-out'), now = () => Date.now() }) {
  let last, line = null, written = 0
  const forget = () => { forgetDrafts(storage); try { storage().removeItem(DRAFT_OF) } catch { /* nothing was kept */ } }
  const hold = () => { written = now(); try { storage().setItem(DRAFT_OF, JSON.stringify({ who: last, at: written })) } catch { /* nothing is kept */ } }
  const held = () => { try { const h = JSON.parse(storage().getItem(DRAFT_OF)); return typeof h?.who === 'string' && Number.isFinite(h.at) ? h : null } catch { return null } }
  const out = () => { try { return Number(shared().getItem(SIGNED_OUT)) || 0 } catch { return 0 } }
  const tell = () => { try { shared().setItem(SIGNED_OUT, String(now())) } catch { /* the message below then */ } try { line?.postMessage('signed-out') } catch { /* closed */ } }
  const fresh = h => !!h && h.at > out() && now() - h.at < WAIT_MS
  // another tab signed out: whoever is still signed in here goes on, but what was kept is gone, and nothing old writes again
  try { line = channel(); line.onmessage = () => { forget(); if (last) hold() } } catch { /* the mark alone then */ }
  if (!fresh(held())) forget()
  return {
    saw(who) {
      if (last === undefined && !who) { if (!fresh(held())) forget(); return }
      if (who === last) { if (who && now() - written >= SEEN_MS) { if (written <= out()) forget(); hold() } return }
      const h = held()
      if (last !== undefined || !fresh(h) || h.who !== who) forget()
      if (last) tell()
      last = who
      if (who) hold()
    },
    left() { forget(); last = null; tell() },
    close() { try { line?.close() } catch { /* closed */ } },
  }
}

// ---- the logo: times from shots
export const MAX_APPEARANCES = 12
/** [{ from, to }] in milliseconds of every shot. */
export const shotTimes = shots => { let at = 0; return shots.map(s => ({ from: at, to: at += s * 1000 })) }
/** One appearance for every run of chosen shots, with the look of ``like``. Shots side by side share one, so nothing blinks at the cut. */
export function appearancesForShots(shots, chosen, like) {
  const times = shotTimes(shots), seconds = shots.reduce((n, s) => n + s, 0), runs = []
  for (const [i, t] of times.entries()) {
    if (!chosen.has(i + 1)) continue
    if (runs.length && chosen.has(i)) runs.at(-1).to = t.to
    else runs.push({ ...t })
  }
  if (!runs.length) throw wrong('Choose at least one shot.')
  if (runs.length > MAX_APPEARANCES) throw wrong(`A logo can appear at most ${MAX_APPEARANCES} times. Choose shots that are side by side, or fewer of them.`)
  const fade = Number(like.fade) >= 0 ? Number(like.fade) : 0
  return runs.map(r => ({ ...like, from: showClock(r.from, seconds), to: showClock(r.to, seconds), black: false, fade: Math.min(fade, Math.floor((r.to - r.from) / 500) / 4) }))
}

// ---- a reading that tries again by itself, until it worked once or the page is left
export const AGAIN_MS = Object.freeze([4000, 8000, 15000, 30000, 60000])
export function createReading({ read, publish, setTimer = (f, ms) => setTimeout(f, ms), clearTimer = id => clearTimeout(id) }) {
  let closed = false, timer = null, task = null, failed = 0, value = null
  async function run() {
    clearTimer(timer)
    if (closed || task) return
    const mine = task = new AbortController()
    publish({ value, busy: true, failed: failed > 0 })
    try { value = await read(mine.signal); failed = 0 } catch { failed++ }
    task = null
    if (closed) return
    publish({ value, busy: false, failed: failed > 0 })
    if (failed) timer = setTimer(() => { void run() }, AGAIN_MS[Math.min(failed, AGAIN_MS.length) - 1])
  }
  return { refresh: () => { void run() }, close() { closed = true; clearTimer(timer); task?.abort() } }
}
