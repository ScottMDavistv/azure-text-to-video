import { useEffect, useRef, useState } from 'react'
import { depositCents, depositNano, LIMITED_BY, readDeposit, type AccountSummary, type DepositTerms } from './longVideoBuild.mjs'
import { OwnerSignInError, VideoApiError, type SetupPreview, type SetupResult } from './secureJourney.mjs'

// The spending ledger's own summary, refreshed with the build list. Display only: every figure and the reason a
// plan does not fit come from the ledger; nothing is worked out here.
const usd = (amount: number) => new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' }).format(amount / 100)
const at = (value: string | null) => value ? new Date(value).toLocaleTimeString() : 'never'

export type DepositApi = {
  check: (nano: number, signal: AbortSignal) => Promise<SetupPreview>
  confirm: (nano: number, reading: number, shown: SetupPreview, signal: AbortSignal) => Promise<SetupResult>
}
const DEPOSIT_REASONS: Record<string, string> = {
  deposit_mismatch: 'Fal’s balance does not show exactly this deposit. Enter everything you added since your last confirmed deposit. If you have just added it, or a video has just finished, try again in a few minutes.',
  deposit_unproven: 'The ledger cannot check it yet. No video may be open, every charge must be matched, and Fal’s balance must stay the same for five minutes. Try again in a few minutes.',
  deposit_too_small: 'A deposit must be at least $1.00.',
  confirm_mismatch: 'Fal’s balance or charges changed since you checked. Check the deposit again.',
  owner_required: 'Only an owner of the spending ledger can confirm a deposit.',
  owner_token_stale: 'Your sign-in for this step expired. Select Confirm deposit again.',
  owner_token_used: 'That sign-in was already used. Select Confirm deposit again.',
}
const AGAIN = ['owner_token_stale', 'owner_token_used']

/** One confirmation for each deposit: the amount, what the ledger found at Fal, then the owner's sign-in. */
function ConfirmDeposit({ api, account, onConfirmed }: { api: DepositApi; account: AccountSummary; onConfirmed: () => void }) {
  const [text, setText] = useState('')
  const [shown, setShown] = useState<{ terms: DepositTerms; preview: SetupPreview } | null>(null)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const task = useRef<AbortController | null>(null)
  useEffect(() => () => task.current?.abort(), [])
  const amount = depositCents(text)

  async function step(work: (signal: AbortSignal) => Promise<void>, failed: (cause: unknown) => string) {
    if (task.current) return
    const mine = task.current = new AbortController()
    setBusy(true)
    setNotice('')
    try { await work(mine.signal) } catch (cause) { if (!mine.signal.aborted) setNotice(failed(cause)) } finally {
      task.current = null
      if (!mine.signal.aborted) setBusy(false)
    }
  }
  const named = (cause: unknown) => cause instanceof VideoApiError && cause.code ? DEPOSIT_REASONS[cause.code] ?? null : null
  const check = () => step(async signal => {
    if (amount === null) return
    const preview = await api.check(depositNano(amount), signal)
    const terms = readDeposit(preview.values, amount)
    if (!signal.aborted) setShown({ terms, preview })
  }, cause => named(cause) ?? 'The deposit could not be checked. Nothing was recorded. Try again.')
  const confirm = () => step(async signal => {
    if (!shown) return
    const done = await api.confirm(depositNano(shown.terms.depositCents), shown.terms.reading, shown.preview, signal)
    if (signal.aborted) return
    if (done.state !== 'committed') {
      setNotice('The answer was lost. Select Confirm deposit again to check it. It cannot count twice.')
      return
    }
    setShown(null)
    setText('')
    setNotice(`Your deposit of ${usd(shown.terms.depositCents)} is confirmed.`)
    onConfirmed()
  }, cause => {
    if (cause instanceof OwnerSignInError) return 'Sign-in did not finish. Nothing was recorded.'
    const code = cause instanceof VideoApiError ? cause.code : undefined
    if (code && !AGAIN.includes(code)) setShown(null)              // a refusal: nothing was recorded, so start with a new check
    return named(cause) ?? (code ? 'The deposit was not confirmed. Nothing was recorded.'
      : 'The answer was lost. Select Confirm deposit again to check it. It cannot count twice.')
  })

  return <><details className="long-video-deposit" open={account.unconfirmedCents > 0}>
    <summary>Confirm a Fal deposit</summary>
    {!shown ? <>
      <p>After you add money at Fal, confirm it here once. Videos then need only Build Video.</p>
      <label htmlFor="long-video-deposit">Amount added at Fal since your last confirmed deposit (US dollars)</label>
      <input id="long-video-deposit" inputMode="decimal" autoComplete="off" value={text} disabled={busy}
        onChange={event => setText(event.target.value)} />
      <div className="actions"><button type="button" className="secondary" disabled={busy || amount === null} onClick={() => void check()}>
        {busy ? 'Checking…' : 'Check deposit'}</button></div>
    </> : <>
      <dl className="long-video-money">
        <div><dt>Your deposit</dt><dd>{usd(shown.terms.depositCents)}</dd></div>
        <div><dt>Fal balance now</dt><dd>{usd(shown.terms.balanceCents)}</dd></div>
        <div><dt>Counted by the ledger from now on</dt><dd>{usd(shown.terms.countedCents)}</dd></div>
      </dl>
      <p>Confirm only if you added this money and Fal’s billing page shows this balance now.</p>
      <div className="actions">
        <button type="button" className="primary" disabled={busy} onClick={() => void confirm()}>{busy ? 'Confirming…' : 'Confirm deposit'}</button>
        <button type="button" className="secondary" disabled={busy} onClick={() => { setShown(null); setNotice('') }}>Change amount</button>
      </div>
    </>}
  </details>
  {notice && <p role="status">{notice}</p>}</>
}

export function LongVideoMoney({ account, lastRead, deposit, onConfirmed }: { account: AccountSummary | null; lastRead: number | null
  deposit?: DepositApi; onConfirmed: () => void }) {
  if (!account) return lastRead === null ? null : <p role="status">Spending details are not available right now. They refresh by themselves.</p>
  const rows: [string, string][] = [
    ['Fal balance', account.balanceCents === null ? 'Unavailable' : usd(account.balanceCents)],
    ['Can be used for a new video', usd(account.capacityCents)],
    ['Held for open work', usd(account.heldCents)],
    ['Always kept back', usd(account.reserveCents)],
  ]
  const more: [string, string][] = [
    ['Starting balance', usd(account.baselineCents)],
    ['Counted at your last confirmed deposit', account.checkpointCents === null ? 'None yet' : `${usd(account.checkpointCents)} at ${new Date(account.checkpointAt ?? '').toLocaleString()}`],
    ['Lowest balance since then', usd(account.lowestCents)],
    ['Counted by the ledger, at list price', `${usd(account.postedCents)} in all, ${usd(account.postedSinceCents)} since your last confirmed deposit`],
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
    {account.unconfirmedCents > 0 && <p role="status">Fal has {usd(account.unconfirmedCents)} more than the ledger has counted. If you added this money, confirm it below.
      {!account.depositReady && ' The ledger can check it once Fal’s balance has stayed the same for five minutes and no video is open.'}</p>}
    {deposit && <ConfirmDeposit api={deposit} account={account} onConfirmed={onConfirmed} />}
    <details><summary>Spending details</summary>
      <dl>{more.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl></details>
    <p className="muted">Balance read {at(account.observedAt)}. Updated {at(account.asOf)}. It updates by itself.</p>
  </section>
}
