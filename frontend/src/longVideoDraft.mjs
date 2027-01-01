import { filmValid } from './longVideoBuild.mjs'
// Release 5.1 draft editing and wire validation for the 5.0.1 preview-only route.
export const FAL_PREVIEW_PROFILE = 'wan26-720p'
export const FAL_QUOTE_MODELS = Object.freeze({
  'happywan-720p': Object.freeze({ label: 'HappyWan (720p)', endpoint: 'alibaba/happy-wan/text-to-video' }),
  'wan26-720p': Object.freeze({ label: 'Wan 2.6 (720p)', endpoint: 'wan/v2.6/text-to-video' }),
  'wan27-720p-fixture': Object.freeze({ label: 'Wan 2.7 (synthetic fixture only)', endpoint: 'fal-ai/wan/v2.7/text-to-video' }),
})
const QUOTE_DIGEST = /^[0-9a-f]{64}$/
// 5.4: whole seconds, up to 10. Wan 2.6 itself takes only 5 or 10. Without a model: the older estimate.
const SHOT_SECONDS = Object.freeze({ 'happywan-720p': Object.freeze([2, 3, 4, 5, 6, 7, 8, 9, 10]), 'wan26-720p': Object.freeze([5, 10]) })
const OLD_SECONDS = Object.freeze([5, 10, 15])
export const shotSeconds = modelId => SHOT_SECONDS[modelId] ?? OLD_SECONDS
export const SOUNDS = Object.freeze({ scene: 'Scene sounds and speech, no music', all: 'All sound', silent: 'Silent' })
export const MAX_SHOT_IMAGES = 4
export const MAX_IMAGE_BYTES = 10 * 1024 * 1024
export const IMAGE_TYPES = Object.freeze(['image/png', 'image/jpeg', 'image/webp'])
const imagesValid = v => Array.isArray(v) && v.length >= 1 && v.length <= MAX_SHOT_IMAGES &&
  v.every(x => typeof x === 'string' && QUOTE_DIGEST.test(x)) && new Set(v).size === v.length
export const MAX_DRAFT_SHOTS = 256
const REDO_TEXT = 10000   // the server applies the video's own model limit
const MAX_TEXT = 2000
// Brief, shot, and both together. Wan 2.6: Fal takes 1,500 characters, but the server decides that at the hold.
const MODEL_TEXT = Object.freeze({ 'happywan-720p': 10000 })
export const maxDraftText = modelId => MODEL_TEXT[modelId] ?? MAX_TEXT
const MAX_PLAN_BYTES = 256 * 1024
const MAX_CENTS = 2147483647
const ID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/
const UTC = /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+00:00)$/
const unsafe = /[\x00-\x08\x0b-\x1f\x7f\uD800-\uDFFF]/u

const length = value => Array.from(value).length
const validText = (value, limit = MAX_TEXT) => typeof value === 'string' && length(value) <= limit && !unsafe.test(value)
const cents = value => Number.isInteger(value) && value >= 1 && value <= MAX_CENTS
const projectIdValid = id => typeof id === 'string' && ID.test(id) && id !== '00000000-0000-0000-0000-000000000000'

export function makePreviewPlan(sharedBrief, shots, modelId, sound) {
  const happy = modelId === 'happywan-720p'
  if (sound !== undefined && (!happy || !Object.hasOwn(SOUNDS, sound))) throw new Error('Choose one of the sound options.')
  if (modelId !== undefined && !Object.hasOwn(FAL_QUOTE_MODELS, modelId)) throw new Error('Choose an available Fal model.')
  if (!Array.isArray(shots) || shots.length < 1 || shots.length > MAX_DRAFT_SHOTS) {
    throw new Error('Use between 1 and 256 shots in this draft.')
  }
  const limit = maxDraftText(modelId)
  const shown = limit.toLocaleString('en-US')
  if (!validText(sharedBrief, limit)) throw new Error('The shared brief contains invalid text or is too long.')
  const shared_brief = sharedBrief.trim()
  const plan = { shared_brief, shots: shots.map((shot, index) => {
    const position = index + 1
    if (!validText(shot?.prompt, limit) || !shot.prompt.trim()) {
      throw new Error('Shot ' + position + ' needs a prompt of 1–' + shown + ' characters.')
    }
    const prompt = shot.prompt.trim()
    if (shared_brief && length(shared_brief) + 2 + length(prompt) > limit) {
      throw new Error('The shared brief plus shot ' + position + ' exceeds ' + shown + ' characters.')
    }
    if (!shotSeconds(modelId).includes(shot.duration_s)) throw new Error('Choose a supported length for shot ' + position + '.')
    if (shot.images?.length && (!happy || !imagesValid(shot.images))) {
      throw new Error(happy ? 'Shot ' + position + ' can have up to 4 different images.' : 'Reference images need the HappyWan model.')
    }
    return { prompt, duration_s: shot.duration_s, ...(shot.images?.length ? { images: [...shot.images] } : {}) }
  }), concurrency: 1, ...(sound !== undefined ? { sound } : {}) }
  if (modelId !== undefined) plan.model_id = modelId
  if (new TextEncoder().encode(JSON.stringify(plan)).length > MAX_PLAN_BYTES) {
    throw new Error('The draft is too large for one estimate.')
  }
  return plan
}

