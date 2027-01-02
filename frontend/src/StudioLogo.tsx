import { useEffect, useRef, useState } from 'react'
import { appearanceToSend, appearanceToShow, clock, LANGUAGES, newAppearance, POSITIONS, prepare, smallTask, smallUsd, versionProblem,
  type AppearanceRow, type Ask, type LogoSettings, type Position, type Prepared, type StoredLogo, type Version, type VersionMoney } from './filmVersions.mjs'
import type { FilmsApi } from './secureJourney.mjs'
import { appearancesForShots, MAX_APPEARANCES, shotTimes } from './filmWork.mjs'
import { StudioWaiting } from './StudioWaiting'
import { useWaiting } from './useWaiting'

type Stills = { pictures: { name: string; src: string }[]; cuts: Version['cuts']; hardToSee: Version['hardToSee'] }
const NAMES = ['First', 'Second', 'Third', 'Fourth', 'Fifth', 'Sixth', 'Seventh', 'Eighth', 'Ninth', 'Tenth', 'Eleventh', 'Twelfth'].map(n => n + ' appearance')

// Release 5.4: a logo on a finished video. The description only fills in the form; the form is what is approved.
export function StudioLogo({ films, project, video, seconds, shots, voiceFrom, voiceLeftOut, money, waiting, onSend, onSent }: {
  films: FilmsApi
  project: string
  video: string
  seconds: number
  shots: number[]                    // the length of every shot of the finished video, in order
  voiceFrom: Version | null         // the newest voice-over of this video: it can be kept
  voiceLeftOut: boolean             // the newest one has a voice or a tone of 5.5, which this Studio cannot ask for
  money: VersionMoney | null
  waiting: boolean                   // an approval for this video is still being confirmed
  onSend: (seen: Prepared) => Promise<unknown>
  onSent: () => void                 // only while this page is still open
}) {
  const [first, setFirst] = useState<(StoredLogo & { name: string }) | null>(null)       // as uploaded
  const [logo, setLogo] = useState<StoredLogo | null>(null)                               // as it will be used
  const [how, setHow] = useState({ remove_background: false, white: false })
  const [say, setSay] = useState('')
  const [rows, setRows] = useState<AppearanceRow[]>(() => [newAppearance(seconds)])
  const [keepVoice, setKeepVoice] = useState(true)
  const [stills, setStills] = useState<Stills | null>(null)
  const [seen, setSeen] = useState<Prepared | null>(null)
  const [busy, setBusy] = useState('')
  const [notice, setNotice] = useState('')
  const [picked, setPicked] = useState<ReadonlySet<number>>(new Set())
  const { waiting: line, begin, end, follow } = useWaiting(films)
  const work = useRef<AbortController | null>(null)
  useEffect(() => () => work.current?.abort(), [])

  const voice = keepVoice && voiceFrom?.voice ? { script: voiceFrom.voice.script, languages: voiceFrom.voice.languages.map(r => ({ language: r.language, voice: r.voice })),
    scene_percent: voiceFrom.voice.scene_percent, captions: voiceFrom.voice.captions } : null
  const change = (apply: () => void) => { apply(); setSeen(null); setStills(null); setNotice('') }
  async function during(what: string, job: (signal: AbortSignal) => Promise<void>) {
    if (busy) return
    const task = work.current = new AbortController()
    setBusy(what)
    setNotice('')
    try { await job(task.signal) } catch (cause) { if (!task.signal.aborted) setNotice(cause instanceof Error && cause.name === 'Error' && !('code' in cause) ? cause.message : versionProblem(cause)) }
    finally { if (!task.signal.aborted) { setBusy(''); end() } }
  }
  const settings = (): LogoSettings => {
    if (!logo) throw new Error('Choose a logo file first.')
    return { image: logo.image, appearances: rows.map(r => appearanceToSend(r, seconds)).sort((a, b) => a.start_ms - b.start_ms) }
  }
  const upload = (file: File | undefined) => file && during('Saving the logo…', async signal => {
    const got = await films.uploadLogo(file, signal)
    setFirst({ ...got, name: file.name })
    setLogo(got)
    setHow({ remove_background: false, white: false })
    setSeen(null)
    setStills(null)
  })
  const treat = (next: typeof how) => during('Changing the logo…', async signal => {
    if (!first) return
    setLogo(next.remove_background || next.white ? await films.treatLogo(first.image, next, signal) : first)
    setHow(next)
    setSeen(null)
    setStills(null)
  })
  const fill = () => during('Reading what you want…', async signal => {
    begin('Waiting for the settings from your description')
    const v = await smallTask(films, project, { kind: 'words', quote_id: video, logo: null, voice: null, words: { task: 'logo', description: say.trim().replace(/\s+/g, ' ') } }, follow(signal))
    const got = await films.words(v.id, signal)
    if (got.task === 'logo' && got.appearances) {
      const found = got.appearances.map(a => appearanceToShow(a, seconds))
      change(() => setRows(found))
    } else setNotice('The settings could not be read from this. Say when, where and how large, or fill them in below.')
  })
  const look = () => during('Making test pictures…', async signal => {
    const logo = settings()
    begin('Waiting for the test pictures')
    const v = await smallTask(films, project, { kind: 'stills', quote_id: video, logo, voice: null, words: null }, follow(signal))
    setStills({ pictures: await films.stills(v.id, signal), cuts: v.cuts, hardToSee: v.hardToSee })
  })
  const check = () => during('Checking the price…', async signal => {
    const ask: Ask = { kind: voice ? 'voice' : 'film', quote_id: video, logo: settings(), voice, words: null }
    setSeen(await prepare(films, project, ask, signal))
  })
  const make = () => during('Sending…', async signal => {
    if (!seen) return
    setSeen(null)                                              // one press sends it once; another needs the price again
    await onSend(seen)
    if (!signal.aborted) onSent()
  })
  const times = shotTimes(shots)
  const fillFrom = (chosen: ReadonlySet<number>) => {
    try { const next = appearancesForShots(shots, chosen, rows[0]); change(() => setRows(next)) } catch (cause) { setNotice((cause as Error).message) }
  }
  const put = (at: number, edit: Partial<AppearanceRow>) => change(() => setRows(now => now.map((r, i) => i === at ? { ...r, ...edit } : r)))

  return <div className="studio-two">
    <div className="studio-main">
      <section className="studio-card" aria-labelledby="logo-file">
        <h2 id="logo-file">Logo file</h2>
        {first && logo && <p>{first.name} ({logo.width} × {logo.height})</p>}
        <label className="studio-file">{first ? 'Choose another file' : 'Choose a file'}{' '}<input type="file" accept="image/png,image/jpeg,image/webp" disabled={!!busy}
          onChange={event => { void upload(event.target.files?.[0]); event.target.value = '' }} /></label>
        <p className="muted">PNG, JPEG or WebP, up to 5 MB. Only you can see it.</p>
        {first && <div className="studio-choices">
          <label><input type="checkbox" checked={how.remove_background} disabled={!!busy} onChange={event => void treat({ ...how, remove_background: event.target.checked })} /> Remove plain background</label>
          <label><input type="checkbox" checked={how.white} disabled={!!busy} onChange={event => void treat({ ...how, white: event.target.checked })} /> Make it white</label>
        </div>}
      </section>
      <section className="studio-card" aria-labelledby="logo-say">
        <h2 id="logo-say">Say what you want</h2>
        <textarea rows={3} aria-label="Say what you want" value={say} maxLength={1000} disabled={!!busy} onChange={event => setSay(event.target.value)}
          placeholder="Bottom right for the first three seconds, then fade out. At the end, large in the center while the picture fades to black." />
        <button type="button" className="secondary" disabled={!!busy || !say.trim()} onClick={() => void fill()}>Fill in the settings below</button>
      </section>
      <section className="studio-card" aria-labelledby="logo-shots">
        <h2 id="logo-shots">Choose shots</h2>
        <p className="muted">The times below are filled in for you. Shots side by side share one appearance. Position, size and fade come from the first appearance.</p>
        <div className="studio-choices">{times.map((t, i) => <label key={i}><input type="checkbox" checked={picked.has(i + 1)} disabled={!!busy}
          onChange={event => setPicked(now => { const next = new Set(now); if (event.target.checked) next.add(i + 1); else next.delete(i + 1); return next })} /> Shot {i + 1} <span className="muted">{clock(t.from / 1000)} to {clock(t.to / 1000)}</span></label>)}</div>
        <div className="studio-choices">
          <button type="button" className="secondary" disabled={!!busy || !picked.size} onClick={() => fillFrom(picked)}>Use these shots</button>
          <button type="button" className="secondary" disabled={!!busy} onClick={() => fillFrom(new Set(times.map((_, i) => i + 1)))}>Use the whole video</button>
        </div>
      </section>
      {rows.map((r, i) => <section key={i} className="studio-card" aria-label={NAMES[i]}>
        <div className="panel-heading"><h2>{NAMES[i]}</h2>
          {rows.length > 1 && <button type="button" className="secondary" disabled={!!busy} aria-label={`Remove the ${NAMES[i].toLowerCase()}`} onClick={() => change(() => setRows(now => now.filter((_, at) => at !== i)))}>Remove</button>}</div>
        <div className="studio-fields">
          <label>Appears at<input value={r.from} disabled={!!busy} onChange={event => put(i, { from: event.target.value })} /></label>
          <label>Gone by<input value={r.to} disabled={!!busy} onChange={event => put(i, { to: event.target.value })} /></label>
          <label>Position<select value={r.position} disabled={!!busy} onChange={event => put(i, { position: event.target.value as Position })}>
            {(Object.keys(POSITIONS) as Position[]).map(k => <option key={k} value={k}>{POSITIONS[k]}</option>)}</select></label>
          <label>Size, %<input type="number" min={5} max={80} value={r.size} disabled={!!busy} onChange={event => put(i, { size: event.target.value })} /></label>
          <label>Fade, seconds<input type="number" min={0} max={5} step={0.5} value={r.fade} disabled={!!busy} onChange={event => put(i, { fade: event.target.value })} /></label>
        </div>
        <label><input type="checkbox" checked={r.black} disabled={!!busy} onChange={event => put(i, { black: event.target.checked })} /> Fade the picture to black behind the logo</label>
      </section>)}
      {rows.length < MAX_APPEARANCES && <button type="button" className="studio-add" disabled={!!busy} onClick={() => change(() => setRows(now => [...now, newAppearance(seconds, true)]))}>Add another appearance</button>}
    </div>
    <aside className="studio-card studio-side" aria-label="Preview and cost">
      <h2>Preview</h2>
      {stills ? <>
        {stills.pictures.map((p, i) => <figure key={p.name}><img src={p.src} alt={`Test picture ${i + 1} with the logo`} /></figure>)}
        {stills.cuts.map(c => <p key={`c${c.appearance}-${c.at_ms}`} role="status">The picture cuts at {clock(c.at_ms / 1000)}, while the logo is showing.</p>)}
        {stills.hardToSee.map(c => <p key={`h${c.appearance}-${c.at_ms}`} role="status">At {clock(c.at_ms / 1000)} the logo is about as bright as what is behind it.</p>)}
      </> : <p className="muted">{rows.length <= 3 ? 'Test pictures show the logo at the start, middle and end of each appearance.' : 'Test pictures show the logo in the middle of each appearance.'}</p>}
      <button type="button" className="secondary" disabled={!!busy || !logo} onClick={() => void look()}>Show test pictures</button>
      <StudioWaiting waiting={line} stay />
      {voiceFrom?.voice && <label><input type="checkbox" checked={keepVoice} disabled={!!busy} onChange={event => change(() => setKeepVoice(event.target.checked))} />{' '}
        Keep the voice-over from your last version ({voiceFrom.voice.languages.map(x => LANGUAGES[x.language]).join(', ')})</label>}
      {voiceLeftOut && <p role="status">Your last voice-over uses a voice that this Studio cannot make again. The new version will have the logo only.</p>}
      {seen && <div className="studio-cost" aria-label="Logo price"><span>Most this can cost</span><strong>{smallUsd(seen.preview.maxMicro)}</strong><span className="muted">No text to video charge.</span></div>}
      {seen ? <button type="button" className="primary" disabled={!!busy || waiting || !!seen.same || !!seen.preview.tooLong.length} onClick={() => void make()}>Make the new video</button>
        : <button type="button" className="primary" disabled={!!busy || !logo} onClick={() => void check()}>Check the price</button>}
      {seen?.same && <p role="status">{seen.same.state === 'ready' ? 'You already have exactly this version. It is with the versions of this video.' : 'Exactly this version is being made now.'}</p>}
      {waiting && <p role="status">Studio is still checking whether your last approval for this video arrived. This is decided within about 15 minutes.</p>}
      <p className="muted">The video without the logo is kept.</p>
      {money && <p className="muted">Test pictures and suggestions share a limit of {smallUsd(money.smallDailyMicro)} a day.</p>}
      {busy && <p role="status">{busy}</p>}
      {notice && <p role="alert">{notice}</p>}
    </aside>
  </div>
}
