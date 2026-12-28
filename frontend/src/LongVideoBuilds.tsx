import { PHASES, REASONS, SHOT_WORDS, type BuildView } from './longVideoBuild.mjs'

// Release 5.3: progress and results of builds. Display only; every fact is the server's last status read.
const usd = (amount: number) => new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' }).format(amount / 100)
const when = (value: string | null) => value ? new Date(value).toLocaleString() : 'Unknown time'

export function LongVideoBuilds({ view, onRefresh, onChoose, onStop, onPlay, playBusy }: {
  view: BuildView
  onRefresh: () => void
  onChoose: (id: string) => void
  onStop?: (id: string) => void
  onPlay?: (id: string) => void
  playBusy: boolean
}) {
  const { build, builds } = view
  const saved = build ? build.shots.filter(s => s.state === 'saved').length : 0
  const open = build && ['rendering', 'finishing', 'unconfirmed'].includes(build.phase)
  return <section className="long-video-builds" aria-labelledby="long-video-builds-heading">
    <div className="panel-heading">
      <h3 id="long-video-builds-heading">Your builds</h3>
      <button type="button" className="secondary" disabled={view.reading} onClick={onRefresh}>
        {view.reading ? 'Reading…' : 'Refresh'}</button>
    </div>
    <p className="muted">{view.lastRead === null ? 'Status not read yet.'
      : 'Last successful status read: ' + new Date(view.lastRead).toLocaleTimeString() + '. It updates by itself.'}</p>
    {view.problem ? <p role="status">{view.problem}</p> : null}
    {build ? <div className="long-video-build" aria-label="Selected build">
      <h4>{PHASES[build.phase]}</h4>
      <div aria-live="polite">
        {build.phase === 'unconfirmed' && <p>Checking whether this build was approved. Do not build it again; this is decided within about 12 minutes of the quote.</p>}
        {build.phase === 'not_approved' && <p>This build was not approved. Nothing was held or charged.</p>}
        {build.phase === 'rendering' && <p>{build.shot ? `Shot ${build.shot} of ${build.shotCount}. ` : ''}{build.reason ? REASONS[build.reason] : ''}</p>}
        {build.phase !== 'rendering' && build.reason ? <p>{REASONS[build.reason]}</p> : null}
        {open && build.phase !== 'unconfirmed' && <p className="muted">You can close this page. The build keeps going.</p>}
      </div>
      {build.shots.length > 0 && <>
        <progress max={build.shotCount} value={saved} aria-label="Shots saved" />
        <p>{saved} of {build.shotCount} shots saved</p>
      </>}
      {build.maxCents !== null && <dl className="long-video-money">
        <div><dt>Approved maximum</dt><dd>{usd(build.maxCents)}</dd></div>
        <div><dt>{build.settling ? 'Charged by Fal so far' : 'Charged by Fal'}</dt><dd>{usd(build.chargedCents ?? 0)}</dd></div>
        <div><dt>Still held</dt><dd>{usd(build.heldCents ?? 0)}</dd></div>
      </dl>}
      {build.maxCents !== null && <p className="muted">{build.settling
        ? 'Costs are still being settled from Fal’s records.' : 'Costs are final. Nothing is held.'}</p>}
      {build.shots.length > 0 && <details>
        <summary>Shots</summary>
        <ol>{build.shots.map(s => <li key={s.position}>Shot {s.position}: {s.seconds} seconds, {SHOT_WORDS[s.state].toLowerCase()}</li>)}</ol>
      </details>}
      <div className="actions">
        {build.phase === 'ready' && onPlay && <button type="button" className="primary" disabled={playBusy}
          onClick={() => onPlay(build.id)}>{playBusy ? 'Getting video…' : 'Play or download'}</button>}
        {build.phase === 'rendering' && onStop && <button type="button" onClick={() => onStop(build.id)}>Stop this build…</button>}
      </div>
    </div> : view.lastRead !== null && !builds.length ? <p>No builds yet.</p> : null}
    {builds.length > 1 && <details>
      <summary>All builds ({builds.length})</summary>
      <ul>{builds.map(b => <li key={b.id}>
        <button type="button" className="secondary" aria-current={b.id === view.followed} onClick={() => onChoose(b.id)}>
          {when(b.approvedAt)}: {PHASES[b.phase]}</button></li>)}</ul>
    </details>}
  </section>
}
