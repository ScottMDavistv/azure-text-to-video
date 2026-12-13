import { useEffect, useRef, useState, type FormEvent } from 'react'
import { makePreviewPlan, MAX_DRAFT_SHOTS, moveDraftShot, pasteShotLines, SHOT_DURATIONS,
  type DraftPlan, type DraftPreview, type DraftShot } from './longVideoDraft.mjs'
import { VideoApiError } from './secureJourney.mjs'
import { StudioSpending } from './StudioSpending'
import './LongVideoStudio.css'

type EditableShot = DraftShot & { id: number }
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

export default function LongVideoStudio({ projectName, estimate, onClose }: {
  projectName: string
  estimate: (plan: DraftPlan, signal: AbortSignal) => Promise<DraftPreview>
  onClose: () => void
}) {
  const nextId = useRef(2)
  const [sharedBrief, setBrief] = useState('')
  const [shots, setShots] = useState<EditableShot[]>([{ id: 1, prompt: '', duration_s: 10 }])
  const [pasted, setPasted] = useState('')
  const [preview, setPreview] = useState<DraftPreview | null>(null)
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const inFlight = useRef<AbortController | null>(null)

  useEffect(() => () => inFlight.current?.abort(), [])
  useEffect(() => {
    if (!preview) return
    const timer = window.setTimeout(() => {
      setPreview(null)
      setNotice('This estimate expired. Request a fresh one.')
    }, Math.max(0, preview.expires - Date.now()))
    return () => window.clearTimeout(timer)
  }, [preview])

  function invalidate() {
    inFlight.current?.abort()
    inFlight.current = null
    setBusy(false)
    setPreview(null)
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
    if (inFlight.current) return
    let plan
    try {
      plan = makePreviewPlan(sharedBrief, shots)
    } catch (error) {
      setNotice(error instanceof Error ? error.message : 'This draft could not be verified.')
      return
    }
    invalidate()
    const task = new AbortController()
    inFlight.current = task
    setBusy(true)
    try {
      const result = await estimate(plan, task.signal)
      if (inFlight.current === task && !task.signal.aborted) setPreview(result)
    } catch (error) {
      if (inFlight.current === task && !task.signal.aborted) setNotice(previewProblem(error))
    } finally {
      if (inFlight.current === task) {
        inFlight.current = null
        setBusy(false)
      }
    }
  }

  const duration = shots.reduce((total, shot) => total + shot.duration_s, 0)
  return <div className="dashboard long-video">
    <section className="panel full" aria-labelledby="long-video-heading">
      <div className="panel-heading">
        <h2 id="long-video-heading">Long Video</h2>
        <button type="button" className="secondary" onClick={onClose}>Back to single-clip Studio</button>
      </div>
      <p className="muted">Project: {projectName}. Drafts are kept only while this screen is open.</p>
      <p className="demo-flag">Draft and estimate only. Nothing here approves, reserves or starts a render.</p>
      <p><strong>Fal only</strong> · Wan 2.6, 720p preview profile. Changing models is not available yet.</p>
      <form onSubmit={requestEstimate} aria-busy={busy}>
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
          <button type="submit" className="primary" disabled={busy}>{busy ? 'Checking estimate…' : 'Get server estimate'}</button>
        </div>
      </form>
      {notice ? <p role="status">{notice}</p> : null}
      {preview ? <section className="long-video-preview" aria-label="Server estimate" aria-live="polite">
        <h3>Estimated render cost: {usd(preview.estimated_cents)}</h3>
        <p>{preview.duration_s} seconds · Not approved or billed · Expires <time dateTime={new Date(preview.expires).toISOString()}>
          {new Date(preview.expires).toLocaleTimeString()}
        </time></p>
        <ol>{preview.shots.map(shot => <li key={shot.position}>Shot {shot.position}: {shot.duration_s} seconds, {usd(shot.estimated_cents)}</li>)}</ol>
      </section> : null}
      <StudioSpending />
    </section>
  </div>
}
