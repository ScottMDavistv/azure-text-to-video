// Release 5.4: versions of a finished video (logo, voice-over, captions), its description, the player and the automatic
// download. The gateway and the API check every value; this file reads their answers, words them and keeps the page's
// own small state. It writes nothing private to browser storage: only IDs of videos that were downloaded and of approvals
// that are still being confirmed. (The draft of a voice-over is kept by filmWork.mjs, for this tab only.)

import { safetyText } from './contentSafety.mjs'

export const LANGUAGES = Object.freeze({
  en: 'English', fr: 'French', de: 'German', it: 'Italian', uk: 'Ukrainian', sv: 'Swedish', ja: 'Japanese', zh: 'Mandarin', ko: 'Korean', ar: 'Arabic', es: 'Spanish',
})
const VOICES = Object.freeze({
  en: ['en-US-JennyNeural', 'en-US-GuyNeural'], fr: ['fr-FR-DeniseNeural', 'fr-FR-HenriNeural'], de: ['de-DE-KatjaNeural', 'de-DE-ConradNeural'],
  it: ['it-IT-ElsaNeural', 'it-IT-DiegoNeural'], uk: ['uk-UA-PolinaNeural', 'uk-UA-OstapNeural'], sv: ['sv-SE-SofieNeural', 'sv-SE-MattiasNeural'],
  ja: ['ja-JP-NanamiNeural', 'ja-JP-KeitaNeural'], zh: ['zh-CN-XiaoxiaoNeural', 'zh-CN-YunxiNeural'], ko: ['ko-KR-SunHiNeural', 'ko-KR-InJoonNeural'],
  ar: ['ar-EG-SalmaNeural', 'ar-EG-ShakirNeural'], es: ['es-ES-ElviraNeural', 'es-ES-AlvaroNeural'],
})
/** 5.5: how the voice speaks, in the languages for which the server offers it. */
export const TONES = Object.freeze({ calm: 'Calm', warm: 'Warm', lively: 'Lively' })
export const SPEAKERS = Object.freeze({ female: 'Female', male: 'Male' })
/** The server's own list of high-definition voices comes first; a language without one keeps today's voice. */
export const voiceOf = (language, speaker, hd = null) => (hd?.[language] ?? VOICES[language])[speaker === 'male' ? 1 : 0]
const HD_NAME = /^[a-z]{2}-[A-Z]{2}-[A-Za-z]{2,30}:DragonHDLatestNeural$/
// spoken characters in a second at a calm pace, as the server estimates
const PACE = { en: 14, fr: 15, de: 14, it: 15, uk: 13, sv: 14, ja: 7, zh: 4.5, ko: 6.5, ar: 12, es: 15 }
export const speakingSeconds = (language, lines) => Math.round(lines.reduce((n, t) => n + t.length, 0) / PACE[language])
export const POSITIONS = Object.freeze({ 'top-left': 'Top left', 'top-right': 'Top right', center: 'Center', 'bottom-left': 'Bottom left', 'bottom-right': 'Bottom right' })
export const MAX_LOGO_BYTES = 5 * 1024 * 1024
export const MAX_SCRIPT_CHARS = 20000

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/
const SHA = /^[0-9a-f]{64}$/
const refuse = () => { throw new Error('Unexpected answer about a video version.') }
const whole = v => Number.isSafeInteger(v) && v >= 0
const time = v => typeof v === 'string' && v.length <= 40 && Number.isFinite(Date.parse(v))
const text = v => typeof v === 'string' && v.length > 0

const tooLongOk = r => Object.hasOwn(LANGUAGES, r?.language) && whole(r.count) && Array.isArray(r.lines) && r.lines.length > 0 && r.lines.every(x => whole(x?.line) && whole(x.over_ms))
/** One language: how many lines do not fit, and the first twenty. */
export const readTooLong = r => ({ language: r.language, count: r.count, lines: r.lines.map(x => ({ line: x.line, overMs: x.over_ms })) })

/** 5.5: the one file made from a finished voice-over: which one, and its languages in order. */
const oneOk = d => UUID.test(d?.from ?? '') && Array.isArray(d.languages) && d.languages.length > 0 && d.languages.every(c => Object.hasOwn(LANGUAGES, c)) && typeof d.captions === 'boolean'

