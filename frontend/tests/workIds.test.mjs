// R242: one lasting ID for each approved job, read strictly.
import test from 'node:test'
import assert from 'node:assert/strict'
import { onceText, readOneWork, readWork, shortId } from '../src/workIds.mjs'

const P = '00000000-0000-4000-8000-000000000002', Q = '44e804f7-0000-4000-8000-000000000001', T = '2027-01-01T00:00:00+00:00'
const ROW = { work_id: Q, kind: 'render', video_id: Q, state: 'done', approved_at: T, ended_at: null, max_nano: '1000000000' }
const STEP = { position: 1, tries: 1, sendings: 1, requests: ['a1b2c3'], state: 'settled', held_nano: '0', booked_nano: '1000000000', billed_nano: '250000000' }
const ONE = { project_id: P, as_of: T, ...ROW, plan: 'a'.repeat(64), tries: 1, results: 1, once: 'once', counted: 'sendings', calls: 1, held_nano: '0', booked_nano: '1000000000', billed_nano: '250000000', steps: [STEP] }

test('the list and one job are read whole, or not at all', () => {
  assert.deepEqual(readWork({ project_id: P, as_of: T, work: [ROW], complete: true }, P).work.map(w => [shortId(w.id), w.state, w.maxCents]), [['44e804f7', 'done', 100]])
  const w = readOneWork(ONE, P, Q)
  assert.deepEqual([w.bookedCents, w.billedCents, w.steps[0].requests], [100, 25, ['a1b2c3']])
  assert.equal(readOneWork({ ...ONE, kind: 'voice', counted: 'runs', calls: null, billed_nano: null, steps: [] }, P, Q).calls, null)
  for (const bad of [{ extra: 1 }, { work_id: P }, { state: 'paid' }, { kind: 'x' }, { results: 2 }, { billed_nano: null }, { steps: [{ ...STEP, requests: ['a-whole-request-id'] }] }, { once: true }, { counted: 'runs' }, { calls: null }]) {
    assert.throws(() => readOneWork({ ...ONE, ...bad }, P, Q), /verified/)
  }
  assert.throws(() => readWork({ project_id: P, as_of: T, work: [{ ...ROW, prompt: 'x' }], complete: true }, P), /verified/)
})

test('"once" is said only when it was read', () => {
  const say = (once, kind, tries, results) => onceText({ once, kind, tries, results })
  assert.match(say('none', 'render', 0, 0), /Nothing was sent/)
  assert.match(say('unknown', 'render', 2, 1), /do not show/)
  assert.match(say('once', 'render', 2, 1), /once, and there is one finished video/)
  assert.match(say('more', 'render', 2, 1), /more than one/)
  assert.match(say('more', 'voice', 2, 1), /started 2 times.*one result.*Azure is not known/)
  assert.match(say('none', 'voice', 0, 0), /not been started/)
})
