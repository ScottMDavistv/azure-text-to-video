import type { StudioBilling } from './studioSpending.mjs'
import type { Services } from './studioServices.mjs'
import type { Ask, Captions, Language, OldPrompt, ScriptDoc, ScriptLine, StoredLogo, Version, VersionList, VersionPreview, Words } from './filmVersions.mjs'
import type { Build, BuildList } from './longVideoBuild.mjs'
import type { BoundQuote, DraftPlan, DraftPreview, FilmPlace, LedgerPreview, QuoteCancellation, RedoRequest, StoredImage } from './longVideoDraft.mjs'

export class VideoApiError extends Error { status: number; outcomeUnknown?: boolean; duplicate?: { job_id: string; seconds_ago: number }; contention?: boolean; intakePaused?: boolean; code?: string; line?: number; shot?: number; constructor(status: number, message: string) }
export const PAID_ONE_CLIP_PROFILE: "wan26-single-5s-720p-v1"
export const PAID_CLIP_DURATIONS: readonly [5, 10, 15]
export const LONG_VIDEO_MAX_BYTES: number
export type VideoJob = { job_id: string; owner_id?: string; prompt: string; status: 'draft' | 'created' | 'queued' | 'processing' | 'completed' | 'failed' | 'cancelled'; created_at: string; profile?: string; duration_s?: number; estimated_cents?: number; prompt_sha256?: string; draft_version?: number; artifact_status?: 'recorded'; billing_status?: 'awaiting_verified_charge'; settlement_evidence?: { request_id: string; sha256: string; bytes: number } }
export function validateDraft(data: unknown): VideoJob
export type VideoMetadata = { job_id: string; status: string; available: true; content_type: 'video/mp4'; size_bytes: number; download_endpoint: string }
export type JobHistoryItem = { job_id: string; status: Exclude<VideoJob['status'], 'draft'>; created_at: string | null }
export type StudioProject = { id: string; name: string; owner_id?: string; short_description?: string | null }
export type ProjectLimits = { project_id: string; project_limit_cents: number; project_available_cents: number;
  global_available_cents: number; available_cents: number; duration_limit_s: number;
  remaining_duration_s: number; paid_path_enabled: boolean }
