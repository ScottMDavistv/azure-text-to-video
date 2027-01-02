import { useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { undecided, type Build, type BuildView } from './longVideoBuild.mjs'
import { checkText, createFilmChecks, mayBeSeen } from './contentSafety.mjs'
import { StudioReleaseFilm } from './StudioRelease'
import { StudioSegments } from './StudioSegments'
import type { SegmentsApi } from './filmSegments.mjs'
import type { FilmCheck, FilmChecks } from './contentSafety.mjs'
import { createApprovals, createAutoDownload, createDescriptions, createPlayer, createVersionWatch, clock, dayTime, fileName, LANGUAGES, openDownloadLedger, openVersion, reasonCode, reasonText, shownVersions, versionProblem,
  versionTitle, videoFacts, videoSeconds, type Approvals, type AutoDownload, type Description, type DownloadLedger, type Language,
  type Player, type PlayerView, type Prepared, type Tones, type Version, type VersionView, type VersionWatch, type WaitingApproval } from './filmVersions.mjs'
import { MoneyReading, WorkReading } from './moneyReading'
import { createReading, type ReadingView } from './filmWork.mjs'
import type { FilmsApi, LedgerSetupStatus, ServicesApi } from './secureJourney.mjs'
import { FilesOnPc } from './FilesOnPc'
import { StudioServices } from './StudioServices'
import { LongVideoBuilds } from './LongVideoBuilds'
import { StudioLogo } from './StudioLogo'
import { StudioOneFile } from './StudioOneFile'
import { StudioVoice } from './StudioVoice'
import './StudioPages.css'

type Page = 'new' | 'videos' | 'clips' | 'watch' | 'redo' | 'voice' | 'logo' | 'money'
const TITLES: Record<Page, string> = { new: 'New video', videos: 'My videos', clips: 'Saved clips', watch: 'Watch a video', redo: 'Redo some shots', voice: 'Add a voice-over', logo: 'Add a logo', money: 'Money and key' }
const INNER: readonly Page[] = ['watch', 'redo', 'voice', 'logo']
const usd = (cents: number) => new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' }).format(cents / 100)
const storage = () => window.localStorage

function saveFile(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob), a = document.createElement('a')
  a.href = url
  a.download = name
  document.body.append(a)
  a.click()
  a.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 60000)
}

/** What this project has turned on beside the videos themselves. */
export type StudioExtras = {
  segments?: SegmentsApi             // 5.5 (R220): shown only when the server says that it is on
  owner: string                      // the signed-in account: what this browser remembers belongs to it alone
  stillSignedIn: () => Promise<boolean>
  films?: FilmsApi
  readKey?: (signal: AbortSignal) => Promise<LedgerSetupStatus>
  stopLedger?: (signal: AbortSignal) => Promise<'stopped' | 'stop_pending_confirmation'>
  readLedger?: (signal: AbortSignal) => Promise<LedgerSetupStatus>      // unlike readKey always there: what cannot be read is said as unknown
  services?: ServicesApi
  openSetup?: () => void
  openKeys?: () => void              // 5.5 (R205): in its place only when the server says that it is on. The Ledger setup opens from there too
}

