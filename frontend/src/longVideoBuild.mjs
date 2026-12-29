// Release 5.3: what Studio knows about a build after "Build Video". Every word comes from the server's own
// status read; nothing here approves, sends, stops or repeats anything. Only reads are ever retried.

const ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/
const NANO = /^[0-9]{1,24}$/
const TIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?\+00:00$/

export const PHASES = Object.freeze({
  not_approved: 'Not approved',
  prepared: 'Waiting for Build Video',
  unconfirmed: 'Checking approval',
  rendering: 'Building',
  finishing: 'Finishing',
  ready: 'Ready to play',
  stopped: 'Stopped',
  failed: 'Did not finish',
})

/** The server has no answer yet: only the price was read (`prepared`), or Build arrived and is being checked. */
export const undecided = phase => phase === 'prepared' || phase === 'unconfirmed'

export const REASONS = Object.freeze({
  joining_video: 'All shots are saved. The final video is being joined and checked.',
  publish_failed: 'The shots are saved, but the final video could not be joined and checked. The administrator needs to look at it.',
  shot_failed: 'Fal could not make one of the shots, so the rest were not sent.',
  price_changed: 'Fal’s price rose above the approved maximum, so no more shots were sent.',
  send_lost: 'One shot’s request was lost on the way to Fal, so the rest were not sent.',
  clip_unavailable: 'Fal finished a shot, but its clip could not be collected, so the rest were not sent.',
  cutoff_passed: 'The time limit for sending shots passed before every shot was sent.',
  needs_review: 'Fal’s records for this shot do not agree. The administrator needs to look at it.',
  saving_clip: 'The shot is finished. Its clip is being checked and saved.',
  provider_rendering: 'Fal is rendering this shot.',
  waiting_for_billing: 'Fal finished this shot. Waiting for its bill before the next shot.',
  send_unconfirmed: 'Fal’s answer for this shot was lost. It will not be sent again. Waiting for Fal’s records; if Fal never received it, this can take about a day.',
  sending: 'This shot is being sent to Fal.',
  stopped_by_administrator: 'The administrator has stopped new work. This continues after a Resume.',
  activation_expired: 'The render key’s approval has ended. The administrator needs to renew it.',
  waiting_for_ledger_data: 'Waiting for a fresh balance and price reading.',
  waiting_to_send: 'Waiting for the next scheduled run, usually within five minutes.',
})

export const READINESS = Object.freeze({
  ledger_not_set_up: 'The spending ledger is not set up yet.',
  stopped_by_administrator: 'The administrator has stopped new work.',
  activation_missing: 'No render key is approved.',
  activation_expired: 'The render key’s approval has ended.',
  waiting_for_ledger_data: 'Waiting for a fresh balance and price reading. This usually takes a minute or two.',
  build_unconfirmed: 'An earlier build was sent and is still being checked. This is decided within about 15 minutes.',
  another_build_open: 'Another build is still open. The next one can start when it has finished and its costs are settled.',
})

export const SHOT_WORDS = Object.freeze({
  saved: 'Saved', rendered: 'Rendered', never_received: 'Never reached Fal', failed: 'Failed', not_sent: 'Not sent',
  price_changed: 'Price changed', rendering: 'Rendering', unconfirmed: 'Unconfirmed', sending: 'Sending', waiting: 'Waiting',
})

const has = (table, key) => typeof key === 'string' && Object.hasOwn(table, key)
const time = (v, none = true) => (none && v === null) || (typeof v === 'string' && TIME.test(v) && Number.isFinite(Date.parse(v)))
const nano = (v, none = false) => (none && v === null) || (typeof v === 'string' && NANO.test(v))
const keys = (v, names) => v !== null && typeof v === 'object' && !Array.isArray(v) &&
  Object.keys(v).sort().join() === [...names].sort().join()
/** Whole cents, rounded up: never shows less than the ledger holds or charged. */
export const cents = value => Number((BigInt(value) + 9999999n) / 10000000n)

function refuse() { throw new Error('The build status could not be verified.') }