export type PaidClipOption = Readonly<{ duration_s: number; estimated_cents: number }>
export type HostedProjectLimits = ProjectLimits & { paid_clip_options?: readonly PaidClipOption[] }
export function validateProjectLimits(data: unknown, projectId: string): ProjectLimits
export function hostedPaidOptions(limits: HostedProjectLimits | null): readonly PaidClipOption[]
export function hostedQueueEligible(job: VideoJob | null, project: StudioProject | undefined, limits: HostedProjectLimits | null): boolean
type HostedQueueStorage = () => Pick<Storage, 'getItem' | 'setItem'>
export function hostedQueueAttempted(storage: HostedQueueStorage, projectId: string, jobId: string): boolean
export function recordHostedQueueAttempt(storage: HostedQueueStorage, projectId: string, jobId: string): boolean
export const RECENT_HISTORY_WINDOW: 26
export function recentJobRank(job: JobHistoryItem): string
export function mergeRecentJobs(previous: readonly JobHistoryItem[], candidates: readonly JobHistoryItem[]): JobHistoryItem[]
export type RecentJobHistory = { jobs: JobHistoryItem[]; next_scan: string | null }
export type JobHistory = { jobs: JobHistoryItem[]; next_after: string | null }
export type AdminJobFields = { owner_id: string; duration_s: number | null; estimated_cents: number | null; actual_cents: number | null }
export type AdminJobSummary = Omit<JobHistoryItem, 'status'> & { status: VideoJob['status'] } & AdminJobFields
export type AdminJob = { job_id: string; status: VideoJob['status']; prompt: string; artifact_status?: 'recorded' } & AdminJobFields
export type AdminSettlement = { job_id: string; request_id: string; artifact_verified_at: string | null; reserved_cents: number; actual_cents: number | null; ledger: 'not_written' | 'committed' | 'uncertain'; billing_check: 'not_started' | 'in_progress_or_uncertain' | 'finished'; admin_check: 'not_requested' | 'queued' | 'expired' | 'in_progress_or_uncertain' | 'finished'; can_verify_and_settle: boolean }
export type VaultReadiness = { state: 'verified' | 'unavailable' | 'unverified'; checked_at: string | null; expires_at: string | null }
export type AdminJobHistory = { jobs: AdminJobSummary[]; next_after: string | null }
export function validateProjectId(value: string): string
export function validateJob(data: unknown): VideoJob
export function isIntakePausedAnswer(response: { headers?: { get?(name: string): string | null } } | null | undefined, document: unknown): boolean
export function duplicateOverrideOffered(pageOrigin: string, durableStudioOrigin: string, studioOneClip: boolean): boolean
/** Release 5.4: versions of a finished video in one project. */
export type ServicesApi = { read(signal?: AbortSignal): Promise<Services | 'off'>; stop(signal?: AbortSignal): Promise<Services | 'off'>; start(signal?: AbortSignal): Promise<Services | 'off'> }
export type FilmsApi = {
  list(signal?: AbortSignal): Promise<VersionList>
  read(id: string, signal?: AbortSignal): Promise<Version>
  preview(ask: Ask, signal?: AbortSignal): Promise<VersionPreview>
  approve(ask: Ask, seen: VersionPreview, id: string, signal?: AbortSignal): Promise<Version>
  describe(quoteId: string, signal?: AbortSignal): Promise<Version>
  check(quoteId: string, versionId: string | null, again: boolean, signal?: AbortSignal): Promise<import('./contentSafety.mjs').FilmCheck>
  signInAgain(): Promise<string>
  releaseItem(what: { kind: 'text' | 'image'; item: string; reason: string }, fresh: string, signal?: AbortSignal): Promise<void>
  beginViewing(quoteId: string, versionId: string | null, item: string, fresh: string, signal?: AbortSignal): Promise<{ id: string; endsAt: string }>
  viewing(id: string, fresh: string, signal?: AbortSignal): Promise<Blob>
  releaseFilm(viewingId: string, item: string, reason: string, fresh: string, signal?: AbortSignal): Promise<void>
  words(id: string, signal?: AbortSignal): Promise<Words>
  captions(id: string, signal?: AbortSignal): Promise<Captions>
  stills(id: string, signal?: AbortSignal): Promise<{ name: string; src: string }[]>
  file(id: string, language: Language | 'all' | null, signal?: AbortSignal): Promise<Blob>
  uploadLogo(file: File, signal?: AbortSignal): Promise<StoredLogo>
  treatLogo(image: string, how: { remove_background: boolean; white: boolean }, signal?: AbortSignal): Promise<StoredLogo>
  parseScript(script: string, signal?: AbortSignal): Promise<ScriptLine[]>
  keepScript(doc: ScriptDoc, signal?: AbortSignal): Promise<string>
}
export function createVideoApi(options: {
  baseUrl?: string
  tokenProvider: (interactive?: boolean) => Promise<string>
  fetcher?: typeof fetch
  requestTimeoutMs?: number
  studioOneClip?: boolean
  r184Ledger?: boolean
  freshTokenProvider?: () => Promise<string>
  ownerTokenProvider?: (interactive?: boolean) => Promise<string>
  r184Setup?: boolean
}): {
  myProjects(signal?: AbortSignal, interactive?: boolean): Promise<StudioProject[]>
  studioBilling(projectId: string, environment: string, signal?: AbortSignal): Promise<StudioBilling>
  longVideoPreview(projectId: string, plan: DraftPlan, signal?: AbortSignal): Promise<DraftPreview>
  longVideoMint(projectId: string, plan: DraftPlan, signal?: AbortSignal): Promise<BoundQuote>
  longVideoApprove(projectId: string, quote: BoundQuote, signal?: AbortSignal): Promise<void>
  longVideoLedgerPreview(projectId: string, quote: BoundQuote, signal?: AbortSignal): Promise<LedgerPreview>
  ledgerSetupStatus(projectId: string, signal?: AbortSignal): Promise<LedgerSetupStatus>
  ledgerSetupPreview(projectId: string, step: LedgerSetupStep, args: Record<string, unknown>, signal?: AbortSignal): Promise<SetupPreview>
  ledgerSetupRun(projectId: string, step: LedgerSetupStep, args: Record<string, unknown>, preview: SetupPreview, signal?: AbortSignal): Promise<SetupResult>
  falKeys(projectId: string): import('./falKeys.mjs').FalKeysApi
  ledgerSetupStop(projectId: string, signal?: AbortSignal): Promise<'stopped' | 'stop_pending_confirmation'>
  longVideoLedgerApprove(projectId: string, quote: BoundQuote, preview: LedgerPreview, signal?: AbortSignal): Promise<'approved' | 'approval_pending_confirmation'>
  longVideoImage(projectId: string, file: File, signal?: AbortSignal): Promise<StoredImage>
  longVideoRedo(projectId: string, baseId: string, film: readonly FilmPlace[], body: RedoRequest, signal?: AbortSignal): Promise<BoundQuote>
  longVideoBuilds(projectId: string, signal?: AbortSignal): Promise<BuildList>
  longVideoBuild(projectId: string, quoteId: string, signal?: AbortSignal): Promise<Build>
  work(projectId: string): import('./workIds.mjs').WorkApi
  longVideoMoney(projectId: string, quoteId: string, signal?: AbortSignal): Promise<import('./moneyApart.mjs').MoneyApart | null>
  longVideoPrompts(projectId: string, quoteId: string, signal?: AbortSignal): Promise<OldPrompt[]>
  segments(projectId: string): import('./filmSegments.mjs').SegmentsApi
  films(projectId: string): FilmsApi
  services(projectId: string): ServicesApi
  longVideoCancel(projectId: string, quoteId: string, signal?: AbortSignal): Promise<QuoteCancellation>
  longVideoStopStatus(projectId: string, quoteId: string, signal?: AbortSignal): Promise<QuoteCancellation>
  longVideoExport(projectId: string, quoteId: string, signal?: AbortSignal): Promise<Blob>
  projectLimits(projectId: string, signal?: AbortSignal): Promise<ProjectLimits>
  hostedProjectLimits(projectId: string, signal?: AbortSignal): Promise<HostedProjectLimits>
  myJobs(projectId: string, signal?: AbortSignal, after?: string | null): Promise<JobHistory>
  recentMyJobs(projectId: string, signal?: AbortSignal, before?: string | null, resume?: string | null): Promise<RecentJobHistory | JobHistory>
  adminAccess(projectId: string, signal?: AbortSignal): Promise<{ downloads_enabled: boolean; project_name: string; vault_readiness?: Record<'render' | 'settlement', VaultReadiness> }>
  adminJobs(projectId: string, signal?: AbortSignal, after?: string | null): Promise<AdminJobHistory>
  adminJob(projectId: string, jobId: string, signal?: AbortSignal): Promise<AdminJob>
  adminSettlement(projectId: string, jobId: string, signal?: AbortSignal): Promise<AdminSettlement>
  requestAdminSettlement(projectId: string, jobId: string, requestId: string, signal?: AbortSignal): Promise<void>
  adminVideo(projectId: string, jobId: string, action: 'preview' | 'download', signal?: AbortSignal): Promise<Blob>
  submit(projectId: string, prompt: string, signal?: AbortSignal, operationId?: string, options?: { recovery?: boolean; confirmDuplicate?: boolean; durationSeconds?: number; hostedPaid?: boolean }): Promise<VideoJob>
  reviseDraft(projectId: string, draft: VideoJob, prompt: string, signal?: AbortSignal): Promise<VideoJob>
  confirm(projectId: string, draft: VideoJob, signal?: AbortSignal): Promise<VideoJob>
  vocabulary(projectId: string, signal?: AbortSignal): Promise<string[]>
  queue(projectId: string, jobId: string, signal?: AbortSignal): Promise<{job_id: string;status: 'queued';dispatched: boolean}>
  status(projectId: string, jobId: string, signal?: AbortSignal, interactive?: boolean): Promise<VideoJob>
  metadata(projectId: string, jobId: string, signal?: AbortSignal): Promise<VideoMetadata>
  download(projectId: string, jobId: string, signal?: AbortSignal): Promise<Blob>
}

