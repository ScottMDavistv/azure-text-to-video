export const FAL_PREVIEW_PROFILE: 'wan26-720p'
export const SHOT_DURATIONS: readonly [5, 10, 15]
export const MAX_DRAFT_SHOTS: 256
export type DraftShot = { prompt: string; duration_s: number }
export type DraftPlan = { shared_brief: string; shots: DraftShot[]; concurrency: number }
export type DraftPreview = {
  duration_s: number; estimated_cents: number; expires: number; currency: 'USD'
  shots: { position: number; duration_s: number; estimated_cents: number }[]
}
export function makePreviewPlan(sharedBrief: string, shots: readonly DraftShot[]): DraftPlan
export function pasteShotLines(value: string, availableSlots: number): DraftShot[]
export function moveDraftShot<T extends DraftShot>(shots: T[], from: number, to: number): T[]
export function readDraftPreview(value: unknown, projectId: string, plan: DraftPlan, now?: number): DraftPreview