/** The finished video's places in order: `shot` numbers this build's own shots 1..n; null is a reused clip. */
export function filmValid(film, shots) {
  return Array.isArray(film) && film.length >= shots && film.length <= 256 &&
    film.every(p => keys(p, ['duration_s', 'shot']) && Number.isInteger(p.duration_s) && p.duration_s >= 1 && p.duration_s <= 60 &&
      (p.shot === null || Number.isInteger(p.shot))) &&
    film.filter(p => p.shot !== null).every((p, i) => p.shot === i + 1) && film.filter(p => p.shot !== null).length === shots
}
/** Where this build's own shot number `shot` sits in the finished video. */
export const placeOf = (film, shot) => film.findIndex(p => p.shot === shot) + 1

export function readBuildStatus(v, projectId, quoteId) {
  if (!keys(v, ['quote_id', 'project_id', 'as_of', 'phase', 'reason', 'shot', 'shots', 'shot_count', 'max_charge_nano',
    'charged_nano', 'held_nano', 'approved_at', 'closed_at', 'cutoff', 'settling', 'stopped', 'film']) ||
      v.project_id !== projectId || v.quote_id !== quoteId || !has(PHASES, v.phase) ||
      !(v.reason === null || has(REASONS, v.reason)) || !time(v.as_of, false) ||
      !time(v.approved_at) || !time(v.closed_at) || !time(v.cutoff) ||
      !nano(v.max_charge_nano, true) || !nano(v.charged_nano, true) || !nano(v.held_nano, true) ||
      typeof v.settling !== 'boolean' || typeof v.stopped !== 'boolean' ||
      !Number.isInteger(v.shot_count) || v.shot_count < 1 || v.shot_count > 256 ||
      !filmValid(v.film, v.shot_count) ||
      !(v.shot === null || (Number.isInteger(v.shot) && v.shot >= 1 && v.shot <= v.shot_count)) ||
      !Array.isArray(v.shots) || (v.shots.length !== 0 && v.shots.length !== v.shot_count) ||
      !v.shots.every((s, i) => keys(s, ['position', 'duration_s', 'state', 'charged_nano', 'held_nano']) &&
        s.position === i + 1 && Number.isInteger(s.duration_s) && has(SHOT_WORDS, s.state) &&
        nano(s.charged_nano) && nano(s.held_nano))) refuse()
  const money = x => x === null ? null : cents(x)
  return { id: quoteId, phase: v.phase, reason: v.reason, shot: v.shot, shotCount: v.shot_count,
    maxCents: money(v.max_charge_nano), chargedCents: money(v.charged_nano), heldCents: money(v.held_nano),
    approvedAt: v.approved_at, closedAt: v.closed_at, cutoff: v.cutoff, settling: v.settling, stopped: v.stopped,
    film: v.film.map(p => ({ seconds: p.duration_s, shot: p.shot })),
    shots: v.shots.map(s => ({ position: s.position, seconds: s.duration_s, state: s.state,
      chargedCents: cents(s.charged_nano), heldCents: cents(s.held_nano) })) }
}

// The ledger's own account summary. Every figure is its figure: nothing is worked out here. What is there rounds
// down; what is taken off rounds up (``cents``).
const ACCOUNT_NANOS = ['baseline_nano', 'lowest_nano', 'posted_nano', 'posted_since_nano', 'held_nano', 'unmatched_nano',
  'reserve_nano', 'unconfirmed_nano']
const ACCOUNT_OR_NULL = ['balance_nano', 'checkpoint_nano', 'billed_nano', 'quote_max_nano', 'quote_short_nano', 'quote_deposit_nano']
const ACCOUNT_BOOLS = ['baseline_set', 'ready', 'deposit_ready', 'plan_open', 'admission_stopped', 'dispatch_stopped']
const ACCOUNT_INTS = ['collector_epoch', 'collector_generation', 'open_conflicts', 'open_bill_anomalies']
const ACCOUNT_KEYS = [...ACCOUNT_NANOS, ...ACCOUNT_OR_NULL, ...ACCOUNT_BOOLS, ...ACCOUNT_INTS, 'as_of', 'evidence',
  'observed_at', 'checkpoint_at', 'capacity_nano', 'limited_by', 'quote_id', 'quote_reason']
