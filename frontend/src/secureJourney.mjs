import { segmentsApi } from './filmSegments.mjs'
import { readMoneyApart } from './moneyApart.mjs'
import { readOneWork, readWork } from './workIds.mjs'
import { readFilmCheck } from './contentSafety.mjs'
import { readStudioBilling } from './studioSpending.mjs'
import { readBuildList, readBuildStatus } from './longVideoBuild.mjs'
import { MAX_LOGO_BYTES, readCaptions, readKeptScript, readLogo, readOldPrompts, readScriptLines, readStills, readVersion, readVersionList, readVersionPreview,
  readMoney, readWords } from './filmVersions.mjs'
import { readServices } from './studioServices.mjs'
import { createFalKeys } from './falKeys.mjs'
import { IMAGE_TYPES, MAX_IMAGE_BYTES, makePreviewPlan, readBoundQuote, readStoredImage, readDraftPreview, readLedgerApproval, readLedgerCancellation, readLedgerPreview,
  readQuoteCancellation, readQuoteReservation, readRedoQuote } from './longVideoDraft.mjs'

// Entra-backed video API client. No token persistence or service credentials.
// Caller must acquire a fresh delegated token for each request.
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
const STATES = new Set(['draft', 'created', 'queued', 'processing', 'completed', 'failed', 'cancelled'])
const HISTORY_SIZE = 25
export const RECENT_HISTORY_WINDOW = HISTORY_SIZE + 1
const RECENT_CURSOR = /^[A-Za-z0-9_-]{1,2048}$/
const RECENT_TIME = /^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z$/
const RECENT_RANK = /^(?:[0-9]{20}|n)-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/
export function recentJobRank(job) {
  return (job.created_at === null ? 'n' : job.created_at.replace(/[^0-9]/g, '')) + '-' + job.job_id
}
function compareRecentRanks(a, b) {
  if (a[0] === 'n' && b[0] !== 'n') return 1
  if (b[0] === 'n' && a[0] !== 'n') return -1
  return a === b ? 0 : (a > b ? -1 : 1)
}
export function mergeRecentJobs(previous, candidates) {
  const unique = new Map(previous.map(job => [job.job_id, job]))
  for (const job of candidates) unique.set(job.job_id, job)
  return [...unique.values()].sort((a, b) => compareRecentRanks(recentJobRank(a), recentJobRank(b)))
    .slice(0, RECENT_HISTORY_WINDOW)
}

export const PAID_ONE_CLIP_PROFILE = 'wan26-single-5s-720p-v1'
export const PAID_CLIP_DURATIONS = Object.freeze([5, 10, 15])
const clipCents = seconds => seconds * 10
const LEGACY_HOSTED_CLIP = Object.freeze({ duration_s: 5, estimated_cents: 50 })
const LIMIT_KEYS = ['project_id', 'project_limit_cents', 'project_available_cents',
  'global_available_cents', 'available_cents', 'duration_limit_s',
  'remaining_duration_s', 'paid_path_enabled']
const canonicalUuid = value => typeof value === 'string' && value.length === 36 &&
  UUID.test(value) && value === value.toLowerCase()
