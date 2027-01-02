import { useEffect, useRef, useState } from 'react'
import { clipState, segmentProblem, size, type Clip, type SegmentList, type SegmentsApi, type Uses } from './filmSegments.mjs'
import { dayTime, fileName } from './filmVersions.mjs'

/** Release 5.5 (R220): every saved clip of this project, its download, and the bin. Nothing here renders or costs anything. */
export function StudioSegments({ api, nameOf, saveFile }: {
  api: SegmentsApi
  nameOf: (videoId: string, at: string | null) => string
  saveFile: (blob: Blob, name: string) => void
}) {
  const [list, setList] = useState<SegmentList | null>(null)
  const [open, setOpen] = useState('')
  const [clips, setClips] = useState<Clip[] | null>(null)
  const [asked, setAsked] = useState<{ position: number; uses: Uses } | null>(null)
  const [busy, setBusy] = useState('')
  const [notice, setNotice] = useState('')
  const task = useRef<AbortController | null>(null)

  async function work(what: string, job: (signal: AbortSignal) => Promise<void>) {
    task.current?.abort()
    const mine = task.current = new AbortController()
    setBusy(what)
    setNotice('')
    try { await job(mine.signal) } catch (cause) { if (!mine.signal.aborted) setNotice(segmentProblem(cause)) } finally { if (!mine.signal.aborted) setBusy('') }
  }
  const readList = useRef(async (signal: AbortSignal) => { const got = await api.list(signal); if (!signal.aborted) setList(got) })
  useEffect(() => {
    const mine = task.current = new AbortController()
    void readList.current(mine.signal).catch(cause => { if (!mine.signal.aborted) setNotice(segmentProblem(cause)) })
    return () => task.current?.abort()
  }, [])

  const show = (id: string) => {
    setAsked(null)
    setClips(null)
    setOpen(id === open ? '' : id)
    if (id !== open) void work('read', async signal => { const got = await api.video(id, signal); if (!signal.aborted) setClips(got) })
  }
  const download = (c: Clip) => work('get' + c.position, async signal => {
    const blob = await api.file(open, c.position, signal)
    if (!signal.aborted) saveFile(blob, fileName(`${title(open)} shot ${c.position}`, '.mp4'))
  })
  const ask = (c: Clip) => work('ask' + c.position, async signal => { setAsked(null); const uses = await api.uses(open, c.position, signal); if (!signal.aborted) setAsked({ position: c.position, uses }) })
  const change = (position: number, send: (signal: AbortSignal) => Promise<Clip>) => work('change', async signal => {
    setAsked(null)                                                // one press sends it once
    const id = open, now = await send(signal)
    if (signal.aborted) return
    setClips(rows => rows && rows.map(c => c.position === position ? now : c))
    setNotice(now.state === 'binned' ? `Shot ${position} of ${title(id)} is in the bin.` : `Shot ${position} of ${title(id)} is back.`)
    await readList.current(signal)
  })
  const title = (id: string) => nameOf(id, list?.videos.find(v => v.id === id)?.at ?? null)

  return <section className="studio-card studio-segments" aria-labelledby="saved-clips">
    <div className="panel-heading"><h2 id="saved-clips">Saved clips</h2>
      <button type="button" className="secondary" disabled={!!busy} onClick={() => { setOpen(''); setAsked(null); void work('read', readList.current) }}>Refresh</button></div>
    <p className="muted">Each shot as it was rendered, kept privately.{list ? ` Together ${size(list.bytes)}.` : ''} A clip in the bin stays stored and can be taken back at any time; no new video uses it.{list?.noFiles ? ' Single clips cannot be downloaded while the content check is on, because they have no check of their own. Finished videos can.' : ''}</p>
    {notice && <p role="status">{notice}</p>}
    {!list ? !notice && <p role="status">Reading your clips…</p> : !list.videos.length ? <p>No clip yet.</p> : <ul className="studio-versions">
      {list.videos.map(v => <li key={v.id}>
        <button type="button" className="studio-link" aria-expanded={open === v.id} onClick={() => show(v.id)}>{title(v.id)}</button>
        <span className="muted">{v.clips === 1 ? '1 clip' : `${v.clips} clips`}{v.binned ? `, ${v.binned} in the bin` : ''}{v.bytes ? `, ${size(v.bytes)}` : ''}</span>
        {open === v.id && (!clips ? busy === 'read' && <p role="status">Reading…</p> : !clips.length ? <p>No clip of this video was made.</p> : <div className="studio-scroll"><table className="studio-list">
          <thead><tr><th scope="col">Shot</th><th scope="col">Length</th><th scope="col">Saved</th><th scope="col">Size</th><th scope="col"><span className="studio-hidden">Actions</span></th></tr></thead>
          <tbody>{clips.map(c => <tr key={c.position}>
            <th scope="row">Shot {c.position}<span className="muted">{clipState(c)}</span>
              {asked?.position === c.position && <div role="group" aria-label={`Put shot ${c.position} into the bin`}>
                {asked.uses.inUse ? <p>A video that is being made needs this clip. Try again when it is finished.</p> : <>
                  <p>{asked.uses.usedBy.length ? 'These videos use this clip. They keep playing, but can then no longer be made again with it:' : 'No finished video uses this clip.'}</p>
                  {asked.uses.usedBy.length > 0 && <ul>{asked.uses.usedBy.map(u => <li key={u.id}>{nameOf(u.id, u.at)}</li>)}</ul>}
                  <p>Nothing is deleted. The clip stays stored, and you can take it back at any time.</p></>}
                <span className="studio-actions">
                  {!asked.uses.inUse && <button type="button" className="primary" disabled={!!busy} onClick={() => void change(c.position, signal => api.toBin(open, c.position, asked.uses.confirm, signal))}>Put into the bin</button>}
                  <button type="button" className="secondary" onClick={() => setAsked(null)}>Keep it</button></span></div>}</th>
            <td>{c.seconds} s</td><td>{c.savedAt ? dayTime(c.savedAt) : ''}</td><td>{c.bytes ? size(c.bytes) : ''}</td>
            <td><span className="studio-actions">
              {c.state === 'saved' && <>{!list.noFiles && <button type="button" className="secondary" disabled={!!busy} aria-label={`Download shot ${c.position}`} onClick={() => void download(c)}>{busy === 'get' + c.position ? 'Getting it…' : 'Download'}</button>}
                <button type="button" className="secondary" disabled={!!busy} aria-label={`Move shot ${c.position} to the bin`} onClick={() => void ask(c)}>Move to bin…</button></>}
              {c.state === 'binned' && <button type="button" className="secondary" disabled={!!busy} aria-label={`Take shot ${c.position} back`} onClick={() => void change(c.position, signal => api.back(open, c.position, signal))}>Take back</button>}
            </span></td></tr>)}</tbody></table></div>)}
      </li>)}</ul>}
    {!!list?.leftOut && <p role="status">This list is not complete: {list.leftOut === 1 ? '1 older video is' : `${list.leftOut} older videos are`} not shown.</p>}
    {list?.ledgerCut && <p role="status">Only the newest videos are known here by their approval. Older ones appear if a clip of them is saved, perhaps without the right date.</p>}
  </section>
}
