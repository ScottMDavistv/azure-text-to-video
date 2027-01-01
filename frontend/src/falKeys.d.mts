export type KeyPurpose = 'render' | 'billing' | 'requests' | 'clip'
export interface FalKey {
  purpose: KeyPurpose; version: string; program: { image: string; identity: string; rulesInForce: boolean } | null
  expiresAt: string; usableUntil: string; daysLeft: number; warn: boolean
  state: 'in_use' | 'not_confirmed' | 'activated' | 'can_return' | 'recorded' | 'ended' | 'wrong_key' | 'proving' | 'waiting_for_activation' | 'waiting_for_first_run'
  failedRuns: number; oldStillOn: boolean; heldBy: HeldRun[]; candidateVersion: string | null; endOldInFalSince: string | null
  replacedAt: string | null; savedBy: string | null; seenAt: string | null; checkedAt: string | null
  checksItself: boolean; refusedWhy: string | null
}
export interface HeldRun { job: string; execution: string; since: string }
export interface AzureRun { id: string; name: string; status: string; startTime: string; endTime: string }
export interface FalKeysStatus { handedOver: boolean | null; started: boolean; keys: FalKey[]; idle: boolean | null; sendingStopped: boolean | null; endsFirst: string | null; unclear: { purpose: KeyPurpose; since: string; looks: number; mayEnd: boolean } | null }
export interface KeysStart { keys: { purpose: KeyPurpose; expiresAt: string }[]; confirm: string }
export interface KeyCheck {
  purpose: KeyPurpose; state: 'open' | 'unanswered' | 'superseded' | 'passed' | 'refused' | 'used'; reason: string | null
  checkedAt: string | null; expiresAt: string | null; permissions: string[] | null; recheck: boolean; itself: boolean
}
export interface FalKeysApi {
  status(signal?: AbortSignal): Promise<FalKeysStatus>
  check(purpose: KeyPurpose, print: string | null, signal?: AbortSignal, endsOn?: string): Promise<string>
  result(check: string, signal?: AbortSignal): Promise<KeyCheck>
  preview(check: string, signal?: AbortSignal): Promise<{ purpose: KeyPurpose; expiresAt: string; confirm: string }>
  permit(check: string, confirm: string, ownerToken: string, signal?: AbortSignal): Promise<{ permit: string; expiresAt: string; key: string }>
  save(permit: string, packet: string, signal?: AbortSignal): Promise<'saved' | 'unclear'>
  startPreview(signal?: AbortSignal): Promise<KeysStart>
  start(confirm: string, ownerToken: string, signal?: AbortSignal): Promise<{ started: true }>
  discardPreview(purpose: KeyPurpose, version: string, signal?: AbortSignal): Promise<string>
  discard(purpose: KeyPurpose, version: string, confirm: string, ownerToken: string, signal?: AbortSignal): Promise<{ state: 'discarded' }>
  runPreview(record: AzureRun, signal?: AbortSignal): Promise<{ execution: string; status: string; endedAt: string; confirm: string }>
  endRun(record: AzureRun, confirm: string, ownerToken: string, signal?: AbortSignal): Promise<{ state: 'over' }>
  handoverPreview(receipt: string, signal?: AbortSignal): Promise<string>
  handover(receipt: string, confirm: string, ownerToken: string, signal?: AbortSignal): Promise<{ done: true }>
  unclearPreview(signal?: AbortSignal): Promise<string>
  endUnclear(confirm: string, ownerToken: string, signal?: AbortSignal): Promise<{ state: 'closed' }>
}
export interface Paste {
  forget(): void
  held(): boolean
  check(purpose: KeyPurpose, text: string, options?: { signal?: AbortSignal; endsOn?: string }): Promise<{ ok: true; result: KeyCheck } | { ok: false; text: string }>
  save(options?: { signal?: AbortSignal }): Promise<'saved' | 'unclear'>
}
export const PURPOSES: KeyPurpose[]
export const KEYS: Record<KeyPurpose, { name: string; about: string; model?: boolean }>
export const WORDS: Record<string, string>
export function askAzure(held: HeldRun): string
export function azureRecord(text: string): AzureRun | null
export const POLL_MS: number
export function mayTryAgain(code: unknown): boolean
export function formProblem(text: string): string
export function fingerprint(key: string): Promise<string>
export function seal(key: string, publicKey: string, permit: string): Promise<string>
export function createFalKeys(options: { request: (path: string, options: object) => Promise<unknown>; project: string }): FalKeysApi
export function createPaste(options: { api: FalKeysApi; signIn: () => Promise<string> }): Paste
export function waitForCheck(api: Pick<FalKeysApi, 'result'>, check: string, options: { signal?: AbortSignal }): Promise<KeyCheck>
export function activate(setup: object, options: { signal: AbortSignal; onProgress?: (text: string | null) => void; runCheck: unknown; checkDone: unknown; previewChecked: unknown; confirmChecked: unknown }): Promise<void>
export function stateWords(key: FalKey): string
export function readKeys(data: unknown): FalKeysStatus
export function readCheck(data: unknown): KeyCheck
