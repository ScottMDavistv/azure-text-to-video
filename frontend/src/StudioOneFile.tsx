import { useEffect, useRef, useState } from 'react'
import { LANGUAGES, prepare, smallUsd, versionProblem, type Prepared, type Version } from './filmVersions.mjs'
import type { FilmsApi } from './secureJourney.mjs'

// 5.5: a voice-over that was finished before the one file existed gets it now. Its own files are copied; nothing is
// spoken or rendered again. The price is shown first, and only the second button sends anything.
export function StudioOneFile({ films, project, version, waiting, making, onSend }: {
  films: FilmsApi; project: string; version: Version; waiting: boolean; making: boolean
  onSend: (seen: Prepared) => Promise<unknown>
}) {
  const [seen, setSeen] = useState<Prepared | null>(null)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const task = useRef<AbortController | null>(null)
  useEffect(() => () => task.current?.abort(), [])

  async function work(job: (signal: AbortSignal) => Promise<void>) {
    if (busy) return
    const mine = task.current = new AbortController()
    setBusy(true)
    setNotice('')
    try { await job(mine.signal) } catch (cause) { if (!mine.signal.aborted) setNotice(versionProblem(cause)) } finally { if (!mine.signal.aborted) setBusy(false) }
  }
  const check = () => work(async signal => { setSeen(await prepare(films, project, { kind: 'one', from: version.id, quote_id: version.video, logo: null, voice: null, words: null }, signal)) })
  const make = () => work(async () => {
    if (!seen) return
    setSeen(null)                                                // one press sends it once; another needs the price again
    await onSend(seen)
  })
  const names = version.voice!.languages.map(r => LANGUAGES[r.language]).join(', ')

  if (making) return <p role="status">The file with all languages is being made. You can close this page.</p>
  return <div className="studio-one-file">
    <p>One video file can hold all of these: {names}{version.voice!.captions ? ', with their captions' : ''}. Nothing is spoken or rendered again.</p>
    {seen && <div className="studio-cost" aria-label="One file price"><span>Most this can cost</span><strong>{smallUsd(seen.preview.maxMicro)}</strong><span className="muted">For computing only.</span></div>}
    {seen ? <button type="button" className="primary" disabled={busy || waiting || !!seen.same} onClick={() => void make()}>Make the file</button>
      : <button type="button" className="secondary" disabled={busy || waiting} onClick={() => void check()}>{busy ? 'Checking…' : 'Put all languages into one file'}</button>}
    {notice && <p role="alert">{notice}</p>}
  </div>
}