/** 5.4: the stored picture's name, exactly as the server gave it. */
export function readStoredImage(value) {
  if (!value || Object.keys(value).sort().join() !== 'height,image,size_bytes,width' || typeof value.image !== 'string' ||
      !QUOTE_DIGEST.test(value.image) || ![value.width, value.height, value.size_bytes].every(n => Number.isSafeInteger(n) && n > 0)) {
    throw new Error('The image was not confirmed. Add it again.')
  }
  return { image: value.image, width: value.width, height: value.height }
}

export function pasteShotLines(value, availableSlots, modelId) {
  const limit = maxDraftText(modelId)
  const lines = value.split(/\r\n|\n|\r/).map(line => line.trim()).filter(Boolean)
  if (!lines.length) throw new Error('Paste at least one nonempty prompt, one shot per line.')
  if (lines.length > availableSlots) throw new Error('Those prompts would exceed the draft shot limit.')
  if (lines.some(line => !validText(line, limit))) throw new Error('Each pasted line must be a valid prompt of up to ' + limit.toLocaleString('en-US') + ' characters.')
  return lines.map(prompt => ({ prompt, duration_s: 10 }))
}

export function moveDraftShot(shots, from, to) {
  if (!Number.isInteger(from) || !Number.isInteger(to) ||
      from < 0 || to < 0 || from >= shots.length || to >= shots.length || from === to) return shots
  const ordered = [...shots]
  const [moved] = ordered.splice(from, 1)
  ordered.splice(to, 0, moved)
  return ordered
}

export function readDraftPreview(value, projectId, plan, now = Date.now()) {
  // Never retain echoed prompts or an approval/dispatch identifier in the UI.
  const expires = typeof value?.expires_at === 'string' && UTC.test(value.expires_at)
    ? Date.parse(value.expires_at) : NaN
  if (!projectIdValid(projectId) || value?.project_id !== projectId ||
      value.state !== 'quote_preview' || value.submission_authorized !== false ||
      value.profile !== (plan.model_id ?? FAL_PREVIEW_PROFILE) || value.currency !== 'USD' ||
      (plan.model_id !== undefined && (!Object.hasOwn(FAL_QUOTE_MODELS, plan.model_id) ||
        value.model_id !== plan.model_id || value.endpoint_id !== FAL_QUOTE_MODELS[plan.model_id].endpoint ||
        value.resolution !== '720p')) ||
      !Number.isFinite(expires) || expires <= now || expires > now + 15 * 60_000 ||
      value.concurrency !== 1 || !cents(value.estimated_cents) ||
      value.quote_ceiling_cents !== value.estimated_cents ||
      !Array.isArray(value.shots) || value.shots.length !== plan.shots.length ||
      value.shot_count !== plan.shots.length) {
    throw new Error('The estimate did not match the expected preview contract.')
  }
  let duration_s = 0
  let estimated_cents = 0
  const shots = Array.from(value.shots, (shot, index) => {
    if (!shot || shot.position !== index + 1 ||
        shot.duration_s !== plan.shots[index].duration_s || !cents(shot.estimated_cents)) {
      throw new Error('The estimate did not match the ordered shot plan.')
    }
    duration_s += shot.duration_s
    estimated_cents += shot.estimated_cents
    return { position: index + 1, duration_s: shot.duration_s, estimated_cents: shot.estimated_cents }
  })
  if (duration_s !== value.duration_s || estimated_cents !== value.estimated_cents) {
    throw new Error('The estimate totals did not match the shot estimates.')
  }
  return { duration_s, estimated_cents, shots, expires, currency: 'USD' }
}

