import { useEffect, useRef, useState } from 'react'
import { heldItems, timeLeft } from './contentSafety.mjs'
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
  // one sign-in lets go of one text or one picture; a place with more of them, like a prompt alone and with the look, asks again
  const next = (one: Releasable) => one.items.find(x => !done.includes(x.item))
  const release = (one: Releasable) => step(async signal => {
    const mine = next(one)
    if (!mine) return
    const fresh = await films.signInAgain()                        // straight from the click, or the browser blocks the window
    await films.releaseItem({ ...mine, reason: reason.trim() }, fresh, signal)
    setDone(now => [...now, mine.item])
  })
  return <details className="studio-release"><summary>This is a false alarm</summary>
    <p className="muted">You can release one item at a time, after a new sign-in. It counts only for exactly these words or this picture, and it stays on record with your reason.</p>
    <Reason value={reason} change={setReason} />
    <ul>{items.map(one => <li key={one.place}>{one.place}{' '}{!next(one) ? <strong>Released. Try again.</strong>
      : <button type="button" className="secondary" disabled={busy || !enough(reason)} onClick={() => void release(one)}>Sign in again and release{one.items.length > 1 ? ` (${one.items.indexOf(next(one)!) + 1} of ${one.items.length})` : ''}</button>}</li>)}</ul>
    {notice && <p role="alert">{notice}</p>}
  </details>
}

/** A finished video that is held back: first a private look, then the release of exactly that file. */
export function StudioReleaseFilm({ films, quote, version, files, onReleased }: {
  films: FilmsApi; quote: string; version: string | null; files: readonly { item: string; language: string | null }[]; onReleased: () => void
}) {
  const [look, setLook] = useState<{ id: string; item: string; url: string; askedAt: number; fresh: string } | null>(null), [reason, setReason] = useState('')
  const [looked, setLooked] = useState(false), [over, setOver] = useState(false)
  const { busy, notice, step } = useStep()
  const url = look?.url, askedAt = look?.askedAt
  useEffect(() => () => { if (url) URL.revokeObjectURL(url) }, [url])
  // the video leaves the page when its time is over, and when the page is left or put away; signing out takes the whole page down
  useEffect(() => {
    if (askedAt === undefined) return
    const end = () => { setLook(null); setOver(true) }
    const timer = window.setTimeout(end, timeLeft(askedAt, Date.now()))
    const back = () => { if (timeLeft(askedAt, Date.now()) === 0) end() }        // the computer slept meanwhile
    window.addEventListener('pagehide', end)
    document.addEventListener('visibilitychange', back)
    return () => { window.clearTimeout(timer); window.removeEventListener('pagehide', end); document.removeEventListener('visibilitychange', back) }
  }, [askedAt])
  const see = (item: string) => step(async signal => {
    setOver(false)
    setLooked(false)
    const fresh = await films.signInAgain()
    const askedAt = Date.now(), begun = await films.beginViewing(quote, version, item, fresh, signal)
    const video = await films.viewing(begun.id, fresh, signal)
    signal.throwIfAborted()                                       // only the whole file gets here
    if (timeLeft(askedAt, Date.now()) === 0) { setOver(true); return }
    setLook({ id: begun.id, item, url: URL.createObjectURL(video), askedAt, fresh })      // the token lives only as long as the private look
  })
  const release = () => step(async signal => {
    if (!look || !looked) return
    await films.releaseFilm(look.id, look.item, reason.trim(), look.fresh, signal)        // the sign-in of the private look covers this step
    setLook(null)
    onReleased()
  })
  return <div className="studio-release">
    {look ? <>
      <p><strong>Private look.</strong> Only you can see this, for at most 20 minutes. It is not saved and nothing is released by looking.</p>
      <video controls controlsList="nodownload noremoteplayback" disablePictureInPicture preload="metadata" src={look.url} aria-label="Held-back video, private look" onContextMenu={event => event.preventDefault()} />
      <label><input type="checkbox" checked={looked} disabled={busy} onChange={event => setLooked(event.target.checked)} /> I have looked at it</label>
      <Reason value={reason} change={setReason} />
      <div className="studio-choices"><button type="button" className="primary" disabled={busy || !looked || !enough(reason)} onClick={() => void release()}>Release this video</button>
        <button type="button" className="secondary" disabled={busy} onClick={() => setLook(null)}>Keep it held back</button></div>
    </> : <>
      <p className="muted">If this is a false alarm, you can look at it privately after a new sign-in, and then release exactly this file.</p>
      <div className="studio-choices">{files.map(f => <button key={f.item} type="button" className="secondary" disabled={busy} onClick={() => void see(f.item)}>
        {busy ? 'One moment…' : `Sign in again and look at it${f.language ? `, ${LANGUAGES[f.language as Language]}` : files.length > 1 ? ', all languages in one file' : ''}`}</button>)}</div>
      {over && <p role="status">The private look is over, and the video is gone from this page. Nothing was released. You can start it again.</p>}
    </>}
    {notice && <p role="alert">{notice}</p>}
  </div>
}