export class OwnerSignInError extends Error { constructor() }
export type LedgerSetupStep = 'record-cutover' | 'record-pilot-scope' | 'freeze-for-baseline' | 'cancel-freeze' |
  'quiet-period-start' | 'activation-challenge' | 'record-activation' | 'resume' | 'revoke-activation' | 'record-render-policy' |
  'accept-key-policy'
export const LEDGER_SETUP_STEPS: readonly LedgerSetupStep[]
export type SetupPreview = { command: string; objects: string[]; values: Record<string, unknown>; confirm: string; attempt: string; attested?: { teamFp: string | null; keyIdFp: string | null } }
export type SetupResult = { state: 'committed' | 'pending_confirmation'; result: Record<string, string> | null }
export type LedgerSetupStatus = {
  account: null | { baselineSet: boolean; ready: boolean; admissionStopped: boolean; dispatchStopped: boolean;
    stopVersion: number; collectorEpoch: number; capacityNano: string; reserveNano: string; exposureNano: string;
    postedNano: string; unmatchedNano: string; openBillAnomalies: number; openConflicts: number }
  cutover: null | { inventoryDigest: string; legacyExposureNano: string }
  freeze: null | { freezeId: string | null; freezeAt: string | null; teamCreatedAt: string | null; baselineAt: string | null }
  activation: null | { activationId: string; state: string; expiresAt: string }
  check: null | { challengeId: string; purpose: 'activate' | 'reverify' | 'replace'; expiresAt: string; renderAttested: boolean; policyAttested: boolean }
  policy: null | { digest: string; acceptedAt: string | null; endpoints: string[]; egressIps: string[]; permissions: string[]; maxLifetimeDays: number }
}
export function readSetupPreview(value: unknown, step: LedgerSetupStep): SetupPreview
export function readSetupResult(value: unknown, step: LedgerSetupStep): SetupResult
