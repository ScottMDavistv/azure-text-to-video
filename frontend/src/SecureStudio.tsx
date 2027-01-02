import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { acquireApiToken, acquireLedgerOwnerToken, apiScopes, getSignedInAccount, ledgerOwnerScopes, signInAgain } from './entraAuth'
import { STUDIO_OWNER_V43_ORIGIN } from './entraAuthCore'
import { SCENES, TOTAL_SECONDS, validatePrompt } from './mockJourney.mjs'
import {
  createVideoApi, duplicateOverrideOffered, PAID_ONE_CLIP_PROFILE, validateProjectId,
  hostedQueueEligible, hostedQueueAttempted, recordHostedQueueAttempt, hostedPaidOptions,
  PAID_CLIP_DURATIONS, type HostedProjectLimits, type StudioProject, type VideoJob,
} from './secureJourney.mjs'

import { shouldPauseStatusPolling } from './statusPolling.mjs'
import type { SpellingItem } from './composer/spelling.mjs'
import { answersKey, focusedQuestions, readyToConfirm, type QuestionResponse } from './composer/questions.mjs'
import { DEFAULT_BRAND_TERMS } from './composer/brandTerms.mjs'
import { StudioJobList } from './StudioJobList'
import { StudioAdmin } from './StudioAdmin'
import StudioStart from './StudioStart'
import LongVideoStudio from './LongVideoStudio'
import LedgerSetup from './LedgerSetup'
import FalKeys from './FalKeys'
import { MoneyReading, WorkReading } from './moneyReading'
import { readSavedStudioJob, rememberSavedStudioJob } from './studioSavedJob'
import { afterFirstRead } from './firstVisit.mjs'
import { readProjects, rememberProjects } from './studioProjectCache.mjs'

const apiOrigin = import.meta.env.VITE_VIDEO_API_ORIGIN?.trim() || ''
const studioOneClip = import.meta.env.VITE_ENABLE_LOCAL_STUDIO_ONE_CLIP === 'true' && !apiOrigin &&
  window.location.hostname === 'localhost'
const projectPicker = import.meta.env.VITE_ENABLE_STUDIO_PROJECT_PICKER === 'true'
const billingEnvironment = import.meta.env.VITE_STUDIO_BILLING_ENV ?? ''
const billingReadsEnabled = import.meta.env.VITE_ENABLE_STUDIO_BILLING_READS === 'true'
const longVideoDraftEnabled = import.meta.env.VITE_ENABLE_LONG_VIDEO_DRAFT === 'true'
// Release 5.2.2: the owner's download of a published long video (default off).
const longVideoExportEnabled = import.meta.env.VITE_ENABLE_LONG_VIDEO_EXPORT === 'true'
// R184 (protocol v3): long-video approval through the capacity ledger with owner sign-in.
const r184Ledger = import.meta.env.VITE_ENABLE_R184_LEDGER === 'true'
// R184 P11: the owner's ledger setup page (needs the ledger flag too).
const r184Setup = r184Ledger && import.meta.env.VITE_ENABLE_R184_SETUP === 'true'
const falKeysPage = r184Setup && import.meta.env.VITE_ENABLE_FAL_KEYS === 'true'      // 5.5 (R205)
const moneyApart = r184Ledger && import.meta.env.VITE_ENABLE_MONEY_APART === 'true'      // 5.5 (R188)
const workIds = r184Ledger && import.meta.env.VITE_ENABLE_WORK_IDS === 'true'      // 5.5 (R242)
// Release 5.4: Studio as pages, and versions of finished videos. Each has its own switch.
const studioPages = r184Ledger && import.meta.env.VITE_ENABLE_STUDIO_PAGES === 'true'
const filmVersions = studioPages && import.meta.env.VITE_ENABLE_FILM_VERSIONS === 'true'
// 4.3 durable Studio (served from its gateway origin) forbids the duplicate override.
const durableStudio = !apiOrigin && window.location.origin === STUDIO_OWNER_V43_ORIGIN
const duplicateOverride = duplicateOverrideOffered(window.location.origin, STUDIO_OWNER_V43_ORIGIN, studioOneClip)
const initialProject = projectPicker ? '' : import.meta.env.VITE_VIDEO_PROJECT_ID?.trim() || ''
const pollInterval = 3000
const statusDeadline = 10000
const hostedQueueStorage = () => window.localStorage
type PendingCreation = Readonly<{ project: string; account: string; prompt: string; operationId: string; retried: boolean; confirmDuplicate: boolean; durationSeconds: number; hostedPaid: boolean }>

const usd = (cents: number) => '$' + (cents / 100).toFixed(2)

function displayError(error: unknown): string {
  if (error instanceof Error && (
    error.name === 'VideoApiError' || error.message === 'API permission required')) {
    return error.message
  }
  return 'The authenticated request could not complete. Check connectivity and permissions.'
}


// L-13 (D69): say what the server actually holds. Only a job the server shows
// as "created" (confirmed, not yet queued) is offered for explicit queueing.
function notDraftNotice(status: string): string {
  switch (status) {
    case 'created':
      return ' Nothing was queued by this page. The server shows this job was already confirmed but not queued; it has not been queued automatically. Use the job status below to queue it explicitly if you still want it.'
    case 'queued':
    case 'processing':
      return ' Nothing was queued by this page. The server shows this job is already ' + status + '; there is nothing more to confirm or queue. Follow its status below.'
    case 'completed':
      return ' Nothing was queued by this page. The server shows this job is already completed; there is nothing more to confirm or queue.'
    case 'cancelled':
      return ' Nothing was confirmed or queued by this page. The server shows this job was cancelled; create a new request if you still want a video.'
    case 'failed':
      return ' Nothing was confirmed or queued by this page. The server shows this job failed; review it before creating a new request.'
    default:
      return ' Nothing was confirmed or queued by this page. The server shows this job is no longer a draft; check its status below.'
  }
}

const browserStore = () => window.localStorage