/** 5.3 redo: positions, new prompts and (5.4) lengths and images for a finished video. ``chosen``: position to
 *  {prompt, seconds, images}. An empty brief keeps the one that video used. ``sound`` undefined: an older model. */
export function makeRedoRequest(film, chosen, sound, sharedBrief = '') {
  if (sound !== undefined && !Object.hasOwn(SOUNDS, sound)) throw new Error('Choose one of the sound options.')
  const replacements = film.map((_, i) => i + 1).filter(p => chosen.has(p)).map(position => {
    const { prompt, seconds, images } = chosen.get(position)
    if (!validText(prompt, REDO_TEXT) || !prompt.trim()) throw new Error('Shot ' + position + ' needs a new prompt.')
    if (!SHOT_SECONDS['happywan-720p'].includes(seconds)) throw new Error('Choose a length of 2 to 10 seconds for shot ' + position + '.')
    if (images?.length && !imagesValid(images)) throw new Error('Shot ' + position + ' can have up to 4 different images.')
    return { position, prompt: prompt.trim(), duration_s: seconds, ...(images?.length ? { images: [...images] } : {}) }
  })
  if (!replacements.length) throw new Error('Choose at least one shot to redo.')
  if (replacements.length === film.length) throw new Error('Keep at least one shot. To redo every shot, prepare a new video.')
  if (!validText(sharedBrief, REDO_TEXT)) throw new Error('The shared brief contains invalid text or is too long.')
  const brief = sharedBrief.trim()
  return { replacements, silent: sound === 'silent', ...(sound !== undefined ? { sound } : {}), ...(brief ? { shared_brief: brief } : {}) }
}

/** The server's redo quote, checked against exactly what was asked for and the video on screen. */
export function readRedoQuote(value, projectId, baseId, film, body, now = Date.now()) {
  const chosen = body.replacements.map(r => r.position)
  const seconds = new Map(body.replacements.map(r => [r.position, r.duration_s]))
  const quote = readBoundQuote(value, projectId, { model_id: value?.model_id, sound: body.sound,
    shots: body.replacements }, now)
  if (value.base_quote_id !== baseId || value.quote_id === baseId || value.silent !== body.silent ||
      !filmValid(value.film, chosen.length) || value.film.length !== film.length ||
      !value.film.every((p, i) => p.duration_s === (seconds.get(i + 1) ?? film[i].seconds) && (p.shot !== null) === chosen.includes(i + 1))) {
    throw new Error('The redo quote did not match the shots you chose.')
  }
  return { ...quote, base: baseId, silent: value.silent, film: value.film.map(p => ({ seconds: p.duration_s, shot: p.shot })) }
}

export function readBoundQuote(value, projectId, plan, now = Date.now()) {
  if (!Object.hasOwn(FAL_QUOTE_MODELS, plan.model_id) || value?.state !== 'quoted' ||
      !projectIdValid(value.quote_id) || typeof value.quote_digest !== 'string' ||
      !QUOTE_DIGEST.test(value.quote_digest)) {
    throw new Error('The server did not return an approvable model quote.')
  }
  if (plan.model_id === 'happywan-720p' && (!Object.hasOwn(SOUNDS, value.sound) ||
      (plan.sound !== undefined && value.sound !== plan.sound) || !Array.isArray(value.shots) ||
      !value.shots.every((s, i) => s?.reference_images === (plan.shots[i]?.images?.length ?? 0)))) {
    throw new Error('The quote did not match the sound or the images you chose.')
  }
  const preview = readDraftPreview({ ...value, state: 'quote_preview' }, projectId, plan, now)
  return { ...preview, id: value.quote_id, digest: value.quote_digest, model_id: plan.model_id,
    ...(plan.model_id === 'happywan-720p' ? { sound: value.sound, images: value.shots.map(s => s.reference_images) } : {}) }
}

