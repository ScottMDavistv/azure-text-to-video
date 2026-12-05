import { useEffect, useRef, useState } from 'react'
import { createVideoApi, type AdminJob, type AdminJobHistory, type AdminJobFields } from './secureJourney.mjs'
import { getSignedInAccount } from './entraAuth'
import { advanceMockJob, createMockJob, MOCK_STAGES, SCENES, validatePrompt, type MockJob } from './mockJourney.mjs'

type Api = ReturnType<typeof createVideoApi>
type Props = { api: Api; accountIdentity: string; project: string }

function money(cents: number) { return '$' + (cents / 100).toFixed(2) }
function cost(item: AdminJobFields) {
  if (item.actual_cents !== null) return money(item.actual_cents) + ' settled'
  return item.estimated_cents === null ? 'Not recorded' : money(item.estimated_cents) + ' estimate'
}

function AdminDemo() {
  // No API client, application jobs, credentials, or persistent state.
  const [mock, setMock] = useState<MockJob | null>(null)
  const [prompt, setPrompt] = useState('Offline storyboard fixture')
  const [message, setMessage] = useState<string | null>(null)
  return <section className="panel">
    <h2>Offline Demo</h2>
    <p>Uses a synthetic fixture. No real job, video, or provider charge.</p>
    <form onSubmit={event => {
      event.preventDefault()
      const invalid = validatePrompt(prompt)
      setMessage(invalid)
      if (!invalid) setMock(createMockJob(prompt, 1))
    }}>
      <label htmlFor="admin-demo-prompt">Demo prompt</label>
      <textarea id="admin-demo-prompt" value={prompt} maxLength={2000} onChange={event => setPrompt(event.target.value)} />
      <button type="submit">Create mock job</button>
    </form>
    {message ? <p role="alert">{message}</p> : null}
    {mock ? <>
      <p role="status">Mock status: {MOCK_STAGES[mock.stage]}</p>
      <button type="button" disabled={MOCK_STAGES[mock.stage] === 'completed'}
        onClick={() => setMock(advanceMockJob(mock))}>Advance simulation</button>
    </> : null}
    <h3>Scene plan preview</h3>
    <ul>{SCENES.map(scene => <li key={scene.title}>{scene.title} · {scene.duration} s</li>)}</ul>
  </section>
}

export function StudioAdmin({ api, accountIdentity, project, projectName }: Props & { projectName: string }) {
  const [view, setView] = useState<'jobs' | 'diagnostics' | 'demo'>('jobs')
  return <section aria-labelledby="studio-admin-heading">
    <h2 id="studio-admin-heading">Studio Admin</h2>
    <p>Selected project: <strong>{projectName}</strong></p>
    <div className="actions" role="group" aria-label="Admin views">
      <button type="button" aria-pressed={view === 'jobs'} onClick={() => setView('jobs')}>All Jobs</button>
      <button type="button" aria-pressed={view === 'diagnostics'} onClick={() => setView('diagnostics')}>API permission diagnostics</button>
      <button type="button" aria-pressed={view === 'demo'} onClick={() => setView('demo')}>Offline Demo</button>
    </div>
    {view === 'jobs' ? <AdminJobs api={api} accountIdentity={accountIdentity} project={project} /> : null}
    {view === 'diagnostics' ? <AdminDiagnostics api={api} accountIdentity={accountIdentity} project={project} /> : null}
    {view === 'demo' ? <AdminDemo /> : null}
  </section>
}

function AdminDiagnostics({ api, accountIdentity, project }: Props) {
  const request = useRef<AbortController | null>(null)
  const [message, setMessage] = useState('Run a read-only check for this project.')
  useEffect(() => () => { request.current?.abort() }, [])
  async function check() {
    request.current?.abort()
    const task = new AbortController()
    request.current = task
    setMessage('Checking access…')
    try {
      const result = await api.adminAccess(project, task.signal)
      if ((await getSignedInAccount())?.homeAccountId !== accountIdentity || task.signal.aborted) return
      setMessage('Admin project read: allowed. Video delivery: ' + (result.downloads_enabled ? 'enabled, subject to job checks.' : 'disabled.'))
    } catch {
      if (!task.signal.aborted) setMessage('This project’s Admin access could not be verified.')
    }
  }
  return <section className="panel"><h3>API permission diagnostics</h3>
    <button type="button" onClick={() => void check()}>Run access check</button><p role="status">{message}</p>
  </section>
}

