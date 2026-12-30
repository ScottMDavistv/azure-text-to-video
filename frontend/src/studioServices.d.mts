import type { BuildRow } from './longVideoBuild.mjs'
import type { VersionMoney } from './filmVersions.mjs'
import type { FilmsApi, LedgerSetupStatus } from './secureJourney.mjs'

export type Services = { stopped: boolean; emptied: boolean; stoppedAt: string | null; running: number; waiting: number; runningUntil: string | null; runsToday: number; messages: number | null
  failed: { kind: 'film' | 'stills' | 'voice' | 'words'; reason: string | null; at: string }[]; spentMicro: number | null; money: VersionMoney | null }
export type Seen = { ledger: LedgerSetupStatus | null; extras: Services | 'off' | null }
export type PartState = 'on' | 'stopped' | 'partly' | 'off' | 'unknown'
export function readServices(value: unknown, money: (value: unknown) => VersionMoney): Services | 'off'
export function parts(seen: Seen): { renders: PartState; extras: PartState }
export function report(seen: Seen & { builds: readonly BuildRow[] | null }): { part: string; state: PartState; lines: string[] }[]
export function look(api: { readLedger: (signal: AbortSignal) => Promise<LedgerSetupStatus>; films?: FilmsApi }, signal: AbortSignal): Promise<Seen>
export function stopAll(api: { stopLedger: (signal: AbortSignal) => Promise<'stopped' | 'stop_pending_confirmation'>; films?: FilmsApi }, signal: AbortSignal): Promise<string>
