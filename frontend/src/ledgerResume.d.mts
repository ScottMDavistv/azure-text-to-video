import type { LedgerSetupStatus, LedgerSetupStep, SetupPreview, SetupResult } from './secureJourney.mjs'
type Api = {
  status: (signal: AbortSignal) => Promise<LedgerSetupStatus>
  preview: (step: LedgerSetupStep, args: Record<string, unknown>, signal: AbortSignal) => Promise<SetupPreview>
  run: (step: LedgerSetupStep, args: Record<string, unknown>, preview: SetupPreview, signal: AbortSignal) => Promise<SetupResult>
}
type Options = { signal: AbortSignal; purpose?: 'activate' | 'reverify' | 'replace'; onProgress?: (text: string | null) => void; sleep?: (ms: number) => Promise<void>; now?: () => number }
export const POLL_MS: number
export const RESUME_TRIES: number
export function checkProgress(check: LedgerSetupStatus['check'], now?: number): string | null
export function runCheck(api: Api, options: Options): Promise<string>
export function checkDone(api: Api, id: string, options: Options): Promise<string>
export function nextStep(status: LedgerSetupStatus | null, now?: number): 'none' | 'open' | 'resume' | 'baseline' | 'stop' | 'end-key' | 'accept' | 'new-key'
export function previewChecked(api: Api, step: LedgerSetupStep, args: Record<string, unknown>, options: Options): Promise<SetupPreview>
export function confirmChecked(api: Api, step: LedgerSetupStep, args: Record<string, unknown>, preview: SetupPreview, options: Options): Promise<SetupResult>
export function previewResume(api: Api, id: string, options: Options): Promise<SetupPreview>
export function confirmResume(api: Api, id: string, preview: SetupPreview, options: Options): Promise<SetupResult>
