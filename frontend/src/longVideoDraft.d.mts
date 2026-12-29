export const FAL_PREVIEW_PROFILE: 'wan26-720p'
export const SHOT_DURATIONS: readonly [5, 10, 15]
export const MAX_DRAFT_SHOTS: 256
export type DraftShot = { prompt: string; duration_s: number }
export type FalQuoteModel = 'happywan-720p' | 'wan26-720p' | 'wan27-720p-fixture'
export const FAL_QUOTE_MODELS: Readonly<Record<FalQuoteModel, { label: string; endpoint: string }>>
export type DraftPlan = { shared_brief: string; shots: DraftShot[]; concurrency: number; model_id?: FalQuoteModel }
export type DraftPreview = {
  duration_s: number; estimated_cents: number; expires: number; currency: 'USD'
  shots: { position: number; duration_s: number; estimated_cents: number }[]
}
export type FilmPlace = { seconds: number; shot: number | null }
export type BoundQuote = DraftPreview & { id: string; digest: string; model_id: FalQuoteModel
  base?: string; silent?: boolean; film?: FilmPlace[] }
export type RedoRequest = { replacements: { position: number; prompt: string }[]; silent: boolean; shared_brief?: string }
export function makeRedoRequest(film: readonly FilmPlace[], prompts: ReadonlyMap<number, string>, silent: boolean, sharedBrief?: string): RedoRequest
export function readRedoQuote(value: unknown, projectId: string, baseId: string, film: readonly FilmPlace[], body: RedoRequest, now?: number): BoundQuote
export function makePreviewPlan(sharedBrief: string, shots: readonly DraftShot[], model?: FalQuoteModel): DraftPlan
export function readBoundQuote(value: unknown, projectId: string, plan: DraftPlan, now?: number): BoundQuote
export function readQuoteReservation(value: unknown, projectId: string, quote: BoundQuote): void
export type QuoteCancellation = { state: 'not_cancelled' | 'cancellation_requested' | 'cancelled' | 'ledger_finished' | 'ledger_stop_pending'; released_cents: number | null }
export type LedgerPreview = { confirm: string; cutoff: string; endpoint: string; maxChargeCents: number; newMoneyCents: number | null; shotCount: number; shotSeconds: number }
export function readLedgerPreview(value: unknown, projectId: string, quote: BoundQuote): LedgerPreview
export function readLedgerApproval(value: unknown, projectId: string, quote: BoundQuote): 'approved' | 'approval_pending_confirmation'
export function readLedgerCancellation(value: unknown, projectId: string, quoteId: string): QuoteCancellation
export function readQuoteCancellation(value: unknown, projectId: string, quoteId: string, options?: { status?: boolean }): QuoteCancellation
export function pasteShotLines(value: string, availableSlots: number, model?: FalQuoteModel): DraftShot[]
export function moveDraftShot<T extends DraftShot>(shots: T[], from: number, to: number): T[]
export function readDraftPreview(value: unknown, projectId: string, plan: DraftPlan, now?: number): DraftPreview
export function stopNotice(result: QuoteCancellation): string
export function approveRefusal(status: number | undefined, code: string | undefined, knownCodes: Set<string>): { approval: 'unknown'; named: boolean; notice: string }