export function readVersion(v) {
  if (!v || !UUID.test(v.version_id ?? '') || !UUID.test(v.quote_id ?? '') || !['film', 'stills', 'voice', 'words', 'one'].includes(v.kind) || (v.kind === 'one') !== oneOk(v.settings?.one) || !whole(v.seconds) ||
      !['intent', 'approved', 'expired', 'ready', 'failed'].includes(v.state) || !(v.reason === null || /^[a-z_]{2,40}$/.test(v.reason)) || !time(v.created_at) ||
      !(v.ended_at === null || time(v.ended_at)) || !whole(v.maximum_micro) || !v.settings || typeof v.settings !== 'object' || !Array.isArray(v.files) ||
      !v.files.every(f => text(f?.name) && whole(f.size_bytes))) refuse()
  return { id: v.version_id, video: v.quote_id, kind: v.kind, seconds: v.seconds, state: v.state, reason: v.reason, createdAt: v.created_at, endedAt: v.ended_at,
    maxMicro: v.maximum_micro, logo: v.settings.logo ?? null, voice: v.settings.voice ?? null, words: v.settings.words ?? null,
    one: v.settings.one ? { from: v.settings.one.from, languages: v.settings.one.languages, captions: v.settings.one.captions } : null,
    tooLong: Array.isArray(v.notes?.lines) ? v.notes.lines.filter(tooLongOk).map(readTooLong) : [], cuts: v.notes?.cuts ?? [], hardToSee: v.notes?.hard_to_see ?? [], files: v.files.map(f => f.name) }
}

export function readMoney(m) {
  const names = ['spent_micro', 'reserved_micro', 'daily_micro', 'preview_spent_micro', 'preview_reserved_micro', 'preview_daily_micro', 'stored_bytes', 'storage_bytes']
  if (!m || !names.every(k => whole(m[k]))) refuse()
  return { leftMicro: Math.max(0, m.daily_micro - m.spent_micro - m.reserved_micro), smallLeftMicro: Math.max(0, m.preview_daily_micro - m.preview_spent_micro - m.preview_reserved_micro),
    dailyMicro: m.daily_micro, smallDailyMicro: m.preview_daily_micro, storedShare: m.storage_bytes ? m.stored_bytes / m.storage_bytes : 0 }
}

export function readVersionList(d) {
  if (!d || !Array.isArray(d.versions)) refuse()
  if (!time(d.as_of)) refuse()
  const hd = d.hd_voices ?? null
  if (hd !== null && (typeof hd !== 'object' || Array.isArray(hd) || !Object.entries(hd).every(([c, v]) => Object.hasOwn(LANGUAGES, c) && Array.isArray(v) && v.length === 2 && v.every(n => typeof n === 'string' && HD_NAME.test(n))))) refuse()
  const tones = d.tones ?? {}
  if (typeof tones !== 'object' || !Object.entries(tones).every(([c, v]) => Object.hasOwn(LANGUAGES, c) && Array.isArray(v) && v.every(t => Object.hasOwn(TONES, t)))) refuse()
  return { versions: d.versions.map(readVersion), money: readMoney(d.money), asOf: d.as_of, hd, oneFile: d.one_file === true, safety: d.safety === true, segments: d.segments === true, work: d.work === true, amounts: d.amounts === true, keys: d.keys === true, tones, filmMicro: whole(d.prices?.film) ? d.prices.film : null }
}

/** What the owner is about to approve: the digest and the most it can cost, and lines that will probably not fit. */
export function readVersionPreview(d, ask) {
  if (!d || d.kind !== ask.kind || d.quote_id !== ask.quote_id || !SHA.test(d.settings_digest ?? '') || !whole(d.maximum_micro) || !time(d.approve_before) || !Array.isArray(d.probably_too_long) ||
      !d.probably_too_long.every(tooLongOk)) refuse()
  return { digest: d.settings_digest, maxMicro: d.maximum_micro, tooLong: d.probably_too_long.map(readTooLong), money: readMoney(d.money), before: d.approve_before }
}

export function readLogo(d) {
  if (!d || !SHA.test(d.image ?? '') || !whole(d.width) || !whole(d.height)) refuse()
  return { image: d.image, width: d.width, height: d.height }
}
export function readScriptLines(d) {
  if (!Array.isArray(d?.lines) || !d.lines.length || !d.lines.every(r => (r?.shot === null || (whole(r?.shot) && r.shot > 0)) && text(r.text))) refuse()
  return d.lines.map(r => ({ shot: r.shot, text: r.text }))
}
export function readKeptScript(d) {
  if (!SHA.test(d?.script ?? '')) refuse()
  return d.script
}
export function readCaptions(d, id) {
  if (d?.version_id !== id || !Array.isArray(d.captions) || !d.captions.every(c => Object.hasOwn(LANGUAGES, c?.language) && text(c.vtt) && c.vtt.startsWith('WEBVTT\n') && text(c.srt))) refuse()
  return Object.fromEntries(d.captions.map(c => [c.language, { vtt: c.vtt, srt: c.srt }]))
}
export function readStills(d, id) {
  if (d?.version_id !== id || !Array.isArray(d.stills) || !d.stills.every(s => text(s?.name) && /^[A-Za-z0-9+/]+={0,2}$/.test(s.jpeg ?? ''))) refuse()
  return d.stills.map(s => ({ name: s.name, src: 'data:image/jpeg;base64,' + s.jpeg }))
}
export function readWords(d, id) {
  if (d?.version_id !== id || !['translate', 'shorten', 'logo', 'describe'].includes(d.words?.task)) refuse()
  return d.words
}
export function readOldPrompts(d, projectId, quoteId) {
  if (d?.project_id !== projectId || d.quote_id !== quoteId || !Array.isArray(d.shots) || !d.shots.every(s => text(s?.prompt) && typeof s.same_look === 'boolean')) refuse()
  return d.shots.map(s => ({ prompt: s.prompt, sameLook: s.same_look }))
}

