import assert from 'node:assert/strict'
import { test } from 'node:test'
import { readSpendingSnapshot, readStudioBilling } from '../src/studioSpending.mjs'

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
  assert.equal(readSpendingSnapshot(sample(azure, 80, 27 * hour), azure, now).state, 'stale')
  assert.equal(readSpendingSnapshot(sample(azure, 80, 49 * hour), azure, now).state, 'unavailable')
  assert.equal(readSpendingSnapshot({ ...sample(azure), basis: 'forecast' }, azure, now).state, 'unavailable')
  assert.equal(readSpendingSnapshot({ ...sample(azure), period_start: '2026-11-01' }, azure, now).state, 'unavailable')
  const boundary = Date.parse('2027-01-01T00:10:00.000Z')
  assert.equal(readSpendingSnapshot({
    ...sample(azure), checked_at: '2026-12-31T23:59:00.000Z',
  }, azure, boundary).state, 'unavailable')
})

test('billing envelope binds the active project and environment and keeps the sources independent', () => {
  const projectId = '82300000-1234-4abc-8abc-01234567890a'
  const data = { project_id: projectId, environment: 'dev',
    fal: { binding: { ...fal, scopeLabel: 'Dev Fal account' }, snapshot: sample(fal, 0) },
    azure: { binding: { ...azure, scopeLabel: 'Dev subscription' }, snapshot: sample(azure, 1743) },
  }
  assert.equal(readStudioBilling(data, projectId, 'dev', now).fal.snapshot.amount_cents, 0)
  assert.equal(readStudioBilling(data, projectId, 'dev', now).azure.snapshot.amount_cents, 1743)
  assert.deepEqual(readStudioBilling(data, projectId, 'production', now), {})
  assert.deepEqual(readStudioBilling(data, 'foreign', 'dev', now), {})
  assert.deepEqual(readStudioBilling({ ...data, azure: null }, projectId, 'dev', now), { fal: data.fal })
  assert.deepEqual(readStudioBilling({ ...data, fal: null }, projectId, 'dev', now), { azure: data.azure })
  const bad = { ...data, azure: { ...data.azure, snapshot: { ...data.azure.snapshot, scope_id: projectId } } }
  assert.deepEqual(readStudioBilling(bad, projectId, 'dev', now), { fal: data.fal })
})
