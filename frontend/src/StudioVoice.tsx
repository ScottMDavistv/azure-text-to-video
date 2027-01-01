import { useEffect, useRef, useState } from 'react'
import { clock, finished, LANGUAGES, MAX_SCRIPT_CHARS, prepare, shorterBy, smallTask, smallUsd, SPEAKERS, speakingSeconds, TONES, versionProblem, voiceOf,
  type Ask, type HdVoices, type Language, type Prepared, type Speaker, type Tone, type Tones, type Version, type VersionMoney } from './filmVersions.mjs'
import { StudioReleaseItems } from './StudioRelease'
import type { FilmsApi } from './secureJourney.mjs'
import { askedOf, matchLanguages, readLanguageFile, scriptOf, voiceDraft, withTranslation, writeLanguageFile, type VoiceTask } from './filmWork.mjs'
import { StudioWaiting } from './StudioWaiting'
import { useWaiting } from './useWaiting'

type Line = { shot: number | null; text: Partial<Record<Language, string>> }
const CODES = Object.keys(LANGUAGES) as Language[]

// Release 5.4: a voice-over from the owner's own script. Translations are suggestions the owner reads, changes and
// approves; nothing is spoken before that. The picture is never made again.
export function StudioVoice({ films, owner, project, video, seconds, logoFrom, money, hd, tones, waiting, onSend, onSent, saveFile }: {
  films: FilmsApi
  owner: string
  project: string
  video: string
  seconds: number
  logoFrom: Version | null          // the newest version with a logo: it can be kept
  money: VersionMoney | null
  hd: HdVoices                       // the more natural voices the server offers; null: none
  tones: Tones                       // how the voice may speak, for the languages where that was tried
  waiting: boolean                   // an approval for this video is still being confirmed
  onSend: (seen: Prepared) => Promise<unknown>
  onSent: () => void                 // only while this page is still open
  saveFile: (blob: Blob, name: string) => void
}) {
  // what was typed here before a reload, kept in this tab only
  const [draft] = useState(() => voiceDraft({ storage: () => window.sessionStorage, owner, project, video }))
  const [old] = useState(() => draft.read())
  const [script, setScript] = useState(old?.script ?? '')
  const [lines, setLines] = useState<Line[] | null>(old?.lines ?? null)
  const [source, setSource] = useState<Language>(old?.source ?? 'en')                 // the language the script is written in
  const [chosen, setChosen] = useState<readonly Language[]>(old?.chosen ?? [])
  const [approved, setApproved] = useState<readonly Language[]>(old?.approved ?? [])
  const [speaker, setSpeaker] = useState<Speaker>(old?.speaker ?? 'female')
  const [tone, setTone] = useState<Tone | ''>(old?.tone ?? '')
  const [scene, setScene] = useState(old?.scene ?? 25)
  const [captions, setCaptions] = useState(old?.captions ?? false)
  const [task, setTask] = useState<VoiceTask | null>(old?.task ?? null)              // a translation that was sent and is not here yet
  const [unkept] = useState(() => !draft.works())
  const { waiting: line, begin, end, follow } = useWaiting(films)
  const [keepLogo, setKeepLogo] = useState(true)
  const [busy, setBusy] = useState('')
  const [notice, setNotice] = useState('')
  const [refused, setRefused] = useState<unknown>(null)                 // what the last notice was about, for a false alarm
  const [seen, setSeen] = useState<Prepared | null>(null)
  const [shorter, setShorter] = useState<{ language: Language; line: number; text: string } | null>(null)
  const work = useRef<AbortController | null>(null)
  useEffect(() => () => work.current?.abort(), [])
  useEffect(() => {
    if (!script && !lines) draft.clear()
    else draft.write({ script, lines, source, chosen, approved, speaker, tone, scene, captions, task })
  }, [draft, script, lines, source, chosen, approved, speaker, tone, scene, captions, task])

  const languages: Language[] = [source, ...chosen]
  const toned = languages.filter(c => tones[c]?.length), offered = toned.length ? tones[toned[0]]! : [], spokenTone = tone && offered.includes(tone) ? tone : ''
  const missing = lines ? chosen.filter(c => lines.some(l => !l.text[c]?.trim())) : []
  const unread = chosen.filter(c => !missing.includes(c) && !approved.includes(c))
  const logo = keepLogo && logoFrom?.logo ? { image: logoFrom.logo.image, appearances: logoFrom.logo.appearances } : null
  const change = (apply: () => void) => { apply(); setSeen(null); setShorter(null); setNotice('') }

  async function during(what: string, job: (signal: AbortSignal) => Promise<void>) {
    if (busy) return
    const task = work.current = new AbortController()
    setBusy(what)
    setNotice('')
    setRefused(null)
    try { await job(task.signal) } catch (cause) { if (!task.signal.aborted) { setRefused(cause); setNotice(cause instanceof Error && ('file' in cause || cause.name === 'Error' && !('code' in cause) && !('status' in cause)) ? cause.message : versionProblem(cause)) } }
    finally { if (!task.signal.aborted) { setBusy(''); end() } }
  }
  async function pick(file: File | undefined) {
    if (!file) return
    if (file.size > 4 * MAX_SCRIPT_CHARS) { setNotice('This file is too large. Use plain text of up to 20,000 characters.'); return }
    await during('Reading the file…', async signal => {
      const text = await file.text(), got = readLanguageFile(text)
      if (!got) { change(() => { setScript(text); setLines(null); setApproved([]) }); return }
      // a file with languages: the script in it, or the one that is used here already
      const own = scriptOf(got, source)
      if (!own && !lines) throw new Error(`Use your script first, or put it into the file under “${LANGUAGES[source]}”. Nothing was changed.`)
      const base: Line[] = own ? (await films.parseScript(own, signal)).map(l => ({ shot: l.shot, text: { [source]: l.text } })) : lines!
      const found = Object.keys(got).length === 1 && own ? {} : matchLanguages(got, base, source), codes = CODES.filter(c => found[c])
      change(() => {
        if (own) setScript(own)
        setLines(base.map((l, i) => ({ ...l, text: { ...(own ? {} : l.text), [source]: l.text[source] ?? '', ...Object.fromEntries(codes.map(c => [c, found[c]![i]])) } })))
        setChosen(now => [...now, ...codes.filter(c => !now.includes(c))])
        setApproved(now => own ? [] : now.filter(c => !codes.includes(c)))
      })
      setNotice(codes.length ? `Filled in from the file: ${codes.map(c => LANGUAGES[c]).join(', ')}. Read and approve each one below.` : 'The script was read from the file.')
    })
  }
  const kept = (signal: AbortSignal, codes: readonly Language[]) => films.keepScript({ source,
    lines: (lines ?? []).map(l => ({ shot: l.shot, text: Object.fromEntries(codes.map(c => [c, (l.text[c] ?? '').trim()])) })) }, signal)
  const read = () => during('Reading the script…', async signal => {
    const got = await films.parseScript(script, signal)
    setLines(got.map(l => ({ shot: l.shot, text: { [source]: l.text } })))
    setApproved([])
    setSeen(null)
  })
  const names = (codes: readonly Language[]) => codes.map(c => LANGUAGES[c]).join(', ')
  async function translated(sent: VoiceTask, signal: AbortSignal) {
    const words = await films.words(sent.id, signal)
    setTask(null)
    if (words.task !== 'translate') return
    // nothing can be typed while the page waits, so these are the lines that stand there now
    const got = withTranslation(lines, source, sent, words.lines)
    setLines(got.lines)
    setApproved(now => now.filter(c => !got.filled.includes(c)))   // whatever was approved before: this text was not read yet
    setSeen(null)
    if (got.left.length) setNotice(`An older translation arrived and was not used for ${names(got.left)}, because the text was changed after it was asked for. Your own text is still there.`)
  }
  /** Only the server ends a task; then the page forgets it. A lost connection does not. */
  const over = (cause: unknown) => { if (cause instanceof Error && ('version' in cause || (cause as { status?: number }).status === 404)) setTask(null); throw cause }
  const translate = () => during('Translating…', async signal => {
    const to = [...missing], at = Date.now(), of = askedOf(lines ?? [], source, to)
    begin(`Waiting for the translation: ${names(to)}`, at)
    const name = await kept(signal, [source]), options = follow(signal)
    const v = await smallTask(films, project, { kind: 'words', quote_id: video, logo: null, voice: null, words: { task: 'translate', script: name, to } },
      { ...options, sent: id => { options.sent(id); setTask({ id, to, at, of }) } }).catch(over)
    await translated({ id: v.id, to, at, of }, signal)
  })
  // a translation that was still under way when the page was left: only read, never asked for again
  const again = useRef(() => {})
  useEffect(() => { again.current = () => { if (task) void during('Translating…', async signal => {
    begin(`Waiting for the translation: ${names(task.to)}`, task.at)
    await finished(films.read, task.id, follow(signal, task.id)).catch(over)
    await translated(task, signal)
  }) } })
  useEffect(() => { again.current() }, [])
  const check = () => during('Checking the length and the price…', async signal => {
    const name = await kept(signal, languages)
    const ask: Ask = { kind: 'voice', quote_id: video, logo, words: null,
      voice: { script: name, languages: languages.map(c => ({ language: c, voice: voiceOf(c, speaker, hd) })), scene_percent: scene, captions, ...(spokenTone ? { tone: spokenTone } : {}) } }
    setSeen(await prepare(films, project, ask, signal))
  })
  const suggest = (language: Language, line: number, overMs: number) => during('Looking for a shorter wording…', async signal => {
    begin(`Waiting for a shorter wording: ${LANGUAGES[language]}, line ${line}`)
    const words = lines?.[line - 1].text[language] ?? ''
    const name = await kept(signal, languages)
    const v = await smallTask(films, project, { kind: 'words', quote_id: video, logo: null, voice: null,
      words: { task: 'shorten', script: name, language, line, characters: shorterBy(language, words, overMs) } }, follow(signal))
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
        <p className="muted">Start a line with “Shot 3:” to tie it to a shot. Without marks, the script reads straight through. Only you can see it. One file can also hold the translations: put the language, like “French”, on a line of its own above each one.</p>
        {unkept && <p role="status">This browser does not keep your text. A reload of this page would lose it.</p>}
        {!lines && <button type="button" className="primary" disabled={!!busy || !script.trim()} onClick={() => void read()}>Use this script</button>}
      </section>
      <section className="studio-card" aria-labelledby="voice-languages">
        <h2 id="voice-languages">Languages</h2>
        <p>{LANGUAGES[source]}, the language of your script, is always made. Add any of these:</p>
        <div className="studio-choices">{CODES.filter(c => c !== source).map(c => <label key={c}><input type="checkbox" checked={chosen.includes(c)} disabled={!!busy}
          onChange={event => change(() => setChosen(now => event.target.checked ? [...now, c] : now.filter(x => x !== c)))} /> {LANGUAGES[c]}</label>)}</div>
        {lines && missing.length > 0 && <button type="button" className="primary" disabled={!!busy} onClick={() => void translate()}>Translate</button>}
        <StudioWaiting waiting={line} stay={!task} />
        {lines && <div className="studio-choices">
          <label className="studio-file">Fill in translations from a file{' '}<input type="file" accept=".txt,text/plain" disabled={!!busy}
            onChange={event => { void pick(event.target.files?.[0]); event.target.value = '' }} /></label>
          <button type="button" className="secondary" disabled={!!busy} onClick={() => saveFile(new Blob([writeLanguageFile(lines, languages)], { type: 'text/plain;charset=utf-8' }), 'voice-over texts.txt')}>Download all texts</button>
        </div>}
      </section>
      {lines && <section className="studio-card" aria-labelledby="voice-check">
        <h2 id="voice-check">Check before you pay</h2>
        <div className="studio-scroll"><table>
          <thead><tr><th scope="col">Language</th><th scope="col">Speaking time, about</th><th scope="col">Fits the video?</th><th scope="col">Translation</th></tr></thead>
          <tbody>{languages.map(c => <tr key={c}>
            <th scope="row">{LANGUAGES[c]}</th>
            <td>{missing.includes(c) ? '' : clock(speakingSeconds(c, lines.map(l => l.text[c] ?? '')))}</td>
            <td>{!seen ? 'Not checked yet' : long(c) ? <strong>{long(c)!.count} {long(c)!.count === 1 ? 'line is' : 'lines are'} too long</strong> : 'Fits'}</td>
            <td>{c === source ? 'Your own words' : task?.to.includes(c) && missing.includes(c) ? 'Translating…' : missing.includes(c) ? lines.some(l => l.text[c]?.trim()) ? 'A line is empty' : 'Not translated yet' : approved.includes(c) ? 'Approved' : 'Read and approve it below'}</td>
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
        {languages.map(c => (c === source || lines.some(l => l.text[c] !== undefined)) && <details key={c} open={unread.includes(c) || !!long(c) || missing.includes(c)}>
          <summary>{c === source ? `${LANGUAGES[c]} lines` : `${LANGUAGES[c]} translation`}</summary>
          {lines.map((l, i) => <label key={i} className="studio-line">{place(l, i)}{c !== source && <span className="muted" lang={source} dir="auto"> {l.text[source]}</span>}
            <textarea rows={2} lang={c} dir="auto" aria-label={`${LANGUAGES[c]}, line ${i + 1}`} value={l.text[c] ?? ''} disabled={!!busy} onChange={event => write(c, i, event.target.value)} /></label>)}
          {missing.includes(c) && <p role="status">{lines.filter(l => !l.text[c]?.trim()).length === 1 ? 'One line is empty.' : 'Some lines are empty.'} Write it, or translate again.</p>}
          {c !== source && !missing.includes(c) && !approved.includes(c) && <button type="button" className="primary" disabled={!!busy}
            onClick={() => change(() => setApproved(now => [...now, c]))}>Approve the {LANGUAGES[c]} translation</button>}
        </details>)}
      </section>}
    </div>
    <aside className="studio-card studio-side" aria-label="Voice and cost">
      <h2>Voice</h2>
      <label>Who speaks?{' '}<select value={speaker} disabled={!!busy} onChange={event => change(() => setSpeaker(event.target.value as Speaker))}>
        {(Object.keys(SPEAKERS) as Speaker[]).map(k => <option key={k} value={k}>{SPEAKERS[k]}</option>)}</select></label>
      {offered.length > 0 && <label>How?{' '}<select value={spokenTone} disabled={!!busy} onChange={event => change(() => setTone(event.target.value as Tone | ''))}>
        <option value="">As usual</option>{offered.map(t => <option key={t} value={t}>{TONES[t]}</option>)}</select></label>}
      {spokenTone && languages.length > toned.length && <p className="muted">Only {names(toned)} can be spoken this way. The other languages are spoken as usual.</p>}
      {hd && languages.some(c => !hd[c]) && <p className="muted">{languages.filter(c => !hd[c]).map(c => LANGUAGES[c]).join(', ')}: there is no natural-sounding voice yet. The standard voice speaks.</p>}
      <label>Scene sounds under the voice: {scene}%<input type="range" min="0" max="100" step="5" value={scene} disabled={!!busy} onChange={event => change(() => setScene(Number(event.target.value)))} /></label>
      <label><input type="checkbox" checked={captions} disabled={!!busy} onChange={event => change(() => setCaptions(event.target.checked))} /> Make captions in each language</label>
      {logoFrom && <label><input type="checkbox" checked={keepLogo} disabled={!!busy} onChange={event => change(() => setKeepLogo(event.target.checked))} /> Keep the logo from your last version</label>}
      {seen && <div className="studio-cost" aria-label="Voice-over price"><span>Most this can cost</span><strong>{smallUsd(seen.preview.maxMicro)}</strong>
        <span className="muted">{languages.length} {languages.length === 1 ? 'language' : 'languages'}, for the {seconds}-second video. No text to video charge.</span></div>}
      {!seen ? <button type="button" className="primary" disabled={!!busy || !lines || !!missing.length || !!unread.length || lines.some(l => !l.text[source]?.trim())} onClick={() => void check()}>Check length and price</button>
        : <button type="button" className="primary" disabled={!!busy || waiting || !!seen.same || !!seen.preview.tooLong.length} onClick={() => void make()}>Make the voice-over</button>}
      {seen?.same && <p role="status">{seen.same.state === 'ready' ? 'You already have exactly this voice-over. It is with the versions of this video.' : 'Exactly this voice-over is being made now.'}</p>}
      {waiting && <p role="status">Studio is still checking whether your last approval for this video arrived. This is decided within about 15 minutes.</p>}
      {!lines ? <p className="muted">Start with your script.</p> : missing.length ? <p className="muted">{line ? 'Your translations are on their way. See the note under Languages.' : 'Translate first, or remove a language.'}</p>
        : unread.length ? <p className="muted">Read and approve the {LANGUAGES[unread[0]]} translation first.</p> : seen?.preview.tooLong.length ? <p className="muted">Shorten the lines that do not fit, then check again.</p> : null}
      {money && <p className="muted">Translations and suggestions share a limit of {smallUsd(money.smallDailyMicro)} a day.</p>}
      {busy && <p role="status">{busy}</p>}
      {notice && <p role="alert">{notice}</p>}
      {notice && <StudioReleaseItems films={films} cause={refused} />}
    </aside>
  </div>
}
