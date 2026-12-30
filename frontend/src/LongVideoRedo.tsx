import { useState, type FormEvent } from 'react'
import { makeRedoRequest, shotSeconds, SOUNDS, type FilmPlace, type RedoRequest, type Sound } from './longVideoDraft.mjs'
import type { OldPrompt } from './filmVersions.mjs'
import { LongVideoShotImages, type AddImage, type PickedImage } from './LongVideoShotImages'

type Redo = { prompt: string; seconds: number; images: readonly PickedImage[] }
const SECONDS = shotSeconds('happywan-720p')

// Release 5.3: choose the shots of a finished video to make again. The other clips are reused as they are, and the
// finished video is kept. This only asks for a quote; Build Video is still the one approval.
export function LongVideoRedo({ film, busy, locked, addImage, onQuote, onChange, onCancel, oldPrompt }: {
  film: readonly FilmPlace[]
  busy: boolean
  locked: boolean
  addImage?: AddImage
  onQuote: (body: RedoRequest) => void
  onChange: () => void
  onCancel: () => void
  oldPrompt?: (position: number) => Promise<OldPrompt>
}) {
  const [chosen, setChosen] = useState<ReadonlyMap<number, Redo>>(new Map())
  const [redoSound, setRedoSound] = useState<Sound>('silent')
  const [brief, setBrief] = useState('')
  const [problem, setProblem] = useState('')
  const change = (apply: () => void) => { apply(); setProblem(''); onChange() }
  const put = (position: number, edit: ((now: Redo) => Redo) | null) => change(() => setChosen(current => {
    const next = new Map(current)
    if (edit === null) next.delete(position)
    else next.set(position, edit(next.get(position) ?? { prompt: '', seconds: Math.min(film[position - 1].seconds, 10), images: [] }))
    return next
  }))
  const [fetching, setFetching] = useState(0)
  // 5.4: the stored prompt, read from the server only now and only for the owner
  async function readOld(position: number) {
    if (!oldPrompt || fetching) return
    setFetching(position)
    setProblem('')
    try {
      const old = await oldPrompt(position)
      put(position, now => ({ ...now, prompt: old.prompt }))
      if (!old.sameLook) setProblem(`Shot ${position} was first made with another shared look. Check the shared visual brief below.`)
    } catch {
      setProblem('The old prompt could not be read. Try again, or write a new one.')
    } finally {
      setFetching(0)
    }
  }
  function submit(event: FormEvent) {
    event.preventDefault()
    try {
      onQuote(makeRedoRequest(film, new Map([...chosen].map(([p, r]) => [p, { ...r, images: r.images.map(x => x.image) }])), redoSound, brief))
    } catch (cause) {
      setProblem(cause instanceof Error ? cause.message : 'Check the shots you chose.')
    }
  }
  const seconds = [...chosen.values()].reduce((total, r) => total + r.seconds, 0)
  return <form className="long-video-redo" aria-labelledby="long-video-redo-heading" onSubmit={submit}>
    <h3 id="long-video-redo-heading">Redo some shots</h3>
    <p>Choose the shots to make again and write a full new prompt for each. The other shots are reused unchanged. The video you have now is kept.</p>
    <fieldset disabled={busy || locked}>
      <legend>Shots</legend>
      {film.map((place, i) => {
        const position = i + 1
        const row = chosen.get(position)
        return <div key={position} className="long-video-redo-shot">
          <label><input type="checkbox" checked={!!row} onChange={event => put(position, event.target.checked ? now => now : null)} />
            {' '}Redo shot {position} ({place.seconds} seconds)</label>
          {row && <>
            <label>New prompt for shot {position}
              <textarea value={row.prompt} maxLength={10000} onChange={event => put(position, now => ({ ...now, prompt: event.target.value }))} /></label>
            {oldPrompt && <button type="button" className="secondary" disabled={!!fetching} aria-label={`Start from the old prompt for shot ${position}`}
              onClick={() => void readOld(position)}>{fetching === position ? 'Reading…' : 'Start from the old prompt'}</button>}
            <label>New length for shot {position}{' '}
              <select value={row.seconds} onChange={event => put(position, now => ({ ...now, seconds: Number(event.target.value) }))}>
                {SECONDS.map(n => <option key={n} value={n}>{n} seconds</option>)}
              </select></label>
            {addImage && <LongVideoShotImages label={`Shot ${position}`} images={row.images} add={addImage}
              onImages={apply => put(position, now => ({ ...now, images: apply(now.images) }))} />}
          </>}
        </div>
      })}
      <label>Shared visual brief for the new shots (leave empty to keep the one this video used)
        <textarea value={brief} maxLength={10000} onChange={event => change(() => setBrief(event.target.value))} /></label>
      <label>Sound{' '}
        <select value={redoSound} onChange={event => change(() => setRedoSound(event.target.value as Sound))}>
          {(Object.keys(SOUNDS) as Sound[]).map(k => <option key={k} value={k}>{k === 'silent' ? 'Silent (no sound from any shot)' : SOUNDS[k]}</option>)}
        </select></label>
      {redoSound !== 'silent' && <p className="muted">The choice shapes the new shots. Reused shots keep the sound they have.</p>}
      <div className="actions">
        <span>{chosen.size} of {film.length} shots to redo, {seconds} new seconds</span>
        <button type="submit" className="primary" disabled={!chosen.size}>{busy ? 'Checking…' : 'Get exact quote'}</button>
        <button type="button" className="secondary" onClick={onCancel}>Cancel</button>
      </div>
    </fieldset>
    {problem ? <p role="alert">{problem}</p> : null}
  </form>
}