export const SHORT_REASONS = Object.freeze(['insufficient_capacity', 'deposit_unconfirmed', 'funding_limit_reached'])
const down = x => Number((x => x < 0n && x % 10000000n !== 0n ? x / 10000000n - 1n : x / 10000000n)(BigInt(x)))

/** Dollars as typed, in cents; null when it is not a plain amount of at least $1. */
export function depositCents(text) {
  const m = /^\s*\$?\s*(\d{1,5})(?:\.(\d{1,2}))?\s*$/.exec(String(text))
  const amount = m ? Number(m[1]) * 100 + Number((m[2] ?? '').padEnd(2, '0')) : 0
  return amount >= 100 ? amount : null
}
export const depositNano = amount => amount * 10000000
/** The ledger's own terms for exactly this deposit, or an error. Shown before the owner confirms. */
export function readDeposit(values, amount) {
  if (!keys(values, ['balanceNano', 'billedNano', 'countedNano', 'depositNano', 'epoch', 'evidenceDigest', 'lowestNano', 'obsGen', 'postedNano']) ||
      !['balanceNano', 'countedNano', 'depositNano'].every(k => nano(values[k])) ||
      values.depositNano !== String(depositNano(amount)) || !Number.isInteger(values.obsGen) || values.obsGen < 1) {
    throw new Error('The ledger’s answer did not match this deposit. Nothing was recorded.')
  }
  return { depositCents: amount, balanceCents: down(values.balanceNano), countedCents: down(values.countedNano), reading: values.obsGen }
}

export const LIMITED_BY = Object.freeze({
  funding: 'the money counted so far (your deposits, less finished shots at list price)',
  balance: 'the lowest balance Fal has shown since your last confirmed deposit' })
/** Which limit is too low for the shown quote, and by how much; '' when it fits. */
export function shortText(account) {
  const usd = amount => new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' }).format(amount / 100)
  return !account?.quote?.reason ? '' : `It is short by ${usd(account.quote.shortCents)}. The limit is ${LIMITED_BY[account.limitedBy]}.` +
    (account.quote.depositCents === null ? '' : ` Adding ${usd(account.quote.depositCents)} or more at Fal, and confirming it here, makes it fit.`)
}

export function readAccount(a) {
  if (a === null) return null
  if (!keys(a, ACCOUNT_KEYS) || !ACCOUNT_NANOS.every(k => nano(a[k])) || !ACCOUNT_OR_NULL.every(k => nano(a[k], true)) ||
      typeof a.capacity_nano !== 'string' || !/^-?[0-9]{1,24}$/.test(a.capacity_nano) ||
      !ACCOUNT_BOOLS.every(k => typeof a[k] === 'boolean') || !ACCOUNT_INTS.every(k => Number.isInteger(a[k]) && a[k] >= 0) ||
      !['fresh', 'stale', 'unavailable'].includes(a.evidence) ||
      !['funding', 'balance'].includes(a.limited_by) || !time(a.as_of, false) || !time(a.observed_at) || !time(a.checkpoint_at) ||
      (a.balance_nano === null) !== (a.observed_at === null) || (a.balance_nano === null) !== (a.evidence === 'unavailable') ||
      !(a.quote_reason === null || SHORT_REASONS.includes(a.quote_reason)) ||
      (a.quote_deposit_nano !== null && a.quote_reason === null) ||
      !(a.quote_id === null ? a.quote_max_nano === null && a.quote_short_nano === null
        : typeof a.quote_id === 'string' && ID.test(a.quote_id) && nano(a.quote_max_nano) && nano(a.quote_short_nano))) refuse()
  const left = x => x === null ? null : down(x)
  return { asOf: a.as_of, evidence: a.evidence, observedAt: a.observed_at, balanceCents: left(a.balance_nano),
    baselineCents: down(a.baseline_nano), checkpointCents: left(a.checkpoint_nano), checkpointAt: a.checkpoint_at,
    lowestCents: down(a.lowest_nano), postedCents: cents(a.posted_nano), postedSinceCents: cents(a.posted_since_nano),
    billedCents: a.billed_nano === null ? null : cents(a.billed_nano), heldCents: cents(a.held_nano),
    unmatchedCents: cents(a.unmatched_nano), reserveCents: cents(a.reserve_nano), unconfirmedCents: down(a.unconfirmed_nano),
    depositReady: a.deposit_ready, capacityCents: down(a.capacity_nano), limitedBy: a.limited_by,
    planOpen: a.plan_open, admissionStopped: a.admission_stopped, dispatchStopped: a.dispatch_stopped,
    epoch: a.collector_epoch, generation: a.collector_generation, conflicts: a.open_conflicts, anomalies: a.open_bill_anomalies,
    quote: a.quote_id === null ? null : { id: a.quote_id, maxCents: cents(a.quote_max_nano), shortCents: cents(a.quote_short_nano),
      depositCents: a.quote_deposit_nano === null ? null : cents(a.quote_deposit_nano),
      reason: a.quote_reason } }
}

