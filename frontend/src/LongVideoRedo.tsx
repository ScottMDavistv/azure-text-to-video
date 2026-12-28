import { useState, type FormEvent } from 'react'
import { makeRedoRequest, type FilmPlace, type RedoRequest } from './longVideoDraft.mjs'

// Release 5.3: choose the shots of a finished video to make again. The other clips are reused as they are, and the
// finished video is kept. This only asks for a quote; Build Video is still the one approval.
export function LongVideoRedo({ film, busy, locked, onQuote, onChange, onCancel }: {
  film: readonly FilmPlace[]
  busy: boolean
  locked: boolean
  onQuote: (body: RedoRequest) => void
  onChange: () => void
  onCancel: () => void
}) {
  const [prompts, setPrompts] = useState<ReadonlyMap<number, string>>(new Map())
  const [silent, setSilent] = useState(true)
  const [brief, setBrief] = useState('')
  const [problem, setProblem] = useState('')
  const change = (apply: () => void) => { apply(); setProblem(''); onChange() }
  const put = (position: number, prompt: string | null) => change(() => {
    const next = new Map(prompts)
    if (prompt === null) next.delete(position)
    else next.set(position, prompt)
    setPrompts(next)
  })
  function submit(event: FormEvent) {
    event.preventDefault()
    try {
      onQuote(makeRedoRequest(film, prompts, silent, brief))
    } catch (cause) {
      setProblem(cause instanceof Error ? cause.message : 'Check the shots you chose.')
    }
  }
  const seconds = film.reduce((total, place, i) => total + (prompts.has(i + 1) ? place.seconds : 0), 0)
  return <form className="long-video-redo" aria-labelledby="long-video-redo-heading" onSubmit={submit}>
    <h3 id="long-video-redo-heading">Redo some shots</h3>
    <p>Choose the shots to make again and write a full new prompt for each. The other shots are reused unchanged. The video you have now is kept.</p>
    <fieldset disabled={busy || locked}>
      <legend>Shots</legend>
      {film.map((place, i) => {
        const position = i + 1
        const chosen = prompts.has(position)
        return <div key={position} className="long-video-redo-shot">
          <label><input type="checkbox" checked={chosen} onChange={event => put(position, event.target.checked ? '' : null)} />
            {' '}Redo shot {position} ({place.seconds} seconds)</label>
          {chosen && <label>New prompt for shot {position}
            <textarea value={prompts.get(position)} maxLength={10000} onChange={event => put(position, event.target.value)} /></label>}
        </div>
      })}
      <label>Shared visual brief for the new shots (leave empty to keep the one this video used)
        <textarea value={brief} maxLength={10000} onChange={event => change(() => setBrief(event.target.value))} /></label>
      <label><input type="checkbox" checked={silent} onChange={event => change(() => setSilent(event.target.checked))} />
        {' '}Silent video (no sound from any shot)</label>
      <div className="actions">
        <span>{prompts.size} of {film.length} shots to redo, {seconds} new seconds</span>
        <button type="submit" className="primary" disabled={!prompts.size}>{busy ? 'Checking…' : 'Get exact quote'}</button>
        <button type="button" className="secondary" onClick={onCancel}>Cancel</button>
      </div>
    </fieldset>
    {problem ? <p role="alert">{problem}</p> : null}
  </form>
}
