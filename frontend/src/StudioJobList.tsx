import { useEffect, useState } from 'react'
import { mergeRecentJobs, recentJobRank, RECENT_HISTORY_WINDOW, type JobHistoryItem, type JobHistory, type RecentJobHistory } from './secureJourney.mjs'

type Props = {
  load: (signal: AbortSignal, before: string | null, resume: string | null,
    legacyAfter: string | null) => Promise<RecentJobHistory | JobHistory>
  open: (jobId: string) => void
  busy: boolean
  refreshKey: string
  refreshAccess: () => Promise<void>
}
type Scan = { before: string | null; resume: string | null; legacyAfter: string | null; candidates: JobHistoryItem[] }
const FIRST: Scan = { before: null, resume: null, legacyAfter: null, candidates: [] }

export function StudioJobList({ refreshKey, ...props }: Props) {
  return <RecentJobList key={refreshKey} {...props} />
}

function RecentJobList({ load, open, busy, refreshAccess }: Omit<Props, 'refreshKey'>) {
  const [scan, setScan] = useState(FIRST)
  const [result, setResult] = useState<{
    forScan: Scan; candidates: JobHistoryItem[]; resume: string | null; legacyNext: string | null
  } | null>(null)
  const [error, setError] = useState<{ forScan: Scan; message: string } | null>(null)
  const [refreshing, setRefreshing] = useState(false)

  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal, scan.before, scan.resume, scan.legacyAfter).then(
      chunk => {
        if (!controller.signal.aborted) setResult('next_after' in chunk
          ? { forScan: scan, candidates: chunk.jobs, resume: null, legacyNext: chunk.next_after }
          : { forScan: scan, candidates: mergeRecentJobs(scan.candidates, chunk.jobs),
            resume: chunk.next_scan, legacyNext: null })
      },
      cause => {
        if (!controller.signal.aborted) setError({
          forScan: scan,
          message: cause?.status === 400
            ? 'This scan can no longer continue. Refresh jobs to restart.'
            : 'Couldn’t load your jobs. Check project access and try Refresh jobs.',
        })
      },
    )
    return () => controller.abort()
  }, [scan, load])
  const visible = result?.forScan === scan ? result : null
  const failed = error?.forScan === scan ? error.message : null
  const jobs = visible?.resume === null ? visible.candidates.slice(0, RECENT_HISTORY_WINDOW - 1) : []
  const next = visible?.resume === null && visible.candidates.length === RECENT_HISTORY_WINDOW
    ? recentJobRank(jobs[jobs.length - 1]) : null

  async function refresh() {
    setRefreshing(true)
    try { await refreshAccess() } catch { /* The history read reports access failure. */ }
    finally { setScan({ ...FIRST }); setRefreshing(false) }
  }
  const date = (item: JobHistoryItem) => item.created_at
    ? new Date(item.created_at).toLocaleString()
    : 'Date unavailable'

  return <section className="panel" aria-labelledby="studio-my-jobs">
    <h2 id="studio-my-jobs">My Jobs</h2>
    <p className="muted">Open a job to see its status or retrieve its video. Opening never starts a render.</p>
    <button type="button" className="secondary" disabled={busy || refreshing}
      onClick={() => void refresh()}>Refresh jobs</button>
    {failed ? <p role="status">{failed}</p> :
      !visible ? <p role="status">Loading jobs…</p> :
      visible.resume ? <p role="status">More history must be checked before the newest jobs can be shown.</p> :
      jobs.length ? <ul>
        {jobs.map(item => <li key={item.job_id}>
          <strong>{item.status}</strong> · {date(item)}{' '}
          <button type="button" className="secondary" aria-label={`Open ${item.status} job ${item.job_id}`}
            disabled={busy} onClick={() => open(item.job_id)}>Open job</button>
        </li>)}
      </ul> : <p role="status">No saved jobs on this page.</p>}
    {visible?.resume ? <button type="button" className="secondary" disabled={busy || refreshing}
      onClick={() => setScan({ ...scan, resume: visible.resume, candidates: visible.candidates })}>Continue history scan</button> : null}
    {next ? <button type="button" className="secondary" disabled={busy || refreshing}
      onClick={() => setScan({ ...FIRST, before: next })}>Next page</button> : null}
    {visible?.legacyNext ? <button type="button" className="secondary" disabled={busy || refreshing}
      onClick={() => setScan({ ...FIRST, legacyAfter: visible.legacyNext })}>Next page</button> : null}
    {scan.before || scan.legacyAfter ? <button type="button" className="secondary" disabled={busy || refreshing}
      onClick={() => setScan({ ...FIRST })}>First page</button> : null}
  </section>
}