export function readBuildList(v, projectId) {
  const r = v?.readiness
  v = v && typeof v === 'object' ? { account: null, ...v } : v              // an older service has no account summary
  if (!keys(v, ['project_id', 'as_of', 'readiness', 'builds', 'account']) || v.project_id !== projectId || !time(v.as_of, false) ||
      !keys(r, ['state', 'reasons', 'available_nano']) || !['ready', 'waiting', 'blocked'].includes(r.state) ||
      !Array.isArray(r.reasons) || !r.reasons.every(x => has(READINESS, x)) || (r.state === 'ready') !== (r.reasons.length === 0) ||
      !(r.available_nano === null || (typeof r.available_nano === 'string' && /^-?[0-9]{1,24}$/.test(r.available_nano))) ||
      !Array.isArray(v.builds) || v.builds.length > 50 ||
      !v.builds.every(b => keys(b, ['quote_id', 'phase', 'reason', 'approved_at', 'closed_at', 'opened_at', 'max_charge_nano']) &&
        typeof b.quote_id === 'string' && ID.test(b.quote_id) && has(PHASES, b.phase) &&
        (b.reason === null || has(REASONS, b.reason)) && time(b.approved_at) && time(b.closed_at) && time(b.opened_at) &&
        nano(b.max_charge_nano, undecided(b.phase) || b.phase === 'not_approved'))) refuse()
  return { readiness: { state: r.state, reasons: [...r.reasons] },
    account: readAccount(v.account),
    builds: v.builds.map(b => ({ id: b.quote_id, phase: b.phase, reason: b.reason, approvedAt: b.approved_at ?? b.opened_at,
      closedAt: b.closed_at, maxCents: b.max_charge_nano === null ? null : cents(b.max_charge_nano) })) }
}

export function readinessText(readiness) {
  return readiness.reasons.map(r => READINESS[r]).join(' ')
}

// ---------------------------------------------------------------- the build this browser sent
// Only a hint, for the moments before the request reaches the server. The server records every Build before it
// is approved, so any browser finds it in the list.
const key = projectId => 'studio.longVideoBuild.' + projectId
export function rememberBuild(storage, projectId, quoteId) {
  try { storage().setItem(key(projectId), quoteId) } catch { /* the server's list still shows it once approved */ }
}
export function rememberedBuild(storage, projectId) {
  try {
    const id = storage().getItem(key(projectId))
    return typeof id === 'string' && ID.test(id) ? id : null
  } catch { return null }
}
export function forgetBuild(storage, projectId) {
  try { storage().removeItem(key(projectId)) } catch { /* harmless */ }
}

// ---------------------------------------------------------------- reading again, by itself
const WAKING = new Set([0, 502, 503, 504])
export const WAKE_WAITS_MS = Object.freeze([2000, 4000, 8000, 15000, 30000])
export const ACTIVE_WAIT_MS = 15000
export const IDLE_WAIT_MS = 60000
const OPEN = new Set(['unconfirmed', 'rendering', 'finishing'])