// Release 5.4: Studio as pages. Quotes, approvals and builds stay in LongVideoStudio; this shows its panels, the finished
// videos and their versions. Reading anything here never approves or pays.
export function StudioPages(parts: StudioExtras & {
  projectName: string; projectId: string
  editor: ReactNode; redoForm: ReactNode; redoing: string | null
  onStartRedo: (build: Pick<Build, 'id' | 'film'>) => void; onLeaveRedo: () => void
  quotePanel: ReactNode; anotherButton: ReactNode; moneyPanel: ReactNode; stopPanel: ReactNode
  buildView: BuildView | null; ownQuote: string | null; onRefresh: () => void; onStop?: (id: string) => void
  approval: 'idle' | 'busy' | 'reserved' | 'unknown'
  shots: number; seconds: number
  onReadBuild: (quoteId: string, signal: AbortSignal) => Promise<Build>
  onDownload?: (quoteId: string, signal: AbortSignal) => Promise<Blob>
  onClose: () => void
}) {
  const { buildView, projectId, approval, films, readKey, stopLedger, readLedger, services, owner } = parts
  const [page, setPage] = useState<Page>('new')
  const [chosen, setChosen] = useState('')
  const [facts, setFacts] = useState<ReadonlyMap<string, Build>>(new Map())
  const [versions, setVersions] = useState<VersionView>({ versions: null, money: null, problem: '' })
  const [checks, setChecks] = useState<ReadonlyMap<string, FilmCheck>>(new Map())
  const [names, setNames] = useState<ReadonlyMap<string, Description>>(new Map())
  const [player, setPlayer] = useState<PlayerView>({ key: '', busy: false, url: null, captions: null, notice: '' })
  const [auto, setAuto] = useState<boolean | null>(null)       // null: not known yet, or this browser cannot
  const [waiting, setWaiting] = useState<readonly WaitingApproval[]>([])
  const [saving, setSaving] = useState('')
  const [notice, setNotice] = useState('')
  const [lastApproval, setLastApproval] = useState(approval)
  const openSetup = versions.keys === true && parts.openKeys || parts.openSetup
  const workOf = useContext(WorkReading), readMoneyOf = useContext(MoneyReading)      // 5.5 (R242, R188): passed on only when the server says that they are on
  const watch = useRef<VersionWatch | null>(null), play = useRef<Player | null>(null), downloads = useRef<AutoDownload | null>(null)
  const book = useRef<DownloadLedger | null>(null), approvals = useRef<Approvals | null>(null)
  const now = useRef({ parts, films })
  useEffect(() => { now.current = { parts, films } })

  if (approval !== lastApproval) {                             // Build Video was sent: show it being made
    setLastApproval(approval)
    if (approval === 'unknown') setPage('videos')
  }

  // the finished videos, newest first, each with its own record once it is read
  const rows = useMemo(() => {
    const got = (buildView?.builds ?? []).filter(b => b.phase === 'ready')
      .map(b => ({ id: b.id, build: buildView?.build?.id === b.id && buildView.build.phase === 'ready' ? buildView.build : facts.get(b.id) ?? null, at: b.closedAt ?? b.approvedAt }))
    return got.map(r => ({ ...r, at: r.build?.finishedAt ?? r.at })).sort((a, b) => (b.at ?? '').localeCompare(a.at ?? ''))
  }, [buildView, facts])
  const ready = rows.map(r => r.id).join()
  const lastRead = buildView?.lastRead ?? null
  const picked = rows.find(r => r.id === chosen) ?? rows[0] ?? null
  const nameOf = useCallback((id: string, at: string | null) => names.get(id)?.name ?? `Video of ${dayTime(at)}`, [names])

  // one read for each finished video; again only while its costs are still being settled
  const asking = useRef(false), factsNow = useRef(facts), reading = useRef<AbortController | null>(null)
  useEffect(() => {
    const task = reading.current = new AbortController()
    return () => { task.abort(); reading.current = null; asking.current = false }
  }, [])
  useEffect(() => { factsNow.current = facts })
  useEffect(() => {
    if (asking.current || !ready || !reading.current) return           // a slow read is never cut off by the next list
    const task = reading.current
    asking.current = true
    void (async () => {
      for (const id of ready.split(',')) {
        const have = factsNow.current.get(id)
        if (have && !have.settling) continue
        try {
          const build = await now.current.parts.onReadBuild(id, task.signal)
          if (task.signal.aborted) return
          setFacts(old => new Map(old).set(id, build))
        } catch { if (task.signal.aborted) return }              // the next reading of the list tries again
      }
    })().finally(() => { asking.current = false })
  }, [ready, lastRead])

  const hasFilms = !!films
  useEffect(() => {
    if (!hasFilms) return
    const mine = createVersionWatch({ list: signal => now.current.films!.list(signal), publish: setVersions, visible: () => document.visibilityState !== 'hidden' })
    const names = createDescriptions({ describe: id => now.current.films!.describe(id), words: id => now.current.films!.words(id), publish: setNames })
    watch.current = mine
    describing.current = names
    const seen = () => { if (document.visibilityState !== 'hidden') mine.refresh() }
    document.addEventListener('visibilitychange', seen)
    const sending = createApprovals({ storage, owner, project: projectId, publish: setWaiting, changed: () => mine.refresh(), films: { preview: (...a) => now.current.films!.preview(...a),
      approve: (...a) => now.current.films!.approve(...a), read: (...a) => now.current.films!.read(...a), list: (...a) => now.current.films!.list(...a) },
      listen: (key, look) => { const heard = (e: StorageEvent) => { if (e.key === key || e.key === null) look() }; window.addEventListener('storage', heard); return () => window.removeEventListener('storage', heard) } })
    approvals.current = sending
    sending.start()
    mine.refresh()
    return () => { document.removeEventListener('visibilitychange', seen); mine.close(); names.close(); sending.close(); watch.current = null; describing.current = null; approvals.current = null }
  }, [hasFilms, projectId, owner])
  // 5.5 (R199): every finished video and version is checked before it can be seen; Studio asks by itself
  const checking = useRef<FilmChecks | null>(null), safety = versions.safety === true
  useEffect(() => {
    if (!hasFilms || !safety) return
    const mine = checking.current = createFilmChecks({ check: (...a) => now.current.films!.check(...a), publish: setChecks, visible: () => document.visibilityState !== 'hidden' })
    return () => { mine.close(); checking.current = null }
  }, [hasFilms, safety, projectId, owner])
  useEffect(() => {
    if (versions.versions) checking.current?.feed([...rows.map(r => ({ key: r.id, quote: r.id, version: null })),
      ...versions.versions.filter(v => v.state === 'ready' && (v.kind === 'film' || v.kind === 'voice')).map(v => ({ key: v.id, quote: v.video, version: v.id }))])
  }, [safety, rows, versions.versions, projectId, owner])
  // until the list says whether videos are checked, nothing downloads by itself
  const held = useCallback((id: string) => hasFilms && versions.off !== true && (versions.versions === null || (safety && !mayBeSeen(checks.get(id)))), [hasFilms, versions, safety, checks])
  const describing = useRef<ReturnType<typeof createDescriptions> | null>(null)
  useEffect(() => {
    if (ready && versions.versions) describing.current?.feed(ready.split(',').filter(id => !held(id)), versions.versions, () => watch.current?.refresh())
  }, [ready, versions.versions, held])

  useEffect(() => {
    const mine = createPlayer({ publish: setPlayer, describe: versionProblem })
    const ledger = openDownloadLedger({ owner, project: projectId })
    const auto = createAutoDownload({ ledger, saveFile, allowed: () => now.current.parts.stillSignedIn() })
    play.current = mine
    downloads.current = auto
    let gone = false
    void ledger.then(async got => {
      if (gone) return got?.close()
      book.current = got
      if (got) { const on = await got.isOn(); if (!gone) setAuto(on) }
    }).catch(() => {})
    return () => { gone = true; mine.close(); auto.close(); void auto.idle().then(() => book.current?.close()); play.current = null; downloads.current = null }
  }, [projectId, owner])
  async function switchAuto(on: boolean) {
    if (!book.current) return
    try { await book.current.setOn(on); setAuto(on) } catch { setNotice('This could not be changed in this browser.') }
  }

  const canDownload = !!parts.onDownload
  useEffect(() => {
    if (!canDownload || lastRead === null) return
    void downloads.current?.offer('build', rows.map(r => ({ held: held(r.id), id: 'b:' + r.id, name: fileName(nameOf(r.id, r.at), '.mp4'), get: signal => now.current.parts.onDownload!(r.id, signal) })))
  }, [canDownload, lastRead, rows, nameOf, auto, held])
  useEffect(() => {
    if (!versions.versions) return
    void downloads.current?.offer('version', versions.versions.filter(v => v.state === 'ready' && (v.kind === 'film' || v.kind === 'voice' || v.kind === 'one')).flatMap(v => filesOf(v).map(c => ({
      held: held(v.one?.from ?? v.id), id: 'v:' + v.id + (c ? ':' + c : ''), name: versionFile(nameOf(v.video, rows.find(r => r.id === v.video)?.at ?? null), v, c), get: (signal: AbortSignal) => now.current.films!.file(v.id, c, signal) }))))
  }, [versions.versions, rows, nameOf, auto, held])

  const mine = (versions.versions ?? []).filter(v => v.video === picked?.id && (v.kind === 'film' || v.kind === 'voice' || v.kind === 'one'))
  const made = mine.filter(v => v.state === 'ready')
  const newestLogo = made.find(v => v.logo) ?? null, newestVoice = made.find(v => v.voice) ?? null

  function go(next: Page, id?: string) {
    setNotice('')
    const target = id ?? picked?.id ?? ''
    if (id) setChosen(id)
    if (next !== 'watch') play.current?.clear()
    if (approval === 'idle' || approval === 'reserved') {         // while an approval is being sent, its quote stays as it is
      const row = next === 'redo' ? rows.find(r => r.id === target) : undefined
      if (row?.build && row.build.film.length > 1) { if (parts.redoing !== row.id) parts.onStartRedo(row.build) }
      else if (parts.redoing) parts.onLeaveRedo()                 // the form and quote of another video never stay behind
    }
    setPage(next)
  }
  function open(id: string) {
    go('watch', id)
    if (parts.onDownload && !(safety && !mayBeSeen(checks.get(id)))) void play.current?.load(id, async signal => ({ video: await now.current.parts.onDownload!(id, signal) }))
  }
  async function download(key: string, name: string, get: () => Promise<Blob>) {
    if (saving) return
    setSaving(key)
    setNotice('')
    try {
      const blob = await get()
      void downloads.current?.mark(key)
      saveFile(blob, name)
    } catch (cause) { setNotice(versionProblem(cause)) } finally { setSaving('') }
  }
  const onSend = (seen: Prepared) => approvals.current!.send(seen)            // goes on whatever page is open
  const onSent = () => go('watch')

  const following = buildView?.build ?? null
  const building = following && (following.phase !== 'ready' || following.settling) && !(undecided(following.phase) && approval === 'idle')
  const ended = (buildView?.builds ?? []).filter(b => b.phase === 'failed' || b.phase === 'stopped')
  const menu = document.getElementById('studio-menu')
  const shown = (p: Page) => p === 'clips' ? versions.segments === true && !!parts.segments : films || (p !== 'voice' && p !== 'logo')
  const later = (p: Page) => versions.off === true && (p === 'voice' || p === 'logo')
  const link = (p: Page) => <button key={p} type="button" className={'nav-item' + (page === p ? ' active' : '') + (INNER.includes(p) ? ' inner' : '')} aria-current={page === p ? 'page' : undefined}
    disabled={(INNER.includes(p) && !rows.length) || later(p)} onClick={() => go(p)}>{TITLES[p]}{later(p) && <span className="studio-later">Not available yet</span>}</button>
  const locked = approval === 'busy' || approval === 'unknown'
  const picker = rows.length > 1 && picked ? <label className="studio-picker">Video{' '}<select value={picked.id} disabled={page === 'redo' && locked} onChange={event => { play.current?.clear(); go(page, event.target.value) }}>
    {rows.map(r => <option key={r.id} value={r.id}>{nameOf(r.id, r.at)}{names.has(r.id) ? `, ${dayTime(r.at)}` : ''}</option>)}</select></label> : null
  // only the quote of the video on this page may be seen and approved here
  const mineToApprove = page === 'redo' ? !!parts.redoing && parts.redoing === picked?.id : !parts.redoing
  const nothing = <section className="studio-card"><p>{lastRead === null ? 'Reading your videos…' : 'No finished video yet.'}</p></section>

  let body: ReactNode
  if (page === 'new' || page === 'redo') {
    const redoing = page === 'redo'
    body = redoing && !picked ? nothing : <>
      {redoing && picker}
      {redoing && !mineToApprove ? <section className="studio-card"><p>{locked ? 'A build is being sent. Wait until it is confirmed.'
        : picked?.build ? picked.build.film.length > 1 ? 'Choose the shots of this video to make again.' : 'This video has one shot. Make a new video instead.' : 'Reading this video…'}</p>
        {picked?.build && picked.build.film.length > 1 && !locked && <button type="button" className="primary" onClick={() => go('redo')}>Choose shots</button>}</section>
        : <div className="studio-two">
          <div className="studio-main">{redoing ? <section className="studio-card">{parts.redoForm}</section> : mineToApprove ? parts.editor : <section className="studio-card"><p>{locked ? 'A redo is being sent. Wait until it is confirmed.' : 'The redo was approved.'}</p>{parts.anotherButton}</section>}</div>
          <aside className="studio-card studio-side" aria-label="Cost and build">
            <h2>Cost and build</h2>
            {!redoing && <dl className="studio-facts"><div><dt>Shots</dt><dd>{parts.shots}</dd></div><div><dt>Video length</dt><dd>{clock(parts.seconds)}</dd></div></dl>}
            {mineToApprove && parts.quotePanel}
            {mineToApprove && parts.anotherButton}
            {buildView?.account && <p className="muted">You have {usd(buildView.account.capacityCents)} to use.</p>}
            <p className="muted">One approval. You can close the page. The finished video downloads by itself the next time Studio is open.</p>
            {redoing && films && <p className="muted">A voice-over or logo added earlier is not carried over. You can add it to the new video when it is finished.</p>}
          </aside>
        </div>}
    </>
  } else if (page === 'videos') {
    body = <>
      {building && buildView && <LongVideoBuilds view={buildView} own={parts.ownQuote} playBusy={player.busy} choices={false} onRefresh={parts.onRefresh} onChoose={setChosen} onStop={parts.onStop}
        onPlay={canDownload ? open : undefined} onRedo={locked ? undefined : build => go('redo', build.id)} />}
      {parts.stopPanel}
      {!building && buildView?.problem ? <p role="status">{buildView.problem}</p> : null}
      <section className="studio-card" aria-labelledby="finished-videos">
        <div className="panel-heading"><h2 id="finished-videos">Finished videos</h2>
          {canDownload && <label><input type="checkbox" checked={auto === true} disabled={auto === null} onChange={event => void switchAuto(event.target.checked)} /> Download new videos automatically</label>}</div>
        {!rows.length ? <p>{lastRead === null ? 'Reading your videos…' : 'No finished video yet.'}</p> : <div className="studio-scroll"><table className="studio-list">
          <thead><tr><th scope="col">Video</th><th scope="col">Finished</th><th scope="col">Length</th><th scope="col">Cost</th><th scope="col"><span className="studio-hidden">Actions</span></th></tr></thead>
          <tbody>{rows.map(r => <tr key={r.id}>
            <th scope="row"><button type="button" className="studio-link" onClick={() => open(r.id)}>{nameOf(r.id, r.at)}</button>
              <span className="muted">{[names.get(r.id)?.about, r.build ? videoFacts(r.build) + '.' : ''].filter(Boolean).join(' ')}</span></th>
            <td>{dayTime(r.at)}</td><td>{r.build ? clock(videoSeconds(r.build)) : ''}</td>
            <td>{r.build && r.build.chargedCents !== null ? usd(r.build.chargedCents) + (r.build.settling ? ' so far' : '') : ''}</td>
            <td>{canDownload && <span className="studio-actions"><button type="button" className="primary" aria-label={`${safety && !mayBeSeen(checks.get(r.id)) ? 'Open' : 'Play'} ${nameOf(r.id, r.at)}`} onClick={() => open(r.id)}>{safety && !mayBeSeen(checks.get(r.id)) ? 'Open' : 'Play'}</button>
              <button type="button" className="secondary" disabled={!!saving || (safety && !mayBeSeen(checks.get(r.id)))} aria-label={`Download ${nameOf(r.id, r.at)}`}
                onClick={() => void download('b:' + r.id, fileName(nameOf(r.id, r.at), '.mp4'), () => parts.onDownload!(r.id, new AbortController().signal))}>{saving === 'b:' + r.id ? 'Getting it…' : 'Download'}</button></span>}</td>
          </tr>)}</tbody></table></div>}
      </section>
      {ended.length > 0 && <details className="studio-card"><summary>Builds that did not finish ({ended.length})</summary>
        <ul>{ended.map(b => <li key={b.id}>{dayTime(b.approvedAt ?? b.closedAt)}: {b.phase === 'stopped' ? 'stopped' : 'did not finish'}</li>)}</ul></details>}
    </>
  } else if (page === 'clips') body = parts.segments ? <StudioSegments api={parts.segments} nameOf={nameOf} saveFile={saveFile} /> : null
  else if (page === 'money') body = <>{readLedger && stopLedger && services && <StudioServices readLedger={readLedger} stopLedger={stopLedger} services={services} builds={buildView?.builds ?? null} openSetup={openSetup} changed={parts.onRefresh} />}
    <section className="studio-card">{parts.moneyPanel ?? <p>Reading…</p>}</section>{readKey && <KeyCard read={readKey} openSetup={openSetup} />}<FilesOnPc /></>
  else if (!picked) body = nothing
  else if (page === 'watch') body = <>{picker}<Watch key={picked.id} checks={safety ? checks : null} checkAgain={id => checking.current?.again(id)} title={nameOf(picked.id, picked.at)} about={names.get(picked.id)?.about ?? ''} id={picked.id} at={picked.at} build={picked.build} versions={mine}
    problem={versions.problem} player={player} canPlay={canDownload} saving={saving} films={films} off={versions.off === true} canRedo={!!picked.build && picked.build.film.length > 1} go={go}
    load={(key, get) => void play.current?.load(key, get)} original={signal => parts.onDownload!(picked.id, signal)} download={(key, name, get) => void download(key, name, get)}
    oneFile={versions.oneFile && films ? { project: projectId, waiting: waiting.some(w => w.video === picked.id), onSend } : null} /></>
  else {
    const seconds = picked.build ? videoSeconds(picked.build) : 0
    if (later(page)) body = <section className="studio-card"><h2>Not available yet</h2>
      <p>{page === 'voice' ? 'Voice-overs' : 'Logos'} are planned for a later update. Nothing was made or charged, and your videos are not affected.</p></section>
    else {
    const common = { films: films!, owner, saveFile, shots: picked.build?.film.map(p => p.seconds) ?? [], project: projectId, video: picked.id, seconds, money: versions.money, hd: versions.hd ?? null, filmMicro: versions.filmMicro ?? null, tones: versions.tones ?? NO_TONES, onSend, onSent, waiting: waiting.some(w => w.video === picked.id) }
    body = <>{picker}{!seconds || !films ? <section className="studio-card"><p>Reading this video…</p></section>
      : page === 'voice' ? <StudioVoice key={picked.id} {...common} logoFrom={newestLogo} /> : <StudioLogo key={picked.id} {...common} voiceFrom={newestVoice} />}</>
    }
  }
  const intro = page === 'voice' || page === 'logo' ? 'The picture stays the same. No shot is rendered again.' : ''
  return <>
    {menu && createPortal(<>{(['new', 'videos', 'clips', ...INNER, 'money'] as Page[]).filter(shown).map(link)}
      <button type="button" className="nav-item studio-other" disabled={locked} onClick={parts.onClose}>Other tools</button></>, menu)}
    <header className="studio-head"><h1>{TITLES[page]}</h1><p className="muted">{page === 'new' ? `Project: ${parts.projectName}. Your draft is kept while this screen is open.` : intro}</p></header>
    {waiting.length > 0 && page !== 'voice' && page !== 'logo' && <p role="status">Studio is checking whether your last voice-over or logo was approved. This is decided within about 15 minutes. Nothing is sent twice.</p>}
    {notice && <p role="alert">{notice}</p>}
    <WorkReading value={versions.work === true ? workOf : null}><MoneyReading value={versions.amounts === true ? readMoneyOf : null}>{body}</MoneyReading></WorkReading>
  </>
}

