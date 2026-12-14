import { useEffect, useRef, useState, type FormEvent } from 'react'
import { FAL_QUOTE_MODELS, makePreviewPlan, MAX_DRAFT_SHOTS, moveDraftShot, pasteShotLines, SHOT_DURATIONS,
  type BoundQuote, type DraftPlan, type DraftPreview, type DraftShot, type FalQuoteModel,
  lockStop, stopConfirmed, stopNotice, stopStatusRead, type QuoteCancellation, type StopLocks } from './longVideoDraft.mjs'
import { VideoApiError } from './secureJourney.mjs'
import { StudioSpending } from './StudioSpending'
import type { StudioBilling } from './studioSpending.mjs'
import './LongVideoStudio.css'

type EditableShot = DraftShot & { id: number }
// Event-time clock for the stop controls (never called while rendering).
// A monotonic clock, so a wall-clock change can't shorten the settle window.
const eventTime = () => performance.now()
const QUOTE_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/
const usd = (amount: number) => new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' }).format(amount / 100)

function previewProblem(cause: unknown) {
  if (cause instanceof VideoApiError) {
    switch (cause.status) {
      case 401: return 'Connect your Microsoft session in Studio to read this estimate.'
      case 403: return 'An estimate is available only to the project owner.'
      case 404:
      case 405:
      case 503: return 'Long-video estimates are unavailable on this Studio connection.'
      case 413:
      case 422: return 'This plan did not meet the server’s limits. Review the prompts, shot count and total duration.'
    }
  }
  return 'Could not verify an estimate. No render was submitted.'
}

