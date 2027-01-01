import { useEffect, useRef, useState } from 'react'
import { appearanceToSend, appearanceToShow, clock, LANGUAGES, newAppearance, POSITIONS, prepare, smallTask, smallUsd, versionProblem,
  type AppearanceRow, type Ask, type LogoSettings, type Position, type Prepared, type StoredLogo, type Version, type VersionMoney } from './filmVersions.mjs'
import type { FilmsApi } from './secureJourney.mjs'
import { appearancesForShots, MAX_APPEARANCES, shotTimes } from './filmWork.mjs'
import { StudioLogoStage } from './StudioLogoStage'
import { StudioWaiting } from './StudioWaiting'
import { useWaiting } from './useWaiting'

type Stills = { old: boolean; pictures: { name: string; src: string }[]; cuts: Version['cuts']; hardToSee: Version['hardToSee'] }
const NAMES = ['First', 'Second', 'Third', 'Fourth', 'Fifth', 'Sixth', 'Seventh', 'Eighth', 'Ninth', 'Tenth', 'Eleventh', 'Twelfth'].map(n => n + ' appearance')

const SENDING = 'Sending…', SAVING = 'Saving the logo…', CHANGING = 'Changing the logo…'
const CHECK_MS = 900, CHECK_AGAIN_MS = 15000