// ---- words for people
const REASON_TEXT = Object.freeze({
  override_off: 'Releasing a held-back item is not turned on.', override_not_allowed: 'This cannot be released. Give a reason of 3 to 300 characters. What is rated high, sexual content from medium, and what could not be checked can never be released.', sign_in_again: 'Sign in again with your second factor, then press the button within five minutes.', viewing_over: 'The private viewing is over. Start it again.',
  content_held: 'The content check holds this video back, so nothing can be made from it.', content_not_checked: 'This video has not passed the content check yet. Open it on the Watch page to see where the check is.',
  services_stopped: 'You stopped the services. Start them on the Money and key page.', versions_off: 'This is not turned on yet.', services_off: 'Voices and translation are not turned on yet.', services_changed: 'The voice or translation service changed. Check the price again.',
  price_too_old: 'The saved prices are more than 30 days old. The administrator needs to update them.', price_changed: 'The price changed. Check it again.', confirm_mismatch: 'Something changed since the price was checked. Check it again.',
  daily_limit_reached: 'Today’s limit for these extras is used up. It starts again at midnight UTC.', preview_limit_reached: 'Today’s limit for translations, suggestions and test pictures is used up. It starts again at midnight UTC.',
  one_file_too_large: 'One file with all these languages would be larger than 500 MB, so it could not be downloaded. Choose fewer languages.', one_file_there: 'This voice-over already has its file with all languages.',
  too_much_for_one_run: 'This is more than one run can finish. Nothing was made or charged. Choose fewer languages or shorten the script.', version_missing: 'This voice-over was not found. Open the page again.', file_missing: 'A file of this voice-over is missing, so nothing was made from it.',
  content_refused: 'The content check did not allow the script after it was translated back into English. Nothing was spoken. Change the line, or leave out this language.', content_unchecked: 'The script could not be checked, so nothing was spoken. Try again later.',
  safety_unavailable: 'The content check is not available, so nothing was spoken. Try again later.', safety_limit_reached: 'Today’s limit for content checks is used up. It starts again at midnight UTC.',
  version_too_expensive: 'This would cost more than the limit for one version. Choose fewer languages.', storage_full: 'The storage limit is reached. Nothing is deleted by itself.',
  logo_invalid: 'This file could not be read as a picture. Use a PNG, JPEG or WebP.', logo_too_large: 'This logo file is too large. Use one of up to 5 MB.', logo_too_small: 'This logo is too small.',
  logo_empty: 'Nothing of the logo would be left.', logo_background_not_plain: 'The background is not one plain color, so it cannot be removed.', logo_missing: 'The logo file was not found. Choose it again.',
  logo_time_invalid: 'Check the times: each logo needs at least as long as its fades, inside the video.', logo_times_overlap: 'Two logos would show at the same time.', logo_too_tall: 'The logo is too tall at this size. Make it smaller.',
  logo_settings_invalid: 'Check the logo settings.', script_invalid: 'The script could not be read. Use plain text of up to 20,000 characters.', script_too_long: 'The script is too long.', shot_without_text: 'A shot mark has no text after it.',
  shot_repeated: 'A shot is marked twice.', shot_unknown: 'The script names a shot that this video does not have.', shots_out_of_order: 'The shot marks are not in order.', sentence_too_long: 'One sentence is too long. Split it.',
  translation_missing: 'A translation is missing.', line_too_long: 'Some lines are too long for the video. Nothing was cut, and no video was made.', service_unavailable: 'The service did not answer. Try again later.',
  stopped_too_often: 'The work stopped twice before it was finished.', film_missing: 'The finished video could not be confirmed.', approval_too_late: 'The approval did not arrive in time, so nothing was made or charged.', another_being_made: 'Another version of this video is being made. Wait until it is finished.', published_too_late: 'The work took longer than its time, so its result was not used.', approval_not_proven: 'The approval could not be proven, so nothing was made. Tell the administrator.',
  speech_refused: 'The voice service did not accept one of the lines. Check the script for unusual signs, then try again.', translation_refused: 'The translation service did not accept the text. Check the script, then try again.',
  model_refused: 'The wording service did not accept the text. Change the text, then try again.', over_the_approved_amount: 'The work would have cost more than you approved, so it stopped.',
  version_unexpected: 'The new video did not pass Studio’s own check, so it was not kept. Trying the same again will probably end the same way. Tell the administrator.',
  media_refused: 'The video tools could not finish the new video. Tell the administrator.', film_unexpected: 'The finished video is not as its plan says, so nothing was made from it. Tell the administrator.',
  film_unreadable: 'The finished video could not be read. Tell the administrator.', film_changed: 'The finished video changed since you approved this. Open the page again and start over.',
  took_too_long: 'The work took too long and was stopped. Try fewer languages at once.', script_changed: 'The script is not the one you approved. Check the price again.', script_missing: 'The script was not found. Use it again.',
  voice_settings_invalid: 'Check the voice settings, then check the price again.', words_settings_invalid: 'This request could not be read. Check the text, then try again.', logo_changed: 'The logo file is not the one you approved. Choose it again.',
  settings_changed: 'The settings are not the ones you approved. Check the price again.', settings_too_large: 'These settings are too large. Use fewer languages or logo appearances.', version_id_used: 'This approval was used before. Open the page again.',
  storage_unavailable: 'The storage did not answer. Try again later.', not_enough_disk: 'There was not enough working space. Try fewer languages at once.', unconfirmed: 'The answer was lost. Studio is checking whether it was approved. Do not send it again.', studio_intake_paused: 'New work is paused.',
})
export const reasonText = code => REASON_TEXT[code] ?? 'It could not be made. The original video is unchanged.'
/** The short code beside the words, so that it can be told to the administrator. */
export const reasonCode = code => typeof code === 'string' && /^[a-z_]{2,40}$/.test(code) ? code : 'none'

