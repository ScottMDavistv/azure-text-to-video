import { useEffect, useRef, useState } from 'react'
import type { BuildRow } from './longVideoBuild.mjs'
import { versionProblem } from './filmVersions.mjs'
import type { FilmsApi, LedgerSetupStatus } from './secureJourney.mjs'
import { look, parts, report, stopAll, type Seen } from './studioServices.mjs'

/** 5.4.2: one Stop for everything, one Start, and what is going on. Stop needs one press. Start turns the extras on;
 *  renders are resumed by the ledger's own checked steps, because that lets Fal money be spent again. */
export function StudioServices({ readLedger, stopLedger, films, builds, openSetup, changed }: {
  readLedger: (signal: AbortSignal) => Promise<LedgerSetupStatus>
  stopLedger: (signal: AbortSignal) => Promise<'stopped' | 'stop_pending_confirmation'>
  films?: FilmsApi
  builds: readonly BuildRow[] | null
  openSetup?: () => void
  changed: () => void
}) {
  const [seen, setSeen] = useState<Seen | null>(null)
  const [busy, setBusy] = useState<'stop' | 'start' | 'read' | ''>('read')
  const [notice, setNotice] = useState('')
  const api = useRef({ readLedger, stopLedger, films, changed })
  useEffect(() => { api.current = { readLedger, stopLedger, films, changed } })
  const task = useRef<AbortController | null>(null)

  useEffect(() => {
    const mine = new AbortController()
    task.current = mine
    void look(api.current, mine.signal).then(got => { if (!mine.signal.aborted) { setSeen(got); setBusy('') } })
    return () => task.current?.abort()
  }, [])

  async function act(kind: 'stop' | 'start' | 'read') {
    task.current?.abort()                                           // a Stop never waits for a slow read or a Start
    const mine = new AbortController()
    task.current = mine
    setBusy(kind)
    setNotice('')
    let said = ''
    try {
      if (kind === 'stop') said = await stopAll(api.current, mine.signal)
      if (kind === 'start' && api.current.films) {
        await api.current.films.startServices(mine.signal)
        said = 'Voice-overs, translations and logos are on.'
      }
    } catch (cause) {
      said = 'Not confirmed as started. ' + versionProblem(cause)
    }
    if (mine.signal.aborted) return
    const got = await look(api.current, mine.signal)
    if (mine.signal.aborted) return
    setSeen(got)
    setNotice(said)
    setBusy('')
    if (kind !== 'read') api.current.changed()
  }

  const now = seen && parts(seen)
  const canResume = !!openSetup && (now?.renders === 'stopped' || now?.renders === 'partly')
  return <section className="studio-card studio-services" aria-labelledby="services" aria-busy={!!busy}>
    <h2 id="services">Services</h2>
    <div className="studio-services-buttons">
      <button type="button" className="danger" disabled={busy === 'stop'} onClick={() => void act('stop')}>{busy === 'stop' ? 'Stopping…' : 'Stop the services'}</button>
      <button type="button" className="secondary" disabled={!!busy || now?.extras !== 'stopped'} onClick={() => void act('start')}>{busy === 'start' ? 'Starting…' : 'Start the services'}</button>
      <button type="button" className="secondary" disabled={!!busy} onClick={() => void act('read')}>Refresh</button>
    </div>
    {notice && <p role="status">{notice}</p>}
    {seen ? <dl className="studio-services-report">{report({ ...seen, builds }).map(row => <div key={row.part} data-state={row.state}>
      <dt>{row.part}</dt><dd><ul>{row.lines.map(line => <li key={line}>{line}</li>)}</ul></dd></div>)}</dl> : <p role="status">Reading what is running…</p>}
    {canResume && <><p>To make videos again, resume the ledger. It checks the key first and asks you to sign in.</p>
      <button type="button" className="secondary" onClick={openSetup}>Resume video renders</button></>}
  </section>
}