export function readQuoteReservation(value, projectId, quote) {
  if (!projectIdValid(projectId) || !projectIdValid(quote.id) || typeof quote.digest !== 'string' ||
      !QUOTE_DIGEST.test(quote.digest) || value?.state !== 'reserved' ||
      value.quote_id !== quote.id || value.reservation_id !== quote.id || value.project_id !== projectId ||
      value.quote_digest !== quote.digest || value.reserved_cents !== quote.estimated_cents ||
      value.reserved_seconds !== quote.duration_s || value.shot_count !== quote.shots.length ||
      value.currency !== 'USD' || value.submission_authorized !== false) {
    throw new Error('The reservation did not match the approved model quote.')
  }
}

// ============================================================================ R184 (protocol v3) ledger
const LEDGER_CUTOFF = /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?\+00:00$/
const NANO = /^[1-9]\d{0,20}$/

// The gateway's summary of the ledger preview. ``confirm`` and ``cutoff`` go back unchanged with the
// owner token; the rest is what the owner reads before confirming.
export function readLedgerPreview(value, projectId, quote) {
  const shapes = value?.shapes
  if (!projectIdValid(projectId) || !projectIdValid(quote?.id) || value?.project_id !== projectId ||
      value.quote_id !== quote.id || value.quote_digest !== quote.digest ||
      typeof value.confirm !== 'string' || !QUOTE_DIGEST.test(value.confirm) ||
      typeof value.cutoff !== 'string' || !LEDGER_CUTOFF.test(value.cutoff) ||
      typeof value.max_charge_nano !== 'string' || !NANO.test(value.max_charge_nano) ||
      value.shot_count !== quote.shots.length || value.shot_seconds !== quote.duration_s ||
      !Array.isArray(value.endpoints) || !value.endpoints.length || !value.endpoints.every(e => typeof e === 'string') ||
      typeof shapes !== 'object' || shapes === null || Array.isArray(shapes) ||
      !Object.values(shapes).every(wholeCount)) {
    throw new Error('The ledger preview did not match this quote. Nothing was approved.')
  }
  return {
    confirm: value.confirm, cutoff: value.cutoff, endpoints: value.endpoints,
    // Display only: nano-USD as a whole-cent ceiling (rounded up).
    maxChargeCents: Number((BigInt(value.max_charge_nano) + 9999999n) / 10000000n),
    shotCount: value.shot_count, shotSeconds: value.shot_seconds,
    ...(value.price_basis === undefined ? {} : { basis: priceBasis(value.price_basis, value.shot_count) }),
  }
}

// 5.5 (R248): what the maximum rests on, in words. To read only; what is approved is covered by ``confirm``.
function priceBasis(rows, shots) {
  const say = v => typeof v === 'string' && v.length > 0 && v.length <= 200
  const day = v => new Date(v).toLocaleDateString('en-US', { year: 'numeric', month: 'short', day: 'numeric', timeZone: 'UTC' })
  const dollars = nano => '$' + (Number((BigInt(nano) + 9999999n) / 10000000n) / 100).toFixed(2)
  if (!Array.isArray(rows) || !rows.length || rows.reduce((n, r) => n + (wholeCount(r?.shots) ? r.shots : NaN), 0) !== shots ||
      !rows.every(r => [r.endpoint, r.resolution, r.unit, r.usd_per_unit, r.source].every(say) && wholeCount(r.units) && NANO.test(r.estimate_nano) && NANO.test(r.shot_max_nano) &&
        !Number.isNaN(Date.parse(r.checked_at)) && !Number.isNaN(Date.parse(r.expires_at)))) {
    throw new Error('The ledger preview did not match this quote. Nothing was approved.')
  }
  return rows.map(r => `${r.shots} ${r.shots === 1 ? 'shot' : 'shots'} of ${r.units} ${r.unit}${r.units === 1 ? '' : 's'} in ${r.resolution}, at most ${dollars(r.shot_max_nano)} each. Our price card: $${r.usd_per_unit} a ${r.unit}, checked ${day(r.checked_at)}, valid until ${day(r.expires_at)} (${r.source}). Fal’s own estimate: ${dollars(r.estimate_nano)} a shot. Model: ${r.endpoint}.`)
}

