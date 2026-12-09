// A refresh hint for this tab, not a grant. Never store the prompt, tokens,
// media URLs, job status or anything that can create a job.
type SavedJob = { version: 1; project: string; job: string }

const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/
const key = (account: string) => 'vr.studio.last-opened-job.v1:' + account

export function readSavedStudioJob(account: string): SavedJob | null {
  try {
    const raw = sessionStorage.getItem(key(account))
    if (!raw || raw.length > 200) return null
    const saved: unknown = JSON.parse(raw)
    if (!saved || typeof saved !== 'object' || !('version' in saved) || saved.version !== 1 ||
        !('project' in saved) || typeof saved.project !== 'string' || !uuid.test(saved.project) ||
        !('job' in saved) || typeof saved.job !== 'string' || !uuid.test(saved.job)) return null
    return { version: 1, project: saved.project, job: saved.job }
  } catch {
    return null
  }
}

export function rememberSavedStudioJob(account: string, project: string, job: string) {
  if (!uuid.test(project) || !uuid.test(job)) return
  try {
    sessionStorage.setItem(key(account), JSON.stringify({ version: 1, project, job }))
  } catch {
    // Browser policy can block storage; manual history reads still work.
  }
}
