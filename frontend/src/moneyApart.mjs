// R188, R168.08: held, booked and billed of one video, read strictly and never mixed. Nothing is worked out here.
//   held    set aside for a shot that is not settled; nothing was spent with it
//   booked  what the ledger counts as spent: a settled shot with its approved maximum, also when Fal billed less
//   billed  what Fal's own records say; part of the booked amount, never added to it
import { cents } from './longVideoBuild.mjs'

export const MONEY_WORDS = Object.freeze({
  held: 'Held, not sent yet', pending: 'Sent. Fal’s bill is not complete yet', settled: 'Settled with Fal’s bill',
  booked: 'Booked with its approved maximum. Not settled with a bill', none: 'Nothing spent', review: 'Being checked: the records do not agree',
})
const AMOUNTS = ['held_nano', 'booked_nano', 'billed_nano']
const nano = v => typeof v === 'string' && /^[0-9]{1,24}$/.test(v)
const keys = (v, names) => v !== null && typeof v === 'object' && !Array.isArray(v) && Object.keys(v).sort().join() === [...names].sort().join()

export function readMoneyApart(v, projectId, quoteId) {
  if (!keys(v, ['quote_id', 'project_id', 'as_of', 'max_nano', 'shots', ...AMOUNTS]) || v.project_id !== projectId || v.quote_id !== quoteId ||
      typeof v.as_of !== 'string' || !Number.isFinite(Date.parse(v.as_of)) || ![v.max_nano, ...AMOUNTS.map(k => v[k])].every(nano) ||
      !Array.isArray(v.shots) || v.shots.length < 1 || v.shots.length > 256 ||
      !v.shots.every((s, i) => keys(s, ['position', 'state', ...AMOUNTS]) && s.position === i + 1 && Object.hasOwn(MONEY_WORDS, s.state) && AMOUNTS.every(k => nano(s[k]))) ||
      AMOUNTS.some(k => v.shots.reduce((sum, s) => sum + BigInt(s[k]), 0n) !== BigInt(v[k]))) throw new Error('The amounts could not be verified.')
  const row = s => ({ heldCents: cents(s.held_nano), bookedCents: cents(s.booked_nano), billedCents: cents(s.billed_nano) })
  return { id: quoteId, asOf: v.as_of, maxCents: cents(v.max_nano), ...row(v), shots: v.shots.map(s => ({ position: s.position, state: s.state, ...row(s) })) }
}

/** What may be said about the whole video. "Settled" only when no shot is open and none is in question. */
export function moneyText(money) {
  const any = (...states) => money.shots.some(s => states.includes(s.state))
  if (any('review')) return 'Fal’s records for a shot do not agree yet, so these amounts can still change.'
  if (any('pending')) return 'Fal’s bills are not complete yet. Until they are, the rest stays held.'
  if (any('held')) return 'Shots that are not sent yet are held, not spent.'
  return any('booked') ? 'Nothing is held. A shot that was not settled with Fal’s bill stays booked with its approved maximum.' : 'Settled. Nothing is held.'
}
