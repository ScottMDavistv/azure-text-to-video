import { useEffect, useRef, useState } from 'react'
import { clock, LANGUAGES, MAX_SCRIPT_CHARS, prepare, shorterBy, smallTask, smallUsd, SPEAKERS, speakingSeconds, versionProblem, voiceOf,
  type Ask, type Language, type Prepared, type Speaker, type Version, type VersionMoney } from './filmVersions.mjs'
import type { FilmsApi } from './secureJourney.mjs'

type Line = { shot: number | null; text: Partial<Record<Language, string>> }
const CODES = Object.keys(LANGUAGES) as Language[]

// Release 5.4: a voice-over from the owner's own script. Translations are suggestions the owner reads, changes and
// approves; nothing is spoken before that. The picture is never made again.
export function StudioVoice({ films, project, video, seconds, logoFrom, money, waiting, onSend, onSent }: {
  films: FilmsApi
  project: string
  video: string
  seconds: number
  logoFrom: Version | null          // the newest version with a logo: it can be kept
  money: VersionMoney | null
  waiting: boolean                   // an approval for this video is still being confirmed
  onSend: (seen: Prepared) => Promise<unknown>
  onSent: () => void                 // only while this page is still open
}) {
  const [script, setScript] = useState('')
  const [lines, setLines] = useState<Line[] | null>(null)
  const [source, setSource] = useState<Language>('en')                 // the language the script is written in
  const [chosen, setChosen] = useState<readonly Language[]>([])
  const [approved, setApproved] = useState<readonly Language[]>([])
  const [speaker, setSpeaker] = useState<Speaker>('female')
  const [scene, setScene] = useState(25)
  const [captions, setCaptions] = useState(false)
  const [keepLogo, setKeepLogo] = useState(true)
  const [busy, setBusy] = useState('')
  const [notice, setNotice] = useState('')
  const [seen, setSeen] = useState<Prepared | null>(null)
  const [shorter, setShorter] = useState<{ language: Language; line: number; text: string } | null>(null)
  const work = useRef<AbortController | null>(null)
  useEffect(() => () => work.current?.abort(), [])

  const languages: Language[] = [source, ...chosen]
  const missing = lines ? chosen.filter(c => lines.some(l => !l.text[c]?.trim())) : []
  const unread = chosen.filter(c => !missing.includes(c) && !approved.includes(c))
  const logo = keepLogo && logoFrom?.logo ? { image: logoFrom.logo.image, appearances: logoFrom.logo.appearances } : null
  const change = (apply: () => void) => { apply(); setSeen(null); setShorter(null); setNotice('') }

  async function during(what: string, job: (signal: AbortSignal) => Promise<void>) {
    if (busy) return
    const task = work.current = new AbortController()
    setBusy(what)
    setNotice('')
    try { await job(task.signal) } catch (cause) { if (!task.signal.aborted) setNotice(versionProblem(cause)) }
    finally { if (!task.signal.aborted) setBusy('') }
  }
  async function pick(file: File | undefined) {
    if (!file) return
    if (file.size > 4 * MAX_SCRIPT_CHARS) { setNotice('This file is too large. Use plain text of up to 20,000 characters.'); return }
    const text = await file.text()
    change(() => { setScript(text); setLines(null) })
  }
  const kept = (signal: AbortSignal, codes: readonly Language[]) => films.keepScript({ source,
    lines: (lines ?? []).map(l => ({ shot: l.shot, text: Object.fromEntries(codes.map(c => [c, (l.text[c] ?? '').trim()])) })) }, signal)
  const read = () => during('Reading the script…', async signal => {
    const got = await films.parseScript(script, signal)
    setLines(got.map(l => ({ shot: l.shot, text: { [source]: l.text } })))
    setApproved([])
    setSeen(null)
  })
  const translate = () => during('Translating. This can take a few minutes…', async signal => {
    const name = await kept(signal, [source])
    const v = await smallTask(films, project, { kind: 'words', quote_id: video, logo: null, voice: null, words: { task: 'translate', script: name, to: missing } }, { signal })
    const words = await films.words(v.id, signal)
    if (words.task !== 'translate') return
    setLines(now => now && now.map((l, i) => ({ ...l, text: { ...l.text, ...Object.fromEntries(missing.map(c => [c, words.lines[c]?.[i] ?? ''])) } })))
    setSeen(null)
  })
  const check = () => during('Checking the length and the price…', async signal => {
    const name = await kept(signal, languages)
    const ask: Ask = { kind: 'voice', quote_id: video, logo, words: null,
      voice: { script: name, languages: languages.map(c => ({ language: c, voice: voiceOf(c, speaker) })), scene_percent: scene, captions } }
    setSeen(await prepare(films, project, ask, signal))
  })
  const suggest = (language: Language, line: number, overMs: number) => during('Looking for a shorter wording…', async signal => {
    const words = lines?.[line - 1].text[language] ?? ''
    const name = await kept(signal, languages)
    const v = await smallTask(films, project, { kind: 'words', quote_id: video, logo: null, voice: null,
      words: { task: 'shorten', script: name, language, line, characters: shorterBy(language, words, overMs) } }, { signal })
    const got = await films.words(v.id, signal)
    if (got.task === 'shorten' && got.line) setShorter({ language, line, text: got.line })
    else setNotice('No shorter wording was found. Change the line yourself.')
  })
  const make = () => during('Sending…', async signal => {
    if (!seen) return
    setSeen(null)                                              // one press sends it once; another needs the price again
    await onSend(seen)
    if (!signal.aborted) onSent()
  })
  const write = (language: Language, at: number, text: string) => change(() => {
    setLines(now => now && now.map((l, i) => i === at ? { ...l, text: { ...l.text, [language]: text } } : l))
    setApproved(now => now.filter(c => c !== language))
  })
  const place = (l: Line, i: number) => l.shot === null ? `Line ${i + 1}` : `Line ${i + 1}, shot ${l.shot}`
  const long = (c: Language) => seen?.preview.tooLong.find(r => r.language === c)
  const lineText = (c: Language, line: number) => lines?.[line - 1]?.text[c] ?? ''

  return <div className="studio-two">
    <div className="studio-main">
      <section className="studio-card" aria-labelledby="voice-script">
        <h2 id="voice-script">Your script</h2>
        <label className="studio-file">Upload a text file{' '}<input type="file" accept=".txt,text/plain" disabled={!!busy}
          onChange={event => { void pick(event.target.files?.[0]); event.target.value = '' }} /></label>
        <label>This script is written in{' '}<select value={source} disabled={!!busy} onChange={event => change(() => {
          const next = event.target.value as Language
          setSource(next)
          setChosen(now => now.filter(c => c !== next))
          setLines(null)
          setApproved([])
        })}>{CODES.map(c => <option key={c} value={c}>{LANGUAGES[c]}</option>)}</select></label>
        <textarea aria-label="Script" lang={source} dir="auto" rows={6} value={script} maxLength={MAX_SCRIPT_CHARS} disabled={!!busy}
          onChange={event => change(() => { setScript(event.target.value); setLines(null) })} />
        <p className="muted">Start a line with “Shot 3:” to tie it to a shot. Without marks, the script reads straight through. Only you can see it.</p>
        {!lines && <button type="button" className="primary" disabled={!!busy || !script.trim()} onClick={() => void read()}>Use this script</button>}
      </section>
      <section className="studio-card" aria-labelledby="voice-languages">
        <h2 id="voice-languages">Languages</h2>
        <p>{LANGUAGES[source]}, the language of your script, is always made. Add any of these:</p>
        <div className="studio-choices">{CODES.filter(c => c !== source).map(c => <label key={c}><input type="checkbox" checked={chosen.includes(c)} disabled={!!busy}
          onChange={event => change(() => setChosen(now => event.target.checked ? [...now, c] : now.filter(x => x !== c)))} /> {LANGUAGES[c]}</label>)}</div>
        {lines && missing.length > 0 && <button type="button" className="primary" disabled={!!busy} onClick={() => void translate()}>Translate</button>}
      </section>
      {lines && <section className="studio-card" aria-labelledby="voice-check">
        <h2 id="voice-check">Check before you pay</h2>
        <div className="studio-scroll"><table>
          <thead><tr><th scope="col">Language</th><th scope="col">Speaking time, about</th><th scope="col">Fits the video?</th><th scope="col">Translation</th></tr></thead>
          <tbody>{languages.map(c => <tr key={c}>
            <th scope="row">{LANGUAGES[c]}</th>
            <td>{missing.includes(c) ? '' : clock(speakingSeconds(c, lines.map(l => l.text[c] ?? '')))}</td>
            <td>{!seen ? 'Not checked yet' : long(c) ? <strong>{long(c)!.count} {long(c)!.count === 1 ? 'line is' : 'lines are'} too long</strong> : 'Fits'}</td>
            <td>{c === source ? 'Your own words' : missing.includes(c) ? 'Not translated yet' : approved.includes(c) ? 'Approved' : 'Read and approve it below'}</td>
          </tr>)}</tbody>
        </table></div>
        {seen?.preview.tooLong.map(r => <div key={r.language} className="studio-long">
          <h3>{LANGUAGES[r.language]}: too long</h3>
          <ul>{r.lines.map(x => <li key={x.line}>
            <span>Line {x.line}, about {(x.overMs / 1000).toFixed(1)} seconds too long: </span><span lang={r.language} dir="auto">{lineText(r.language, x.line)}</span>{' '}
            {lineText(r.language, x.line).length > 6 && <button type="button" className="secondary" disabled={!!busy} aria-label={`Suggest shorter wording, ${LANGUAGES[r.language]} line ${x.line}`}
              onClick={() => void suggest(r.language, x.line, x.overMs)}>Suggest shorter wording</button>}
            {shorter?.language === r.language && shorter.line === x.line && <p>Shorter wording: <span lang={r.language} dir="auto">{shorter.text}</span>{' '}
              <button type="button" className="primary" onClick={() => write(r.language, x.line - 1, shorter.text)}>Use the shorter wording</button></p>}
          </li>)}</ul>
          {r.count > r.lines.length && <p>And {r.count - r.lines.length} more.</p>}
        </div>)}
        {languages.map(c => !missing.includes(c) && <details key={c} open={unread.includes(c) || !!long(c)}>
          <summary>{c === source ? `${LANGUAGES[c]} lines` : `${LANGUAGES[c]} translation`}</summary>
          {lines.map((l, i) => <label key={i} className="studio-line">{place(l, i)}{c !== source && <span className="muted" lang={source} dir="auto"> {l.text[source]}</span>}
            <textarea rows={2} lang={c} dir="auto" aria-label={`${LANGUAGES[c]}, line ${i + 1}`} value={l.text[c] ?? ''} disabled={!!busy} onChange={event => write(c, i, event.target.value)} /></label>)}
          {c !== source && !approved.includes(c) && <button type="button" className="primary" disabled={!!busy}
            onClick={() => change(() => setApproved(now => [...now, c]))}>Approve the {LANGUAGES[c]} translation</button>}
        </details>)}
      </section>}
    </div>
    <aside className="studio-card studio-side" aria-label="Voice and cost">
      <h2>Voice</h2>
      <label>Who speaks?{' '}<select value={speaker} disabled={!!busy} onChange={event => change(() => setSpeaker(event.target.value as Speaker))}>
        {(Object.keys(SPEAKERS) as Speaker[]).map(k => <option key={k} value={k}>{SPEAKERS[k]}</option>)}</select></label>
      <label>Scene sounds under the voice: {scene}%<input type="range" min="0" max="100" step="5" value={scene} disabled={!!busy} onChange={event => change(() => setScene(Number(event.target.value)))} /></label>
      <label><input type="checkbox" checked={captions} disabled={!!busy} onChange={event => change(() => setCaptions(event.target.checked))} /> Make captions in each language</label>
      {logoFrom && <label><input type="checkbox" checked={keepLogo} disabled={!!busy} onChange={event => change(() => setKeepLogo(event.target.checked))} /> Keep the logo from your last version</label>}
      {seen && <div className="studio-cost" aria-label="Voice-over price"><span>Most this can cost</span><strong>{smallUsd(seen.preview.maxMicro)}</strong>
        <span className="muted">{languages.length} {languages.length === 1 ? 'language' : 'languages'}, for the {seconds}-second video. No text to video charge.</span></div>}
      {!seen ? <button type="button" className="primary" disabled={!!busy || !lines || !!missing.length || !!unread.length || lines.some(l => !l.text[source]?.trim())} onClick={() => void check()}>Check length and price</button>
        : <button type="button" className="primary" disabled={!!busy || waiting || !!seen.same || !!seen.preview.tooLong.length} onClick={() => void make()}>Make the voice-over</button>}
      {seen?.same && <p role="status">{seen.same.state === 'ready' ? 'You already have exactly this voice-over. It is with the versions of this video.' : 'Exactly this voice-over is being made now.'}</p>}
      {waiting && <p role="status">Studio is still checking whether your last approval for this video arrived. This is decided within about 15 minutes.</p>}
      {!lines ? <p className="muted">Start with your script.</p> : missing.length ? <p className="muted">Translate first, or remove a language.</p>
        : unread.length ? <p className="muted">Read and approve the {LANGUAGES[unread[0]]} translation first.</p> : seen?.preview.tooLong.length ? <p className="muted">Shorten the lines that do not fit, then check again.</p> : null}
      {money && <p className="muted">Translations and suggestions share a limit of {smallUsd(money.smallDailyMicro)} a day.</p>}
      {busy && <p role="status">{busy}</p>}
      {notice && <p role="alert">{notice}</p>}
    </aside>
  </div>
}