/** 5.5: 'all' is the one file with every language's sound and captions inside. Versions made before it do not have it. */
type FileOf = Language | 'all' | null
const allInOne = (v: Version) => v.files.includes('voice-all.mp4')
const filesOf = (v: Version): FileOf[] => v.one ? ['all'] : v.kind !== 'voice' ? [null] : allInOne(v) ? ['all'] : v.voice!.languages.map(r => r.language)
const versionFile = (name: string, v: Version, language: FileOf) => fileName(`${name}${v.logo ? ' with logo' : ''}${language === 'all' ? ' all languages' : language ? ' ' + LANGUAGES[language] : ''}`, '.mp4')

/** Messages the owner has read, by ID only, in this browser. */
const NO_TONES: Tones = {}
const AWAY = 'studio.put-away'
function putAway(id?: string): ReadonlySet<string> {
  try {
    const got = JSON.parse(storage().getItem(AWAY) ?? '[]'), all: string[] = Array.isArray(got) ? got.filter(x => typeof x === 'string').slice(-50) : []
    if (id) storage().setItem(AWAY, JSON.stringify([...all, id]))
    return new Set(id ? [...all, id] : all)
  } catch { return new Set(id ? [id] : []) }
}

function Watch({ checks, checkAgain, title, about, id, at, build, versions, problem, player, canPlay, saving, films, off, canRedo, go, load, original, download, oneFile }: {
  checks: ReadonlyMap<string, FilmCheck> | null; checkAgain: (id: string) => void       // null: videos are not checked
  title: string; about: string; id: string; at: string | null; build: Build | null; versions: Version[]; problem: string; player: PlayerView; canPlay: boolean; saving: string
  films?: FilmsApi; off: boolean; canRedo: boolean
  go: (page: Page) => void
  load: (key: string, get: (signal: AbortSignal) => Promise<{ video: Blob; captions?: Blob }>) => void
  original: (signal: AbortSignal) => Promise<Blob>
  download: (key: string, name: string, get: () => Promise<Blob>) => void
  oneFile: { project: string; waiting: boolean; onSend: (seen: Prepared) => Promise<unknown> } | null      // null: not turned on
}) {
  const [picked, setPicked] = useState<string | null>(null)
  const [language, setLanguage] = useState<Language | null>(null)       // until one is chosen: the script's own
  const [captions, setCaptions] = useState(false)                    // off until the owner asks for them
  const [away, setAway] = useState<ReadonlySet<string>>(() => putAway())
  const screen = useRef<HTMLVideoElement>(null)
  const version = versions.find(v => v.id === picked && v.state === 'ready' && !v.one) ?? null
  const spoken = version?.voice?.languages.map(r => r.language) ?? []
  const code = language && spoken.includes(language) ? language : spoken[0] ?? null
  const captioned = !!version?.voice?.captions
  const whole = version && (allInOne(version) ? version : versions.find(v => v.one?.from === version.id && v.state === 'ready')) || null       // where the one file is
  const check = checks?.get(version?.id ?? id), closed = checks !== null && !mayBeSeen(check)
  // no answer about the check (new work is paused, for example): the server alone decides when Play is pressed
  // of a voice-over, each language passes by itself: a finding in one does not hold the others back
  const blocked = closed && check?.state !== 'waiting' && !(check?.state === 'refused' && code !== null && !check.findings.some(r => r.language === code || r.language === null))
  const keyOf = (v: Version | null, c: Language | null) => v ? 'v:' + v.id + (c ? ':' + c : '') : id
  const key = keyOf(version, code)
  const start = (v: Version | null, c: Language | null) => load(keyOf(v, c), async signal => {
    if (!v) return { video: await original(signal) }
    const [video, all] = await Promise.all([films!.file(v.id, c, signal), v.voice?.captions ? films!.captions(v.id, signal) : null])
    const vtt = c ? all?.[c]?.vtt : undefined
    return { video, ...(vtt ? { captions: new Blob([vtt], { type: 'text/vtt' }) } : {}) }
  })
  const choose = (v: Version | null) => {
    const c = v?.voice ? v.voice.languages.some(r => r.language === language) ? language : v.voice.languages[0].language : null
    setPicked(v?.id ?? null)
    if (checks === null || mayBeSeen(checks.get(v?.id ?? id))) start(v, c)
  }
  const tracks = (on: boolean) => { for (const t of screen.current?.textTracks ?? []) t.mode = on ? 'showing' : 'hidden' }
  const captionFile = async (c: Language) => {
    const got = (await films!.captions(version!.id))[c]
    if (!got) throw new Error('missing')
    return new Blob([got.srt], { type: 'application/x-subrip' })
  }
  const cost = build && build.chargedCents !== null ? ` Cost ${usd(build.chargedCents)}.` : ''
  const showing = player.key === key ? player : null
  return <div className="studio-two">
    <div className="studio-main">
      <section className="studio-card" aria-label="Player">
        <h2>{title}</h2>
        <p className="muted">{about} Finished {dayTime(at)}.{build ? ` ${videoFacts(build)}, ${clock(videoSeconds(build))}.` : ''}{cost}</p>
        {showing?.url ? <video key={showing.url} ref={screen} controls autoPlay preload="metadata" src={showing.url} aria-label="Finished video" onLoadedMetadata={() => tracks(captions)}>
          {showing.captions && code && <track key={showing.captions} kind="captions" srcLang={code} label={LANGUAGES[code]} src={showing.captions} />}</video>
          : <div className="studio-screen">{showing?.busy ? <p role="status">Getting the video…</p>
            : blocked && canPlay ? <p>{check?.state === 'refused' ? 'Held back' : check?.state === 'unchecked' ? 'Could not be checked' : 'Being checked'}</p>
            : canPlay ? <button type="button" className="primary" onClick={() => start(version, code)}>Play</button> : <p>Playing is not turned on.</p>}</div>}
        {checks && checkText(check) && <p role="status">{checkText(check)}</p>}
        {checks && (check?.state === 'passed' || check?.state === 'released') && <p className="muted">The content check looks at one picture from every second and at the first and last picture of every shot. Something that shows only in between can be missed. The sound is turned into text and that text is checked, so quiet or unclear speech can be missed too.</p>}
        {checks && version?.voice && (check?.state === 'passed' || check?.state === 'released') && (code === 'uk' || code === 'sv' || code === 'ar') && <p className="muted">{LANGUAGES[code]}: the words were checked before they were spoken. The sound itself could not be listened to again.</p>}
        {check?.state === 'refused' && !!check.mayRelease?.length && films && <StudioReleaseFilm key={version?.id ?? id} films={films} quote={id} version={version?.id ?? null} files={check.mayRelease} onReleased={() => checkAgain(version?.id ?? id)} />}
        {check?.state === 'refused' && check.incomplete && <p className="muted">A part of it could not be checked yet, and only what was checked whole can be released. Checking again renders nothing.</p>}
        {(check?.state === 'unchecked' || check?.incomplete) && <button type="button" className="secondary" onClick={() => checkAgain(version?.id ?? id)}>Check again</button>}
        {showing?.notice && <p role="alert">{showing.notice}</p>}
        {code && <div className="studio-choices">
          <label>Voice{' '}<select value={code} onChange={event => { const c = event.target.value as Language; setLanguage(c); if (!closed) start(version, c) }}>
            {spoken.map(c => <option key={c} value={c}>{LANGUAGES[c]}</option>)}</select></label>
          {captioned && <button type="button" className="secondary" aria-pressed={captions} onClick={() => { setCaptions(!captions); tracks(!captions) }}>{captions ? 'Captions on' : 'Captions off'}</button>}
        </div>}
      </section>
      {canPlay && <section className="studio-card" aria-labelledby="watch-downloads">
        <h2 id="watch-downloads">Downloads</h2>
        {whole && <p className="muted">One file holds every language{captioned ? ' and its captions' : ''}. Choose them in your player; captions start switched off. Some players and browsers play only the first language: use the single file there.</p>}
        <div className="studio-choices">
          {whole && <button type="button" className="primary" disabled={!!saving || closed} onClick={() => download('v:' + whole.id + ':all', versionFile(title, version!, 'all'), () => films!.file(whole.id, 'all'))}>
            {saving === 'v:' + whole.id + ':all' ? 'Getting it…' : 'Download all languages in one video'}</button>}
          <button type="button" className={whole ? 'secondary' : 'primary'} disabled={!!saving || blocked} onClick={() => version ? download(key, versionFile(title, version, code), () => films!.file(version.id, code)) : download('b:' + id, fileName(title, '.mp4'), () => original(new AbortController().signal))}>
            {saving === (version ? key : 'b:' + id) ? 'Getting it…' : whole && code ? `Download only ${LANGUAGES[code]}` : 'Download video'}</button>
          {captioned && spoken.map(c => <button key={c} type="button" className="secondary" disabled={!!saving || closed}
            onClick={() => download('c:' + version!.id + c, fileName(`${title} ${LANGUAGES[c]}`, '.srt'), () => captionFile(c))}>Caption file, {LANGUAGES[c]}</button>)}
        </div>
        {oneFile && films && version?.voice && !whole && !closed && <StudioOneFile key={version.id} films={films} version={version} {...oneFile}
          making={versions.some(v => v.one?.from === version.id && openVersion(v))} />}
      </section>}
      <section className="studio-card" aria-labelledby="watch-versions">
        <h2 id="watch-versions">Versions of this video</h2>
        {problem && <p role="status">{problem}</p>}
        <ul className="studio-versions">
          {shownVersions(versions, away).map(v => <li key={v.id}>{v.state === 'ready' && !v.one ? <button type="button" className="studio-link" aria-pressed={version?.id === v.id} onClick={() => choose(v)}>{versionTitle(v)}</button> : <strong>{versionTitle(v)}</strong>}
            <span className="muted">{openVersion(v) ? 'Being made. It usually starts within 5 minutes, and then takes a few more. You can close this page.' : v.state === 'ready' ? dayTime(v.endedAt) + (v.one ? '. Download it with its voice-over.' : '') : `Not made, ${dayTime(v.endedAt)}. ${reasonText(v.reason)}`}{v.state !== 'ready' && !openVersion(v) && <small> Reason code: {reasonCode(v.reason)}</small>}</span>
            {v.state !== 'ready' && !openVersion(v) && <button type="button" className="secondary studio-hide" onClick={() => { putAway(v.id); setAway(now => new Set([...now, v.id])) }}>Hide this</button>}
            {v.tooLong.map(r => <span key={r.language} className="muted">{LANGUAGES[r.language]}: {r.count === 1 ? 'line' : 'lines'} {r.lines.map(x => x.line).join(', ')}{r.count > r.lines.length ? ` and ${r.count - r.lines.length} more` : ''}</span>)}</li>)}
          <li><button type="button" className="studio-link" aria-pressed={!version} onClick={() => canPlay && choose(null)}>Original</button><span className="muted">{dayTime(at)}</span></li>
        </ul>
      </section>
    </div>
    <aside className="studio-card studio-side" aria-label="Make a new version">
      <h2>Make a new version</h2>
      <p className="muted">This video is always kept.</p>
      {canRedo && <button type="button" className="studio-next" onClick={() => go('redo')}><strong>Redo some shots</strong><span>Change a prompt, length or image</span><span>You pay for the new shots only</span></button>}
      {films && off && <p className="muted">Voice-overs and logos are not available yet.</p>}
      {films && !off && <><button type="button" className="studio-next" onClick={() => go('voice')}><strong>Add a voice-over</strong><span>From your script, in up to eleven languages</span><span>No text to video charge</span></button>
        <button type="button" className="studio-next" onClick={() => go('logo')}><strong>Add a logo</strong><span>On the shots you choose, or the whole video</span><span>No text to video charge</span></button></>}
    </aside>
  </div>
}

