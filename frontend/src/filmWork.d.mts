import type { AppearanceRow, Language } from './filmVersions.mjs'
export type FileRow = { mark: 'shot' | 'line'; n: number; text: string }
export type LanguageFile = Partial<Record<Language, FileRow[]>>
export type DraftLine = { shot: number | null; text: Partial<Record<Language, string>> }
export function readLanguageFile(text: string): LanguageFile | null
export function matchLanguages(file: LanguageFile, lines: DraftLine[], source: Language): Partial<Record<Language, string[]>>
export function scriptOf(file: LanguageFile, source: Language): string | null
export function writeLanguageFile(lines: DraftLine[], codes: readonly Language[]): string
export type VoiceDraft = { script: string; lines: DraftLine[] | null; source: Language; chosen: readonly Language[]; approved: readonly Language[]; speaker: 'female' | 'male'; tone?: '' | 'calm' | 'warm' | 'lively'; scene: number; captions: boolean
  task: VoiceTask | null }
export type Asked = { source: [number | null, string][]; texts: Partial<Record<Language, string[]>> }
export type VoiceTask = { id: string; to: Language[]; at: number; of: Asked }
export function askedOf(lines: DraftLine[], source: Language, to: readonly Language[]): Asked
export function withTranslation(lines: DraftLine[] | null, source: Language, task: VoiceTask, words: Partial<Record<Language, string[]>>): { lines: DraftLine[] | null; filled: Language[]; left: Language[] }
export const WAIT_MS: number
export const SEEN_MS: number
export function draftGuard(options: { storage: () => Storage; shared?: () => Storage; now?: () => number; channel?: () => BroadcastChannel }): { saw(account: string | null): void; left(): void; close(): void }
export function voiceDraft(options: { storage: () => Storage; owner: string; project: string; video: string }): { read(): VoiceDraft | null; works(): boolean; write(d: VoiceDraft): void; clear(): void }
export function forgetDrafts(storage: () => Storage): void
export const MAX_APPEARANCES: number
export function shotTimes(shots: number[]): { from: number; to: number }[]
export function appearancesForShots(shots: number[], chosen: ReadonlySet<number>, like: AppearanceRow): AppearanceRow[]
export const AGAIN_MS: readonly number[]
export type ReadingView<T> = { value: T | null; busy: boolean; failed: boolean }
export function createReading<T>(options: { read: (signal: AbortSignal) => Promise<T>; publish: (view: ReadingView<T>) => void; setTimer?: (f: () => void, ms: number) => unknown; clearTimer?: (id: unknown) => void }): { refresh(): void; close(): void }
