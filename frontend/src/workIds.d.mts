import type { MoneyState } from './moneyApart.mjs'
export type WorkKind = 'render' | 'film' | 'stills' | 'voice' | 'words' | 'one' | 'check'
export type WorkState = 'open' | 'done' | 'stopped' | 'failed'
export interface Work { id: string; kind: WorkKind; video: string; state: WorkState; approvedAt: string; endedAt: string | null; maxCents: number }
export interface WorkStep { position: number; tries: number; sendings: number; requests: string[]; state: MoneyState; heldCents: number; bookedCents: number; billedCents: number }
export interface OneWork extends Work { plan: string; tries: number; results: 0 | 1; once: boolean; heldCents: number; bookedCents: number; billedCents: number | null; steps: WorkStep[] }
export interface WorkApi { list(signal?: AbortSignal): Promise<Work[]>; one(id: string, signal?: AbortSignal): Promise<OneWork> }
export const WORK_KINDS: Readonly<Record<WorkKind, string>>
export const WORK_STATES: Readonly<Record<WorkState, string>>
export function shortId(id: string): string
export function readWork(value: unknown, projectId: string): Work[]
export function readOneWork(value: unknown, projectId: string, workId: string): OneWork
export function onceText(work: Pick<OneWork, 'once' | 'kind' | 'tries' | 'results'>): string