const nonnegativeBounded = value => Number.isSafeInteger(value) && value >= 0 && value <= 2147483647
const safeDescription = value => typeof value === 'string' && value.length > 0 &&
  value.length <= 240 && value === value.trim() && !/[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/u.test(value)

// A confirmed absence of the optional capability route means the older
// hosted API or gateway. It still permits only the original 5-second clip.
export function hostedPaidOptions(limits) {
  if (limits?.paid_path_enabled !== true || !nonnegativeBounded(limits.available_cents) ||
      !nonnegativeBounded(limits.remaining_duration_s)) return []
  const choices = limits.paid_clip_options === undefined ? [LEGACY_HOSTED_CLIP] : limits.paid_clip_options
  if (!Array.isArray(choices)) return []
  return choices.filter(option => option && PAID_CLIP_DURATIONS.includes(option.duration_s) &&
    option.estimated_cents === clipCents(option.duration_s) &&
    option.estimated_cents <= limits.available_cents && option.duration_s <= limits.remaining_duration_s)
}

function validateHostedPaidLimits(data, id) {
  if (!data || typeof data !== 'object' || Array.isArray(data)) {
    throw new VideoApiError(502, 'Hosted clip choices could not be verified.')
  }
  const { paid_clip_options: options, ...rest } = data
  const limits = validateProjectLimits(rest, id)
  const expected = limits.paid_path_enabled
    ? PAID_CLIP_DURATIONS.map(duration_s => ({ duration_s, estimated_cents: clipCents(duration_s) }))
      .filter(option => option.estimated_cents <= limits.available_cents &&
        option.duration_s <= limits.remaining_duration_s)
    : []
  if (!Array.isArray(options) || options.length !== expected.length ||
      (limits.paid_path_enabled && expected.length === 0) ||
      options.some((option, index) => !option || typeof option !== 'object' ||
        Object.keys(option).length !== 2 ||
        option.duration_s !== expected[index].duration_s ||
        option.estimated_cents !== expected[index].estimated_cents)) {
    throw new VideoApiError(502, 'Hosted clip choices could not be verified.')
  }
  return { ...limits, paid_clip_options: expected }
}

// A reopened job is eligible for a separate explicit prepare click, not an
// authorization. The API still enforces the exact job permit and ledgers.
export function hostedQueueEligible(job, project, limits) {
  return !!job && !!project && !!limits && canonicalUuid(job.job_id) &&
    canonicalUuid(project.id) && canonicalUuid(project.owner_id) &&
    job.owner_id === project.owner_id && limits.project_id === project.id &&
    job.status === 'created' && job.profile === PAID_ONE_CLIP_PROFILE &&
    typeof job.prompt_sha256 === 'string' && /^[0-9a-f]{64}$/.test(job.prompt_sha256) &&
    Number.isSafeInteger(job.draft_version) && job.draft_version >= 1 &&
    hostedPaidOptions(limits).some(option => option.duration_s === job.duration_s &&
      option.estimated_cents === job.estimated_cents)
}

function hostedQueueKey(projectId, jobId) {
  return 'video-render:hosted-queue-attempt:v1:' + validateProjectId(projectId) + ':' + validateProjectId(jobId)
}

// Keep an uncertain queue result from becoming a fresh click after a reload.
// Only IDs are stored. There is no bearer, prompt, or financial data here.
export function hostedQueueAttempted(storage, projectId, jobId) {
  try { return storage().getItem(hostedQueueKey(projectId, jobId)) !== null }
  catch { return true }
}

export function recordHostedQueueAttempt(storage, projectId, jobId) {
  try {
    const target = storage()
    const key = hostedQueueKey(projectId, jobId)
    if (target.getItem(key) !== null) return false
    target.setItem(key, '1')
    return target.getItem(key) === '1'
  } catch { return false }
}

// Keep the read contract separate from estimates and later reservation.
export function validateProjectLimits(result, projectId) {
  if (!result || typeof result !== 'object' || Array.isArray(result) ||
      Object.keys(result).length !== LIMIT_KEYS.length ||
      LIMIT_KEYS.some(key => !Object.hasOwn(result, key)) ||
      result.project_id !== validateProjectId(projectId) ||
      typeof result.paid_path_enabled !== 'boolean' ||
      !LIMIT_KEYS.slice(1, -1).every(key => nonnegativeBounded(result[key])) ||
      result.project_available_cents > result.project_limit_cents ||
      result.available_cents > Math.min(result.project_available_cents, result.global_available_cents) ||
      result.remaining_duration_s > result.duration_limit_s) {
    throw new VideoApiError(502, 'Project limits could not be verified.')
  }
  return Object.fromEntries(LIMIT_KEYS.map(key => [key, result[key]]))
}

export class VideoApiError extends Error {
  constructor(status, message) {
    super(message)
    this.name = 'VideoApiError'
    this.status = status
  }
}

export function validateProjectId(value) {
  if (typeof value !== 'string' || !UUID.test(value)) {
    throw new VideoApiError(0, 'A valid project identifier is required.')
  }
  return value.toLowerCase()
}

export function validateJob(data) {
  if (!data || !UUID.test(data.job_id) || !STATES.has(data.status) ||
      typeof data.prompt !== 'string' || typeof data.created_at !== 'string' ||
      (data.owner_id !== undefined && !canonicalUuid(data.owner_id))) {
    throw new VideoApiError(502, 'Unexpected API job response.')
  }
  return data
}

export function validateDraft(data) {
  validateJob(data)
  if (data.status !== 'draft' || !/^[0-9a-f]{64}$/.test(data.prompt_sha256 ?? '') ||
      !Number.isSafeInteger(data.draft_version) || data.draft_version < 1 ||
      typeof data.profile !== 'string' || !Number.isSafeInteger(data.duration_s) ||
      !Number.isSafeInteger(data.estimated_cents) || data.estimated_cents < 0) {
    throw new VideoApiError(502, 'Unexpected draft response.')
  }
  return data
}

const INTAKE_PAUSED_CODE = 'studio_intake_paused'

/** Exactly {"detail":{"code":"studio_intake_paused"}} as JSON; nothing more or less. */
export function isIntakePausedAnswer(response, document) {
  const type = response?.headers?.get?.('content-type')?.split(';')[0].trim().toLowerCase()
  const plain = value => value !== null && typeof value === 'object' && !Array.isArray(value)
  return type === 'application/json' && plain(document) &&
    Object.keys(document).length === 1 && plain(document.detail) &&
    Object.keys(document.detail).length === 1 && document.detail.code === INTAKE_PAUSED_CODE
}

/**
 * The 4.3 durable Studio gateway forbids the duplicate override, so it is
 * offered only elsewhere (local Studio), and never in the paid one-clip lane.
 */
export function duplicateOverrideOffered(pageOrigin, durableStudioOrigin, studioOneClip) {
  return studioOneClip !== true && pageOrigin !== durableStudioOrigin
}

// Release 5.2.2: the most a long-video download may be (the gateway enforces the same).
export const LONG_VIDEO_MAX_BYTES = 512 * 1024 * 1024

// R184 (protocol v3): the one extra header Studio may send, only on the ledger approve.
const OWNER_TOKEN = /^[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}$/

// R184 P11 (12-22): the owner's ledger setup steps (URL names) and the only result fields Studio keeps.
export const LEDGER_SETUP_STEPS = Object.freeze(['record-cutover', 'record-pilot-scope', 'freeze-for-baseline',
  'cancel-freeze', 'quiet-period-start', 'activation-challenge', 'record-activation', 'resume',
  'revoke-activation', 'record-render-policy', 'accept-key-policy'])
const SETUP_RESULT_FIELDS = ['scopeKey', 'freezeId', 'challengeId', 'expiresAt', 'activationId', 'policyDigest']
const HEX64 = /^[0-9a-f]{64}$/

function setupStep(step) {
  if (!LEDGER_SETUP_STEPS.includes(step)) throw new Error('Unknown ledger setup step.')
  return step
}

export function readSetupPreview(value, step) {
  const command = step.replace(/-/g, '_')
  const activation = command === 'record_activation'
  const attested = value?.attested
  if (activation && !(attested && typeof attested === 'object' && Object.keys(attested).sort().join() === 'keyIdFp,teamFp' &&
      Object.values(attested).every(v => v === null || typeof v === 'string'))) {
    throw new Error('The ledger preview did not match this step. Nothing was recorded.')
  }
  const keys = activation ? 'attested,command,confirm,objects,values' : 'command,confirm,objects,values'
  if (!value || typeof value !== 'object' || Object.keys(value).sort().join() !== keys ||
      value.command !== command || typeof value.confirm !== 'string' || !HEX64.test(value.confirm) ||
      !Array.isArray(value.objects) || !value.objects.every(o => typeof o === 'string') ||
      !value.values || typeof value.values !== 'object' || Array.isArray(value.values)) {
    throw new Error('The ledger preview did not match this step. Nothing was recorded.')
  }
  const out = { command, objects: value.objects, values: value.values, confirm: value.confirm }
  if (activation) out.attested = { teamFp: attested.teamFp, keyIdFp: attested.keyIdFp }
  return out
}

export function readSetupResult(value, step) {
  const command = step.replace(/-/g, '_')
  const r = value?.result
  if (!value || Object.keys(value).sort().join() !== 'command,result,state' || value.command !== command ||
      !['committed', 'pending_confirmation'].includes(value.state) ||
      !(r === null || (typeof r === 'object' && !Array.isArray(r) &&
        Object.keys(r).every(k => SETUP_RESULT_FIELDS.includes(k) && typeof r[k] === 'string')))) {
    throw new Error('The ledger step was not confirmed. Check the ledger status before doing anything else.')
  }
  return { state: value.state, result: r }
}

/** Release 5.3: the owner's sign-in did not finish, so the request was never sent. */
export class OwnerSignInError extends Error {
  constructor() { super('Owner sign-in did not finish. Nothing was sent.') }
}

const released = (d, item) => { if (d?.released !== true || d.item !== item) throw new Error('The answer could not be read.') }

export function createVideoApi({ baseUrl = '', tokenProvider, fetcher = fetch, requestTimeoutMs = 30000, studioOneClip = false,
  r184Ledger = false, ownerTokenProvider, freshTokenProvider, r184Setup = false } = {}) {
  if (r184Ledger && typeof ownerTokenProvider !== 'function') throw new Error('Owner token provider required')
  if (r184Setup && !r184Ledger) throw new Error('Ledger setup needs the capacity ledger')
  if (!Number.isInteger(requestTimeoutMs) || requestTimeoutMs < 1 || requestTimeoutMs > 120000) {
    throw new Error('Request deadline must be between 1 and 120000 milliseconds')
  }
  if (typeof tokenProvider !== 'function') throw new Error('Token provider required')
  // Only same-origin relative paths or an explicitly configured HTTPS API origin.
  let origin = ''
  if (baseUrl) {
    const url = new URL(baseUrl)
    if (url.protocol !== 'https:' && !(url.protocol === 'http:' &&
        (url.hostname === 'localhost' || url.hostname === '127.0.0.1'))) {
      throw new Error('Video API origin must be HTTPS (localhost development excepted)')
    }
    if (url.username || url.password || url.search || url.hash || url.pathname !== '/') {
      throw new Error('Video API origin must not contain credentials, paths or query')
    }
    origin = url.origin
  }
  async function requestUnbounded(path, { method = 'GET', body, file, signal, video = false, videoLimit = 0, onDispatch, interactive = true, ownerToken, freshToken, traceId } = {}) {
    if (ownerToken !== undefined && (typeof ownerToken !== 'string' || ownerToken.length > 8192 || !OWNER_TOKEN.test(ownerToken))) {
      throw new VideoApiError(401, 'Owner sign-in for the ledger is required.')
    }
    const token = freshToken ?? await tokenProvider(interactive)           // R259: the token of the new sign-in itself
    if (typeof token !== 'string' || !token.trim()) {
      throw new VideoApiError(401, 'Microsoft API permission is required.')
    }
    if (signal?.aborted) throw new DOMException('Request aborted', 'AbortError')
    onDispatch?.()
    const response = await fetcher(origin + path, {
      method, signal, credentials: 'omit', redirect: 'error',
      cache: 'no-store',
      headers: {
        Authorization: 'Bearer ' + token,
        ...(traceId ? { 'X-Video-Trace-Id': traceId } : {}),
        ...(body === undefined ? {} : { 'Content-Type': 'application/json' }),
        ...(file === undefined ? {} : { 'Content-Type': file.type }),
        ...(ownerToken === undefined ? {} : { 'X-Ledger-Owner-Token': ownerToken }),
      },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
      ...(file === undefined ? {} : { body: file }),
    })
    if (traceId) {
      // Local console only, never response contents or headers other than the
      // generated request ID. No dispatch/read behavior depends on telemetry.
      try { console.info('r184.http_response', { correlation_id: traceId, status: response.status }) } catch { /* telemetry only */ }
    }
    if (!response.ok) {
      // 4.3 durable Studio: the API's intake fence refuses every write before
      // any route runs, so only its exact answer is a definite no-write. Any
      // other 503 keeps its uncertain meaning.
      if (response.status === 503 && method !== 'GET') {
        let document = null
        try { document = await response.json() } catch { document = null }
        if (isIntakePausedAnswer(response, document)) {
          const paused = new VideoApiError(503, 'Studio intake is closed. Nothing was created or changed.')
          paused.intakePaused = true
          throw paused
        }
      }
      // Scott 2026-12-02: a definite "you sent this exact prompt moments ago"
      // answer. Only the fixed code, an earlier job ID and a seconds count are
      // read from the body; nothing else is echoed.
      // 12-21: one parse of a POST refusal body; only fixed fields are read from it.
      let refusal = null
      if ((response.status === 409 || response.status === 422) && method === 'POST') {
        try { refusal = await response.json() } catch { refusal = null }
      }
      if (response.status === 409 && method === 'POST') {
        const detail = refusal?.detail ?? null
        if (detail?.code === 'duplicate_check_contention') {
          // R4-03: a definite no-write for this request; safe to try again.
          const contention = new VideoApiError(409, 'Another request for this prompt is in progress. This attempt created nothing; try again.')
          contention.contention = true
          throw contention
        }
        // R4-16: the guard is 60 s; anything else is not a valid answer.
        if (detail?.code === 'duplicate_recent_prompt' && UUID.test(detail.job_id ?? '') &&
            Number.isSafeInteger(detail.seconds_ago) && detail.seconds_ago >= 0 && detail.seconds_ago < 60 &&
            detail.window_seconds === 60) {
          const duplicate = new VideoApiError(409,
            `You sent this exact prompt ${detail.seconds_ago} seconds ago. Nothing new was created.`)
          duplicate.duplicate = { job_id: detail.job_id, seconds_ago: detail.seconds_ago }
          throw duplicate
        }
      }
      // Do not echo server error bodies that might include sensitive records.
      const messages = {
        401: 'Sign in again to access this project.',
        403: 'You do not have permission for this project or job.',
        404: 'Video job or artifact not found.',
        // 4.3 owner entry: the gateway refuses every write before forwarding it.
        405: 'This Studio entry is read-only. Nothing was sent to the video service.',
        409: 'Job is not ready or its state changed. Refresh status.',
        413: 'The video exceeds the configured download limit.',
        422: 'The prompt was rejected by the server.',
        503: 'The authenticated video feature or service is unavailable.',
      }
      const failure = new VideoApiError(response.status, messages[response.status] ||
        'Video API request failed.')
      // The gateway passes a long-video refusal's reason only as one fixed lower-case code.
      if (typeof refusal?.code === 'string' && /^[a-z][a-z_]{2,40}$/.test(refusal.code)) failure.code = refusal.code
      for (const k of ['line', 'shot']) if (failure.code && Number.isInteger(refusal[k]) && refusal[k] > 0 && refusal[k] <= 999) failure[k] = refusal[k]
      if (failure.code && Array.isArray(refusal.where)) failure.where = refusal.where
      throw failure
    }
    if (video || videoLimit) {
      // ChatGPT ed6f317 Low: a refused video answer's body is cancelled, never left open.
      const refuse = (message) => {
        try { void response.body?.cancel?.().catch(() => {}) } catch { /* already closed */ }
        return new VideoApiError(502, message)
      }
      // ChatGPT ed6f317 Low: a long-video export must be the whole file (200),
      // never a partial (206) answer taken as complete.
      if (videoLimit && response.status !== 200) throw refuse('Only a whole video can be downloaded.')
      const type = response.headers.get('content-type')?.split(';')[0].trim().toLowerCase()
      if (type !== 'video/mp4') throw refuse('Unexpected video format.')
      const claimed = response.headers.get('content-length')
      // Release 5.2.2: a long-video export has no metadata read first, so its
      // declared length is the expected size, within a fixed limit.
      const expected = videoLimit && claimed !== null && /^[0-9]{1,10}$/.test(claimed) ? Number(claimed) : video
      // Reject a declared mismatch before allocating any MP4 response body.
      if (claimed === null || !/^[0-9]+$/.test(claimed) || Number(claimed) !== expected ||
          (videoLimit && !(expected > 0 && expected <= videoLimit))) {
        throw refuse('Video response size conflicts with authorized metadata.')
      }
      // Do not trust Content-Length to bound allocation: enforce the authorized
      // byte limit while reading, before constructing the private Blob URL.
      if (!response.body?.getReader) throw refuse('Video body is unavailable.')
      const reader = response.body.getReader()
      const chunks = []
      let size = 0
      const cancel = () => { void reader.cancel().catch(() => {}) }
      signal.addEventListener('abort', cancel, { once: true })
      try {
        while (true) {
          if (signal.aborted) throw signal.reason
          const { done, value } = await reader.read()
          if (done) break
          size += value.byteLength
          if (size > expected) throw new VideoApiError(502, 'Video size is invalid.')
          chunks.push(value)
        }
        if (signal.aborted) throw signal.reason
        if (size !== expected) throw new VideoApiError(502, 'Video size is invalid.')
        return new Blob(chunks, { type: 'video/mp4' })
      } catch (error) {
        cancel()
        throw error
      } finally {
        signal.removeEventListener('abort', cancel)
        reader.releaseLock()
      }
    }
    return response.json()
  }
  async function request(path, options = {}) {
    const controller = new AbortController()
    const abort = () => controller.abort(options.signal.reason)
    if (options.signal?.aborted) abort()
    else options.signal?.addEventListener('abort', abort, { once: true })
    // Only a read may ask for a longer limit (a long-video download); never a write.
    const limit = options.readTimeoutMs && (options.method ?? 'GET') === 'GET' &&
      Number.isInteger(options.readTimeoutMs) && options.readTimeoutMs > 0 && options.readTimeoutMs <= 600000
      ? options.readTimeoutMs : options.file ? Math.max(requestTimeoutMs, 90000) : requestTimeoutMs   // 5.4: a picture, safe to send again
    const timer = setTimeout(() => controller.abort(new VideoApiError(0,
      'The request timed out. Its outcome may be unknown. Check job status before retrying.')),
    limit)
    let rejectOnAbort
    const cancelled = new Promise((_, reject) => {
      rejectOnAbort = () => reject(controller.signal.reason)
      if (controller.signal.aborted) rejectOnAbort()
      else controller.signal.addEventListener('abort', rejectOnAbort, { once: true })
    })
    cancelled.catch(() => {})                                        // a request cancelled before it began never reaches the race below
    const isLedgerRoute = /^\/projects\/[0-9a-f-]{36}\/(?:ledger\/setup(?:\/[a-z-]+(?:\/preview)?)?|long-video\/(?:builds|images|quotes(?:\/[0-9a-f-]{36}(?:\/[a-z-]+)?)?))$/.test(path)
    const traceId = isLedgerRoute && (origin === '' || origin === globalThis.location?.origin)
      && typeof globalThis.crypto?.randomUUID === 'function' ? globalThis.crypto.randomUUID() : undefined
    const started = performance.now()
    try {
      if (controller.signal.aborted) throw controller.signal.reason
      // Cover token acquisition and body parsing, not just fetch. No retry:
      // timing out a mutation does not prove that the server rejected it.
      return await Promise.race([cancelled,
        requestUnbounded(path, { ...options, signal: controller.signal, traceId })])
    } catch (cause) {
      if (traceId) { try { console.info('r184.http_failure', { correlation_id: traceId,
        category: controller.signal.aborted ? 'aborted_or_timeout' : 'request_failed',
        elapsed_ms: Math.round(performance.now() - started) }) } catch { /* telemetry only */ } }
      throw cause
    } finally {
      clearTimeout(timer)
      options.signal?.removeEventListener('abort', abort)
      controller.signal.removeEventListener('abort', rejectOnAbort)
    }
  }
  const path = (projectId, jobId = '') =>
    '/projects/' + validateProjectId(projectId) + '/jobs' +
    (jobId ? '/' + validateProjectId(jobId) : '')
  const adminPath = (projectId, jobId = '') =>
    '/projects/' + validateProjectId(projectId) + '/studio-admin/jobs' +
    (jobId ? '/' + validateProjectId(jobId) : '')
  const nullableInt = n => n === null || (Number.isSafeInteger(n) && n >= 0 && n <= 2 ** 31 - 1)
  function adminFields(row) {
    if (typeof row.owner_id !== 'string' || !UUID.test(row.owner_id) || row.owner_id.toLowerCase() !== row.owner_id ||
        ![row.duration_s, row.estimated_cents, row.actual_cents].every(nullableInt)) {
      throw new VideoApiError(502, 'Unexpected Studio Admin response.')
    }
    return { owner_id: row.owner_id, duration_s: row.duration_s, estimated_cents: row.estimated_cents, actual_cents: row.actual_cents }
  }
  function validateHistoryPage(result, cursor, admin) {
    if (!result || !Array.isArray(result.jobs) || result.jobs.length > HISTORY_SIZE) {
      throw new VideoApiError(502, 'Unexpected job history response.')
    }
    let previous = cursor
    const jobs = result.jobs.map(row => {
      if (!row || typeof row.job_id !== 'string' || !UUID.test(row.job_id) ||
          row.job_id.toLowerCase() !== row.job_id || row.job_id <= previous ||
          !STATES.has(row.status) || (!admin && row.status === 'draft') ||
          !(row.created_at === null || (typeof row.created_at === 'string' &&
            row.created_at.length <= 40 && Number.isFinite(Date.parse(row.created_at))))) {
        throw new VideoApiError(502, 'Unexpected job history response.')
      }
      previous = row.job_id
      const summary = { job_id: row.job_id, status: row.status, created_at: row.created_at }
      return admin ? { ...summary, ...adminFields(row) } : summary
    })
    if (result.next_after !== null &&
        (jobs.length !== HISTORY_SIZE || result.next_after !== previous)) {
      throw new VideoApiError(502, 'Unexpected job history response.')
    }
    return { jobs, next_after: result.next_after }
  }
  async function history(projectId, signal, after, admin) {
    const cursor = after === null ? '' : validateProjectId(after)
    const prefix = admin ? adminPath(projectId) : path(projectId)
    const result = await request(prefix + (cursor ? '?after=' + cursor : ''), { signal, interactive: false })
    return validateHistoryPage(result, cursor, admin)
  }

  return {
    async myProjects(signal, interactive = false) {
      const result = await request('/projects/studio-projects', { signal, interactive })
      if (!Array.isArray(result?.projects) || result.projects.length > 100) {
        throw new VideoApiError(502, 'Unexpected Studio project list.')
      }
      let previous = ''
      return result.projects.map(row => {
        if (!row || typeof row.id !== 'string' || row.id.length !== 36 ||
            !UUID.test(row.id) || row.id.toLowerCase() !== row.id || row.id <= previous ||
            typeof row.name !== 'string' || !row.name.trim() || row.name.length > 120 ||
            (row.owner_id !== undefined && !canonicalUuid(row.owner_id)) ||
            (row.short_description !== undefined && row.short_description !== null &&
              !safeDescription(row.short_description))) {
          throw new VideoApiError(502, 'Unexpected Studio project list.')
        }
        previous = row.id
        return { id: row.id, name: row.name,
          ...(row.owner_id === undefined ? {} : { owner_id: row.owner_id }),
          ...(row.short_description === undefined ? {} : { short_description: row.short_description }) }
      })
    },
    async studioBilling(projectId, environment, signal) {
      const id = validateProjectId(projectId)
      if (environment !== 'dev' && environment !== 'production') return {}
      const data = await request('/projects/' + id + '/studio-billing', { signal, interactive: false })
      signal?.throwIfAborted()
      return readStudioBilling(data, id, environment)
    },
    async longVideoPreview(projectId, plan, signal) {
      const id = validateProjectId(projectId)
      const body = makePreviewPlan(plan.shared_brief, plan.shots)
      const data = await request('/projects/' + id + '/long-video/quote', {
        method: 'POST', body, signal, interactive: false,
      })
      return readDraftPreview(data, id, body)
    },
    async longVideoMint(projectId, plan, signal) {
      const id = validateProjectId(projectId)
      const body = makePreviewPlan(plan.shared_brief, plan.shots, plan.model_id, plan.sound)
      if (!body.model_id) throw new Error('Choose a Fal model before requesting a quote.')
      const data = await request('/projects/' + id + '/long-video/quotes', {
        method: 'POST', body, signal, interactive: false,
      })
      return readBoundQuote(data, id, body)
    },
    // Release 5.4: one reference picture. The server decodes it, writes a clean copy and stores it privately.
    async longVideoImage(projectId, file, signal) {
      if (!r184Ledger) throw new Error('The capacity ledger is not enabled in this Studio.')
      const id = validateProjectId(projectId)
      if (!IMAGE_TYPES.includes(file?.type)) throw new Error('Choose a PNG, JPEG or WebP image.')
      if (!(file.size > 0) || file.size > MAX_IMAGE_BYTES) throw new Error('Choose an image of up to 10 MB.')
      return readStoredImage(await request('/projects/' + id + '/long-video/images', {
        method: 'POST', file, signal, interactive: false,
      }))
    },
    // Release 5.3: a new quote that redoes chosen shots of a finished video. Nothing is approved or spent.
    async longVideoRedo(projectId, baseId, film, body, signal) {
      if (!r184Ledger) throw new Error('The capacity ledger is not enabled in this Studio.')
      const id = validateProjectId(projectId)
      const base = validateProjectId(baseId)
      const data = await request('/projects/' + id + '/long-video/quotes/' + base + '/redo', {
        method: 'POST', body, signal, interactive: false,
      })
      return readRedoQuote(data, id, base, film, body)
    },
    // R184: the ledger's preview of exactly what an approval would hold, for the owner to read.
    async longVideoLedgerPreview(projectId, quote, signal) {
      if (!r184Ledger) throw new Error('The capacity ledger is not enabled in this Studio.')
      const id = validateProjectId(projectId)
      const quoteId = validateProjectId(quote.id)
      const data = await request('/projects/' + id + '/long-video/quotes/' + quoteId + '/ledger-preview', {
        method: 'POST', signal, interactive: false,
      })
      return readLedgerPreview(data, id, quote)
    },
    // R184: approve exactly the previewed hold. The owner token is asked for here (popup if
    // needed) and sent once, on this request only. Returns the ledger state.
    async longVideoLedgerApprove(projectId, quote, preview, signal) {
      if (!r184Ledger) throw new Error('The capacity ledger is not enabled in this Studio.')
      const id = validateProjectId(projectId)
      const quoteId = validateProjectId(quote.id)
      if (typeof quote.digest !== 'string' || !/^[0-9a-f]{64}$/.test(quote.digest) || quote.expires <= Date.now() ||
          !/^[0-9a-f]{64}$/.test(preview?.confirm ?? '') || typeof preview.cutoff !== 'string') {
        throw new Error('Request a fresh quote and preview before approving.')
      }
      let ownerToken
      try {
        ownerToken = await ownerTokenProvider(true)
      } catch {                                  // 5.3: closed or blocked sign-in: nothing left this browser
        throw new OwnerSignInError()
      }
      if (signal?.aborted) throw new DOMException('Request aborted', 'AbortError')
      const data = await request('/projects/' + id + '/long-video/quotes/' + quoteId + '/approve', {
        method: 'POST', body: { quote_digest: quote.digest, confirm: preview.confirm, cutoff: preview.cutoff },
        signal, interactive: false, ownerToken,
      })
      return readLedgerApproval(data, id, quote)
    },
    // Release 5.3: build status for a returning owner. Reads only.
    async longVideoBuilds(projectId, signal) {
      if (!r184Ledger) throw new Error('The capacity ledger is not enabled in this Studio.')
      const id = validateProjectId(projectId)
      return readBuildList(await request('/projects/' + id + '/long-video/builds', { signal, interactive: false }), id)
    },
    async longVideoBuild(projectId, quoteId, signal) {
      if (!r184Ledger) throw new Error('The capacity ledger is not enabled in this Studio.')
      const id = validateProjectId(projectId)
      const quote = validateProjectId(quoteId)
      const data = await request('/projects/' + id + '/long-video/quotes/' + quote + '/build', { signal, interactive: false })
      return readBuildStatus(data, id, quote)
    },
    /** 5.5 (R188): held, booked and billed of each shot. null: the server has it switched off, or there is no approval. */
    async longVideoMoney(projectId, quoteId, signal) {
      const id = validateProjectId(projectId), quote = validateProjectId(quoteId)
      try { return readMoneyApart(await request('/projects/' + id + '/long-video/quotes/' + quote + '/money', { signal, interactive: false }), id, quote) }
      catch (cause) { if (cause?.status === 404 || cause?.status === 405) return null; throw cause }
    },
    /** 5.5 (R242): every approved piece of work with its one lasting ID, and what lies behind one of them. Reads only. */
    work(projectId) {
      const id = validateProjectId(projectId), root = '/projects/' + id + '/work'
      return { list: async signal => readWork(await request(root, { signal, interactive: false }), id),
        one: async (workId, signal) => readOneWork(await request(root + '/' + validateProjectId(workId), { signal, interactive: false }), id, workId) }
    },
    // Release 5.4: the prompts a finished video was made from. Asked for only by "Start from the old prompt".
    async longVideoPrompts(projectId, quoteId, signal) {
      const id = validateProjectId(projectId), quote = validateProjectId(quoteId)
      return readOldPrompts(await request('/projects/' + id + '/long-video/quotes/' + quote + '/prompts', { signal, interactive: false }), id, quote)
    },
    // Release 5.4: versions of a finished video. The server prices, checks and limits everything.
    /** 5.4.2: Stop, Start and the report. They need no switch of Studio's own, so a Stop is always asked for. */
    services(projectId) {
      const root = '/projects/' + validateProjectId(projectId) + '/film-services'
      const press = what => async signal => readServices(await request(root + what, { method: 'POST', signal, interactive: false }), readMoney)
      return { read: async signal => readServices(await request(root, { signal, interactive: false }), readMoney), stop: press('/stop'), start: press('/start') }
    },
    /** 5.5 (R220): the private list of saved clips and the bin. Asked only when the server says that it is on. */
    segments: projectId => segmentsApi(request, validateProjectId(projectId), { videoLimit: LONG_VIDEO_MAX_BYTES, readTimeoutMs: 300000 }),
    films(projectId) {
      const root = '/projects/' + validateProjectId(projectId) + '/'
      const get = (path, signal) => request(root + path, { signal, interactive: false })
      const post = (path, body, signal) => request(root + path, { method: 'POST', body, signal, interactive: false })
      const one = id => 'film-versions/' + validateProjectId(id)
      return {
        list: async signal => readVersionList(await get('film-versions', signal)),
        read: async (id, signal) => readVersion(await get(one(id), signal)),
        preview: async (ask, signal) => readVersionPreview(await post('film-versions/preview', ask, signal), ask),
        // one ID for one approval: sending it again after a lost answer never makes or pays for a second one
        approve: async (ask, seen, id, signal) => {
          const v = readVersion(await post('film-versions', { ...ask, version_id: validateProjectId(id), settings_digest: seen.digest, maximum_micro: seen.maxMicro, approve_before: seen.before }, signal))
          if (v.id !== id || v.video !== ask.quote_id) throw new Error('The approval was not confirmed.')
          return v
        },
        describe: async (quoteId, signal) => readVersion(await post('film-descriptions', { quote_id: validateProjectId(quoteId) }, signal)),
        check: async (quoteId, versionId, again, signal) => readFilmCheck(await post('film-checks', { quote_id: validateProjectId(quoteId), version_id: versionId && validateProjectId(versionId), again }, signal), quoteId, versionId),
        // R259. ``fresh``: the token of a new sign-in, used for this one step and kept nowhere
        signInAgain: async () => { if (typeof freshTokenProvider !== 'function') throw new Error('not available'); return freshTokenProvider() },
        releaseItem: async ({ kind, item, reason }, fresh, signal) => { released(await request(root + 'content-overrides', { method: 'POST', body: { kind, item, reason }, freshToken: fresh, signal, interactive: false }), item) },
        beginViewing: async (quoteId, versionId, item, fresh, signal) => {
          const d = await request(root + 'film-viewings', { method: 'POST', body: { quote_id: validateProjectId(quoteId), version_id: versionId && validateProjectId(versionId), item }, freshToken: fresh, signal, interactive: false })
          if (d?.item !== item) throw new Error('The answer could not be read.')
          return { id: validateProjectId(d.viewing_id), endsAt: d.ends_at }
        },
        // the private look and the release take only the token that opened the session
        viewing: (id, fresh, signal) => request(root + 'film-viewings/' + validateProjectId(id) + '/video', { freshToken: fresh, videoLimit: LONG_VIDEO_MAX_BYTES, readTimeoutMs: 300000, signal, interactive: false }),
        releaseFilm: async (id, item, reason, fresh, signal) => { released(await request(root + 'film-viewings/' + validateProjectId(id) + '/release', { method: 'POST', body: { item, reason, looked: true }, freshToken: fresh, signal, interactive: false }), item) },
        words: async (id, signal) => readWords(await get(one(id) + '/words', signal), id),
        captions: async (id, signal) => readCaptions(await get(one(id) + '/captions', signal), id),
        stills: async (id, signal) => readStills(await get(one(id) + '/stills', signal), id),
        file: (id, language, signal) => request(root + one(id) + '/file' + (language === null ? '' : '/' + language), {
          videoLimit: LONG_VIDEO_MAX_BYTES, readTimeoutMs: 300000, signal, interactive: false }),
        uploadLogo: async (file, signal) => {
          if (!IMAGE_TYPES.includes(file?.type) || !(file.size > 0) || file.size > MAX_LOGO_BYTES) throw new VideoApiError(413, 'Choose a PNG, JPEG or WebP picture of up to 5 MB.')
          return readLogo(await request(root + 'film-logos', { method: 'POST', file, signal, interactive: false }))
        },
        treatLogo: async (image, how, signal) => readLogo(await post('film-logos/' + image + '/treated', how, signal)),
        parseScript: async (script, signal) => readScriptLines(await post('film-scripts/parsed', { script }, signal)),
        keepScript: async (doc, signal) => readKeptScript(await post('film-scripts', doc, signal)),
      }
    },
    async longVideoApprove(projectId, quote, signal) {
      if (r184Ledger) throw new Error('Approve through the ledger preview.')
      const id = validateProjectId(projectId)
      const quoteId = validateProjectId(quote.id)
      if (typeof quote.digest !== 'string' || !/^[0-9a-f]{64}$/.test(quote.digest) || quote.expires <= Date.now()) {
        throw new Error('Request a fresh quote before approving.')
      }
      const data = await request('/projects/' + id + '/long-video/quotes/' + quoteId + '/approve', {
        method: 'POST', body: { quote_digest: quote.digest }, signal, interactive: false,
      })
      readQuoteReservation(data, id, quote)
    },
    async longVideoCancel(projectId, quoteId, signal) {
      const id = validateProjectId(projectId)
      const quote = validateProjectId(quoteId)
      // No body: the gateway relays the owner's cancel only without one.
      const data = await request('/projects/' + id + '/long-video/quotes/' + quote + '/cancel', {
        method: 'POST', signal, interactive: false,
      })
      return r184Ledger ? readLedgerCancellation(data, id, quote) : readQuoteCancellation(data, id, quote)
    },
    // R184 P11: the owner's ledger setup page. Status and previews never write; each step is sent
    // once with a fresh owner sign-in and the preview's confirm hash, which the writer checks.
    async ledgerSetupStatus(projectId, signal) {
      if (!r184Setup) throw new Error('Ledger setup is not enabled in this Studio.')
      const id = validateProjectId(projectId)
      const data = await request('/projects/' + id + '/ledger/setup', { signal, interactive: false })
      if (!data || typeof data !== 'object' || Object.keys(data).sort().join() !== 'account,activation,check,cutover,freeze,policy' ||
          !(data.policy === null || (typeof data.policy === 'object' && HEX64.test(data.policy.digest) &&
            (data.policy.acceptedAt === null || Number.isFinite(Date.parse(data.policy.acceptedAt))) &&
            [data.policy.endpoints, data.policy.egressIps, data.policy.permissions].every(v => Array.isArray(v) && v.every(x => typeof x === 'string')))) ||
          !(data.check === null || (typeof data.check === 'object' && /^[0-9a-f]{32}$/.test(data.check.challengeId) &&
            ['activate', 'reverify', 'replace'].includes(data.check.purpose) && Number.isFinite(Date.parse(data.check.expiresAt)) &&
            typeof data.check.renderAttested === 'boolean' && typeof data.check.policyAttested === 'boolean'))) {
        throw new Error('The ledger status could not be read.')
      }
      return data
    },
    async ledgerSetupPreview(projectId, step, args, signal) {
      if (!r184Setup) throw new Error('Ledger setup is not enabled in this Studio.')
      const id = validateProjectId(projectId)
      const data = await request('/projects/' + id + '/ledger/setup/' + setupStep(step) + '/preview', {
        method: 'POST', body: { args }, signal, interactive: false,
      })
      // ChatGPT P11 kit H2: a fresh attempt ID with every preview; Confirm retries reuse it
      const bytes = crypto.getRandomValues(new Uint8Array(16))
      return { ...readSetupPreview(data, step), attempt: [...bytes].map(b => b.toString(16).padStart(2, '0')).join('') }
    },
    async ledgerSetupRun(projectId, step, args, preview, signal) {
      if (!r184Setup) throw new Error('Ledger setup is not enabled in this Studio.')
      const id = validateProjectId(projectId)
      if (!preview || typeof preview.confirm !== 'string' || !HEX64.test(preview.confirm) ||
          typeof preview.attempt !== 'string' || !/^[0-9a-f]{32}$/.test(preview.attempt)) {
        throw new Error('Preview the step before confirming it.')
      }
      const ownerToken = await ownerTokenProvider(true)
      if (signal?.aborted) throw new DOMException('Request aborted', 'AbortError')
      const data = await request('/projects/' + id + '/ledger/setup/' + setupStep(step), {
        method: 'POST', body: { args, confirm: preview.confirm, attempt: preview.attempt }, signal, interactive: false, ownerToken,
      })
      return readSetupResult(data, step)
    },
    falKeys: projectId => createFalKeys({ request, project: validateProjectId(projectId) }),      // 5.5 (R205)
    async ledgerSetupStop(projectId, signal) {                  // 5.4.2: a Stop depends on no switch
      const id = validateProjectId(projectId)
      const data = await request('/projects/' + id + '/ledger/setup/stop', { method: 'POST', signal, interactive: false })
      if (!data || !['stopped', 'stop_pending_confirmation'].includes(data.state)) throw new Error('The stop was not confirmed.')
      return data.state
    },
    // Release 5.2.2: the owner's private download of a published long video.
    // Read-only; the API checks ownership and the verified publication receipt.
    async longVideoExport(projectId, quoteId, signal) {
      const id = validateProjectId(projectId)
      const quote = validateProjectId(quoteId)
      return request('/projects/' + id + '/long-video/quotes/' + quote + '/export', {
        videoLimit: LONG_VIDEO_MAX_BYTES, readTimeoutMs: 300000, signal, interactive: false,
      })
    },
    // Read-only: resolves an uncertain stop without repeating the write.
    async longVideoStopStatus(projectId, quoteId, signal) {
      const id = validateProjectId(projectId)
      const quote = validateProjectId(quoteId)
      const data = await request('/projects/' + id + '/long-video/quotes/' + quote + '/cancel', { signal, interactive: false })
      return readQuoteCancellation(data, id, quote, { status: true })
    },
    async projectLimits(projectId, signal) {
      const id = validateProjectId(projectId)
      return validateProjectLimits(await request('/projects/' + id + '/limits', { signal, interactive: false }), id)
    },
    async hostedProjectLimits(projectId, signal) {
      const id = validateProjectId(projectId)
      const options = { signal, interactive: false }
      try {
        return validateHostedPaidLimits(await request('/projects/' + id + '/paid-limits', options), id)
      } catch (error) {
        if (!(error instanceof VideoApiError) || error.status !== 404) throw error
        const limits = validateProjectLimits(await request('/projects/' + id + '/limits', options), id)
        return { ...limits, paid_clip_options: hostedPaidOptions(limits) }
      }
    },
    async myJobs(projectId, signal, after = null) {
      return history(projectId, signal, after, false)
    },
    async recentMyJobs(projectId, signal, before = null, resume = null) {
      if ((before !== null && !RECENT_RANK.test(before)) ||
          (resume !== null && !RECENT_CURSOR.test(resume))) {
        throw new VideoApiError(400, 'Invalid job history cursor.')
      }
      const query = '?history=recent' + (before === null ? '' : '&before=' + before) +
        (resume === null ? '' : '&resume=' + resume)
      const firstPage = before === null && resume === null
      let result
      try {
        result = await request(path(projectId) + query, { signal, interactive: false })
      } catch (error) {
        // The shipped gateway rejects the new query with 400. Only an initial
        // read can fall back; authorization and availability errors propagate.
        if (!firstPage || !(error instanceof VideoApiError) || error.status !== 400) throw error
        signal?.throwIfAborted()
        return history(projectId, signal, null, false)
      }
      // The shipped API may ignore the new query and return its original
      // two-field page. Never reinterpret a recent continuation as a UUID.
      if (firstPage && result && Object.keys(result).length === 2 &&
          Object.hasOwn(result, 'jobs') && Object.hasOwn(result, 'next_after')) {
        return validateHistoryPage(result, '', false)
      }
      const invalid = () => new VideoApiError(502, 'Unexpected job history response.')
      if (!Array.isArray(result?.jobs) || result.jobs.length > RECENT_HISTORY_WINDOW ||
          (result.next_scan !== null && (typeof result.next_scan !== 'string' ||
            !RECENT_CURSOR.test(result.next_scan) || result.next_scan === resume))) {
        throw invalid()
      }
      let boundary = before
      const seen = new Set()
      const jobs = result.jobs.map(row => {
        if (!row || !canonicalUuid(row.job_id) || seen.has(row.job_id) ||
            !STATES.has(row.status) || row.status === 'draft' ||
            !(row.created_at === null || (typeof row.created_at === 'string' &&
              RECENT_TIME.test(row.created_at) && Number.isFinite(Date.parse(row.created_at))))) {
          throw invalid()
        }
        const item = { job_id: row.job_id, status: row.status, created_at: row.created_at }
        const key = recentJobRank(item)
        if (boundary !== null && compareRecentRanks(key, boundary) <= 0) throw invalid()
        boundary = key
        seen.add(item.job_id)
        return item
      })
      return { jobs, next_scan: result.next_scan }
    },
    async adminAccess(projectId, signal) {
      const result = await request('/projects/' + validateProjectId(projectId) + '/studio-admin/access',
        { signal, interactive: false })
      if (result?.admin !== true || result.project_read !== true || typeof result.downloads_enabled !== 'boolean' ||
          typeof result.project_name !== 'string' || !result.project_name.trim() || result.project_name.length > 120) {
        throw new VideoApiError(502, 'Unexpected Studio Admin access response.')
      }
      const access = { downloads_enabled: result.downloads_enabled, project_name: result.project_name }
      if (result.vault_readiness !== undefined) {
        const readiness = {}
        const date = value => typeof value === 'string' && value.length <= 40 && Number.isFinite(Date.parse(value))
        for (const role of ['render', 'settlement']) {
          const row = result.vault_readiness?.[role]
          if (!row || !['verified', 'unavailable', 'unverified'].includes(row.state) ||
              (row.state === 'unverified' ? row.checked_at !== null : !date(row.checked_at)) ||
              (row.state === 'verified' ? (!date(row.expires_at) || Date.parse(row.expires_at) <= Date.parse(row.checked_at)) : row.expires_at !== null)) {
            throw new VideoApiError(502, 'Unexpected Vault readiness response.')
          }
          readiness[role] = { state: row.state, checked_at: row.checked_at, expires_at: row.expires_at }
        }
        access.vault_readiness = readiness
      }
      return access
    },
    async adminJobs(projectId, signal, after = null) {
      return history(projectId, signal, after, true)
    },
    async adminJob(projectId, jobId, signal) {
      const row = await request(adminPath(projectId, jobId), { signal, interactive: false })
      if (row?.job_id !== validateProjectId(jobId) || !STATES.has(row.status) ||
          typeof row.prompt !== 'string' || row.prompt.length > 2000) {
        throw new VideoApiError(502, 'Unexpected Studio Admin job response.')
      }
      return { job_id: row.job_id, status: row.status, prompt: row.prompt,
        ...(row.artifact_status === 'recorded' ? { artifact_status: 'recorded' } : {}),
        ...adminFields(row) }
    },
    async adminSettlement(projectId, jobId, signal) {
      const row = await request(adminPath(projectId, jobId) + '/settlement', { signal, interactive: false })
      const cents = value => Number.isSafeInteger(value) && value >= 0 && value <= 2147483647
      if (row?.job_id !== validateProjectId(jobId) ||
          typeof row.request_id !== 'string' || !UUID.test(row.request_id) || row.request_id.toLowerCase() !== row.request_id ||
          (row.artifact_verified_at !== null && (typeof row.artifact_verified_at !== 'string' ||
            row.artifact_verified_at.length > 40 || !Number.isFinite(Date.parse(row.artifact_verified_at)))) ||
          !cents(row.reserved_cents) ||
          !['not_written', 'committed', 'uncertain'].includes(row.ledger) ||
          !['not_started', 'in_progress_or_uncertain', 'finished'].includes(row.billing_check) ||
          !['not_requested', 'queued', 'expired', 'in_progress_or_uncertain', 'finished'].includes(row.admin_check) ||
          typeof row.can_verify_and_settle !== 'boolean' ||
          (row.can_verify_and_settle && (row.ledger !== 'not_written' || row.admin_check !== 'not_requested' || row.billing_check !== 'finished')) ||
          (row.ledger === 'committed' ? (!cents(row.actual_cents) || row.actual_cents > row.reserved_cents) : row.actual_cents !== null)) {
        throw new VideoApiError(502, 'Unexpected Studio settlement response.')
      }
      return { job_id: row.job_id, request_id: row.request_id, artifact_verified_at: row.artifact_verified_at,
        reserved_cents: row.reserved_cents, actual_cents: row.actual_cents, ledger: row.ledger,
        billing_check: row.billing_check, admin_check: row.admin_check, can_verify_and_settle: row.can_verify_and_settle }
    },
    async requestAdminSettlement(projectId, jobId, requestId, signal) {
      const result = await request(adminPath(projectId, jobId) + '/settlement', {
        method: 'POST', body: { request_id: validateProjectId(requestId) }, signal, interactive: false,
      })
      if (result?.job_id !== validateProjectId(jobId) || result.status !== 'queued') {
        throw new VideoApiError(502, 'Settlement request outcome unknown. Check the timeline.')
      }
    },
    async adminVideo(projectId, jobId, action, signal) {
      if (action !== 'preview' && action !== 'download') throw new VideoApiError(0, 'Invalid media action.')
      const prefix = adminPath(projectId, jobId) + '/media'
      const data = await request(prefix, { signal, interactive: false })
      if (data?.job_id !== validateProjectId(jobId) || !['processing', 'completed'].includes(data.status) || data.available !== true ||
          data.content_type !== 'video/mp4' || !Number.isSafeInteger(data.size_bytes) ||
          data.size_bytes <= 0 || data.size_bytes > 100 * 1024 * 1024) {
        throw new VideoApiError(502, 'Untrusted Studio Admin media metadata.')
      }
      return request(prefix + '/' + action, { video: data.size_bytes, signal, interactive: false })
    },
    // R4: a fresh create must come back as a draft. Only an explicit recovery
    // replay (recovery: true) may return an already-confirmed job.
    async submit(projectId, prompt, signal, operationId, { recovery = false, confirmDuplicate = false, durationSeconds = 5, hostedPaid = false } = {}) {
      if (typeof prompt !== 'string' || prompt.trim().length < 1 ||
          prompt.length > 2000) throw new VideoApiError(422, 'Enter 1–2,000 characters.')
      if (hostedPaid && (studioOneClip || !PAID_CLIP_DURATIONS.includes(durationSeconds) || confirmDuplicate)) {
        throw new VideoApiError(422, 'Hosted paid Studio requires one supported clip without a duplicate override.')
      }
      if (studioOneClip && !PAID_CLIP_DURATIONS.includes(durationSeconds)) {
        throw new VideoApiError(422, 'Choose a duration supported by the model.')
      }
      const operation = operationId === undefined ? undefined : validateProjectId(operationId)
      // Reuse an operation only through an explicit caller action, never automatically.
      let dispatched = false
      try {
        const job = validateJob(await request(path(projectId), {
          // R4 A21/A22: send exactly what the owner wrote; the server stores it unchanged.
          method: 'POST', body: { prompt,
            ...(studioOneClip || hostedPaid ? { profile: PAID_ONE_CLIP_PROFILE, duration_s: durationSeconds } : {}),
            ...(operation === undefined ? {} : { operation_id: operation }),
            ...(confirmDuplicate === true ? { confirm_duplicate: true } : {}) }, signal,
          onDispatch: () => { dispatched = true },
        }))
        if (!recovery) validateDraft(job)
        if ((studioOneClip || hostedPaid) && (job.profile !== PAID_ONE_CLIP_PROFILE ||
            job.duration_s !== durationSeconds || !Number.isSafeInteger(job.estimated_cents) ||
            job.estimated_cents < 1 || (hostedPaid && job.estimated_cents !== clipCents(durationSeconds)))) {
          throw new VideoApiError(502, 'The paid profile or estimate did not match.')
        }
        // A recovery replay is matched on the server by the immutable creation
        // fingerprint, so a draft revised since creation (draft_version > 1)
        // legitimately carries newer text; the owner reviews it again.
        const revisedSince = recovery && Number.isSafeInteger(job.draft_version) && job.draft_version > 1
        if (job.prompt !== prompt && !revisedSince) {
          throw new VideoApiError(502, 'Creation response does not match the submitted prompt.')
        }
        return job
      } catch (error) {
        const refused = error instanceof VideoApiError &&
          ([400, 401, 403, 404, 405, 413, 422].includes(error.status) || error.duplicate !== undefined ||
           error.contention === true || error.intakePaused === true)
        if (dispatched && !refused) {
          const unknown = new VideoApiError(error instanceof VideoApiError ? error.status : 0,
            'Creation outcome unknown. A job may have been saved, but no confirmed job ID was received. Do not submit again or reload to retry. Ask an authorized operator to reconcile this project before creating a replacement.')
          unknown.outcomeUnknown = true
          throw unknown
        }
        throw error
      }
    },
    // R4 A22: server-side draft revision. Nothing queues.
    // The current profile and duration are always resent, so a prompt edit can
    // never silently change them.
    async reviseDraft(projectId, draft, prompt, signal) {
      validateDraft(draft)
      if (typeof prompt !== 'string' || prompt.trim().length < 1 || prompt.length > 2000) {
        throw new VideoApiError(422, 'Enter 1–2,000 characters.')
      }
      const job = validateDraft(await request(path(projectId, draft.job_id) + '/draft', {
        method: 'PUT', signal, body: { prompt, profile: draft.profile, duration_s: draft.duration_s,
          expected_draft_version: draft.draft_version } }))
      if (job.job_id !== draft.job_id || job.prompt !== prompt ||
          job.profile !== draft.profile || job.duration_s !== draft.duration_s ||
          job.draft_version !== draft.draft_version + 1) {
        throw new VideoApiError(502, 'Unexpected draft response.')
      }
      return job
    },
    // R4 A22: confirm exactly what the owner saw. Confirming never queues.
    async confirm(projectId, draft, signal) {
      validateDraft(draft)
      const job = validateJob(await request(path(projectId, draft.job_id) + '/confirm', {
        method: 'POST', signal, body: {
          prompt_sha256: draft.prompt_sha256, profile: draft.profile,
          duration_s: draft.duration_s, estimated_cents: draft.estimated_cents,
          draft_version: draft.draft_version } }))
      if (job.job_id !== draft.job_id || job.status !== 'created' || job.prompt_sha256 !== draft.prompt_sha256 ||
          job.draft_version !== draft.draft_version || job.profile !== draft.profile ||
          job.duration_s !== draft.duration_s || job.estimated_cents !== draft.estimated_cents) {
        throw new VideoApiError(502, 'Unexpected confirmation response.')
      }
      return job
    },
    // R4 A21 (verdict L7): project-approved vocabulary, read-only, owner-only.
    async vocabulary(projectId, signal) {
      const result = await request('/projects/' + validateProjectId(projectId) + '/vocabulary', { signal })
      if (!result || !Array.isArray(result.terms) || result.terms.length > 200 ||
          result.terms.some(term => typeof term !== 'string' || !term.trim() || term.length > 80) ||
          (result.source !== 'project' && result.source !== 'none')) {
        throw new VideoApiError(502, 'Unexpected vocabulary response.')
      }
      return result.terms
    },
    async queue(projectId, jobId, signal) {
      const result = await request(path(projectId, jobId) + '/queue', { method: 'POST', signal })
      if (result?.job_id !== jobId || result?.status !== 'queued') {
        throw new VideoApiError(502, 'Unexpected queue response.')
      }
      return result
    },
    async status(projectId, jobId, signal, interactive = true) {
      const job = validateJob(await request(path(projectId, jobId), { signal, interactive }))
      if (job.job_id !== validateProjectId(jobId)) {
        throw new VideoApiError(502, 'Job response does not match the requested job.')
      }
      return job
    },
    async metadata(projectId, jobId, signal) {
      const data = await request(path(projectId, jobId) + '/video/metadata', { signal })
      if (data?.job_id !== jobId || data?.status !== 'completed' || data?.available !== true ||
          data?.content_type !== 'video/mp4' ||
          !Number.isSafeInteger(data.size_bytes) || data.size_bytes <= 0 ||
          data.size_bytes > 100 * 1024 * 1024 ||
          data.download_endpoint !== path(projectId, jobId) + '/video') {
        throw new VideoApiError(502, 'Untrusted video metadata.')
      }
      return data
    },
    async download(projectId, jobId, signal) {
      const metadata = await this.metadata(projectId, jobId, signal)
      return request(path(projectId, jobId) + '/video', { video: metadata.size_bytes, signal })
    },
  }
}
