// These are sanitized Studio snapshots, not raw provider payloads. The
// backend that eventually supplies them must authorize billing access and
// bind account/subscription server-side, separately from project membership.
const AGES = Object.freeze({
  'fal-credit': { fresh: 30 * 60_000, maximum: 24 * 60 * 60_000 },
  'azure-month-to-date': { fresh: 6 * 60 * 60_000, maximum: 48 * 60 * 60_000 },
})
const UTC = /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$/
const UUID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/
const ID = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$/
const currencyFormat = new Intl.NumberFormat('en-US', {
  style: 'currency', currency: 'USD', currencyDisplay: 'code',
})
const MAX_CENTS = 1_000_000_000_000
const unavailable = () => ({ state: 'unavailable' })

function canonicalTime(value) {
  if (typeof value !== 'string' || !UTC.test(value)) return NaN
  const stamp = Date.parse(value)
  return Number.isFinite(stamp) && new Date(stamp).toISOString() === value ? stamp : NaN
}

function exactKeys(item, expected) {
  return !!item && typeof item === 'object' && !Array.isArray(item) &&
    Object.keys(item).length === expected.length && expected.every(key => Object.hasOwn(item, key))
}

export function readSpendingSnapshot(snapshot, binding, now = Date.now()) {
  // No authorized binding can be constructed from a readable project path.
  if (!binding || (binding.kind !== 'fal-credit' && binding.kind !== 'azure-month-to-date') ||
      !Number.isSafeInteger(now) ||
      (binding.environment !== 'dev' && binding.environment !== 'production') ||
      typeof binding.scopeId !== 'string' || typeof binding.scopeLabel !== 'string' ||
      !binding.scopeLabel.trim() || binding.scopeLabel.length > 80 ||
      /[\x00-\x1f\x7f]/.test(binding.scopeLabel)) return unavailable()
  const azure = binding.kind === 'azure-month-to-date'
  if (azure ? !UUID.test(binding.scopeId) ||
    binding.scopeId === '00000000-0000-0000-0000-000000000000' : !ID.test(binding.scopeId)) return unavailable()
  const keys = ['kind', 'environment', 'scope_id', 'currency', 'amount_cents', 'checked_at']
  if (azure) keys.push('period_start', 'basis')
  if (!exactKeys(snapshot, keys) || snapshot.kind !== binding.kind ||
      snapshot.environment !== binding.environment || snapshot.scope_id !== binding.scopeId ||
      snapshot.currency !== 'USD' || !Number.isSafeInteger(snapshot.amount_cents) ||
      Math.abs(snapshot.amount_cents) > MAX_CENTS || (!azure && snapshot.amount_cents < 0)) return unavailable()

  const checked = canonicalTime(snapshot.checked_at)
  const age = now - checked
  const limits = AGES[binding.kind]
  if (!Number.isFinite(age) || age < 0 || age > limits.maximum) return unavailable()
  let periodStart = null
  if (azure) {
    // Actual, pre-tax calendar month-to-date for the exact verified subscription.
    // Do not present stale November data as December spend near the boundary.
    const current = new Date(now).toISOString().slice(0, 7)
    periodStart = current + '-01'
    if (snapshot.basis !== 'actual_cost' || snapshot.period_start !== periodStart ||
        snapshot.checked_at.slice(0, 7) !== current) return unavailable()
  }
  return {
    state: age > limits.fresh ? 'stale' : 'reported',
    checkedAt: snapshot.checked_at, amount: currencyFormat.format(snapshot.amount_cents / 100),
    scopeLabel: binding.scopeLabel, periodStart,
  }
}