/** 5.4.2: logos and voice-overs are not part of this installation yet. Then Studio's own server has no such address
 *  (404 for a read, 405 for an action, both without a reason), or the video server says so. */
export const notTurnedOn = (cause, reading = false) => cause?.code === 'versions_off' ||
  (!cause?.code && (cause?.status === 405 || (reading && cause?.status === 404)))

/** The refusal of a request, in words, with the line or shot it is about. */
export function versionProblem(cause) {
  if (cause?.status === 403) return 'Only the project owner can do this.'
  if (cause?.status === 401) return 'Sign in again to continue.'
  if (notTurnedOn(cause)) return REASON_TEXT.versions_off
  const unsafe = safetyText(cause)
  if (unsafe) return unsafe
  const code = cause?.code
  if (!code) return cause?.status === 503 ? 'The service is starting or busy. Try again in a minute.' : cause?.status === 413 ? 'That file is too large.' : 'This could not be confirmed. Try again; asking twice is safe.'
  const where = cause.line ? `Line ${cause.line}: ` : cause.shot ? `Shot ${cause.shot}: ` : ''
  return where + reasonText(code)
}

/** Small amounts, never shown as less than they are. */
export function smallUsd(micro) {
  const cents = Math.ceil(micro / 10000)
  return '$' + (cents / 100).toFixed(2)
}
export const clock = seconds => `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, '0')}`
/** "1:55", "4" or "End" as milliseconds, or null. */
export function parseClock(value, seconds) {
  const v = String(value).trim()
  if (/^end$/i.test(v)) return seconds * 1000
  const m = /^(?:(\d{1,3}):)?(\d{1,3})(?:\.(\d))?$/.exec(v)
  if (!m || (m[1] !== undefined && Number(m[2]) > 59)) return null
  const ms = (Number(m[1] ?? 0) * 60 + Number(m[2])) * 1000 + Number(m[3] ?? 0) * 100
  return ms <= seconds * 1000 ? ms : null
}
export const showClock = (ms, seconds) => ms === seconds * 1000 ? 'End' : clock(ms / 1000) + (ms % 1000 ? '.' + Math.floor(ms % 1000 / 100) : '')

const list = words => words.length < 2 ? words.join('') : words.slice(0, -1).join(', ') + ' and ' + words.at(-1)
/** 5.5 (R239): what the owner sees of the finishing versions, newest first. One that was not made is shown only while it is
 *  the last thing that was tried and was not put away. Nothing is deleted: records and costs stay where they are. */
