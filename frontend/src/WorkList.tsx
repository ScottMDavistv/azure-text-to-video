import { useContext, useEffect, useState } from 'react'
import { MONEY_WORDS } from './moneyApart.mjs'
import { WorkReading } from './moneyReading'
import { onceText, shortId, WORK_KINDS, WORK_STATES, type AllWork, type OneWork } from './workIds.mjs'
import './LongVideoShotMoney.css'

// R242: all approved work with its one lasting ID, and what lies behind one of them. Display only; it is read when it is opened.
const usd = (amount: number | null) => amount === null ? 'Not known for one job' : new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' }).format(amount / 100)
const when = (value: string) => new Date(value).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })

export function WorkList({ lastRead }: { lastRead: number | null }) {
  const api = useContext(WorkReading)
  const [open, setOpen] = useState(false)
  const [work, setWork] = useState<AllWork | null>(null)
  const [chosen, setChosen] = useState<string | null>(null)
  const [one, setOne] = useState<OneWork | null>(null)
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    if (!api || !open) return
    const reading = new AbortController()
    Promise.all([api.list(reading.signal), chosen ? api.one(chosen, reading.signal) : null]).then(([all, behind]) => {
      if (!reading.signal.aborted) { setWork(all); setOne(behind); setFailed(false) }
    }, () => { if (!reading.signal.aborted) setFailed(true) })
    return () => reading.abort()
  }, [api, open, chosen, lastRead])
  if (!api) return null
  const shown = one?.id === chosen ? one : null
  return <details className="shot-money" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>All approved jobs</summary>
    <p className="muted">Each approved job keeps one ID for good. The same ID is in our logs, receipts and costs.</p>
    {failed && <p role="status">The jobs could not be read just now. They refresh by themselves.</p>}
    {!failed && !work && <p role="status">Reading…</p>}
    {work && !work.work.length && <p>Nothing has been approved yet.</p>}
    {!!work?.work.length && <table><thead><tr><th scope="col">Job</th><th scope="col">What</th><th scope="col">Approved</th><th scope="col">At most</th><th scope="col">State</th></tr></thead>
      <tbody>{work.work.map(w => <tr key={w.id}><th scope="row"><button type="button" className="secondary" aria-pressed={chosen === w.id} onClick={() => setChosen(chosen === w.id ? null : w.id)}>{shortId(w.id)}</button></th>
        <td>{WORK_KINDS[w.kind]}{w.kind !== 'render' && <span className="muted"> for {shortId(w.video)}</span>}</td><td data-label="Approved: ">{when(w.approvedAt)}</td><td data-label="At most: ">{usd(w.maxCents)}</td><td>{WORK_STATES[w.state]}</td></tr>)}</tbody></table>}
    {work && !work.complete && <p className="muted">These are the newest jobs. Older ones are not listed here.</p>}
    {chosen && !shown && !failed && <p role="status">Reading job {shortId(chosen)}…</p>}
    {shown && <section aria-labelledby="one-work-heading"><h4 id="one-work-heading">Job {shortId(shown.id)}</h4>
      <p>{onceText(shown)}</p>
      <dl className="long-video-money"><div><dt>Whole ID</dt><dd><code>{shown.id}</code></dd></div>
        <div><dt>Held</dt><dd>{usd(shown.heldCents)}</dd></div><div><dt>Booked</dt><dd>{usd(shown.bookedCents)}</dd></div>
        <div><dt>{shown.kind === 'render' ? 'Billed by Fal' : 'Billed by Azure'}</dt><dd>{usd(shown.billedCents)}</dd></div></dl>
      {shown.steps.length > 0 && <table><thead><tr><th scope="col">Shot</th><th scope="col">Sent to Fal</th><th scope="col">Fal’s request ends in</th><th scope="col">Billed by Fal</th><th scope="col">State</th></tr></thead>
        <tbody>{shown.steps.map(s => <tr key={s.position}><th scope="row">New shot {s.position}</th><td data-label="Sent to Fal: ">{s.sendings === 1 ? 'Once' : s.sendings === 0 ? 'No' : `${s.sendings} times`}</td>
          <td data-label="Fal’s request ends in: ">{s.requests.length ? s.requests.join(', ') : 'None yet'}</td><td data-label="Billed by Fal: ">{usd(s.billedCents)}</td><td>{MONEY_WORDS[s.state]}</td></tr>)}</tbody></table>}
    </section>}
  </details>
}
