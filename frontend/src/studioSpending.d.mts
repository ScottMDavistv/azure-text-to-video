export type SpendingBinding = {
  kind: 'fal-credit' | 'azure-month-to-date'
  scopeId: string
  scopeLabel: string
  environment: 'dev' | 'production'
}
export type SpendingRead = { state: 'unavailable' } | {
  state: 'stale' | 'reported'
  checkedAt: string
  amount: string
  scopeLabel: string
  periodStart: string | null
}
export function readSpendingSnapshot(snapshot: unknown, binding?: SpendingBinding, now?: number): SpendingRead