export function shownVersions(versions, away = new Set()) {
  return versions.filter((v, i) => (v.state !== 'failed' && v.state !== 'expired') || (!away.has(v.id) && !versions.some((w, k) => k !== i && w.createdAt > v.createdAt)))
}
export function versionTitle(v) {
  if (v.one) return 'One file with ' + list(v.one.languages.map(c => LANGUAGES[c]))
  const spoken = v.voice ? list(v.voice.languages.map(r => LANGUAGES[r.language])) + ' voice-over' : ''
  return 'With ' + list([spoken, v.logo ? 'logo' : ''].filter(Boolean))
}
/** The facts of a finished video from its build record. */
export function videoFacts(build) {
  const total = build.film.length, made = build.shotCount, plural = n => n === 1 ? 'shot' : 'shots'
  const shots = made === total ? `${total} new ${plural(total)}` : `${total} shots, ${made} redone and ${total - made} reused`
  return shots + (build.sound === 'silent' ? ', silent' : ', with sound')
}
export const videoSeconds = build => build.film.reduce((n, p) => n + p.seconds, 0)
export const dayTime = value => value ? new Date(value).toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }) : 'Unknown time'
/** A name that every system accepts. */
export function fileName(name, ending) {
  const plain = String(name).normalize('NFC').replace(/[^\p{L}\p{M}\p{N} ._-]+/gu, ' ').replace(/\s+/g, ' ').replace(/^[ .]+|[ .]+$/g, '').slice(0, 80)
  return (plain || 'video') + ending
}

// ---- the logo form: what is typed, and what is sent
export const newAppearance = (seconds, atEnd = false) => ({ from: atEnd ? showClock(Math.max(0, seconds - 5) * 1000, seconds) : '0:00', to: atEnd ? 'End' : showClock(Math.min(4, seconds) * 1000, seconds),
  position: atEnd ? 'center' : 'bottom-right', size: atEnd ? 48 : 18, fade: 1, black: atEnd })
export function appearanceToSend(row, seconds) {
  const start = parseClock(row.from, seconds), end = parseClock(row.to, seconds), fade = Math.round(Number(row.fade) * 1000), size = Number(row.size)
  if (start === null || end === null || end <= start) throw new Error('Check the times. Use minutes and seconds, like 1:55, or End.')
  if (!Number.isInteger(size) || size < 5 || size > 80) throw new Error('The size is a whole number from 5 to 80 percent.')
  if (!(fade >= 0 && fade <= 5000) || fade * (end === seconds * 1000 ? 1 : 2) > end - start) throw new Error('The fade is longer than the logo shows.')
  return { start_ms: start, end_ms: end, position: row.position, width_percent: size, fade_in_ms: start === 0 ? 0 : fade, fade_out_ms: end === seconds * 1000 ? 0 : fade,
    black_from_ms: row.black ? start : null, black_to_ms: row.black ? Math.min(end, start + 1000) : null }
}
export const appearanceToShow = (a, seconds) => ({ from: showClock(a.start_ms, seconds), to: showClock(a.end_ms, seconds), position: a.position, size: a.width_percent,
  fade: Math.max(a.fade_in_ms, a.fade_out_ms) / 1000, black: a.black_from_ms !== null })

// ---- the list of versions, read again by itself only while something is being made
export const OPEN_WAIT_MS = 5000
export const openVersion = v => v.state === 'intent' || v.state === 'approved'
export function createVersionWatch({ list: read, publish, setTimer = (f, ms) => setTimeout(f, ms), clearTimer = id => clearTimeout(id), visible = () => true }) {
  let closed = false, timer = null, task = null, again = false, view = { versions: null, money: null, problem: '', off: false }
  async function run() {
    if (closed) return
    if (task) { again = true; return }
    clearTimer(timer)
    timer = null
    const mine = task = new AbortController()
    try {
      const got = await read(mine.signal)
      if (closed) return
      view = { ...got, problem: '', off: false }
    } catch (cause) {
      if (closed) return
      const off = notTurnedOn(cause, true)                    // not a fault: nothing to report and nothing to ask again
      view = { ...view, off, problem: off ? '' : versionProblem(cause) }
    } finally { task = null }
    publish(view)
    if (again) { again = false; void run() } else if (view.versions?.some(v => openVersion(v) && v.state === 'approved') || view.problem) {
      timer = setTimer(() => { if (visible()) void run(); else timer = null }, view.problem ? 6 * OPEN_WAIT_MS : OPEN_WAIT_MS)
    }
  }
  return { refresh: () => { void run() }, close() { closed = true; clearTimer(timer); task?.abort() } }
}

/** Wait until one small task has ended. Reading costs nothing and starts nothing. Only the server ends it: however long an
 *  accepted request stands in line, the page never says that it was not made. ``waits(n, read)``: after every look. */
