import { placeOf, PHASES, REASONS, SHOT_WORDS, type Build, type BuildView } from './longVideoBuild.mjs'

// Release 5.3: progress and results of builds. Display only; every fact is the server's last status read.
const usd = (amount: number) => new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' }).format(amount / 100)
const when = (value: string | null) => value ? new Date(value).toLocaleString() : 'Unknown time'

export function LongVideoBuilds({ view, onRefresh, onChoose, onStop, onPlay, onRedo, own, playBusy, choices = true }: {
  view: BuildView
  onRefresh: () => void
  onChoose: (id: string) => void
  onStop?: (id: string) => void
  onPlay?: (id: string) => void
  onRedo?: (build: Build) => void
  own: string | null      // the quote on this page
  playBusy: boolean
  choices?: boolean       // the list of all builds; 5.4's pages have a table instead
}) {
  const { build, builds } = view
  const saved = build ? build.shots.filter(s => s.state === 'saved').length : 0
  const waiting = builds.some(b => b.phase === 'prepared' && b.id !== own && b.id !== build?.id)
  const reused = build ? build.film.length - build.shotCount : 0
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
        {build.phase === 'prepared' && <p>Build Video has not reached the server. If you selected it, do not select it again. This is decided within about 15 minutes, or at once if you get a price for another video.</p>}
        {build.phase === 'unconfirmed' && <p>Checking whether this build was approved. Do not build it again. This is decided within about 15 minutes.</p>}
        {build.phase === 'not_approved' && <p>This build was not approved. Nothing was held or charged.</p>}
        {build.phase === 'rendering' && <p>{build.shot ? `Shot ${placeOf(build.film, build.shot)}${reused ? ` (new shot ${build.shot} of ${build.shotCount})` : ` of ${build.shotCount}`}. ` : ''}{build.reason ? REASONS[build.reason] : ''}</p>}
        {build.phase !== 'rendering' && build.reason ? <p>{REASONS[build.reason]}</p> : null}
        {open && build.phase !== 'unconfirmed' && <p className="muted">You can close this page. The build keeps going.</p>}
      </div>
      {build.shots.length > 0 && <>
        <progress max={build.shotCount} value={saved} aria-label="Shots saved" />
        <p>{saved} of {build.shotCount} {reused ? 'new shots' : 'shots'} saved{reused ? `. ${reused} reused from an earlier video.` : ''}</p>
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
        <ol>{build.film.map((p, i) => <li key={i}>Shot {i + 1}: {p.seconds} seconds, {p.shot === null
          ? 'reused' : SHOT_WORDS[build.shots[p.shot - 1].state].toLowerCase()}</li>)}</ol>
      </details>}
      <div className="actions">
        {build.phase === 'ready' && onPlay && <button type="button" className="primary" disabled={playBusy}
          onClick={() => onPlay(build.id)}>{playBusy ? 'Getting video…' : 'Play or download'}</button>}
        {build.phase === 'ready' && onRedo && build.film.length > 1 && <button type="button" className="secondary" onClick={() => onRedo(build)}>Redo some shots…</button>}
        {build.phase === 'rendering' && onStop && <button type="button" onClick={() => onStop(build.id)}>Stop this build…</button>}
      </div>
    </div> : null}
    {waiting ? <p>A video priced earlier has not been built. If Build Video was selected for it, that request may still arrive. Getting a price for another video closes it for good.</p> : null}
    {!build && view.lastRead !== null && !builds.length ? <p>No builds yet.</p> : null}
    {choices && builds.length > 1 && <details>
      <summary>All builds ({builds.length})</summary>
      <ul>{builds.map(b => <li key={b.id}>
        <button type="button" className="secondary" aria-current={b.id === view.followed} onClick={() => onChoose(b.id)}>
          {when(b.approvedAt)}: {PHASES[b.phase]}</button></li>)}</ul>
    </details>}
  </section>
}