export default function LongVideoStudio({ projectName, estimate, onClose, quoteConnection, readBilling, stop, stopStatus }: {
  projectName: string
  estimate: (plan: DraftPlan, signal: AbortSignal) => Promise<DraftPreview>
  quoteConnection?: {
    mint: (plan: DraftPlan, signal: AbortSignal) => Promise<BoundQuote>
    approve: (quote: BoundQuote, signal: AbortSignal) => Promise<void>
    fixture: boolean
  }
  // Release 5.2.1: the owner's stop, offered whatever the quote flags are.
  stop?: (quoteId: string, signal: AbortSignal) => Promise<QuoteCancellation>
  stopStatus?: (quoteId: string, signal: AbortSignal) => Promise<QuoteCancellation>
  onClose: () => void
  readBilling?: (signal: AbortSignal) => Promise<StudioBilling>
}) {
  const nextId = useRef(2)
  const [sharedBrief, setBrief] = useState('')
  const [shots, setShots] = useState<EditableShot[]>([{ id: 1, prompt: '', duration_s: 10 }])
  const [pasted, setPasted] = useState('')
  const [preview, setPreview] = useState<DraftPreview | null>(null)
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const [model, setModel] = useState<FalQuoteModel>('wan26-720p')
  const [quote, setQuote] = useState<BoundQuote | null>(null)
  const [approval, setApproval] = useState<'idle' | 'busy' | 'reserved' | 'unknown'>('idle')
  const inFlight = useRef<AbortController | null>(null)
  // Release 5.2.1: the owner's live stop. Two steps, so a stray tap can't stop a plan.
  const [stopId, setStopId] = useState('')
  const [stopArmed, setStopArmed] = useState(false)
  const armedAt = useRef(0)
  const [stopBusy, setStopBusy] = useState(false)
  // Each notice names the quote it was verified for and shows only while that
  // quote is selected, so a stale or switched answer never reads as this quote's.
  const [stopNoticeFor, setStopNotice] = useState<{ quote: string; text: string } | null>(null)
  // Unconfirmed stops, per quote: Stop stays locked for each until its status is read.
  const [locks, setLocks] = useState<StopLocks>({})
  const [billing, setBilling] = useState<StudioBilling>({})

  useEffect(() => {
    if (!readBilling) return
    const request = new AbortController()
    void readBilling(request.signal).then(result => {
      if (!request.signal.aborted) setBilling(result)
    }).catch(() => {
      if (!request.signal.aborted) setBilling({})
    })
    return () => request.abort()
  }, [readBilling])

  useEffect(() => () => inFlight.current?.abort(), [])
  useEffect(() => {
    if (!preview) return
    const timer = window.setTimeout(() => {
      setPreview(null)
      setQuote(null)
      setNotice(current => current || 'This quote or estimate expired. Request a fresh one.')
    }, Math.max(0, preview.expires - Date.now()))
    return () => window.clearTimeout(timer)
  }, [preview])

  function invalidate() {
    inFlight.current?.abort()
    inFlight.current = null
    setBusy(false)
    setPreview(null)
    setQuote(null)
    setNotice('')
  }

  function changeShots(next: EditableShot[]) {
    invalidate()
    setShots(next)
  }

  function newShot(shot: DraftShot): EditableShot {
    return { ...shot, id: nextId.current++ }
  }

  function importShots() {
    try {
      const isBlank = shots.length === 1 && !shots[0].prompt.trim()
      const existing = isBlank ? [] : shots
      const added = pasteShotLines(pasted, MAX_DRAFT_SHOTS - existing.length).map(newShot)
      changeShots([...existing, ...added])
      setPasted('')
    } catch (error) {
      setNotice(error instanceof Error ? error.message : 'The pasted shots could not be added.')
    }
  }

  async function requestEstimate(event: FormEvent) {
    event.preventDefault()
    if (inFlight.current || approval !== 'idle') return
    let plan
    try {
      plan = makePreviewPlan(sharedBrief, shots, quoteConnection ? model : undefined)
    } catch (error) {
      setNotice(error instanceof Error ? error.message : 'This draft could not be verified.')
      return
    }
    invalidate()
    const task = new AbortController()
    inFlight.current = task
    setBusy(true)
    try {
      if (quoteConnection) {
        const exact = await quoteConnection.mint(plan, task.signal)
        if (inFlight.current === task && !task.signal.aborted) {
          setPreview(exact)
          setQuote(exact)
        }
      } else {
        const result = await estimate(plan, task.signal)
        if (inFlight.current === task && !task.signal.aborted) setPreview(result)
      }
    } catch (error) {
      if (inFlight.current === task && !task.signal.aborted) setNotice(previewProblem(error))
    } finally {
      if (inFlight.current === task) {
        inFlight.current = null
        setBusy(false)
      }
    }
  }

  async function approveCurrentQuote() {
    if (!quoteConnection || !quote || quote.model_id !== model || quote.expires <= Date.now() ||
        approval !== 'idle' || inFlight.current) return
    const task = new AbortController()
    inFlight.current = task
    setApproval('busy')
    setNotice('')
    try {
      await quoteConnection.approve(quote, task.signal)
      if (!task.signal.aborted && inFlight.current === task) {
        setApproval('reserved')
        setNotice('Quote approved and budget reserved. No render was started from this screen.')
      }
    } catch {
      if (!task.signal.aborted && inFlight.current === task) {
        setApproval('unknown')
        setNotice('Approval was not confirmed. Check the existing quote before taking another action.')
      }
    } finally {
      if (inFlight.current === task) inFlight.current = null
    }
  }

  const selectedQuote = stopId.trim().toLowerCase()
  const stopLocked = !!stopStatus && Object.hasOwn(locks, selectedQuote)

  async function stopPlan() {
    const quoteId = selectedQuote
    // The lock is enforced here as well as on the button.
    if (!stop || stopBusy || !QUOTE_ID.test(quoteId) || stopLocked) return
    if (!stopArmed) { armedAt.current = eventTime(); setStopArmed(true); setStopNotice(null); return }
    // A fast double-tap must not arm and confirm in one gesture.
    if (eventTime() - armedAt.current < 600) return
    setStopArmed(false)
    setStopBusy(true)
    const task = new AbortController()
    try {
      const result = await stop(quoteId, task.signal)
      setLocks(current => stopConfirmed(current, quoteId))
      setStopNotice({ quote: quoteId, text: stopNotice(result) })
    } catch (cause) {
      const forbidden = cause instanceof VideoApiError && cause.status === 403
      if (!forbidden) {
        const ended = eventTime()
        setLocks(current => lockStop(current, quoteId, ended))
      }
      setStopNotice({ quote: quoteId, text: forbidden
        ? 'Only the project owner can stop this plan.'
        : 'The stop was not confirmed. Use “Check stop status” before trying again.' })
    } finally {
      setStopBusy(false)
    }
  }

  async function checkStop() {
    const quoteId = selectedQuote
    if (!stopStatus || stopBusy || !QUOTE_ID.test(quoteId)) return
    setStopBusy(true)
    const task = new AbortController()
    try {
      const result = await stopStatus(quoteId, task.signal)
      // One clock reading decides both the notice and the lock.
      const now = eventTime()
      const read = stopStatusRead(locks, quoteId, result.state, now)
      const resolved = read.resolved
      setLocks(current => stopStatusRead(current, quoteId, result.state, now).locks)
      setStopNotice({ quote: quoteId, text: resolved ? stopNotice(result)
        : 'No stop is recorded yet, but the earlier attempt may still land. Check again in a minute.' })
    } catch {
      setStopNotice({ quote: quoteId, text: 'Stop status is unavailable right now. Nothing was changed.' })
    } finally {
      setStopBusy(false)
    }
  }

  const duration = shots.reduce((total, shot) => total + shot.duration_s, 0)
  return <div className="dashboard long-video">
    <section className="panel full" aria-labelledby="long-video-heading">
      <div className="panel-heading">
        <h2 id="long-video-heading">Long Video</h2>
        <button type="button" className="secondary" disabled={approval === 'busy'} onClick={onClose}>Back to single-clip Studio</button>
      </div>
      <p className="muted">Project: {projectName}. Drafts are kept only while this screen is open.</p>
      <p className="demo-flag">{quoteConnection
        ? 'Approving an exact quote reserves budget. This screen does not start rendering.'
        : 'Draft and estimate only. Nothing here approves, reserves or starts a render.'}</p>
      <p><strong>Fal only</strong>{!quoteConnection && ' · Wan 2.6, 720p preview profile.'}</p>
      <form onSubmit={requestEstimate} aria-busy={busy || approval === 'busy'}>
        <fieldset disabled={approval !== 'idle'}>
        {quoteConnection && <label>Fal model{' '}
          <select value={model} onChange={event => { invalidate(); setModel(event.target.value as FalQuoteModel) }}>
            <option value="wan26-720p">{FAL_QUOTE_MODELS['wan26-720p'].label}</option>
            {quoteConnection.fixture && <option value="wan27-720p-fixture">{FAL_QUOTE_MODELS['wan27-720p-fixture'].label}</option>}
          </select>
        </label>}
        <label htmlFor="lv-brief">Shared visual brief (optional)</label>
        <textarea id="lv-brief" value={sharedBrief} maxLength={4000}
          onChange={event => { invalidate(); setBrief(event.target.value) }}
          placeholder="Describe the look and continuity to carry across every shot." />
        <label htmlFor="lv-pasted">Paste shot prompts (one per line)</label>
        <textarea id="lv-pasted" value={pasted} maxLength={256 * 1024} onChange={event => setPasted(event.target.value)} />
        <button type="button" className="secondary" disabled={!pasted.trim()} onClick={importShots}>Add pasted shots</button>
        <ol aria-label="Ordered shot plan">
          {shots.map((shot, index) => (
            <li key={shot.id}>
              <fieldset>
                <legend>Shot {index + 1}</legend>
                <label htmlFor={'lv-prompt-' + shot.id}>Shot {index + 1} prompt</label>
                <textarea id={'lv-prompt-' + shot.id} value={shot.prompt} maxLength={4000}
                  onChange={event => changeShots(shots.map(row => row.id === shot.id ? { ...row, prompt: event.target.value } : row))} />
                <div className="long-video-shot-tools">
                  <label>Shot {index + 1} duration{' '}
                    <select value={shot.duration_s}
                      onChange={event => changeShots(shots.map(row => row.id === shot.id ? { ...row, duration_s: Number(event.target.value) } : row))}>
                      {SHOT_DURATIONS.map(seconds => <option key={seconds} value={seconds}>{seconds} seconds</option>)}
                    </select>
                  </label>
                  <button type="button" className="secondary" aria-label={'Move shot ' + (index + 1) + ' up'} disabled={!index}
                    onClick={() => changeShots(moveDraftShot(shots, index, index - 1))}>Move up</button>
                  <button type="button" className="secondary" aria-label={'Move shot ' + (index + 1) + ' down'} disabled={index === shots.length - 1}
                    onClick={() => changeShots(moveDraftShot(shots, index, index + 1))}>Move down</button>
                  <button type="button" className="secondary" aria-label={'Remove shot ' + (index + 1)} disabled={shots.length === 1}
                    onClick={() => changeShots(shots.filter(row => row.id !== shot.id))}>Remove</button>
                </div>
              </fieldset>
            </li>
          ))}
        </ol>
        <div className="actions">
          <button type="button" className="secondary" disabled={shots.length >= MAX_DRAFT_SHOTS}
            onClick={() => changeShots([...shots, newShot({ prompt: '', duration_s: 10 })])}>Add a shot</button>
          <span>{shots.length} {shots.length === 1 ? 'shot' : 'shots'} · {duration} seconds</span>
          <button type="submit" className="primary" disabled={busy}>{busy ? 'Checking…' : quoteConnection ? 'Get exact quote' : 'Get server estimate'}</button>
        </div>
        </fieldset>
      </form>
      {notice ? <p role="status">{notice}</p> : null}
      {preview ? <section className="long-video-preview" aria-label="Server estimate" aria-live="polite">
        <h3>Estimated render cost: {usd(preview.estimated_cents)}</h3>
        {quote && <p>Model: {FAL_QUOTE_MODELS[quote.model_id].label}. Quote ID: {quote.id}</p>}
        <p>{preview.duration_s} seconds · {approval === 'reserved' ? 'Budget reserved' : 'Not billed'} · Expires <time dateTime={new Date(preview.expires).toISOString()}>
          {new Date(preview.expires).toLocaleTimeString()}
        </time></p>
        <ol>{preview.shots.map(shot => <li key={shot.position}>Shot {shot.position}: {shot.duration_s} seconds, {usd(shot.estimated_cents)}</li>)}</ol>
        {quote && approval === 'idle' && <button type="button" className="primary" onClick={approveCurrentQuote}>Approve quote</button>}
        {quote && approval === 'reserved' && stop &&
          <button type="button" onClick={() => { setStopId(quote.id); setStopArmed(false) }}>
            Stop this plan…</button>}
      </section> : null}
      {stop ? <section className="long-video-stop" aria-labelledby="long-video-stop-heading">
        <h3 id="long-video-stop-heading">Stop an approved plan</h3>
        <p>After the stop, no new shots are claimed. A shot that had already passed the stop check may still be submitted; any charge is settled from Fal’s records.</p>
        <label>Quote ID{' '}
          <input value={stopId} spellCheck={false} autoComplete="off" disabled={stopBusy}
            onChange={event => { setStopId(event.target.value); setStopArmed(false) }} />
        </label>{' '}
        <button type="button" className={stopArmed ? 'danger' : undefined} onClick={stopPlan}
          disabled={stopBusy || stopLocked || !QUOTE_ID.test(selectedQuote)}>
          {stopBusy ? 'Stopping…' : stopArmed ? 'Confirm stop' : 'Stop rendering'}</button>
        {stopArmed && <button type="button" onClick={() => setStopArmed(false)}>Keep rendering</button>}
        {stopStatus && <button type="button" onClick={checkStop}
          disabled={stopBusy || !QUOTE_ID.test(stopId.trim().toLowerCase())}>Check stop status</button>}
        {stopNoticeFor && stopNoticeFor.quote === selectedQuote ? <p role="status">{stopNoticeFor.text}</p> : null}
      </section> : null}
      <StudioSpending {...billing} />
    </section>
  </div>
}
