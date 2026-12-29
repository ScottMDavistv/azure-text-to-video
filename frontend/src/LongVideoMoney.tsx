import { LIMITED_BY, type AccountSummary } from './longVideoBuild.mjs'

// The spending ledger's own summary, refreshed with the build list. Display only: every figure and the reason a
// plan does not fit come from the ledger; nothing is worked out here.
const usd = (amount: number) => new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' }).format(amount / 100)
const at = (value: string | null) => value ? new Date(value).toLocaleTimeString() : 'never'
export function LongVideoMoney({ account, lastRead }: { account: AccountSummary | null; lastRead: number | null }) {
  if (!account) return lastRead === null ? null : <p role="status">Spending details are not available right now. They refresh by themselves.</p>
  const rows: [string, string][] = [
    ['Fal balance', account.balanceCents === null ? 'Unavailable' : usd(account.balanceCents)],
    ['Can be used for a new video', usd(account.capacityCents)],
    ['Held for open work', usd(account.heldCents)],
    ['Always kept back', usd(account.reserveCents)],
  ]
  const more: [string, string][] = [
    ['Starting balance', usd(account.baselineCents)],
    ['Last deposit check', account.checkpointCents === null ? 'None yet' : `${usd(account.checkpointCents)} at ${new Date(account.checkpointAt ?? '').toLocaleString()}`],
    ['Lowest balance since then', usd(account.lowestCents)],
    ['Counted by the ledger, at list price', `${usd(account.postedCents)} in all, ${usd(account.postedSinceCents)} since the last deposit check`],
    ['Charged by Fal', account.billedCents === null ? 'Needs review' : usd(account.billedCents)],
    ['Charges not matched yet', usd(account.unmatchedCents)],
    ['Limited by', LIMITED_BY[account.limitedBy]],
    ['Open video', account.planOpen ? 'Yes' : 'No'],
    ['New videos', account.admissionStopped ? 'Stopped' : 'Allowed'],
    ['Sending to Fal', account.dispatchStopped ? 'Stopped' : 'Allowed'],
    ['Billing reader', `run ${account.generation}, period ${account.epoch}`],
    ['Conflicts and bills to review', String(account.conflicts + account.anomalies)],
  ]
  return <section className="long-video-account" aria-labelledby="long-video-account-heading">
    <h3 id="long-video-account-heading">Money available</h3>
    {account.evidence !== 'fresh' && <p role="status">{account.evidence === 'stale'
      ? `Out of date: Fal’s balance was last read at ${at(account.observedAt)}. Nothing new can be built until it is read again.`
      : 'Fal’s balance has not been read yet.'}</p>}
    <dl className="long-video-money">{rows.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>
    {account.newMoney !== 'none' && <p role="status">{account.newMoney === 'proven'
      ? `${usd(account.newMoneyCents)} of new Fal money is confirmed. The next video that needs it counts it.`
      : `${usd(account.newMoneyCents)} of new Fal money was seen. It is confirmed once the balance stays the same for five minutes and no video is open. An amount equal to the charges of the last 24 hours follows a day later.`}</p>}
    <details><summary>Spending details</summary>
      <dl>{more.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl></details>
    <p className="muted">Balance read {at(account.observedAt)}. Updated {at(account.asOf)}. It updates by itself.</p>
  </section>
}
