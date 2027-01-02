export const SAFETY_CODES: readonly string[]
export function safetyText(cause: unknown): string | null
export type Finding = { field: string; number: number | null; language: string | null; category: string; level: number }
export type FilmCheck = { state: 'before' | 'checking' | 'passed' | 'released' | 'refused' | 'unchecked' | 'waiting'; findings: Finding[]; incomplete?: boolean; mayRelease?: { item: string; language: string | null }[] }
export type Releasable = { place: string; items: { kind: 'text' | 'image'; item: string }[] }
export function timeLeft(askedAt: number, now: number): number
export function heldItems(cause: unknown): Releasable[]
export function readFilmCheck(v: unknown, quoteId: string, versionId: string | null): FilmCheck
export function mayBeSeen(check: FilmCheck | undefined): boolean
export function checkText(check: FilmCheck | undefined): string | null
export type FilmChecks = { feed(items: { key: string; quote: string; version: string | null }[]): void; again(key: string): void; close(): void }
export function createFilmChecks(options: { check: (quote: string, version: string | null, again: boolean, signal: AbortSignal) => Promise<FilmCheck>; publish: (checks: Map<string, FilmCheck>) => void
  setTimer?: (f: () => void, ms: number) => unknown; clearTimer?: (id: unknown) => void; visible?: () => boolean; wait?: number }): FilmChecks