export async function finished(read, id, { signal, sleep = ms => new Promise(done => setTimeout(done, ms)), wait = 3000, waits = () => {} } = {}) {
  for (let n = 0; ; n++) {
    signal?.throwIfAborted()
    let v = null
    try { v = await read(id, signal) } catch (cause) { if (cause?.status === 403 || cause?.status === 404) throw cause }
    if (v?.state === 'ready') return v
    if (v && (v.state === 'failed' || v.state === 'expired')) throw Object.assign(new Error('not made'), { code: v.reason ?? 'unknown', version: v })
    signal?.throwIfAborted()                                       // the page was left during the look: ask nothing more
    waits(n, v)
    await sleep(n < 40 ? wait : 3 * wait)                          // every three seconds for two minutes, then every nine
  }
}
/** How many requests stand before this one, as the job takes them: first what someone waits for, the oldest first. */
export function ahead(versions, id) {
  const mine = versions.find(v => v.id === id)
  if (!mine) return null
  return versions.filter(v => v.id !== id && v.state === 'approved' && v.words?.task !== 'describe' && v.createdAt < mine.createdAt).length
}

// ---- names and descriptions of finished videos: asked for once per video and page, kept in memory only
export function createDescriptions({ describe, words, publish }) {
  const names = new Map(), asked = new Set(), read = new Set()
  let closed = false, line = Promise.resolve()
  const step = job => { line = line.then(() => closed ? undefined : job()).catch(() => {}) }           // the facts stand alone without it
  async function tell(id, version) {
    read.add(version)
    const w = await words(version)
    if (closed || !w.name || !w.about) return
    names.set(id, { name: w.name, about: w.about })
    publish(new Map(names))
  }
  return {
    feed(videos, versions, more = () => {}) {
      for (const id of videos) {
        const mine = versions.filter(v => v.video === id && v.words?.task === 'describe'), done = mine.find(v => v.state === 'ready')
        if (done && !read.has(done.id)) {
          read.add(done.id)
          step(() => tell(id, done.id))
        } else if (!done && !mine.some(openVersion) && !asked.has(id)) {
          asked.add(id)
          step(async () => {
            const v = await describe(id)                           // the server gives the one there is, also when no list shows it
            if (closed) return
            if (v?.state === 'ready' && v.words?.task === 'describe') await tell(id, v.id)
            else if (v && openVersion(v)) more()
          })
        }
      }
    },
    close() { closed = true },
  }
}

// ---- one private video at a time in the player, with its captions when it has some
export function createPlayer({ publish, describe, makeUrl = b => URL.createObjectURL(b), revokeUrl = u => URL.revokeObjectURL(u) }) {
  let closed = false, task = null, view = { key: '', busy: false, url: null, captions: null, notice: '' }
  const show = next => { view = next; if (!closed) publish(view) }
  const drop = () => { task?.abort(); task = null; for (const u of [view.url, view.captions]) if (u) revokeUrl(u) }
  return {
    clear() { if (closed) return; drop(); show({ key: '', busy: false, url: null, captions: null, notice: '' }) },
    async load(key, get) {
      if (closed || (view.key === key && (view.busy || view.url))) return
      drop()
      const mine = task = new AbortController()
      show({ key, busy: true, url: null, captions: null, notice: '' })
      try {
        const got = await get(mine.signal)
        if (!closed && task === mine) show({ key, busy: false, url: makeUrl(got.video), captions: got.captions ? makeUrl(got.captions) : null, notice: '' })
      } catch (cause) {
        if (!closed && task === mine) show({ key, busy: false, url: null, captions: null, notice: describe(cause) })
      }
    },
    close() { drop(); closed = true },
  }
}

// ---- automatic download: every video that is finished from now on, once in this browser
const STALE_MS = 3600000, MAX_TRIES = 3
/**
 * What this browser has downloaded, for one signed-in person and project: IDs only, without a limit. Every decision is
 * one IndexedDB transaction, so two pages can never both take the same video. Without IndexedDB there is no automatic
 * download (null); the Download buttons still work.
 */
