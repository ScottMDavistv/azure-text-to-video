export type BuildPhase = 'not_approved' | 'prepared' | 'unconfirmed' | 'rendering' | 'finishing' | 'ready' | 'stopped' | 'failed'
export type Build = {
  id: string; phase: BuildPhase; reason: string | null; shot: number | null; shotCount: number
  maxCents: number | null; chargedCents: number | null; heldCents: number | null
  approvedAt: string | null; closedAt: string | null; cutoff: string | null; settling: boolean; stopped: boolean
  film: { seconds: number; shot: number | null }[]
  shots: { position: number; seconds: number; state: string; chargedCents: number; heldCents: number }[]
}
export type BuildRow = { id: string; phase: BuildPhase; reason: string | null; approvedAt: string | null; closedAt: string | null; maxCents: number | null }
export type Readiness = { state: 'ready' | 'waiting' | 'blocked'; reasons: string[] }
/** The ledger's account summary, in cents. */
export type AccountSummary = { asOf: string; evidence: 'fresh' | 'stale' | 'unavailable'; observedAt: string | null
  balanceCents: number | null; baselineCents: number; checkpointCents: number | null; checkpointAt: string | null
  lowestCents: number; postedCents: number; postedSinceCents: number; billedCents: number | null; heldCents: number
  unmatchedCents: number; reserveCents: number; unconfirmedCents: number; depositReady: boolean
  capacityCents: number; limitedBy: 'funding' | 'balance'; planOpen: boolean; admissionStopped: boolean
  dispatchStopped: boolean; epoch: number; generation: number; conflicts: number; anomalies: number
  quote: { id: string; maxCents: number; shortCents: number; depositCents: number | null; reason: string | null } | null }
export type BuildList = { readiness: Readiness; builds: BuildRow[]; account: AccountSummary | null }
export type BuildView = { readiness: Readiness | null; account: AccountSummary | null; builds: BuildRow[]; build: Build | null; followed: string | null
  lastRead: number | null; problem: string; reading: boolean }
export type BuildWatch = { refresh(): void; choose(id: string): void; track(id: string): void; close(): void }
export const PHASES: Readonly<Record<BuildPhase, string>>
export const REASONS: Readonly<Record<string, string>>
export const READINESS: Readonly<Record<string, string>>
export const SHOT_WORDS: Readonly<Record<string, string>>
export const WAKE_WAITS_MS: readonly number[]
export const ACTIVE_WAIT_MS: number
export const IDLE_WAIT_MS: number
export function cents(value: string): number
export function undecided(phase: BuildPhase): boolean
export function filmValid(film: unknown, shots: number): boolean
export function placeOf(film: readonly { shot: number | null }[], shot: number): number
export function readBuildStatus(value: unknown, projectId: string, quoteId: string): Build
export function readBuildList(value: unknown, projectId: string): BuildList
export const SHORT_REASONS: readonly string[]
export type DepositTerms = { depositCents: number; balanceCents: number; countedCents: number; reading: number }
export function depositCents(text: string): number | null
export function depositNano(amount: number): number
export function readDeposit(values: Record<string, unknown>, amount: number): DepositTerms
export const LIMITED_BY: Readonly<Record<'funding' | 'balance', string>>
export function shortText(account: AccountSummary | null | undefined): string
export function readAccount(value: unknown): AccountSummary | null
export function readinessText(readiness: Readiness): string
export function rememberBuild(storage: () => Storage, projectId: string, quoteId: string): void
export function rememberedBuild(storage: () => Storage, projectId: string): string | null
export function forgetBuild(storage: () => Storage, projectId: string): void
export function isWaking(cause: unknown): boolean
export function createBuildWatch(options: {
  list: (signal: AbortSignal) => Promise<BuildList>
  status: (id: string, signal: AbortSignal) => Promise<Build>
  publish: (view: BuildView) => void
  now?: () => number
  setTimer?: (fn: () => void, ms: number) => unknown
  clearTimer?: (id: unknown) => void
  visible?: () => boolean
}): BuildWatch
export function readWhenReady<T>(read: () => Promise<T>, options: {
  signal?: AbortSignal; until: number; waitFor?: (cause: unknown) => boolean; onWait?: (cause: unknown) => void
  now?: () => number; sleep?: (ms: number) => Promise<void>
}): Promise<T>
