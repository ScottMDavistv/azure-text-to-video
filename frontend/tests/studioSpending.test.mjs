import assert from 'node:assert/strict'
import { test } from 'node:test'
import { readSpendingSnapshot } from '../src/studioSpending.mjs'

const now = Date.parse('2026-12-11T12:00:00.000Z')
const fal = { kind: 'fal-credit', scopeId: 'my-dev-fal', scopeLabel: 'Dev Fal Team', environment: 'dev' }
const azure = { kind: 'azure-month-to-date', scopeId: '72300000-1234-4abc-8abc-01234567890a',
  scopeLabel: 'Video Render Dev', environment: 'dev' }
const sample = (bind, amount = 2200, age = 0) => ({
  kind: bind.kind, environment: bind.environment, scope_id: bind.scopeId, currency: 'USD', amount_cents: amount,
  checked_at: new Date(now - age).toISOString(),
  ...(bind.kind === 'azure-month-to-date' ? { period_start: '2026-12-01', basis: 'actual_cost' } : {}),
})

test('separate sanitized Fal balance and actual Azure subscription spend; explicit zero is real', () => {
  assert.deepEqual(readSpendingSnapshot(sample(fal), fal, now), {
    state: 'reported', amount: 'USD\u00a022.00', scopeLabel: fal.scopeLabel,
    checkedAt: '2026-12-11T12:00:00.000Z', periodStart: null,
  })
  const zero = readSpendingSnapshot(sample(azure, 0), azure, now)
  assert.equal(zero.amount, 'USD\u00a00.00')
  assert.equal(zero.periodStart, '2026-12-01')
  assert.equal(zero.scopeLabel, azure.scopeLabel)
})

test('missing authorization or malformed, foreign, wrong-currency, failed reads are unavailable rather than zero', () => {
  assert.deepEqual(readSpendingSnapshot(sample(fal), undefined, now), { state: 'unavailable' })
  for (const value of [
    null, {}, { ...sample(fal), currency: 'EUR' }, { ...sample(fal), environment: 'production' },
    { ...sample(fal), scope_id: 'other-fal' }, { ...sample(fal), amount_cents: -1 },
    { ...sample(fal), amount_cents: Infinity }, { ...sample(fal), amount_cents: 1.5 },
    { ...sample(fal), token: 'sensitive' }, { ...sample(fal), checked_at: '2026-12-41T00:00:00.000Z' },
    sample(fal, 10, -60),
  ]) assert.deepEqual(readSpendingSnapshot(value, fal, now), { state: 'unavailable' })
  assert.equal(readSpendingSnapshot(sample(azure), azure, now).state, 'reported')
})

test('stale data is bounded; non-actual and prior-month Azure data cannot become current', () => {
  const hour = 3_600_000
  assert.equal(readSpendingSnapshot(sample(fal, 2200, hour), fal, now).state, 'stale')
  assert.equal(readSpendingSnapshot(sample(fal, 2200, 25 * hour), fal, now).state, 'unavailable')
  assert.equal(readSpendingSnapshot(sample(azure, 80, 7 * hour), azure, now).state, 'stale')
  assert.equal(readSpendingSnapshot(sample(azure, 80, 49 * hour), azure, now).state, 'unavailable')
  assert.equal(readSpendingSnapshot({ ...sample(azure), basis: 'forecast' }, azure, now).state, 'unavailable')
  assert.equal(readSpendingSnapshot({ ...sample(azure), period_start: '2026-11-01' }, azure, now).state, 'unavailable')
  const boundary = Date.parse('2027-01-01T00:10:00.000Z')
  assert.equal(readSpendingSnapshot({
    ...sample(azure), checked_at: '2026-12-31T23:59:00.000Z',
  }, azure, boundary).state, 'unavailable')
})
