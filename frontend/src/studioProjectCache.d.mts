import type { StudioProject } from './secureJourney.mjs'
type Store = () => Storage
export function readProjects(storage: Store, account: string | null, now?: number): { projects: StudioProject[]; selected: string } | null
export function rememberProjects(storage: Store, account: string | null, projects: readonly StudioProject[], selected: string, now?: number): void
export function forgetProjects(storage: Store): void
export function wakingWait(cause: unknown, tries: number): number | null
