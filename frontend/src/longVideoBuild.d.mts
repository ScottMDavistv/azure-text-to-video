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
export type BuildList = { readiness: Readiness; builds: BuildRow[] }
export type BuildView = { readiness: Readiness | null; builds: BuildRow[]; build: Build | null; followed: string | null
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