export default function SecureStudio({ accountIdentity }: { accountIdentity: string | null }) {
  const [known] = useState(() => projectPicker ? readProjects(browserStore, accountIdentity) : null)
  const [projectId, setProjectId] = useState<string>(initialProject || known?.selected || '')
  const [projects, setProjects] = useState<StudioProject[] | null>(known?.projects ?? null)
  const [projectListError, setProjectListError] = useState(false)
  const [projectListRevision, setProjectListRevision] = useState(0)
  const [projectListRead, setProjectListRead] = useState(0)        // read again by itself while the server starts
  const [projectListWaking, setProjectListWaking] = useState(false)
  const [projectListAsk, setProjectListAsk] = useState(false)      // 5.5 (R161): Microsoft wants a press before the first list
  const wakeTries = useRef(0)
  const manualProjectSelection = useRef(false)
  const restoredJob = useRef(false)
  const projectRef = useRef(projectId)
  projectRef.current = projectId
  const [uncertainProjects, setUncertainProjects] = useState<ReadonlySet<string>>(() => new Set())
  const [availableRecoveries, setAvailableRecoveries] = useState<ReadonlySet<string>>(() => new Set())
  const recoveryKey = (account: string, project: string) => JSON.stringify([account, project])
  const pendingCreations = useRef(new Map<string, PendingCreation>())
  const rememberCreation = (pending: PendingCreation) => {
    pendingCreations.current.set(pending.project, pending)
    setAvailableRecoveries(previous => new Set([...previous, recoveryKey(pending.account, pending.project)]))
  }
  const forgetCreation = (pending: PendingCreation) => {
    pendingCreations.current.delete(pending.project)
    setAvailableRecoveries(previous => {
      const next = new Set(previous)
      next.delete(recoveryKey(pending.account, pending.project))
      return next
    })
  }
  const creationUncertain = uncertainProjects.has(projectId.toLowerCase())
  const [prompt, setPrompt] = useState('')
  const [durationSeconds, setDurationSeconds] = useState(5)
  const [limitsRevision, setLimitsRevision] = useState(0)
  const [limitsState, setLimitsState] = useState<{ key: string; limits: HostedProjectLimits | null } | null>(null)
  const [hostedOptInKey, setHostedOptInKey] = useState<string | null>(null)
  const [job, setJob] = useState<VideoJob | null>(null)
  const [jobToReopen, setJobToReopen] = useState('')
  const [adminCheck, setAdminCheck] = useState<{
    key: string; result: 'verified'; name: string
  } | { key: string; result: 'denied' | 'unavailable' } | null>(null)
  const [adminView, setAdminView] = useState(false)
  const [draftProject, setDraftProject] = useState<string | null>(null)
  const [setupProject, setSetupProject] = useState<string | null>(null)
  const [keysProject, setKeysProject] = useState<string | null>(null)
  const [accessRevision, setAccessRevision] = useState(0)
  const [readOnlyJobId, setReadOnlyJobId] = useState<string | null>(null)
  const [selectedScene, setSelectedScene] = useState(0)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [pollEpoch, setPollEpoch] = useState(0)
  const [pollPaused, setPollPaused] = useState(false)
  const [pollError, setPollError] = useState<string | null>(null)
  const [queueError, setQueueError] = useState<string | null>(null)
  const [videoUrl, setVideoUrl] = useState<string | null>(null)
  const [draftText, setDraftText] = useState('')
  const [dismissed, setDismissed] = useState<ReadonlySet<string>>(() => new Set())
  // Answers belong to one draft version (verdict M4): keyed by job and version.
  const [answers, setAnswers] = useState<{ key: string; responses: ReadonlyMap<string, QuestionResponse> }>(() => ({ key: '', responses: new Map() }))
  const [vocabulary, setVocabulary] = useState<{ project: string; terms: string[]; status: 'project' | 'none' | 'unavailable' } | null>(null)
  const [spellingUnavailable, setSpellingUnavailable] = useState(false)
  // R4-04: after an uncertain save, 'readback' = must reload from the server
  // first; 'review' = reloaded, owner must review. Only a successful
  // same-session read moves 'readback' to 'review'.
  const [reviewState, setReviewState] = useState<null | 'readback' | 'review'>(null)
  const attempt = useRef<{ jobId: string; text: string; startText: string } | null>(null)
  const readBackStatus = useRef('')   // L-13: the status a 'not-draft' read-back found
  const needsReview = reviewState !== null
  const errorSummary = useRef<HTMLParagraphElement | null>(null)
  const jobStatusHeading = useRef<HTMLHeadingElement | null>(null)
  const generation = useRef(0)
  const inFlight = useRef<AbortController | null>(null)
  const terminalPoll = useRef<string | null>(null)
  const invalidate = () => {
    generation.current += 1
    inFlight.current?.abort()
    inFlight.current = null
  }
  const begin = useCallback(() => {
    inFlight.current?.abort()
    const controller = new AbortController()
    inFlight.current = controller
    const version = ++generation.current
    return { controller, current: () => generation.current === version && !controller.signal.aborted }
  }, [])

  useEffect(() => { if (error) errorSummary.current?.focus() }, [error])

  const api = useMemo(() => createVideoApi({
    baseUrl: apiOrigin,
    studioOneClip,
    r184Ledger,
    r184Setup,
    // R184: the Ledger.Owner token for the signed-in owner, checked against the same account.
    ownerTokenProvider: async (interactive = true) => {
      const before = await getSignedInAccount()
      if (!accountIdentity || before?.homeAccountId !== accountIdentity) throw new Error('Authentication session changed')
      const result = await acquireLedgerOwnerToken(interactive)
      const after = await getSignedInAccount()
      if (after?.homeAccountId !== accountIdentity || !result?.accessToken) throw new Error('Authentication session changed')
      return result.accessToken
    },
    // R208, R259: a new sign-in for one step; the window opens straight from the click, so nothing is awaited before it
    freshTokenProvider: async () => {
      const result = await signInAgain(apiScopes)
      if (!accountIdentity || result.account?.homeAccountId !== accountIdentity || !result.accessToken) throw new Error('Authentication session changed')
      return result.accessToken
    },
    tokenProvider: async (interactive = true) => {
      const before = await getSignedInAccount()
      if (!accountIdentity || before?.homeAccountId !== accountIdentity) {
        throw new Error('Authentication session changed')
      }
      const result = await acquireApiToken(interactive)
      const after = await getSignedInAccount()
      if (after?.homeAccountId !== accountIdentity || !result?.accessToken) {
        throw new Error('Authentication session changed')
      }
      return result.accessToken
    },
    fetcher: async (url, options) => {
      const response = await fetch(url, options)
      const current = await getSignedInAccount()
      if (!accountIdentity || current?.homeAccountId !== accountIdentity) {
        throw new Error('Authentication session changed')
      }
      return response
    },
  }), [accountIdentity])
  useEffect(() => {
    if (!projectPicker || !accountIdentity) return
    const task = new AbortController()
    let again = 0
    void api.myProjects(task.signal, projectListRevision > 0).then(async list => {
      const current = await getSignedInAccount()
      if (task.signal.aborted || current?.homeAccountId !== accountIdentity) return
      wakeTries.current = 0
      setProjectListWaking(false)
      setProjects(list)
      rememberProjects(browserStore, accountIdentity, list, projectRef.current)
      if (manualProjectSelection.current || projectRef.current) return
      const saved = readSavedStudioJob(accountIdentity)
      if (saved && list.some(project => project.id === saved.project)) {
        setProjectId((previous: string) => previous || saved.project)
      } else if (studioPages && list.length === 1) {         // 5.4.2: nothing to choose, so nothing to ask
        setProjectId((previous: string) => previous || list[0].id)
        rememberProjects(browserStore, accountIdentity, list, list[0].id)
      }
    }).catch(cause => {
      if (task.signal.aborted) return
      const { wait, waking, ask } = afterFirstRead(cause, wakeTries.current)     // 5.5: a server that is starting is not an error
      if (wait !== undefined) {
        wakeTries.current++
        setProjectListWaking(waking === true)
        again = window.setTimeout(() => setProjectListRead(n => n + 1), wait)
        return
      }
      setProjectListWaking(false)
      if (cause instanceof Error && 'status' in cause && (cause.status === 401 || cause.status === 403)) {     // refused: show nothing remembered
        rememberProjects(browserStore, accountIdentity, [], '')
        setProjects(null)
      }
      setProjectListAsk(ask === true)
      setProjectListError(true)
    })
    return () => { task.abort(); window.clearTimeout(again) }
  }, [api, accountIdentity, projectListRevision, projectListRead])
  const selectedProject = projects?.find(project => project.id === projectId)
  const projectAllowed = !projectPicker || !!selectedProject
  const loadMyJobs = useCallback(async (signal: AbortSignal, before: string | null, resume: string | null,
    legacyAfter: string | null) => {
    const result = legacyAfter === null ? await api.recentMyJobs(projectId, signal, before, resume) :
      await api.myJobs(projectId, signal, legacyAfter)
    if ((await getSignedInAccount())?.homeAccountId !== accountIdentity || signal.aborted) {
      throw new Error('Authentication session changed')
    }
    return result
  }, [api, projectId, accountIdentity])
  const validHistoryProject = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(projectId)
  const limitsKey = accountIdentity && validHistoryProject && projectAllowed
    ? JSON.stringify([accountIdentity, projectId, limitsRevision])
    : null
  const currentLimitsState = limitsState?.key === limitsKey ? limitsState : null
  const limits = currentLimitsState?.limits ?? null
  const hostedOptions = hostedPaidOptions(limits)
  const hostedPaidAvailable = durableStudio && hostedOptions.length > 0
  const hostedPaidSelected = !!limitsKey && hostedOptInKey === limitsKey
  const hostedSelectionAvailable = hostedPaidAvailable &&
    hostedOptions.some(option => option.duration_s === durationSeconds)
  const hostedPaidJob = durableStudio && job?.profile === PAID_ONE_CLIP_PROFILE
  const hostedJobWithinLimits = !hostedPaidJob || (hostedPaidAvailable && hostedOptions.some(
    option => option.duration_s === job?.duration_s && option.estimated_cents === job?.estimated_cents))
  const durationChoices: readonly number[] = studioOneClip ? PAID_CLIP_DURATIONS :
    hostedOptions.map(option => option.duration_s)
  useEffect(() => {
    if (!limitsKey) return
    const task = new AbortController()
    const readLimits = durableStudio ? api.hostedProjectLimits : api.projectLimits
    void readLimits(projectId, task.signal).then(async value => {
      if ((await getSignedInAccount())?.homeAccountId !== accountIdentity) return
      if (!task.signal.aborted) setLimitsState({ key: limitsKey, limits: value })
    }).catch(() => {
      if (!task.signal.aborted) setLimitsState({ key: limitsKey, limits: null })
    })
    return () => task.abort()
  }, [api, projectId, limitsKey, accountIdentity])
  const adminKey = adminView && accountIdentity && validHistoryProject && projectAllowed
    ? JSON.stringify([accountIdentity, projectId, accessRevision])
    : null
  const currentAdminCheck = adminCheck?.key === adminKey ? adminCheck : null
  useLayoutEffect(() => {
    if (!adminKey) return
    const task = new AbortController()
    // Cancel in the commit that changes the account/project/view. Fetch's
    // account check runs before body parsing, so check again before using it.
    void (async () => {
      try {
        const result = await api.adminAccess(projectId, task.signal)
        const current = await getSignedInAccount()
        if (task.signal.aborted || current?.homeAccountId !== accountIdentity) return
        setAdminCheck({ key: adminKey, result: 'verified', name: result.project_name })
      } catch (cause) {
        if (!task.signal.aborted) setAdminCheck({
          key: adminKey,
          result: cause instanceof Error && 'status' in cause && [401, 403].includes(Number(cause.status))
            ? 'denied' : 'unavailable',
        })
      }
    })()
    return () => task.abort()
  }, [api, accountIdentity, projectId, adminKey])
  async function refreshHistoryAccess() {
    const before = await getSignedInAccount()
    if (!accountIdentity || before?.homeAccountId !== accountIdentity) return
    await acquireApiToken()
    if ((await getSignedInAccount())?.homeAccountId === accountIdentity) setAccessRevision(n => n + 1)
  }
  function selectProject(value: string) {
    manualProjectSelection.current = true
    restoredJob.current = true
    invalidate()
    setAdminCheck(null)
    setHostedOptInKey(null)
    setLimitsRevision(n => n + 1)
    setProjectId(value)
    setJob(null); setJobToReopen(''); setReadOnlyJobId(null); setVideoUrl(null)
    setBusy(false); setError(null); setPollError(null); setQueueError(null)
  }
  useEffect(() => () => { if (videoUrl) URL.revokeObjectURL(videoUrl) }, [videoUrl])
  useEffect(() => () => { generation.current += 1; inFlight.current?.abort() }, [])

  const activeJobId = !adminView && job && job.status !== 'draft' && job.status !== 'completed' && job.status !== 'failed' && job.status !== 'cancelled' ? job.job_id : null
  useEffect(() => {
    if (!accountIdentity || !activeJobId || busy) return
    const sessionKey = JSON.stringify([accountIdentity, projectId, activeJobId])
    if (terminalPoll.current === sessionKey) return
    const version = generation.current
    const abort = new AbortController()
    const current = () => !abort.signal.aborted && generation.current === version
    let timer: number
    const started = Date.now()
    let consecutiveErrors = 0
    setPollPaused(false)
    const pause = () => {
      terminalPoll.current = sessionKey
      setPollPaused(true)
      setPollError('Automatic status checks paused. The job may still be running. Resume checks when ready; do not submit a replacement job.')
    }
    const poll = async () => {
      if (shouldPauseStatusPolling(Date.now() - started, consecutiveErrors)) { pause(); return }
      const deadline = new AbortController()
      const signal = AbortSignal.any([abort.signal, deadline.signal])
      const timeout = window.setTimeout(() => {
        deadline.abort(new DOMException('Status request timed out', 'TimeoutError'))
      }, statusDeadline)
      // The deadline also covers token acquisition and response parsing.
      // Those promises may not observe the fetch signal themselves.
      let onAbort: () => void = () => {}
      const cancelled = new Promise<never>((_, reject) => {
        onAbort = () => reject(signal.reason)
        signal.addEventListener('abort', onAbort, { once: true })
      })
      try {
        const next = await Promise.race([cancelled, (async () => {
          const result = await api.status(projectId, activeJobId, signal, activeJobId !== readOnlyJobId)
          return (await getSignedInAccount())?.homeAccountId === accountIdentity ? result : null
        })()])
        if (!current() || !next) return
        consecutiveErrors = 0
        setPollError(null)
        setJob(next)
        if (next.status === 'completed' || next.status === 'failed' || next.status === 'cancelled') return
      } catch (cause) {
        if (!current()) return
        consecutiveErrors += 1
        setPollError(deadline.signal.aborted ?
          'The status check timed out. The studio will try again.' : displayError(cause))
        if (cause instanceof Error && 'status' in cause &&
            [401, 403, 404].includes(Number(cause.status))) {
          terminalPoll.current = sessionKey
          return
        }
      } finally {
        window.clearTimeout(timeout)
        signal.removeEventListener('abort', onAbort)
      }
      if (shouldPauseStatusPolling(Date.now() - started, consecutiveErrors)) { pause(); return }
      timer = window.setTimeout(poll, pollInterval)
    }
    timer = window.setTimeout(poll, 0)
    return () => { abort.abort(); window.clearTimeout(timer) }
  }, [api, activeJobId, projectId, accountIdentity, busy, pollEpoch, readOnlyJobId])

  async function queueJob(project: string, jobId: string, task: ReturnType<typeof begin>) {
    try {
      await api.queue(project, jobId, task.controller.signal)
      if (task.current()) {
        setQueueError(null)
        setJob(previous => previous?.job_id === jobId ? { ...previous, status: 'queued' } : previous)
      }
    } catch (cause) {
      if (task.current()) {
        setQueueError(displayError(cause) + (hostedPaidJob
          ? ' The job was saved. Check its status and have the original outcome reconciled before any further action.'
          : ' The job was saved. Check its status before retrying the queue.'))
      }
    }
  }

  // Scott 2026-12-02: the same exact prompt within 60 s is asked first.
  const [duplicate, setDuplicate] = useState<{ project: string; prompt: string; job_id: string; seconds_ago: number } | null>(null)
  // R4-16: the question is about the last 60 s; it closes when that window ends.
  useEffect(() => {
    if (!duplicate) return
    const timer = setTimeout(() => setDuplicate(null), Math.max(0, 60 - duplicate.seconds_ago) * 1000)
    return () => clearTimeout(timer)
  }, [duplicate])
  async function create(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault()
    await startCreation(false)
  }
  async function openEarlierJob() {
    if (inFlight.current || !duplicate) return
    const earlier = duplicate
    const task = begin()
    setBusy(true)
    setError(null)
    try {
      const found = await api.status(earlier.project, earlier.job_id, task.controller.signal)
      if (!task.current()) return
      setDuplicate(null)
      setJob(found)
      setDraftText(found.prompt)
      setDismissed(new Set())
      setAnswers({ key: '', responses: new Map() })
      setReviewState(null)
    } catch (cause) {
      if (task.current()) setError(displayError(cause))
    } finally {
      if (task.current()) { setBusy(false); inFlight.current = null }
    }
  }
  async function reopenJob(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!studioOneClip) return
    await openSavedJob(jobToReopen.trim(), true)
  }
  const openSavedJob = useCallback(async (jobId: string, onlyOneClip = false, restore = false) => {
    if (!accountIdentity || inFlight.current) return
    const task = begin()
    setBusy(true)
    setError(null)
    try {
      const project = validateProjectId(projectId)
      const id = validateProjectId(jobId)
      const found = await api.status(project, id, task.controller.signal, !restore)
      if ((await getSignedInAccount())?.homeAccountId !== accountIdentity || !task.current()) return
      if ((onlyOneClip && found.profile !== 'wan26-single-5s-720p-v1') || found.status === 'draft') {
        if (!restore) setError('Choose a confirmed job in this project.')
        return
      }
      // Reopen is an authenticated status read, not a create or queue action.
      setVideoUrl(null)
      setDuplicate(null)
      setQueueError(null)
      setPollError(null)
      setPollPaused(false)
      setReviewState(null)
      terminalPoll.current = null
      rememberSavedStudioJob(accountIdentity, project, found.job_id)
      setReadOnlyJobId(found.job_id)
      setJob(found)
      if (!restore) jobStatusHeading.current?.focus()
    } catch (cause) {
      if (!restore && task.current()) setError(displayError(cause))
    } finally {
      if (task.current()) { setBusy(false); inFlight.current = null }
    }
  }, [api, accountIdentity, projectId, begin])

  useEffect(() => {
    if (!accountIdentity || adminView || !validHistoryProject || !projectAllowed || job ||
        restoredJob.current || inFlight.current) return
    const saved = readSavedStudioJob(accountIdentity)
    if (!saved || saved.project !== projectId.toLowerCase()) return
    // Defer until the current effects are mounted (StrictMode may clean up
    // and remount them). Never restore across projects or a user selection.
    const timer = window.setTimeout(() => {
      if (restoredJob.current || inFlight.current) return
      restoredJob.current = true
      void openSavedJob(saved.job, false, true)
    }, 0)
    return () => window.clearTimeout(timer)
  }, [accountIdentity, adminView, projectId, validHistoryProject, projectAllowed, job, openSavedJob])
  async function startCreation(confirmDuplicate: boolean) {
    if (!projectAllowed || inFlight.current || creationUncertain || pendingCreations.current.has(projectId.toLowerCase())) return
    if (confirmDuplicate && !duplicateOverride) return
    if (hostedPaidSelected && !hostedSelectionAvailable) {
      setError('Hosted paid rendering is on hold until the selected project’s limits are verified.')
      return
    }
    const promptError = validatePrompt(prompt)
    if (promptError) { setError(promptError); return }
    try {
      validateProjectId(projectId)
      if (!accountIdentity) { setError('Sign in with Microsoft first.'); return }
    } catch (cause) { setError(displayError(cause)); return }
    const project = validateProjectId(projectId)
    const pending: PendingCreation = Object.freeze({ project, account: accountIdentity!,
      prompt, operationId: crypto.randomUUID(), retried: false, confirmDuplicate,
      durationSeconds, hostedPaid: hostedPaidSelected })
    rememberCreation(pending)
    const task = begin()
    setBusy(true)
    setError(null)
    setPollError(null)
    setQueueError(null)
    setVideoUrl(null)
    try {
      const created = await api.submit(project, pending.prompt, task.controller.signal, pending.operationId,
        { confirmDuplicate, durationSeconds: pending.durationSeconds, hostedPaid: pending.hostedPaid })
      if ((await getSignedInAccount())?.homeAccountId !== accountIdentity || !task.current()) {
        setUncertainProjects(previous => new Set([...previous, project]))
        return
      }
      forgetCreation(pending)
      setDuplicate(null)
      setJob(created)
      setDraftText(created.prompt)
      setDismissed(new Set())
      setAnswers({ key: '', responses: new Map() })
      setReviewState(null)
      // R4 A22: a new request is a draft. Nothing queues until the owner
      // reviews it and confirms the prompt, duration and estimate.
    } catch (cause) {
      if (cause instanceof Error && 'outcomeUnknown' in cause && cause.outcomeUnknown === true) {
        // Keep the original project's hold even if the owner changed projects
        // while the dispatched request was being aborted.
        setUncertainProjects(previous => new Set([...previous, project.toLowerCase()]))
      } else {
        forgetCreation(pending)
      }
      const earlier = cause instanceof Error && 'duplicate' in cause
        ? (cause as { duplicate?: { job_id: string; seconds_ago: number } }).duplicate : undefined
      if (earlier && task.current()) {
        setDuplicate({ project, prompt: pending.prompt, ...earlier })
        return
      }
      if (task.current()) setError(displayError(cause))
    } finally {
      if (task.current()) { setBusy(false); inFlight.current = null }
    }
  }
  async function recoverCreation() {
    const pending = pendingCreations.current.get(projectId.toLowerCase())
    if (inFlight.current || !creationUncertain || !pending || pending.retried ||
        pending.account !== accountIdentity ||
        (pending.hostedPaid && (!hostedPaidAvailable ||
          !hostedOptions.some(option => option.duration_s === pending.durationSeconds)))) return
    // Spend the one explicit recovery attempt before awaiting anything.
    pendingCreations.current.set(pending.project, Object.freeze({ ...pending, retried: true }))
    setAvailableRecoveries(previous => {
      const next = new Set(previous)
      next.delete(recoveryKey(pending.account, pending.project))
      return next
    })
    const task = begin()
    setBusy(true)
    setError(null)
    try {
      if ((await getSignedInAccount())?.homeAccountId !== pending.account) {
        throw new Error('Authentication session changed')
      }
      const recovered = await api.submit(pending.project, pending.prompt,
        task.controller.signal, pending.operationId, { recovery: true, confirmDuplicate: pending.confirmDuplicate, durationSeconds: pending.durationSeconds, hostedPaid: pending.hostedPaid })
      if (!task.current() || (await getSignedInAccount())?.homeAccountId !== pending.account) return
      forgetCreation(pending)
      setUncertainProjects(previous => {
        const next = new Set(previous)
        next.delete(pending.project)
        return next
      })
      setJob(recovered)
      setDraftText(recovered.prompt)
      setDismissed(new Set())
      setQueueError(null)
      setPollError(null)
      // Recovery never queues automatically. A recovered created job may be
      // queued separately through the existing, known-ID queue action.
    } catch (cause) {
      if (!task.current()) return
      // Re-review 3/4, R4-03: contention AND duplicate answers are definite for
      // THIS ATTEMPT only. The original request may still commit (e.g. it saw
      // the earlier claim just outside the 60 s window while this attempt saw
      // it just inside), so the hold stays and recovery is offered again until
      // the server returns the operation's own job.
      // An intake-closed answer is likewise definite for this attempt only.
      if (cause instanceof Error && ('contention' in cause || 'duplicate' in cause || 'intakePaused' in cause)) {
        // This attempt was answered definitely, so it does not spend the one recovery.
        pendingCreations.current.set(pending.project, Object.freeze({ ...pending, retried: false }))
        setAvailableRecoveries(previous => new Set(previous).add(recoveryKey(pending.account, pending.project)))
        setError('intakePaused' in cause
          ? displayError(cause) + ' The earlier request is still unresolved, so the project stays on hold. Try recovery again after intake reopens.'
          : ('duplicate' in cause
            ? 'This recovery attempt matched an earlier job with the same prompt and created nothing.'
            : displayError(cause)) +
          ' The original request may still be saving; the project stays on hold. Try recovery again in a moment.')
        return
      }
      setError(displayError(cause))
    } finally {
      if (task.current()) { setBusy(false); inFlight.current = null }
    }
  }
  const hostedQueueOnHold = !!(hostedPaidJob && job?.status === 'created' &&
    hostedQueueAttempted(hostedQueueStorage, projectId, job.job_id))
  // Opening from My Jobs still only reads. An exact hosted confirmation can
  // be prepared by a separate click; archived legacy jobs stay read-only.
  const canRetryQueue = !creationUncertain && (hostedPaidJob
    ? !!accountIdentity && queueError === null && !hostedQueueOnHold &&
      hostedQueueEligible(job, selectedProject, limits)
    : job?.job_id !== readOnlyJobId &&
      (job?.status === 'created' || (job?.status === 'queued' && queueError !== null)))
  async function queueAgain() {
    if (inFlight.current || !job || !canRetryQueue) return
    const project = projectId
    const jobId = job.job_id
    if (hostedPaidJob && !recordHostedQueueAttempt(hostedQueueStorage, project, jobId)) {
      setQueueError('Studio could not record a new prepare attempt. Check this job’s status; do not resubmit.')
      return
    }
    const task = begin()
    setBusy(true)
    setError(null)
    setPollError(null)
    try {
      await queueJob(project, jobId, task)
    } finally {
      if (task.current()) { setBusy(false); inFlight.current = null }
    }
  }
  const draft = job?.status === 'draft' ? job : null
  // The word list is loaded only when a draft is reviewed, and the scan runs
  // once per stored prompt (not on every dismissal).
  const [speller, setSpeller] = useState<typeof import('./composer/spelling.mjs') | null>(null)
  useEffect(() => {
    if (!draft || speller || spellingUnavailable) return
    let live = true
    // Verdict L7: say so when the lazy spellchecker cannot load.
    void import('./composer/spelling.mjs').then(module => { if (live) setSpeller(module) },
      () => { if (live) setSpellingUnavailable(true) })
    return () => { live = false }
  }, [draft, speller, spellingUnavailable])
  // Verdict L7: project-approved vocabulary is never flagged.
  useEffect(() => {
    if (!draft || vocabulary?.project === projectId) return
    let live = true
    const project = projectId
    const controller = new AbortController()
    void api.vocabulary(project, controller.signal).then(
      terms => { if (live) setVocabulary({ project, terms, status: terms.length ? 'project' : 'none' }) },
      () => { if (live) setVocabulary({ project, terms: [], status: 'unavailable' }) })
    return () => { live = false; controller.abort() }
  }, [draft, projectId, vocabulary, api])
  const draftPrompt = draft?.prompt
  const brandTerms = useMemo(() => [...DEFAULT_BRAND_TERMS, ...(vocabulary && vocabulary.project === projectId ? vocabulary.terms : [])],
    [vocabulary, projectId])
  const allSpelling = useMemo<SpellingItem[]>(() => {
    if (!speller || draftPrompt === undefined) return []
    try { return speller.suggestSpelling(draftPrompt, { brandTerms }) } catch { return [] }
  }, [speller, draftPrompt, brandTerms])
  const spelling = allSpelling.filter(item => !dismissed.has(item.start + ':' + item.word))
  const draftKey = draft && Number.isSafeInteger(draft.draft_version) ? answersKey(draft) : ''
  const responses = answers.key === draftKey ? answers.responses : new Map<string, QuestionResponse>()
  const questions = useMemo(() => draft ? focusedQuestions(draft.prompt, {
    profile: draft.profile ?? '', paid: draft.profile !== 'synthetic-300s', duration_s: draft.duration_s ?? 0,
    estimated_cents: draft.estimated_cents ?? 0,
  }) : [], [draft])
  const questionsReady = readyToConfirm(questions, responses)
  function respond(id: string, response: QuestionResponse) {
    setAnswers(previous => {
      const base = previous.key === draftKey ? previous.responses : new Map<string, QuestionResponse>()
      return { key: draftKey, responses: new Map([...base, [id, response]]) }
    })
  }
  async function saveDraft(nextPrompt: string) {
    if (inFlight.current || !draft || !draft.prompt_sha256 || !Number.isSafeInteger(draft.draft_version)) return
    const project = projectId
    // The editor text when this save started. A suggestion saves text the
    // editor never showed, so both it and the saved text count as "not edited
    // since" (pre-review M-C); anything else the owner typed is kept unsaved.
    const startText = draftText
    const task = begin()
    setBusy(true)
    setError(null)
    try {
      const revised = await api.reviseDraft(project, draft, nextPrompt, task.controller.signal)
      if (task.current()) {
        setJob(revised)
        setDraftText(current => current === nextPrompt || current === startText ? revised.prompt : current)
        setDismissed(new Set())
        setReviewState(null)
        // The new draft version starts with no answers (answersKey changed).
      }
    } catch (cause) {
      if (!task.current()) return
      // Verdict M5: never claim the draft is unchanged when the outcome is
      // unknown. Read the draft back with the same sign-in and make the owner
      // review what the server actually holds before confirming.
      setReviewState('readback')
      setAnswers({ key: '', responses: new Map() })  // answers must be given again
      // Re-review 2, R4-04: remember exactly what this save tried to store, so
      // both read-back paths can show it (as unsaved) if the server lacks it.
      attempt.current = { jobId: draft.job_id, text: nextPrompt, startText }
      const outcome = await readBackDraft(project, draft.job_id, task)
      if (!task.current()) return
      if (outcome === 'reloaded') {
        setError(displayError(cause) + ' The save outcome was not confirmed, so the draft was reloaded from the server.' +
          ' Review the draft (any edit the server lacks is shown below as unsaved) and answer the questions again before confirming.')
      } else if (outcome === 'not-draft') {
        setError(displayError(cause) + notDraftNotice(readBackStatus.current))
      } else {
        setError(displayError(cause) + ' The save outcome is unknown and the draft could not be reloaded. Reload it before reviewing or confirming.')
      }
    } finally {
      if (task.current()) { setBusy(false); inFlight.current = null }
    }
  }
  // Re-review 2, R4-04: one account- and job-bound read-back used by both the
  // automatic path (after an uncertain save) and the manual Reload button.
  // Editor rule: newer typing is kept; otherwise the attempted edit is shown
  // (as unsaved text) when the server lacks it, or the server copy when it has it.
  // Round 1 M2: 'not-draft' = the server already moved this job on (for
  // example a confirmation whose response was lost, or a cancellation). It is
  // shown as it is and never queued automatically; only a "created" job keeps
  // the explicit queue control (L-13).
  async function readBackDraft(project: string, jobId: string, task: { controller: AbortController; current: () => boolean }): Promise<'reloaded' | 'not-draft' | 'failed'> {
    const account = accountIdentity
    let readBack: VideoJob | null
    try { readBack = await api.status(project, jobId, task.controller.signal) } catch { readBack = null }
    if (!task.current() || !readBack || readBack.job_id !== jobId) return 'failed'
    const signedIn = (await getSignedInAccount())?.homeAccountId
    // Re-review 3, R4-04: re-check the task and its context AFTER the final
    // await, immediately before touching state.
    if (!task.current() || signedIn !== account || projectRef.current !== project) return 'failed'
    const serverPrompt = readBack.prompt
    const tried = attempt.current && attempt.current.jobId === jobId ? attempt.current : null
    setJob(readBack)
    if (readBack.status !== 'draft') {
      readBackStatus.current = readBack.status
      attempt.current = null
      setAnswers({ key: '', responses: new Map() })
      setReviewState(null)
      return 'not-draft'
    }
    setDraftText(current => {
      if (!tried) return current === draft?.prompt ? serverPrompt : current
      if (current !== tried.startText && current !== tried.text) return current   // typed since
      return serverPrompt === tried.text ? serverPrompt : tried.text
    })
    setDismissed(new Set())
    setAnswers({ key: '', responses: new Map() })
    setReviewState('review')
    return 'reloaded'
  }
  async function reloadDraft() {
    if (inFlight.current || !draft || reviewState !== 'readback') return
    const project = projectId
    const task = begin()
    setBusy(true)
    try {
      const outcome = await readBackDraft(project, draft.job_id, task)
      if (!task.current()) return
      setError(outcome === 'reloaded'
        ? 'The draft was reloaded from the server. Review it (any edit the server lacks is shown as unsaved) and answer the questions again before confirming.'
        : outcome === 'not-draft' ? notDraftNotice(readBackStatus.current).trim()
        : 'The draft could not be reloaded; try again.')
    } catch (cause) {
      if (task.current()) setError(displayError(cause) + ' The draft could not be reloaded; try again.')
    } finally {
      if (task.current()) { setBusy(false); inFlight.current = null }
    }
  }
  async function confirmAndQueue() {
    if (inFlight.current || !draft || needsReview || !questionsReady || !hostedJobWithinLimits) return
    const project = projectId
    const task = begin()
    setBusy(true)
    setError(null)
    setQueueError(null)
    try {
      const confirmed = await api.confirm(project, draft, task.controller.signal)
      if (!task.current()) return
      setJob(confirmed)
      // A hosted paid confirmation must not implicitly reserve or queue a job.
      if (!hostedPaidJob) await queueJob(project, confirmed.job_id, task)
    } catch (cause) {
      if (!task.current()) return
      // Round 1 M2: a refused (409, for example a revision from another tab)
      // or unknown confirmation goes through the same same-session read-back
      // as an uncertain save. A changed draft needs a renewed review; a job the
      // server already confirmed is shown and never dispatched automatically.
      attempt.current = null
      setReviewState('readback')
      setAnswers({ key: '', responses: new Map() })
      const outcome = await readBackDraft(project, draft.job_id, task)
      if (!task.current()) return
      if (outcome === 'reloaded') {
        setError(displayError(cause) + ' Nothing was queued. The draft was reloaded from the server; review it and answer the questions again before confirming.')
      } else if (outcome === 'not-draft') {
        setError(displayError(cause) + notDraftNotice(readBackStatus.current))
      } else {
        setError(displayError(cause) + ' Nothing was queued, and the draft could not be reloaded. Reload it before reviewing or confirming.')
      }
    } finally {
      if (task.current()) { setBusy(false); inFlight.current = null }
    }
  }
  const canRetrieveVideo = job?.status === 'completed' ||
    (job?.status === 'processing' && job.artifact_status === 'recorded')

  async function retrieveVideo() {
    if (inFlight.current || !job || !canRetrieveVideo) return
    const project = projectId
    const jobId = job.job_id
    const task = begin()
    setBusy(true)
    setError(null)
    setVideoUrl(null)
    try {
      const blob = await api.download(project, jobId, task.controller.signal)
      if ((await getSignedInAccount())?.homeAccountId === accountIdentity && task.current()) setVideoUrl(URL.createObjectURL(blob))
    } catch (cause) {
      if (task.current()) setError(displayError(cause))
    } finally {
      if (task.current()) { setBusy(false); inFlight.current = null }
    }
  }
  const readBilling = useCallback(async (signal: AbortSignal) => {
    const result = await api.studioBilling(projectId, billingEnvironment, signal)
    if ((await getSignedInAccount())?.homeAccountId !== accountIdentity || signal.aborted) return {}
    return result
  }, [api, projectId, accountIdentity])
  const [otherTools, setOtherTools] = useState<string | null>(null)
  // the account is checked again before any private file reaches the page, as for the original video
  const films = useMemo(() => {
    if (!filmVersions || !projectId || !validHistoryProject) return null
    const real = api.films(projectId)
    return { ...real, file: async (id: string, language: Parameters<typeof real.file>[1], signal?: AbortSignal) => {
      const video = await real.file(id, language, signal)
      if ((await getSignedInAccount())?.homeAccountId !== accountIdentity || signal?.aborted) throw new Error('Authentication session changed')
      return video
    }, viewing: async (id: string, fresh: string, signal?: AbortSignal) => {
      const video = await real.viewing(id, fresh, signal)
      if ((await getSignedInAccount())?.homeAccountId !== accountIdentity || signal?.aborted) throw new Error('Authentication session changed')
      return video
    } }
  }, [api, projectId, validHistoryProject, accountIdentity])
  // 5.5 (R220): the saved clips, with the same second look at the account before a file reaches the page
  const segments = useMemo(() => {
    if (!filmVersions || !projectId || !validHistoryProject) return null
    const real = api.segments(projectId)
    return { ...real, file: async (video: string, position: number, signal?: AbortSignal) => {
      const clip = await real.file(video, position, signal)
      if ((await getSignedInAccount())?.homeAccountId !== accountIdentity || signal?.aborted) throw new Error('Authentication session changed')
      return clip
    } }
  }, [api, projectId, validHistoryProject, accountIdentity])
  const canOpenLongVideo = longVideoDraftEnabled && !!accountIdentity && !!projectId &&
    validHistoryProject && projectAllowed && !studioOneClip && !creationUncertain
  const readMoneyOf = useMemo(() => moneyApart && projectId ? (quoteId: string, signal: AbortSignal) => api.longVideoMoney(projectId, quoteId, signal) : null, [api, projectId])      // 5.5 (R188)
  const workOf = useMemo(() => workIds && projectId && validHistoryProject ? api.work(projectId) : null, [api, projectId, validHistoryProject])      // 5.5 (R242)
  const falKeys = useMemo(() => falKeysPage && projectId && validHistoryProject ? api.falKeys(projectId) : null, [api, projectId, validHistoryProject])
  if (falKeys && canOpenLongVideo && keysProject === projectId) return (
    <FalKeys key={accountIdentity + ':keys:' + projectId} api={falKeys} onClose={() => setKeysProject(null)}
      openSetup={() => { setKeysProject(null); setSetupProject(projectId) }}
      signIn={async () => (await signInAgain([...ledgerOwnerScopes])).accessToken}
      setup={{
        status: signal => api.ledgerSetupStatus(projectId, signal),
        preview: (step: Parameters<typeof api.ledgerSetupPreview>[1], args: Record<string, unknown>, signal: AbortSignal) => api.ledgerSetupPreview(projectId, step, args, signal),
        run: (step: Parameters<typeof api.ledgerSetupRun>[1], args: Record<string, unknown>, preview: Parameters<typeof api.ledgerSetupRun>[3], signal: AbortSignal) => api.ledgerSetupRun(projectId, step, args, preview, signal),
        stop: signal => api.ledgerSetupStop(projectId, signal),
      }} />
  )
  if (r184Setup && canOpenLongVideo && setupProject === projectId) return (
    <LedgerSetup key={accountIdentity + ":setup:" + projectId} projectName={selectedProject?.name ?? projectId}
      onClose={() => setSetupProject(null)}
      api={{
        status: signal => api.ledgerSetupStatus(projectId, signal),
        preview: (step, args, signal) => api.ledgerSetupPreview(projectId, step, args, signal),
        run: (step, args, preview, signal) => api.ledgerSetupRun(projectId, step, args, preview, signal),
        stop: signal => api.ledgerSetupStop(projectId, signal),
      }} />
  )
  if (canOpenLongVideo && (draftProject === projectId || (studioPages && otherTools !== projectId))) return (
    <WorkReading value={workOf}><MoneyReading value={readMoneyOf}>
    <LongVideoStudio key={accountIdentity + ":" + projectId} projectName={selectedProject?.name ?? projectId}
      estimate={(plan, signal) => api.longVideoPreview(projectId, plan, signal)}
      readBilling={billingReadsEnabled ? readBilling : undefined}
      quoteConnection={import.meta.env.VITE_ENABLE_LONG_VIDEO_MODEL_QUOTES === 'true' ? {
        mint: (plan, signal) => api.longVideoMint(projectId, plan, signal),
        approve: (quote, signal) => api.longVideoApprove(projectId, quote, signal),
        fixture: import.meta.env.VITE_ENABLE_LONG_VIDEO_FIXTURE_MODEL === 'true',
        ledger: r184Ledger ? {
          preview: (quote, signal) => api.longVideoLedgerPreview(projectId, quote, signal),
          approve: (quote, hold, signal) => api.longVideoLedgerApprove(projectId, quote, hold, signal),
          projectId,
          addImage: (file, signal) => api.longVideoImage(projectId, file, signal),
          redo: (baseId, film, body, signal) => api.longVideoRedo(projectId, baseId, film, body, signal),
          list: signal => api.longVideoBuilds(projectId, signal),
          status: (quoteId, signal) => api.longVideoBuild(projectId, quoteId, signal),
        } : undefined,
      } : undefined}
      stop={(quoteId, signal) => api.longVideoCancel(projectId, quoteId, signal)}
      stopStatus={(quoteId, signal) => api.longVideoStopStatus(projectId, quoteId, signal)}
      download={longVideoExportEnabled ? async (quoteId, signal) => {
        const video = await api.longVideoExport(projectId, quoteId, signal)
        // ChatGPT ed6f317 Medium 5: as for one-clip, recheck the signed-in account
        // before any private URL is made from the bytes.
        if ((await getSignedInAccount())?.homeAccountId !== accountIdentity || signal.aborted) {
          throw new Error('Authentication session changed')
        }
        return video
      } : undefined}
      oldPrompts={studioPages ? (quoteId, signal) => api.longVideoPrompts(projectId, quoteId, signal) : undefined}
      pages={studioPages && accountIdentity ? { owner: accountIdentity, stillSignedIn: async () => (await getSignedInAccount())?.homeAccountId === accountIdentity, films: films ?? undefined, segments: segments ?? undefined, readKey: r184Setup ? signal => api.ledgerSetupStatus(projectId, signal) : undefined,
        services: api.services(projectId), stopLedger: signal => api.ledgerSetupStop(projectId, signal), readLedger: signal => api.ledgerSetupStatus(projectId, signal),
        openSetup: r184Setup ? () => setSetupProject(projectId) : undefined, openKeys: falKeys ? () => setKeysProject(projectId) : undefined } : undefined}
      onClose={() => { setDraftProject(null); setOtherTools(projectId) }} />
    </MoneyReading></WorkReading>
  )

  if (adminView && accountIdentity) return <div>
    <div className="actions">
      <button type="button" onClick={() => setAdminView(false)}>Back to Studio</button>
      {!projectPicker ? <>
        <label htmlFor="admin-project-id">Authorized project ID</label>
        <input id="admin-project-id" value={projectId} onChange={event => selectProject(event.target.value)} />
      </> : null}
    </div>
    {!adminKey ? <p role="status">Choose an authorized project to check Studio Admin access.</p> :
      !currentAdminCheck ? <p role="status">Checking Studio Admin access…</p> :
      currentAdminCheck.result === 'verified' ?
        <StudioAdmin key={adminKey} api={api} accountIdentity={accountIdentity}
          project={projectId} projectName={currentAdminCheck.name} /> :
      currentAdminCheck.result === 'denied' ?
        <p role="status">Your current account does not have Studio Admin access to this project.</p> :
        <div><p role="status">Studio Admin access could not be checked.</p>
          <button type="button" onClick={() => setAccessRevision(revision => revision + 1)}>Try access check again</button></div>}
  </div>

  // 5.4.2: until a project is open, one plain page. The earlier test forms are only behind "Other tools".
  if (studioPages && projectPicker && !studioOneClip && !creationUncertain && otherTools !== projectId) return (
    <StudioStart signedIn={!!accountIdentity} projects={projects} failed={projectListError} ask={projectListAsk} waking={projectListWaking}
      retry={() => { wakeTries.current = 0; setProjectListError(false); setProjectListRevision(n => n + 1) }}
      open={id => {
        if (!projects?.some(project => project.id === id)) return
        selectProject(id)
        rememberProjects(browserStore, accountIdentity, projects ?? [], id)
      }} />
  )

  return (
    <div className="dashboard">
      {canOpenLongVideo ?
        <div className="panel full"><button type="button" className="secondary" disabled={busy}
          onClick={() => { setDraftProject(projectId); setOtherTools(null) }}>{studioPages ? 'Back to videos' : r184Ledger ? 'Open Long Video' : 'Open Long Video draft'}</button>
          {r184Setup ? <button type="button" className="secondary" disabled={busy}
            onClick={() => setSetupProject(projectId)}>Open Ledger setup</button> : null}</div> : null}
      {accountIdentity && !durableStudio && validHistoryProject && projectAllowed ?
        <div className="panel full"><button type="button" className="secondary" disabled={busy}
          onClick={() => { setVideoUrl(null); setAdminCheck(null); setAdminView(true) }}>Open Studio Admin</button></div> : null}
      <section className="panel" aria-labelledby="secure-prompt-heading">
        <h2 id="secure-prompt-heading">Authenticated video request</h2>
        <p className="muted">{studioOneClip || hostedPaidSelected ? 'Owner-only single-clip render. A separate approved run is required after confirmation.' : 'Microsoft Entra identity and project membership are verified by the backend. This request is synthetic.'}</p>
        <p className="muted">{accountIdentity ? 'Microsoft session selected; project access is checked by the backend.' : 'Sign in using the account controls above before submitting.'}</p>
        <form onSubmit={create} aria-busy={busy} aria-describedby={error ? "secure-request-error" : undefined}>
          {projectPicker ? <>
            <label htmlFor="project-id" className="eyebrow">Project</label>
            <select id="project-id" value={projectId} disabled={!accountIdentity || !projects?.length || busy}
              onChange={event => {
                const id = event.target.value
                if (id && !projects?.some(project => project.id === id)) return
                selectProject(id)
                rememberProjects(browserStore, accountIdentity, projects ?? [], id)
              }}>
              <option value="">{!accountIdentity ? 'Sign in to select a project' :
                projects === null ? 'Projects not yet loaded' :
                projects.length ? 'Select a project' : 'No accessible projects'}</option>
              {projects?.map(project => <option key={project.id} value={project.id}>{project.name}</option>)}
            </select>
            {projectListError ? <p role="status">
              Could not load your projects.{' '}
              <button type="button" onClick={() => {
                setProjectListError(false)
                setProjectListRevision(n => n + 1)
              }}>Connect and try again</button>
            </p> : null}
          </> : <>
            <label htmlFor="project-id" className="eyebrow">Authorized project ID</label>
            <input className="project-input" id="project-id" value={projectId} onChange={e => selectProject(e.target.value)} placeholder="Project UUID" />
          </>}
          {accountIdentity && selectedProject ? <dl aria-label="Selected project">
            <dt>Project Name</dt><dd>{selectedProject.name}</dd>
            <dt>Project ID</dt><dd>{selectedProject.id}</dd>
            <dt>Short Description</dt><dd>{selectedProject.short_description ?? 'Not provided'}</dd>
            <dt>Project Owner</dt><dd>{selectedProject.owner_id ?? 'Not available'}</dd>
          </dl> : null}
          {limitsKey ? <section aria-label="Project paid limits">
            {limits ? <dl>
              <dt>Project spend limit</dt><dd>{usd(limits.project_limit_cents)}</dd>
              <dt>Project budget available</dt><dd>{usd(limits.project_available_cents)}</dd>
              <dt>Overall budget available</dt><dd>{usd(limits.global_available_cents)}</dd>
              <dt>Effective budget available</dt><dd>{usd(limits.available_cents)}</dd>
              <dt>Project paid-duration allowance</dt><dd>{limits.duration_limit_s} seconds</dd>
              <dt>Remaining paid-duration allowance</dt><dd>{limits.remaining_duration_s} seconds</dd>
            </dl> : <p role="status">{currentLimitsState ? 'Project limits could not be verified.' : 'Checking project limits.'}</p>}
            {currentLimitsState ? <button type="button" className="secondary" disabled={busy}
              onClick={() => {
                setHostedOptInKey(null)
                setLimitsRevision(n => n + 1)
              }}>Refresh project limits</button> : null}
            {durableStudio && limits?.paid_path_enabled && !hostedPaidAvailable ?
              <p role="status">Hosted paid work is on hold: no supported clip fits the project’s available budget and duration.</p> : null}
            {durableStudio && (hostedPaidAvailable || hostedPaidSelected) ?
              <label><input type="checkbox" checked={hostedPaidSelected}
                disabled={busy || creationUncertain || (!hostedPaidAvailable && !hostedPaidSelected)}
                onChange={event => setHostedOptInKey(event.target.checked ? limitsKey : null)} />
                Prepare a paid Fal draft</label> : null}
          </section> : null}
          <label htmlFor="secure-video-prompt" className="eyebrow">Video prompt</label>
          <textarea id="secure-video-prompt" aria-describedby="secure-prompt-limit" maxLength={2000} value={prompt} onChange={e => setPrompt(e.target.value)} placeholder="Describe your video..." />
          {studioOneClip || hostedPaidSelected ? <label>Video duration <select value={durationSeconds} disabled={busy || creationUncertain}
            onChange={e => setDurationSeconds(Number(e.target.value))}>
            {!durationChoices.includes(durationSeconds) ?
              <option value={durationSeconds} disabled>{durationSeconds} seconds (not available)</option> : null}
            {durationChoices.map(seconds => <option key={seconds} value={seconds}>{seconds} seconds</option>)}
          </select></label> : null}
          <div className="actions"><span id="secure-prompt-limit" className="muted">{prompt.length}/2,000 characters</span><button className="primary" type="submit" disabled={!accountIdentity || !projectAllowed || busy || creationUncertain || (hostedPaidSelected && !hostedSelectionAvailable)}>{busy ? 'Working…' : creationUncertain ? 'Creation outcome unknown' : hostedPaidSelected ? 'Prepare paid draft' : 'Submit authenticated job'}</button></div>
        </form>
        {creationUncertain ? <p role="alert">Creation is paused for this project in this session. No confirmed ID was returned for the uncertain request. You may explicitly retry the original creation once using its unchanged operation ID and submitted prompt. Recovery only restores the job reference; it does not queue automatically. If recovery fails, ask an authorized operator to reconcile it before creating a replacement. Changing projects or reloading does not resolve the server outcome.</p> : null}
        {creationUncertain ? <button type="button" className="secondary" disabled={busy ||
          !accountIdentity || !availableRecoveries.has(recoveryKey(accountIdentity, projectId.toLowerCase()))}
          onClick={recoverCreation}>Retry original creation once</button> : null}
        {duplicate && duplicate.project === projectId.toLowerCase() && duplicate.prompt === prompt ? <div role="alertdialog" aria-labelledby="duplicate-heading" className="notice">
          <h3 id="duplicate-heading">Run the same prompt again?</h3>
          <p>You submitted this exact prompt {duplicate.seconds_ago} seconds ago. Nothing new was created.</p>
          {durableStudio ? <p className="muted">This Studio does not create a second job for the same prompt within 60 seconds. Open the earlier job, change the prompt, or submit again after the minute has passed.</p> : null}
          <div className="actions">
            <button type="button" className="primary" autoFocus disabled={busy} onClick={openEarlierJob}>Open the earlier job</button>
            {duplicateOverride ? <button type="button" className="secondary" disabled={busy || !accountIdentity} onClick={() => void startCreation(true)}>Yes, create another</button> : null}
            <button type="button" className="secondary" disabled={busy} onClick={() => setDuplicate(null)}>Cancel</button>
          </div>
        </div> : null}
        {error ? <p id="secure-request-error" ref={errorSummary} tabIndex={-1} role="alert" className="field-error">{error}</p> : null}
      </section>
      {draft ? <section className="panel" aria-labelledby="secure-review-heading">
        <h2 id="secure-review-heading">Review your request</h2>
        <p className="muted">Nothing has been queued. Suggestions are only applied if you choose them.</p>
        <label htmlFor="secure-draft-text" className="eyebrow">Draft prompt (exactly as it will be used)</label>
        <textarea id="secure-draft-text" maxLength={2000} value={draftText} readOnly={busy} aria-busy={busy} onChange={e => setDraftText(e.target.value)} />
        {draftText !== draft.prompt ? <button type="button" className="secondary" disabled={busy || !draftText.trim()} onClick={() => saveDraft(draftText)}>Save changes to draft</button> : null}
        {spelling.length ? <div role="group" aria-label="Spelling suggestions"><h3>Possible spelling fixes</h3><ul>
          {spelling.map(item => <li key={item.start + ':' + item.word}>“{item.word}”:{' '}
            {item.suggestions.map(choice => <button key={choice} type="button" className="secondary" disabled={busy || draftText !== draft.prompt}
              onClick={() => {
                try { void saveDraft(speller!.applySuggestion(draft.prompt, item, choice)) }
                catch { setError('That suggestion no longer matches the draft. Review it again.') }
              }}>Use “{choice}”</button>)}
            <button type="button" className="secondary" disabled={busy} onClick={() => setDismissed(previous => new Set([...previous, item.start + ':' + item.word]))}>Keep as written</button>
          </li>)}</ul></div> : null}
        {spellingUnavailable ? <p role="status" className="muted">Spelling suggestions could not be loaded. Your prompt is unaffected; review it yourself.</p> : null}
        {vocabulary && vocabulary.project === projectId && vocabulary.status === 'unavailable' ? <p role="status" className="muted">The project's approved terms could not be loaded, so suggestions may flag names your project uses.</p> : null}
        {questions.length ? <div role="group" aria-label="Questions"><h3>Before you confirm</h3><ul>
          {questions.map(question => <li key={question.id}>{question.text}{question.material ? ' (required)' : ''}{' '}
            {responses.get(question.id) ? <strong>{responses.get(question.id) === 'skipped' ? 'Skipped' : responses.get(question.id) === 'accepted-default' ? 'Default accepted' : 'Answered'}</strong> : <>
              <button type="button" className="secondary" disabled={busy} onClick={() => respond(question.id, 'answered')}>I answered this in the prompt</button>
              {question.material
                ? <button type="button" className="secondary" disabled={busy} onClick={() => respond(question.id, 'accepted-default')}>{question.defaultLabel ?? 'Accept default'}</button>
                : <button type="button" className="secondary" disabled={busy} onClick={() => respond(question.id, 'skipped')}>Skip</button>}
            </>}</li>)}
        </ul><p className="muted">To answer, edit the draft prompt above and save it. Saving starts a new draft version, and these questions are asked again.</p></div> : null}
        <dl>
          {hostedPaidJob ? <><dt>Model</dt><dd>Fal Wan 2.6, 720p</dd></> : null}
          <dt>Duration</dt><dd>{draft.duration_s} seconds{draft.profile === 'synthetic-300s' ? ' (synthetic test video)' : ''}</dd>
          <dt>Estimated provider cost</dt><dd>${((draft.estimated_cents ?? 0) / 100).toFixed(2)}</dd>
        </dl>
        {reviewState === 'readback' ? <button type="button" className="secondary" disabled={busy} onClick={() => void reloadDraft()}>Reload the draft from the server</button> : null}
        {reviewState === 'review' ? <button type="button" className="secondary" disabled={busy || draftText !== draft.prompt} onClick={() => setReviewState(null)}>I have reviewed the reloaded draft</button> : null}
        {hostedPaidJob && !hostedJobWithinLimits ?
          <p role="status">Paid confirmation is on hold. The exact estimate and duration must fit verified project and overall capacity.</p> : null}
        <button type="button" className="primary" disabled={busy || needsReview || !questionsReady || draftText !== draft.prompt || !hostedJobWithinLimits} onClick={confirmAndQueue}>Confirm prompt, duration and estimate</button>
      </section> : null}
      {accountIdentity && validHistoryProject && projectAllowed ? <StudioJobList
        key={JSON.stringify([accountIdentity, projectId])}
        load={loadMyJobs} open={id => void openSavedJob(id)} busy={busy}
        refreshAccess={refreshHistoryAccess}
        refreshKey={JSON.stringify([job?.job_id, job?.status])} /> : null}
      <section className="panel" aria-labelledby="secure-job-heading">
        <h2 id="secure-job-heading" ref={jobStatusHeading} tabIndex={-1}>Last confirmed job status</h2>
        {studioOneClip ? <form onSubmit={reopenJob} aria-busy={busy}>
          <label htmlFor="studio-job-id" className="eyebrow">Existing job ID</label>
          <input className="project-input" id="studio-job-id" value={jobToReopen}
            onChange={e => setJobToReopen(e.target.value)} maxLength={48} placeholder="Job UUID" />
          <button type="submit" className="secondary" disabled={!accountIdentity || busy || !jobToReopen.trim()}>Reopen job</button>
          <p className="muted">Your last reopened job is remembered in this tab. Reopening never starts a render.</p>
        </form> : null}
        {creationUncertain ? <p className="muted">Any job shown below is the last confirmed job, not the uncertain creation request.</p> : null}
        {job ? <>
          <p><strong>{job.job_id}</strong></p>
          <p>Job Owner: <strong>{job.owner_id ?? 'Not available'}</strong></p>
          <p role="status">Status: <strong>{job.status}</strong></p>
          {(studioOneClip || hostedPaidJob) && job.status === 'queued' ? <p>Ready for the separately approved render.</p> : null}
          {job.billing_status === 'awaiting_verified_charge' ? <p role="status">Billing is awaiting a verified Fal charge. Video access is checked separately.</p> : null}
          {job.settlement_evidence ? <dl>
            <dt>Fal request ID</dt><dd>{job.settlement_evidence.request_id}</dd>
            <dt>Artifact SHA-256</dt><dd>{job.settlement_evidence.sha256}</dd>
            <dt>Artifact size</dt><dd>{job.settlement_evidence.bytes} bytes</dd>
          </dl> : null}
          <p className="muted">Status is polled from the backend. No percentage is inferred.</p>
          {pollError ? <p role="alert" className="field-error">{pollError}</p> : null}
          {pollPaused && activeJobId ? <button className="secondary" type="button" disabled={busy} onClick={() => {
            jobStatusHeading.current?.focus()
            terminalPoll.current = null
            setPollPaused(false)
            setPollError(null)
            setPollEpoch(value => value + 1)
          }}>Resume status checks</button> : null}
          {(canRetryQueue || hostedPaidJob) && queueError ? <p role="alert" className="field-error">{queueError}</p> : null}
          {hostedQueueOnHold && !queueError ? <p role="status">Preparing this job is on hold. Check the earlier attempt or browser storage before doing anything else.</p> : null}
          {canRetryQueue ? <button className="secondary" type="button" disabled={busy} onClick={queueAgain}>{studioOneClip || hostedPaidJob ? 'Prepare this job for the approved render' : 'Retry synthetic queue'}</button> : null}
          {job.status === 'cancelled' ? <p role="status">The job was cancelled. No video is available for this job.</p> : null}
          {job.status === 'failed' ? <p role="alert">The job failed. Review server-side evidence before retrying.</p> : null}
        </> : <div className="empty">No authorized job in this session.</div>}
        <div className="stats"><div className="stat"><span className="muted">{studioOneClip || hostedPaidJob || hostedPaidSelected ? 'Video duration' : 'Synthetic target'}</span><strong>{studioOneClip || hostedPaidJob || hostedPaidSelected ? (job?.duration_s ?? durationSeconds) + ' seconds' : '05:00'}</strong></div><div className="stat"><span className="muted">Paid requests</span><strong>{studioOneClip || hostedPaidJob || hostedPaidSelected ? 'Owner approval required' : 'Disabled'}</strong></div></div>
      </section>
      <section className="panel full" aria-labelledby="secure-scenes-heading">
        <div className="panel-heading"><h2 id="secure-scenes-heading">Scene plan preview</h2><span className="muted">{SCENES.length} scenes · {TOTAL_SECONDS}s</span></div>
        <div className="scene-grid">
          {SCENES.map((scene, index) => <button className="scene" type="button" key={scene.title} aria-pressed={selectedScene === index} onClick={() => setSelectedScene(index)}>
            <div className="scene-visual">{String(index + 1).padStart(2, '0')}</div><strong>{scene.title}</strong><p>{scene.duration}s · reference only</p>
          </button>)}
        </div>
        <p className="muted">Selected: {SCENES[selectedScene].title} — {SCENES[selectedScene].description}. Scenes are examples, not a server-approved plan.</p>
      </section>
      <section className="panel full" aria-labelledby="secure-video-heading">
        <h2 id="secure-video-heading">Authorized preview and download</h2>
        <div className="preview">
          {canRetrieveVideo ?
            <button type="button" className="primary" disabled={busy} onClick={retrieveVideo}>{videoUrl ? 'Refresh authorized video' : 'Retrieve private MP4'}</button> :
            <p>Available once a private video is saved and the server can verify access and integrity.</p>}
          {videoUrl && job && canRetrieveVideo ? <>
            <video controls src={videoUrl} style={{ width: '100%', maxHeight: 450, marginTop: 20 }} />
            <p><a href={videoUrl} download={job.job_id + '.mp4'}>Download authorized MP4</a></p>
          </> : null}
        </div>
      </section>
    </div>
  )
}
