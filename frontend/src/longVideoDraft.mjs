// Release 5.1 draft editing and wire validation for the 5.0.1 preview-only route.
export const FAL_PREVIEW_PROFILE = 'wan26-720p'
export const SHOT_DURATIONS = Object.freeze([5, 10, 15])
export const MAX_DRAFT_SHOTS = 256
const MAX_TEXT = 2000
const MAX_PLAN_BYTES = 256 * 1024
const MAX_CENTS = 2147483647
const ID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/
const UTC = /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+00:00)$/
const unsafe = /[\x00-\x08\x0b-\x1f\x7f\uD800-\uDFFF]/u

const length = value => Array.from(value).length
const validText = value => typeof value === 'string' && length(value) <= MAX_TEXT && !unsafe.test(value)
const cents = value => Number.isInteger(value) && value >= 1 && value <= MAX_CENTS
const projectIdValid = id => typeof id === 'string' && ID.test(id) && id !== '00000000-0000-0000-0000-000000000000'

export function makePreviewPlan(sharedBrief, shots) {
  if (!Array.isArray(shots) || shots.length < 1 || shots.length > MAX_DRAFT_SHOTS) {
    throw new Error('Use between 1 and 256 shots in this draft.')
  }
  if (!validText(sharedBrief)) throw new Error('The shared brief contains invalid text or is too long.')
  const shared_brief = sharedBrief.trim()
  const plan = { shared_brief, shots: shots.map((shot, index) => {
    const position = index + 1
    if (!validText(shot?.prompt) || !shot.prompt.trim()) {
      throw new Error('Shot ' + position + ' needs a prompt of 1–2,000 characters.')
    }
    const prompt = shot.prompt.trim()
    if (shared_brief && length(shared_brief) + 2 + length(prompt) > MAX_TEXT) {
      throw new Error('The shared brief plus shot ' + position + ' exceeds 2,000 characters.')
    }
    if (!SHOT_DURATIONS.includes(shot.duration_s)) throw new Error('Choose a supported shot duration.')
    return { prompt, duration_s: shot.duration_s }
  }), concurrency: 1 }
  if (new TextEncoder().encode(JSON.stringify(plan)).length > MAX_PLAN_BYTES) {
    throw new Error('The draft is too large for one estimate.')
  }
  return plan
}

export function pasteShotLines(value, availableSlots) {
  const lines = value.split(/\r\n|\n|\r/).map(line => line.trim()).filter(Boolean)
  if (!lines.length) throw new Error('Paste at least one nonempty prompt, one shot per line.')
  if (lines.length > availableSlots) throw new Error('Those prompts would exceed the draft shot limit.')
  if (lines.some(line => !validText(line))) throw new Error('Each pasted line must be a valid prompt of up to 2,000 characters.')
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
      value.profile !== FAL_PREVIEW_PROFILE || value.currency !== 'USD' ||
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
