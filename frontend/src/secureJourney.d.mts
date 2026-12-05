export class VideoApiError extends Error { status: number; outcomeUnknown?: boolean; duplicate?: { job_id: string; seconds_ago: number }; contention?: boolean; constructor(status: number, message: string) }
export type VideoJob = { job_id: string; prompt: string; status: 'draft' | 'created' | 'queued' | 'processing' | 'completed' | 'failed' | 'cancelled'; created_at: string; profile?: string; duration_s?: number; estimated_cents?: number; prompt_sha256?: string; draft_version?: number; billing_status?: 'awaiting_verified_charge'; settlement_evidence?: { request_id: string; sha256: string; bytes: number } }
export function validateDraft(data: unknown): VideoJob
export type VideoMetadata = { job_id: string; status: string; available: true; content_type: 'video/mp4'; size_bytes: number; download_endpoint: string }
export type JobHistoryItem = { job_id: string; status: Exclude<VideoJob['status'], 'draft'>; created_at: string | null }
export type JobHistory = { jobs: JobHistoryItem[]; next_after: string | null }
export function validateProjectId(value: string): string
export function validateJob(data: unknown): VideoJob
export function createVideoApi(options: {
  baseUrl?: string
  tokenProvider: () => Promise<string>
  fetcher?: typeof fetch
  requestTimeoutMs?: number
  studioOneClip?: boolean
}): {
  myJobs(projectId: string, signal?: AbortSignal, after?: string | null): Promise<JobHistory>
  submit(projectId: string, prompt: string, signal?: AbortSignal, operationId?: string, options?: { recovery?: boolean; confirmDuplicate?: boolean; durationSeconds?: number }): Promise<VideoJob>
  reviseDraft(projectId: string, draft: VideoJob, prompt: string, signal?: AbortSignal): Promise<VideoJob>
  confirm(projectId: string, draft: VideoJob, signal?: AbortSignal): Promise<VideoJob>
  vocabulary(projectId: string, signal?: AbortSignal): Promise<string[]>
  queue(projectId: string, jobId: string, signal?: AbortSignal): Promise<{job_id: string;status: 'queued';dispatched: boolean}>
  status(projectId: string, jobId: string, signal?: AbortSignal): Promise<VideoJob>
  metadata(projectId: string, jobId: string, signal?: AbortSignal): Promise<VideoMetadata>
  download(projectId: string, jobId: string, signal?: AbortSignal): Promise<Blob>
}