export function readLedgerApproval(value, projectId, quote) {
  if (value?.project_id !== projectId || value.approval_id !== quote?.id ||
      !['approved', 'approval_pending_confirmation'].includes(value.state) || Object.keys(value).length !== 3) {
    throw new Error('The ledger approval was not confirmed. Check the quote before taking another action.')
  }
  return value.state
}

// The ledger cancel answer, mapped onto the stop wording. A finished plan has nothing to stop.
export function readLedgerCancellation(value, projectId, quoteId) {
  const map = { cancelled: 'cancellation_requested', cancel_pending_confirmation: 'ledger_stop_pending',
                complete: 'ledger_finished', reconciled: 'ledger_finished' }
  if (value?.project_id !== projectId || value.approval_id !== quoteId || !Object.hasOwn(map, value.state) ||
      Object.keys(value).length !== 3) {
    throw new Error('The stop was not confirmed. Check the plan before taking another action.')
  }
  return { state: map[value.state], released_cents: null }
}

const CANCEL_STATES = new Set(['cancellation_requested', 'cancelled'])
const wholeCount = n => Number.isSafeInteger(n) && n >= 0

// Release 5.2.1: the owner's cancel is the durable stop for rendering. After it
// no new shot is claimed; a shot that already passed the worker's cancellation
// read may still be submitted, and any charge is decided by settlement.
export function readQuoteCancellation(value, projectId, quoteId, { status = false } = {}) {
  if (!projectIdValid(projectId) || !projectIdValid(quoteId) || value?.project_id !== projectId ||
      value.quote_id !== quoteId || typeof value.state !== 'string' ||
      !(CANCEL_STATES.has(value.state) || (status && value.state === 'not_cancelled')) ||
      // Amounts are reported once released; while only requested, all are null.
      !(value.state === 'cancelled'
        ? [value.released_cents, value.released_seconds, value.released_shots].every(wholeCount)
        : [value.released_cents, value.released_seconds, value.released_shots].every(n => n === null)) ||
      value.running_attempts_stopped !== false || value.submission_authorized !== false ||
      value.automatic_retry_allowed !== false) {
    throw new Error('The stop was not confirmed. Check the plan before taking another action.')
  }
  return { state: value.state, released_cents: value.released_cents ?? null }
}

// ChatGPT 5.2.1 v3: what the stop can honestly promise. The worker reads the
// cancellation before its last checks, so a shot that already passed that read
// may still be submitted; any charge comes from settlement, not from Studio.
export function stopNotice(result) {
  if (result.state === 'ledger_finished') {
    return 'This plan had already finished in the ledger, so there was nothing left to stop.'
  }
  if (result.state === 'ledger_stop_pending') {
    return 'The stop was sent but the ledger has not confirmed it yet. Pressing Stop rendering again is safe.'
  }
  if (result.state === 'not_cancelled') {
    return 'No stop is recorded for this plan as of this check. If you pressed Stop earlier and it was not confirmed, it may still take effect; pressing Stop rendering again is safe.'
  }
  const tail = ' A shot that had already passed the stop check may still be submitted; any charge is settled from Fal\'s records.'
  return result.state === 'cancelled'
    ? `Plan stopped. No new shots will be claimed. Released unused budget: ${(result.released_cents / 100).toLocaleString('en-US', { style: 'currency', currency: 'USD' })}.` + tail
    : 'Stop recorded. No new shots will be claimed.' + tail + ' No unused budget release has been verified.'
}

// ChatGPT P9d H1: what Studio shows when an approve request fails. A refusal of this request never proves
// the quote has no approval (an earlier approve may have committed with its reply lost), so the state is
// always "unknown" and the owner is sent to check the existing quote; a known code only names the reason.
export function approveRefusal(status, code, knownCodes) {
  const named = (status === 409 || status === 422) && typeof code === 'string' && knownCodes.has(code)
  return {
    approval: 'unknown',
    named,
    notice: (named ? `The ledger refused this approval request (${code.replace(/_/g, ' ')}). ` : 'Approval was not confirmed. ') +
      'That does not show whether this quote already has an approval: check the existing quote before taking another action.',
  }
}
