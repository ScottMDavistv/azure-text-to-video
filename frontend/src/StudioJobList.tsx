import { useEffect, useState } from 'react'
import type { JobHistory, JobHistoryItem } from './secureJourney.mjs'

type Props = {
  load: (signal: AbortSignal, after: string | null) => Promise<JobHistory>
  open: (jobId: string) => void
  busy: boolean
  refreshKey: string
  refreshAccess: () => Promise<void>
}

export function StudioJobList({ load, open, busy, refreshKey, refreshAccess }: Props) {
  const [page, setPage] = useState<{ key: string; result?: JobHistory; failed?: boolean } | null>(null)
  const [after, setAfter] = useState<string | null>(null)
  const [revision, setRevision] = useState(0)
  const [refreshing, setRefreshing] = useState(false)
  const key = JSON.stringify([after, refreshKey, revision])
  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal, after).then(
      result => { if (!controller.signal.aborted) setPage({ key, result }) },
      () => { if (!controller.signal.aborted) setPage({ key, failed: true }) },
    )
    return () => controller.abort()
  }, [after, key, load])

  const visible = page?.key === key ? page : null
  async function refresh() {
    setRefreshing(true)
    try { await refreshAccess() } catch { /* The history read reports access failure. */ }
    finally { setAfter(null); setRevision(n => n + 1); setRefreshing(false) }
  }
  const date = (item: JobHistoryItem) => item.created_at
    ? new Date(item.created_at).toLocaleString()
    : 'Date unavailable'
  return <section className="panel" aria-labelledby="studio-my-jobs">
    <h2 id="studio-my-jobs">My Jobs</h2>
    <p className="muted">Open a job to see its status or retrieve its video. Opening never starts a render.</p>
    <button type="button" className="secondary" disabled={busy || refreshing}
      onClick={() => void refresh()}>Refresh jobs</button>
    {!visible ? <p role="status">Loading jobs…</p> :
      visible.failed ? <p role="status">Couldn’t load your jobs. Check project access and try Refresh jobs.</p> :
      visible.result?.jobs.length ? <ul>
        {visible.result.jobs.map(item => <li key={item.job_id}>
          <strong>{item.status}</strong> · {date(item)}{' '}
          <button type="button" className="secondary" aria-label={`Open ${item.status} job ${item.job_id}`}
            disabled={busy} onClick={() => open(item.job_id)}>Open job</button>
        </li>)}
      </ul> : <p role="status">No saved jobs on this page.</p>}
    {visible?.result?.next_after ? <button type="button" className="secondary" disabled={busy}
      onClick={() => setAfter(visible.result!.next_after)}>Next page</button> : null}
    {after ? <button type="button" className="secondary" disabled={busy} onClick={() => setAfter(null)}>First page</button> : null}
  </section>
}
