// R242: every approved piece of work has one lasting ID, from before its approval to its last bill. Read strictly; nothing
// is worked out here. A render's ID is its quote's, a version's ID is its own: the same as in every log and receipt.
import { cents } from './longVideoBuild.mjs'
import { MONEY_WORDS } from './moneyApart.mjs'

export const WORK_KINDS = Object.freeze({
  render: 'Video', film: 'Logo', stills: 'Pictures for a preview', voice: 'Voice-over', words: 'Translation or description', one: 'One file with all languages', check: 'Content check',
})
export const WORK_STATES = Object.freeze({ open: 'Open', done: 'Done', stopped: 'Stopped', failed: 'Did not finish' })
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/
/** What a person reads. The whole ID is in the details; both are found in a log by searching for these letters. */
export const shortId = id => id.slice(0, 8)

const has = (table, k) => typeof k === 'string' && Object.hasOwn(table, k)
const keys = (v, names) => v !== null && typeof v === 'object' && !Array.isArray(v) && Object.keys(v).sort().join() === [...names].sort().join()
const nano = v => typeof v === 'string' && /^[0-9]{1,24}$/.test(v)
const time = (v, none = false) => (none && v === null) || (typeof v === 'string' && Number.isFinite(Date.parse(v)))
const count = v => Number.isInteger(v) && v >= 0
const ROW = ['work_id', 'kind', 'video_id', 'state', 'approved_at', 'ended_at', 'max_nano'], MONEY = ['held_nano', 'booked_nano', 'billed_nano']
const need = ok => { if (!ok) throw new Error('The jobs could not be verified.') }

function row(w) {
  need(UUID.test(w.work_id) && UUID.test(w.video_id) && has(WORK_KINDS, w.kind) && has(WORK_STATES, w.state) && time(w.approved_at) && time(w.ended_at, true) && nano(w.max_nano))
  return { id: w.work_id, kind: w.kind, video: w.video_id, state: w.state, approvedAt: w.approved_at, endedAt: w.ended_at, maxCents: cents(w.max_nano) }
}

export function readWork(v, projectId) {
  need(keys(v, ['project_id', 'as_of', 'work', 'complete']) && typeof v.complete === 'boolean' && v.project_id === projectId && time(v.as_of) && Array.isArray(v.work) && v.work.length <= 200)
  return { complete: v.complete, work: v.work.map(w => { need(keys(w, ROW)); return row(w) }) }
}

export function readOneWork(v, projectId, workId) {
  need(keys(v, ['project_id', 'as_of', 'plan', 'tries', 'results', 'steps', 'once', 'counted', 'calls', ...ROW, ...MONEY]) && v.project_id === projectId && v.work_id === workId && time(v.as_of)
    && typeof v.plan === 'string' && /^[0-9a-f]{64}$/.test(v.plan) && count(v.tries) && [0, 1].includes(v.results) && ['none', 'once', 'more', 'unknown'].includes(v.once) && v.counted === (v.kind === 'render' ? 'sendings' : 'runs') && (v.calls === null ? v.kind !== 'render' : count(v.calls))
    && nano(v.held_nano) && nano(v.booked_nano) && (v.kind === 'render' ? nano(v.billed_nano) : v.billed_nano === null) && Array.isArray(v.steps) && v.steps.length <= 256
    && v.steps.every((s, i) => keys(s, ['position', 'tries', 'sendings', 'requests', 'state', ...MONEY]) && s.position === i + 1 && count(s.tries) && count(s.sendings)
      && has(MONEY_WORDS, s.state) && MONEY.every(k => nano(s[k])) && Array.isArray(s.requests) && s.requests.every(r => typeof r === 'string' && /^[A-Za-z0-9_-]{6}$/.test(r))))
  const money = s => ({ heldCents: cents(s.held_nano), bookedCents: cents(s.booked_nano), billedCents: s.billed_nano === null ? null : cents(s.billed_nano) })
  return { ...row(v), plan: v.plan, tries: v.tries, results: v.results, once: v.once, calls: v.calls, ...money(v),
    steps: v.steps.map(s => ({ position: s.position, tries: s.tries, sendings: s.sendings, requests: s.requests, state: s.state, ...money(s) })) }
}

/** What may be said about doing it only once. Said only from what was read. */
export function onceText(w) {
  if (w.kind === 'render' && w.once === 'unknown') return 'The records do not show how often each shot was sent. Look at it before you build again.'
  if (w.kind === 'render' && w.once === 'more') return 'A shot has more than one sending or request. Look at it before you build again.'
  if (w.kind === 'render' && w.once === 'none') return 'Nothing was sent to Fal.'
  if (w.kind === 'render') return w.results ? 'Each shot was sent to Fal once, and there is one finished video.' : 'No shot was sent to Fal more than once.'
  if (!w.tries) return 'Our job has not been started for it yet.'
  return `Our job was started ${w.tries > 1 ? `${w.tries} times, and each start counts` : 'once'}. ${w.results ? 'There is one result.' : 'There is no result yet.'} How often it asked Azure is not known here.`
}
