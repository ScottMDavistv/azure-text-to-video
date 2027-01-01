import { useEffect, useRef, useState } from 'react'
import { heldItems } from './contentSafety.mjs'
import type { Releasable } from './contentSafety.mjs'
import { LANGUAGES, versionProblem } from './filmVersions.mjs'
import type { Language } from './filmVersions.mjs'
import type { FilmsApi } from './secureJourney.mjs'

// 5.5 (R259): ADMIN lets go of one false alarm. Every step needs a new Microsoft sign-in, which the server checks.
const enough = (reason: string) => reason.trim().length >= 3 && reason.trim().length <= 300

function useStep() {
  const [busy, setBusy] = useState(false), [notice, setNotice] = useState('')
  const task = useRef<AbortController | null>(null)
  useEffect(() => () => task.current?.abort(), [])
  async function step(job: (signal: AbortSignal) => Promise<void>) {
    if (busy) return
    const mine = task.current = new AbortController()
    setBusy(true)
    setNotice('')
    try { await job(mine.signal) } catch (cause) {
      if (!mine.signal.aborted) setNotice(cause instanceof Error && !('status' in cause) ? 'The new sign-in did not finish, so nothing was released.' : versionProblem(cause))
    } finally { if (!mine.signal.aborted) setBusy(false) }
  }
  return { busy, notice, step }
}
const Reason = ({ value, change }: { value: string; change: (v: string) => void }) => <label>Why this is a false alarm
  <input type="text" maxLength={300} value={value} onChange={event => change(event.target.value)} /></label>

/** One refused text or picture, next to the message that names it. */
export function StudioReleaseItems({ films, cause }: { films: FilmsApi; cause: unknown }) {
  const [done, setDone] = useState<readonly string[]>([]), [reason, setReason] = useState('')
  const { busy, notice, step } = useStep()
  const items = heldItems(cause)
  if (!items.length) return null
  const release = (one: Releasable) => step(async signal => {
    const fresh = await films.signInAgain()                        // straight from the click, or the browser blocks the window
    for (const { kind, item } of one.items) await films.releaseItem({ kind, item, reason: reason.trim() }, fresh, signal)
    setDone(now => [...now, one.place])
  })
  return <details className="studio-release"><summary>This is a false alarm</summary>
    <p className="muted">You can release one item at a time, after a new sign-in. It counts only for exactly these words or this picture, and it stays on record with your reason.</p>
    <Reason value={reason} change={setReason} />
    <ul>{items.map(one => <li key={one.place}>{one.place}{' '}{done.includes(one.place) ? <strong>Released. Try again.</strong>
      : <button type="button" className="secondary" disabled={busy || !enough(reason)} onClick={() => void release(one)}>Sign in again and release</button>}</li>)}</ul>
    {notice && <p role="alert">{notice}</p>}
  </details>
}

/** A finished video that is held back: first a private look, then the release of exactly that file. */
export function StudioReleaseFilm({ films, quote, version, files, onReleased }: {
  films: FilmsApi; quote: string; version: string | null; files: readonly { item: string; language: string | null }[]; onReleased: () => void
}) {
  const [look, setLook] = useState<{ id: string; item: string; url: string } | null>(null), [reason, setReason] = useState('')
  const { busy, notice, step } = useStep()
  const url = look?.url
  useEffect(() => () => { if (url) URL.revokeObjectURL(url) }, [url])
  const see = (item: string) => step(async signal => {
    const fresh = await films.signInAgain()
    const begun = await films.beginViewing(quote, version, item, fresh, signal)
    const video = await films.viewing(begun.id, signal)
    signal.throwIfAborted()
    setLook({ id: begun.id, item, url: URL.createObjectURL(video) })
  })
  const release = () => step(async signal => {
    if (!look) return
    const fresh = await films.signInAgain()
    await films.releaseFilm(look.id, look.item, reason.trim(), fresh, signal)
    setLook(null)
    onReleased()
  })
  return <div className="studio-release">
    {look ? <>
      <p><strong>Private look.</strong> Only you can see this, for at most 20 minutes. It is not saved and nothing is released by looking.</p>
      <video controls controlsList="nodownload noremoteplayback" disablePictureInPicture preload="metadata" src={look.url} aria-label="Held-back video, private look" onContextMenu={event => event.preventDefault()} />
      <Reason value={reason} change={setReason} />
      <div className="studio-choices"><button type="button" className="primary" disabled={busy || !enough(reason)} onClick={() => void release()}>Sign in again and release this video</button>
        <button type="button" className="secondary" disabled={busy} onClick={() => setLook(null)}>Keep it held back</button></div>
    </> : <>
      <p className="muted">If this is a false alarm, you can look at it privately after a new sign-in, and then release exactly this file.</p>
      <div className="studio-choices">{files.map(f => <button key={f.item} type="button" className="secondary" disabled={busy} onClick={() => void see(f.item)}>
        {busy ? 'One moment…' : `Sign in again and look at it${f.language ? `, ${LANGUAGES[f.language as Language]}` : ''}`}</button>)}</div>
    </>}
    {notice && <p role="alert">{notice}</p>}
  </div>
}