// Release 5.4: a logo on a finished video. The description only fills in the form; the form is what is approved.
// 5.5 (R241): the form can be edited at any time, also while something is waited for. An estimated price shows at once. The
// server's own price is asked for by itself, and only that one can be approved: each change takes it back.
export function StudioLogo({ films, project, video, seconds, shots, voiceFrom, money, filmMicro = null, waiting, onSend, onSent }: {
  films: FilmsApi
  project: string
  video: string
  seconds: number
  shots: number[]                    // the length of every shot of the finished video, in order
  voiceFrom: Version | null         // the newest voice-over of this video: it can be kept
  money: VersionMoney | null
  filmMicro?: number | null          // the most a logo alone can cost, from the server's price list: an estimate
  waiting: boolean                   // an approval for this video is still being confirmed
  onSend: (seen: Prepared) => Promise<unknown>
  onSent: () => void                 // only while this page is still open
}) {
  const [first, setFirst] = useState<(StoredLogo & { name: string; file: File }) | null>(null)       // as uploaded
  const [logo, setLogo] = useState<StoredLogo | null>(null)                               // as it will be used
  const [how, setHow] = useState({ remove_background: false, white: false })
  const [say, setSay] = useState('')
  const [rows, setRows] = useState<AppearanceRow[]>(() => [newAppearance(seconds)])
  const [keepVoice, setKeepVoice] = useState(true)
  const [stills, setStills] = useState<Stills | null>(null)
  const [priced, setPriced] = useState<{ key: string; got: Prepared } | null>(null)
  const [found, setFound] = useState<AppearanceRow[] | null>(null)          // from the description, while the owner went on editing
  const [again, setAgain] = useState(0)
  const [busy, setBusy] = useState('')
  const [notice, setNotice] = useState('')
  const [picked, setPicked] = useState<ReadonlySet<number>>(new Set())
  const { waiting: line, begin, end, follow } = useWaiting(films)
  const work = useRef<AbortController | null>(null), edits = useRef(0), isClear = useRef(false)
  useEffect(() => () => work.current?.abort(), [])

  const voice = keepVoice && voiceFrom?.voice ? { script: voiceFrom.voice.script, languages: voiceFrom.voice.languages.map(r => ({ language: r.language, voice: r.voice })),
    scene_percent: voiceFrom.voice.scene_percent, captions: voiceFrom.voice.captions, ...(voiceFrom.voice.tone ? { tone: voiceFrom.voice.tone } : {}) } : null
  const change = (apply: () => void) => { edits.current++; apply(); setPriced(null); setStills(null); setNotice('') }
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
  const upload = (file: File | undefined) => file && during(SAVING, async signal => {
    const got = await films.uploadLogo(file, signal)
    edits.current++
    isClear.current = false
    setFirst({ ...got, name: file.name, file })
    setLogo(got)
    setHow({ remove_background: false, white: false })
    setPriced(null)
    setStills(null)
  })
  const treat = (next: typeof how) => during(CHANGING, async signal => {
    if (!first) return
    const was = how
    change(() => setHow(next))                                   // seen at once; the old price is gone before anything is asked
    // the server has the trimmed logo: a badge with solid corners no longer shows there that it was see-through before
    const send = { ...next, remove_background: next.remove_background && !isClear.current }
    try { setLogo(send.remove_background || send.white ? await films.treatLogo(first.image, send, signal) : first) }
    catch (cause) { if (!signal.aborted) setHow(was); throw cause }
    edits.current++
  })
  const fill = () => during('Reading what you want…', async signal => {
    begin('Waiting for the settings from your description')
    const before = edits.current
    const v = await smallTask(films, project, { kind: 'words', quote_id: video, logo: null, voice: null, words: { task: 'logo', description: say.trim().replace(/\s+/g, ' ') } }, follow(signal))
    const got = await films.words(v.id, signal)
    if (got.task === 'logo' && got.appearances) {
      const next = got.appearances.map(a => appearanceToShow(a, seconds))
      if (edits.current === before) change(() => setRows(next))
      else setFound(next)                                        // what was typed meanwhile is never overwritten
    } else setNotice('The settings could not be read from this. Say when, where and how large, or fill them in below.')
  })
  const look = () => during('Making test pictures…', async signal => {
    const logo = settings()
    begin('Waiting for the test pictures')
    const before = edits.current
    const v = await smallTask(films, project, { kind: 'stills', quote_id: video, logo, voice: null, words: null }, follow(signal))
    const pictures = await films.stills(v.id, signal)
    setStills({ old: edits.current !== before, pictures, cuts: v.cuts, hardToSee: v.hardToSee })
  })
  // the server's price for exactly what stands in the form: asked by itself a moment after the last change. Reads only.
  const key = JSON.stringify([logo?.image, rows, voice, voiceFrom?.id, video]), sending = busy === SENDING || busy === SAVING || busy === CHANGING
  // a price belongs to exactly this form and this voice-over: when a newer voice-over arrives meanwhile, it is asked for again
  const seen = priced?.key === key ? priced.got : null
  const wish = useRef<() => Ask>(() => { throw new Error() })
  useEffect(() => { wish.current = () => ({ kind: voice ? 'voice' : 'film', quote_id: video, logo: settings(), voice, words: null }) })
  useEffect(() => {
    if (!logo || sending || seen || waiting) return
    const task = new AbortController()
    let later = 0
    const timer = window.setTimeout(() => {
      void (async () => {
        const mine = edits.current
        let ask: Ask
        try { ask = wish.current() } catch (cause) { setNotice((cause as Error).message); return }
        try {
          const got = await prepare(films, project, ask, task.signal)
          if (!task.signal.aborted && mine === edits.current) { setPriced({ key, got }); setNotice('') }
        } catch (cause) {
          if (task.signal.aborted || mine !== edits.current) return
          setNotice(versionProblem(cause))
          const status = (cause as { status?: number }).status
          if (status === undefined || status === 0 || status >= 500) later = window.setTimeout(() => setAgain(n => n + 1), CHECK_AGAIN_MS)      // the server may still be starting
        }
      })()
    }, CHECK_MS)
    return () => { window.clearTimeout(timer); window.clearTimeout(later); task.abort() }
  }, [films, project, key, sending, seen, waiting, logo, again])
  const estimate = voice ? voiceFrom?.maxMicro ?? null : filmMicro
  const make = () => during(SENDING, async signal => {
    if (!seen) return
    setPriced(null)                                            // one press sends it once; another needs the price again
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
        <textarea rows={3} aria-label="Say what you want" value={say} maxLength={1000} disabled={sending} onChange={event => setSay(event.target.value)}
          placeholder="Bottom right for the first three seconds, then fade out. At the end, large in the center while the picture fades to black." />
        <button type="button" className="secondary" disabled={!!busy || !say.trim()} onClick={() => void fill()}>Fill in the settings below</button>
        {found && <p role="status">The settings from your description are here. You changed the form meanwhile, so they were not filled in.{' '}
          <button type="button" className="secondary" onClick={() => { change(() => setRows(found)); setFound(null) }}>Use them</button>{' '}<button type="button" className="secondary" onClick={() => setFound(null)}>Keep mine</button></p>}
      </section>
      <section className="studio-card" aria-labelledby="logo-shots">
        <h2 id="logo-shots">Choose shots</h2>
        <p className="muted">The times below are filled in for you. Shots side by side share one appearance. Position, size and fade come from the first appearance.</p>
        <div className="studio-choices">{times.map((t, i) => <label key={i}><input type="checkbox" checked={picked.has(i + 1)} disabled={sending}
          onChange={event => setPicked(now => { const next = new Set(now); if (event.target.checked) next.add(i + 1); else next.delete(i + 1); return next })} /> Shot {i + 1} <span className="muted">{clock(t.from / 1000)} to {clock(t.to / 1000)}</span></label>)}</div>
        <div className="studio-choices">
          <button type="button" className="secondary" disabled={sending || !picked.size} onClick={() => fillFrom(picked)}>Use these shots</button>
          <button type="button" className="secondary" disabled={sending} onClick={() => fillFrom(new Set(times.map((_, i) => i + 1)))}>Use the whole video</button>
        </div>
      </section>
      {rows.map((r, i) => <section key={i} className="studio-card" aria-label={NAMES[i]}>
        <div className="panel-heading"><h2>{NAMES[i]}</h2>
          {rows.length > 1 && <button type="button" className="secondary" disabled={sending} aria-label={`Remove the ${NAMES[i].toLowerCase()}`} onClick={() => change(() => setRows(now => now.filter((_, at) => at !== i)))}>Remove</button>}</div>
        <div className="studio-fields">
          <label>Appears at<input value={r.from} disabled={sending} onChange={event => put(i, { from: event.target.value })} /></label>
          <label>Gone by<input value={r.to} disabled={sending} onChange={event => put(i, { to: event.target.value })} /></label>
          <label>Position<select value={r.position} disabled={sending} onChange={event => put(i, { position: event.target.value as Position })}>
            {(Object.keys(POSITIONS) as Position[]).map(k => <option key={k} value={k}>{POSITIONS[k]}</option>)}</select></label>
          <label>Size, %<input type="number" min={5} max={80} value={r.size} disabled={sending} onChange={event => put(i, { size: event.target.value })} /></label>
          <label>Fade, seconds<input type="number" min={0} max={5} step={0.5} value={r.fade} disabled={sending} onChange={event => put(i, { fade: event.target.value })} /></label>
        </div>
        <label><input type="checkbox" checked={r.black} disabled={sending} onChange={event => put(i, { black: event.target.checked })} /> Fade the picture to black behind the logo</label>
      </section>)}
      {rows.length < MAX_APPEARANCES && <button type="button" className="studio-add" disabled={sending} onClick={() => change(() => setRows(now => [...now, newAppearance(seconds, true)]))}>Add another appearance</button>}
    </div>
    <aside className="studio-card studio-side" aria-label="Preview and cost">
      <h2>Preview</h2>
      {first && <StudioLogoStage file={first.file} how={how} row={rows[0]} onClear={clear => { isClear.current = clear }} />}
      {first && <p className="muted">This shows the size and place of the first appearance as you edit. Test pictures show it on your own video.</p>}
      {stills?.old && <p role="status">These test pictures show your settings from before your last change.</p>}
      {stills ? <>
        {stills.pictures.map((p, i) => <figure key={p.name}><img src={p.src} alt={`Test picture ${i + 1} with the logo`} /></figure>)}
        {stills.cuts.map(c => <p key={`c${c.appearance}-${c.at_ms}`} role="status">The picture cuts at {clock(c.at_ms / 1000)}, while the logo is showing.</p>)}
        {stills.hardToSee.map(c => <p key={`h${c.appearance}-${c.at_ms}`} role="status">At {clock(c.at_ms / 1000)} the logo is about as bright as what is behind it.</p>)}
      </> : <p className="muted">{rows.length <= 3 ? 'Test pictures show the logo at the start, middle and end of each appearance.' : 'Test pictures show the logo in the middle of each appearance.'}</p>}
      <button type="button" className="secondary" disabled={!!busy || !logo} onClick={() => void look()}>Show test pictures</button>
      <StudioWaiting waiting={line} stay />
      {voiceFrom?.voice && <label><input type="checkbox" checked={keepVoice} disabled={sending} onChange={event => change(() => setKeepVoice(event.target.checked))} />{' '}
        Keep the voice-over from your last version ({voiceFrom.voice.languages.map(x => LANGUAGES[x.language]).join(', ')})</label>}
      {(seen || estimate !== null) && logo && <div className="studio-cost" aria-label="Logo price"><span>{seen ? 'Most this can cost' : 'Estimated price'}</span><strong>{smallUsd(seen ? seen.preview.maxMicro : estimate!)}</strong>
        <span className="muted">{seen ? 'No text to video charge.' : 'An estimate. The exact price is being confirmed.'}</span></div>}
      <button type="button" className="primary" disabled={!seen || sending || waiting || !!seen.same || !!seen.preview.tooLong.length} onClick={() => void make()}>
        {seen ? `Make the new video for at most ${smallUsd(seen.preview.maxMicro)}` : !logo ? 'Choose a logo file first' : 'Confirming the price…'}</button>
      {seen?.same && <p role="status">{seen.same.state === 'ready' ? 'You already have exactly this version. It is with the versions of this video.' : 'Exactly this version is being made now.'}</p>}
      {waiting && <p role="status">Studio is still checking whether your last approval for this video arrived. This is decided within about 15 minutes.</p>}
      <p className="muted">The video without the logo is kept.</p>
      {money && <p className="muted">Test pictures and suggestions share a limit of {smallUsd(money.smallDailyMicro)} a day.</p>}
      {busy && <p role="status">{busy}</p>}
      {notice && <p role="alert">{notice}</p>}
    </aside>
  </div>
}
