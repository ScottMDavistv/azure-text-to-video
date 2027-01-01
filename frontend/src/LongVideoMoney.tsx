import type { AccountSummary, Build } from './longVideoBuild.mjs'
import { LongVideoShotMoney } from './LongVideoShotMoney'
import { WorkList } from './WorkList'

// The spending ledger's own summary, refreshed with the build list. Display only: every figure comes from the
// ledger; nothing is worked out here. 5.5 (R188): held, booked and billed are never mixed in one figure.
const usd = (amount: number) => new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' }).format(amount / 100)
const at = (value: string | null) => value ? new Date(value).toLocaleTimeString() : 'never'

export function LongVideoMoney({ account, lastRead, build = null }: { account: AccountSummary | null; lastRead: number | null; build?: Build | null }) {
  const shots = build && <LongVideoShotMoney build={build} lastRead={lastRead} />
  if (!account) return lastRead === null ? null : <><p role="status">Spending details are not available right now. They refresh by themselves.</p>{shots}<WorkList lastRead={lastRead} /></>
  const rows: [string, string][] = [
    ['Fal balance', account.balanceCents === null ? 'Unavailable' : usd(account.balanceCents)],
    ['Held for open work', usd(account.heldCents)],
    ['New bills from Fal', usd(account.recentCents)],
    ['Bills not matched to a shot yet', usd(account.unmatchedCents)],
    ['Always kept back', usd(account.reserveCents)],
    ['Can be used for a new video', usd(account.capacityCents)],
  ]
  const more: [string, string][] = [
    ['Open video', account.planOpen ? 'Yes' : 'No'],
    ['New videos', account.admissionStopped ? 'Stopped' : 'Allowed'],
    ['Sending to Fal', account.dispatchStopped ? 'Stopped' : 'Allowed'],
    ['Billing reader', `run ${account.generation}, period ${account.epoch}`],
    ['Conflicts and bills to review', String(account.conflicts + account.anomalies)],
    ['History: balance when the ledger started', usd(account.baselineCents)],
    ['History: lowest balance since then', usd(account.lowestCents)],
    ['History: billed by Fal', account.billedCents === null ? 'Needs review' : usd(account.billedCents)],
    ['History: booked by our ledger', usd(account.postedCents)],
  ]
  return <section className="long-video-account" aria-labelledby="long-video-account-heading">
    <h3 id="long-video-account-heading">Money available</h3>
    {account.evidence !== 'fresh' && <p role="status">{account.evidence === 'stale'
      ? `Out of date: Fal’s balance was last read at ${at(account.observedAt)}. Nothing new can be built until it is read again.`
      : 'Fal’s balance has not been read yet. Nothing new can be built until it is.'}</p>}
    <dl className="long-video-money">{rows.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>
    {account.balanceCents !== null && account.countedCents < account.balanceCents && <p role="status">Fal’s balance went up. The higher amount counts after the next reading, in a minute or two.</p>}
    <p className="muted">New bills are taken off for ten minutes, because Fal’s balance may not include them yet.</p>
    <details><summary>Spending details</summary>
      <dl>{more.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>
      <p className="muted">Booked is what our ledger counts as spent: a finished shot counts with its approved maximum, also when Fal billed less. So booked and billed differ, and they are never added together.</p></details>
    {shots}
    <WorkList lastRead={lastRead} />
    <p className="muted">Balance read {at(account.observedAt)}. Updated {at(account.asOf)}. It updates by itself.</p>
  </section>
}