export async function openDownloadLedger({ owner, project, idb = globalThis.indexedDB, now = () => Date.now(), token = () => crypto.randomUUID() }) {
  if (!idb || !owner || !project) return null
  let db
  try {
    db = await new Promise((done, fail) => {
      const open = idb.open('studio-downloads', 1)
      open.onupgradeneeded = () => { open.result.createObjectStore('items') }
      open.onsuccess = () => done(open.result)
      open.onerror = open.onblocked = () => fail(new Error('unavailable'))
    })
  } catch { return null }
  db.onversionchange = () => db.close()
  const key = id => [owner, project, id]
  /** ``job`` runs inside one transaction; its answer counts only when the whole transaction is on disk. */
  const once = job => new Promise((done, fail) => {
    const t = db.transaction('items', 'readwrite'), items = t.objectStore('items')
    let answer
    t.oncomplete = () => done(answer)
    t.onerror = t.onabort = () => fail(new Error('unavailable'))
    job(items, v => { answer = v })
  })
  const read = (items, id, then) => { items.get(key(id)).onsuccess = e => then(e.target.result) }
  return {
    /** The first list of a kind is only remembered. True: this was the first. */
    baseline: (kind, ids) => once((items, say) => read(items, 'known:' + kind, known => {
      say(!known)
      if (known) return
      items.put({ state: 'known' }, key('known:' + kind))
      for (const id of ids) items.put({ state: 'done' }, key(id))
    })),
    /** A claim of one's own, or null. Only its holder can finish it or give it back; one that was taken over is worth nothing. */
    claim: id => once((items, say) => read(items, id, had => {
      const tries = had?.tries ?? 0, free = !had || had.state === 'free' || (had.state === 'claimed' && now() - had.at > STALE_MS)
      const mine = free && tries < MAX_TRIES ? token() : null
      say(mine)
      if (mine) items.put({ state: 'claimed', by: mine, at: now(), tries: tries + 1 }, key(id))
    })),
    /** True only for the one page that may save the file now. */
    done: (id, mine) => once((items, say) => read(items, id, had => {
      const ok = had?.state === 'claimed' && had.by === mine
      say(ok)
      if (ok) items.put({ state: 'done' }, key(id))
    })),
    release: (id, mine) => once(items => read(items, id, had => { if (had?.state === 'claimed' && had.by === mine) items.put({ state: 'free', tries: had.tries }, key(id)) })),
    /** Downloaded by hand: whoever is still fetching it has nothing to finish any more. */
    mark: id => once(items => { items.put({ state: 'done' }, key(id)) }),
    isOn: () => once((items, say) => read(items, 'off', off => say(!off))),
    /** Turned on again it starts from then: what was finished in between is not downloaded all at once. */
    setOn: (on, kinds = ['build', 'version']) => once(items => {
      if (on) { items.delete(key('off')); for (const k of kinds) items.delete(key('known:' + k)) } else items.put({ state: 'off' }, key('off'))
    }),
    close: () => db.close(),
  }
}

/** ``offer(kind, items)``: every finished item of one kind that the server lists now. ``ledger``: a promise. ``allowed``: the
 *  same person is still signed in, asked last of all. */
export function createAutoDownload({ ledger, saveFile, allowed = async () => true }) {
  const tried = new Set()
  let closed = false, line = Promise.resolve()
  const task = new AbortController()
  const next = job => { line = line.then(async () => { const book = await ledger; if (book && !closed) await job(book) }).catch(() => {}); return line }
  return {
    offer: (kind, items) => next(async book => {
      if (await book.baseline(kind, items.map(x => x.id)) || !await book.isOn()) return
      for (const item of items) {
        if (closed) return
        if (item.held) continue                                   // counted as known above, but not for now
        const mine = tried.has(item.id) ? null : await book.claim(item.id)
        if (!mine) continue
        tried.add(item.id)                                        // one try while this page is open
        try {
          const blob = await item.get(task.signal)
          if (closed || !await book.isOn() || !await allowed() || closed) throw new Error('not now')
          // first the note, then the file: never two copies. The note takes time too, so the person and the page are asked
          // again after it, and nothing comes between that answer and the file
          if (await book.done(item.id, mine) && await allowed() && !closed) saveFile(blob, item.name)
        } catch { await book.release(item.id, mine) }
      }
    }),
    /** Downloaded by hand: no second copy by itself. */
    mark: id => next(book => book.mark(id)),
    idle: () => line,
    close() { closed = true; task.abort() },
  }
}

// ---- one approval, whatever happens to its answer
/** The ID of the nth making of exactly these settings. The same operation has the same ID in every page, tab and visit,
 *  and the server makes and reserves one version for one ID. */
export async function operationId(project, digest, n) {
  const h = [...new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(`${project}:${digest}:${n}`)))].slice(0, 16)
  h[6] = (h[6] & 15) | 80
  h[8] = (h[8] & 63) | 128
  const x = h.map(b => b.toString(16).padStart(2, '0')).join('')
  return [x.slice(0, 8), x.slice(8, 12), x.slice(12, 16), x.slice(16, 20), x.slice(20)].join('-')
}
/** The price, and whether exactly this is being made or was made already. Only one that failed or ran out of time is
 *  followed by a new one. Reads only. */