function KeyCard({ read, openSetup }: { read: (signal: AbortSignal) => Promise<LedgerSetupStatus>; openSetup?: () => void }) {
  const [view, setView] = useState<ReadingView<LedgerSetupStatus>>({ value: null, busy: true, failed: false })
  const reading = useRef(read), again = useRef(() => {})
  useEffect(() => { reading.current = read })
  useEffect(() => {
    const mine = createReading<LedgerSetupStatus>({ read: signal => reading.current(signal), publish: setView })
    again.current = mine.refresh
    mine.refresh()
    return () => mine.close()
  }, [])
  const status = view.value
  const act = status?.activation
  return <section className="studio-card" aria-labelledby="render-key">
    <h2 id="render-key">Render key</h2>
    <p>Studio reads these from Fal. There is nothing to type and no screenshot to add.</p>
    {status ? <dl className="studio-facts">
      <div><dt>Status</dt><dd>{act ? 'Active' : 'No key is active'}</dd></div>
      {act?.expiresAt && <div><dt>Approved until</dt><dd>{dayTime(act.expiresAt)}</dd></div>}
      {status.policy && <div><dt>Can do</dt><dd>{status.policy.permissions.join(', ')}</dd></div>}
    </dl> : <p role="status">{view.failed ? 'The key’s status could not be read yet. The video server may still be starting. Studio tries again by itself.' : 'Reading…'}</p>}
    {view.failed && <button type="button" className="secondary" disabled={view.busy} onClick={() => again.current()}>{view.busy ? 'Reading…' : 'Try again now'}</button>}
    {status?.policy && <><h3>Check these yourself in Fal</h3><p className="muted">Fal does not let Studio read them. They do not block activation.</p>
      <ul><li>The key allows only: {status.policy.endpoints.join(', ')}</li><li>The key accepts only: {status.policy.egressIps.join(', ')}</li></ul></>}
    {openSetup && <button type="button" className="secondary" onClick={openSetup}>Switch, check or stop the key</button>}
  </section>
}