function AdminJobs({ api, accountIdentity, project }: Props) {
  const [after, setAfter] = useState<string | null>(null)
  const [revision, setRevision] = useState(0)
  const [page, setPage] = useState<{ key: string; data?: AdminJobHistory } | null>(null)
  const [job, setJob] = useState<AdminJob | null>(null)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [preview, setPreview] = useState<string | null>(null)
  const active = useRef<AbortController | null>(null)
  const downloads = useRef(new Map<string, number>())
  const key = JSON.stringify([after, revision])
  useEffect(() => {
    const task = new AbortController()
    void api.adminJobs(project, task.signal, after).then(async data => {
      if ((await getSignedInAccount())?.homeAccountId === accountIdentity && !task.signal.aborted) {
        setPage({ key, data })
      }
    }).catch(() => { if (!task.signal.aborted) setPage({ key }) })
    return () => task.abort()
  }, [api, project, accountIdentity, after, key])
  useEffect(() => () => { if (preview) URL.revokeObjectURL(preview) }, [preview])
  useEffect(() => {
    const urls = downloads.current
    return () => {
      active.current?.abort()
      for (const [url, timer] of urls) { window.clearTimeout(timer); URL.revokeObjectURL(url) }
      urls.clear()
    }
  }, [])
  function clearDetail() {
    active.current?.abort()
    active.current = null
    setBusy(false)
    setJob(null)
    setPreview(null)
    setMessage('')
  }
  async function operation<T>(run: (signal: AbortSignal) => Promise<T>, show: (data: T) => void) {
    if (active.current) return
    const task = new AbortController()
    active.current = task
    setBusy(true)
    setMessage('')
    try {
      const data = await run(task.signal)
      if ((await getSignedInAccount())?.homeAccountId === accountIdentity && !task.signal.aborted) show(data)
    } catch {
      if (!task.signal.aborted) setMessage('Couldn’t verify access to that job or video.')
    } finally {
      if (active.current === task) { active.current = null; setBusy(false) }
    }
  }
  function open(id: string) {
    clearDetail()
    void operation(signal => api.adminJob(project, id, signal), setJob)
  }
  function media(action: 'preview' | 'download') {
    if (!job || job.status !== 'completed') return
    const id = job.job_id
    void operation(signal => api.adminVideo(project, id, action, signal), blob => {
      const url = URL.createObjectURL(blob)
      if (action === 'preview') { setPreview(url); return }
      const link = document.createElement('a')
      link.href = url
      link.download = id + '.mp4'
      link.click()
      downloads.current.set(url, window.setTimeout(() => {
        URL.revokeObjectURL(url)
        downloads.current.delete(url)
      }, 1000))
    })
  }
  const visible = page?.key === key ? page : null
  return <section className="panel">
    <h3>All Jobs in this project</h3>
    <button type="button" onClick={() => { clearDetail(); setAfter(null); setRevision(n => n + 1) }}>Refresh all jobs</button>
    {!visible ? <p role="status">Loading jobs…</p> : !visible.data ?
      <p role="status">Couldn’t read this project’s jobs.</p> : visible.data.jobs.length ?
        <ul>{visible.data.jobs.map(row => <li key={row.job_id}>
          <strong>{row.status}</strong> · Owner {row.owner_id} · {row.duration_s === null ? 'Duration not recorded' : row.duration_s + ' s'} · {cost(row)}{' '}
          <button type="button" disabled={busy} onClick={() => open(row.job_id)}
            aria-label={`Open Admin job ${row.job_id}`}>Open job</button>
        </li>)}</ul> : <p>No jobs on this page.</p>}
    {visible?.data?.next_after ? <button type="button" onClick={() => { clearDetail(); setAfter(visible.data!.next_after) }}>Next page</button> : null}
    {after ? <button type="button" onClick={() => { clearDetail(); setAfter(null) }}>First page</button> : null}
    {message ? <p role="status">{message}</p> : null}
    {job ? <section aria-labelledby="admin-job-heading">
      <h4 id="admin-job-heading">Job details</h4>
      <p>{job.status} · {cost(job)}</p><p>{job.prompt}</p>
      {job.status === 'completed' ? <div className="actions">
        <button type="button" disabled={busy} onClick={() => media('preview')}>Preview private video</button>
        <button type="button" disabled={busy} onClick={() => media('download')}>Download private video</button>
      </div> : null}
      {preview ? <video controls controlsList="nodownload" disablePictureInPicture src={preview} style={{ width: '100%' }} /> : null}
    </section> : null}
  </section>
}