export function isWaking(cause) {
  // no answer, a gateway time-out or a starting service; anything the server decided is not
  return Number.isInteger(cause?.status) && WAKING.has(cause.status)
}

/** Read the list, then the build being followed, again and again until closed. One read at a time.
 *  Publishes { readiness, builds, build, followed, lastRead, problem, reading }. */
export function createBuildWatch({ list, status, publish, now = () => Date.now(),
  setTimer = (fn, ms) => setTimeout(fn, ms), clearTimer = id => clearTimeout(id), visible = () => true }) {
  let view = { readiness: null, account: null, builds: [], build: null, followed: null, lastRead: null, problem: '', reading: false }
  let closed = false
  let chosen = null            // the owner's own choice
  let tracked = null           // approval sent from here, not yet decided
  let timer = null
  let task = null
  let failures = 0

  const emit = change => { view = { ...view, ...change }; if (!closed) publish(view) }
  const plan = ms => {
    clearTimer(timer)
    timer = closed ? null : setTimer(() => { timer = null; void read() }, ms)
  }

  async function read() {
    if (closed) return
    if (!visible()) { plan(ACTIVE_WAIT_MS); return }
    task?.abort()
    const mine = task = new AbortController()
    const current = () => !closed && task === mine
    emit({ reading: true })
    try {
      const got = await list(mine.signal)
      if (!current()) return
      const followed = tracked ?? chosen ?? got.builds.find(b => OPEN.has(b.phase))?.id ??
        got.builds.find(b => b.phase !== 'prepared')?.id ?? null
      const build = followed ? await status(followed, mine.signal) : null
      if (!current()) return
      failures = 0
      if (tracked && build && !undecided(build.phase)) {       // the server's record has decided
        if (build.phase !== 'not_approved') chosen = tracked
        tracked = null
      }
      emit({ ...got, build, followed, lastRead: now(), problem: '', reading: false })
      const busy = tracked || (build && (OPEN.has(build.phase) || build.settling)) || got.readiness.state === 'waiting' ||
        (got.account && got.account.unconfirmedCents > 0 && !got.account.depositReady)
      plan(busy ? ACTIVE_WAIT_MS : IDLE_WAIT_MS)
    } catch (cause) {
      if (!current()) return
      if (isWaking(cause)) {
        const wait = WAKE_WAITS_MS[Math.min(failures, WAKE_WAITS_MS.length - 1)]
        failures += 1
        emit({ reading: false, problem: 'Studio’s service is starting or cannot be reached. Trying again by itself. Your build keeps going.' })
        plan(wait)
      } else {
        emit({ reading: false, problem: cause?.status === 401 ? 'Sign in again to see your builds. They keep going.'
          : cause?.status === 403 ? 'Only the project owner can see these builds.'
            : 'The build status could not be read. Your build keeps going.' })
        plan(IDLE_WAIT_MS)
      }
    } finally {
      if (task === mine) task = null
    }
  }

  return {
    refresh() { if (!closed) { clearTimer(timer); void read() } },
    choose(id) { if (!closed && ID.test(id)) { chosen = id; emit({ build: null, followed: id }); this.refresh() } },
    /** An approval was sent from here: follow it until the server says what became of it. */
    track(id) { if (!closed && ID.test(id)) { tracked = id; emit({ build: null, followed: id }); this.refresh() } },
    close() { closed = true; clearTimer(timer); task?.abort(); task = null },
  }
}

/** Repeat a read while the service is starting or its data is on the way; give up at ``until``. */
export async function readWhenReady(read, { signal, until, waitFor = () => false, onWait = () => {},
  now = () => Date.now(), sleep = ms => new Promise(resolve => setTimeout(resolve, ms)) }) {
  for (let i = 0; ; i += 1) {
    try {
      return await read()
    } catch (cause) {
      const wait = WAKE_WAITS_MS[Math.min(i, WAKE_WAITS_MS.length - 1)]
      if (signal?.aborted || !(isWaking(cause) || waitFor(cause)) || now() + wait >= until) throw cause
      onWait(cause)
      await sleep(wait)
      if (signal?.aborted) throw cause
    }
  }
}