export async function prepare(films, project, ask, signal) {
  const preview = await films.preview(ask, signal)
  for (let n = 0; n < 50; n++) {
    const id = await operationId(project, preview.digest, n)
    let same = null
    try { same = await films.read(id, signal) } catch (cause) { if (cause?.status !== 404) throw cause }
    if (!same || (same.state !== 'failed' && same.state !== 'expired')) return { ask, preview, id, same: same?.state === 'intent' ? null : same }
  }
  throw Object.assign(new Error('not made'), { code: 'stopped_too_often' })
}
/** A clear refusal of one request: it made nothing. Any 5xx, with or without a code, a timeout and a broken line are not. */
const refusal = cause => cause?.intakePaused === true || (cause?.status >= 400 && cause.status < 500 && cause.status !== 408)
/** Send an approval. When the answer is lost it is asked once more with the same ID. ``lost``: still nobody knows. */
export async function approveOnce(films, ask, seen, id, signal) {
  try { return await films.approve(ask, seen, id, signal) } catch (cause) {
    if (refusal(cause)) throw cause
    const lost = second => Object.assign(new Error('not confirmed'), { code: 'unconfirmed', lost: true, second })
    if (signal?.aborted) throw lost(cause)
    try { return await films.approve(ask, seen, id, signal) } catch (second) { throw lost(second) }
  }
}
/** A translation, a suggestion or test pictures: priced, sent and awaited. It counts against the small daily limit. The
 *  same question again gives the same answer and costs nothing. */
export async function smallTask(films, project, ask, { signal, sent = () => {}, ...rest } = {}) {
  const seen = await prepare(films, project, ask, signal)
  if (!seen.same) await approveOnce(films, ask, seen.preview, seen.id, signal)
  sent(seen.id)
  return finished(films.read, seen.id, { signal, ...rest })
}

const PENDING = 'studio.finishing.', SURELY_MS = 120000
/**
 * Approvals of versions, kept above the pages. Leaving a page never cancels one. One whose answer was lost stays here, by
 * ID only and also after a reload, until the server decides it: by the record of that ID, or because its own clock is past
 * the time after which it makes nothing from that request any more. This computer's clock decides nothing. Every open tab
 * sees the same list; and the server itself makes one version of a film at a time, whoever asks.
 */
export function createApprovals({ films, storage, owner, project, publish, changed = () => {}, listen = () => () => {}, sleep = ms => new Promise(done => setTimeout(done, ms)) }) {
  const key = PENDING + owner + '.' + project
  let closed = false, waiting = [], stop = () => {}
  const following = new Set()
  const stored = () => {
    try {
      const d = JSON.parse(storage().getItem(key) ?? '[]')
      return Array.isArray(d) ? d.filter(x => UUID.test(x?.id ?? '') && UUID.test(x.video ?? '') && time(x.before)) : []
    } catch { return waiting }                                    // only this page then
  }
  const show = () => { if (!closed) publish(waiting) }
  const keep = edit => {                                          // read and written at once, so another tab's entry stays
    waiting = edit(stored())
    try { if (waiting.length) storage().setItem(key, JSON.stringify(waiting)); else storage().removeItem(key) } catch { /* only this page then */ }
    show()
  }
  const drop = id => keep(all => all.filter(x => x.id !== id))
  async function follow(item) {
    if (following.has(item.id)) return
    following.add(item.id)
    for (let wait = 3000; !closed; wait = Math.min(wait * 2, 30000)) {
      let decided = false
      try {
        const asOf = Date.parse((await films.list()).asOf)          // the server's clock, read before its record
        try { decided = (await films.read(item.id)).state !== 'intent' } catch (cause) {
          decided = cause?.status === 404 && asOf > Date.parse(item.before) + SURELY_MS
        }
      } catch { /* not readable now: nothing is decided */ }
      if (closed) return
      if (decided || !stored().some(x => x.id === item.id)) { following.delete(item.id); drop(item.id); changed(); return }
      await sleep(wait)
    }
  }
  return {
    start() {
      const look = () => { waiting = stored(); show(); for (const item of waiting) void follow(item) }
      stop = listen(key, look)                                    // another tab sent or settled one
      look()
    },
    async send(seen) {
      const item = { id: seen.id, video: seen.ask.quote_id, before: seen.preview.before }
      if (stored().some(x => x.video === item.video && x.id !== item.id)) throw Object.assign(new Error('not sent'), { code: 'unconfirmed' })
      keep(all => [...all.filter(x => x.id !== item.id), item])
      try {
        const v = await approveOnce(films, seen.ask, seen.preview, seen.id)
        drop(item.id)
        changed()
        return v
      } catch (cause) {
        if (cause?.lost) void follow(item)
        else drop(item.id)
        throw cause
      }
    },
    close() { closed = true; stop() },
  }
}
/** How long a line may be to fit, a little less than the estimate says. */
export const shorterBy = (language, words, overMs) => Math.max(5, Math.min(words.length - 1, words.length - Math.ceil(overMs / 1000 * PACE[language]) - 2))
