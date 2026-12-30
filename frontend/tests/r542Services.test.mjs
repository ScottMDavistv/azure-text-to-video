import assert from 'node:assert/strict'
import test from 'node:test'
import * as f from '../src/filmVersions.mjs'
import * as s from '../src/studioServices.mjs'

const MONEY = { spent_micro: 250000, reserved_micro: 0, daily_micro: 1900000, preview_spent_micro: 0, preview_reserved_micro: 0, preview_daily_micro: 1000000, stored_bytes: 0, storage_bytes: 9 }
const answer = (over = {}) => ({ stopped: false, stopped_at: null, emptied: true, running: 0, waiting: 0, running_until: null, runs_today: 2, messages: 0, failed: [], money: MONEY, as_of: '2026-12-30T20:00:00+00:00', ...over })
const read = over => s.readServices(answer(over), f.readMoney)
const ledger = (a = false, d = a) => ({ account: { admissionStopped: a, dispatchStopped: d }, activation: { activationId: 'x' } })
const STOPPED = { emptied: true, stopped: true, stopped_at: '2026-12-30T20:00:00+00:00' }
const words = seen => s.report({ builds: [], ...seen }).map(r => r.state + ': ' + r.lines.join(' '))
const signal = new AbortController().signal

test('an answer that is missing or odd is never shown as stopped', () => {
  for (const over of [{ stopped: 'yes' }, { running: -1 }, { failed: [{ kind: 'x' }] }, { stopped_at: 'soon' }, { emptied: 1 }, { installed: false }, { money: {} }]) assert.throws(() => read(over))
  assert.deepEqual(s.parts({ ledger: null, extras: null }), { renders: 'unknown', extras: 'unknown' })
  assert.deepEqual(s.parts({ ledger: ledger(true, false), extras: read(STOPPED) }), { renders: 'partly', extras: 'stopped' })
  const [renders, extras] = words({ ledger: null, extras: null })
  assert.ok(/may still be running/.test(renders) && /may still be running/.test(extras))
})

test('the report names what runs, waits, failed and costs', () => {
  const extras = read({ ...STOPPED, running: 1, running_until: '2026-12-30T20:17:00+00:00', waiting: 2, emptied: false, messages: 1, failed: [{ kind: 'voice', reason: 'daily_limit_reached', ended_at: '2026-12-30T19:00:00+00:00' }] })
  const [renders, more] = words({ ledger: ledger(true), extras, builds: [{ phase: 'rendering' }, { phase: 'ready' }] })
  assert.match(renders, /stopped: Stopped\. No shot is sent to Fal\. 1 video is not finished yet\. A shot that Fal already has is still made and charged/)
  for (const part of [/1 job is working now and will end before the next paid step/, /2 approved items wait\. Start the services/, /could not be emptied, so Azure may still start the job\. Press Stop/, /2 job runs, \$0\.25 counted, \$1\.65 left/, /A voice-over failed .*limit/]) assert.match(more, part)
  const [, off] = words({ ledger: ledger(), extras: 'off' })
  assert.equal(off, 'off: Not available yet.')
  assert.match(words({ ledger: { ...ledger(), activation: null }, extras: read() })[0], /No render key is active/)
})

test('one part that cannot be stopped is named and never holds back the other', async () => {
  const done = []
  const films = { stopServices: async () => { done.push('extras'); return read(STOPPED) } }
  assert.equal(await s.stopAll({ stopLedger: async () => { done.push('ledger'); return 'stopped' }, films }, signal), 'The services are stopped.')
  assert.deepEqual(done, ['ledger', 'extras'])
  assert.match(await s.stopAll({ stopLedger: async () => { throw new Error('x') }, films }, signal), /^Not confirmed as fully stopped: Video renders\./)
  assert.match(await s.stopAll({ stopLedger: async () => 'stop_pending_confirmation', films }, signal), /Video renders/)
  const down = status => ({ stopServices: async () => { throw Object.assign(new Error('x'), { status }) } })
  assert.match(await s.stopAll({ stopLedger: async () => 'stopped', films: down(503) }, signal), /^Not confirmed as fully stopped: Voice-overs/)
  // an error is never "not installed"; only the server's own word is
  for (const status of [404, 405, 409]) assert.match(await s.stopAll({ stopLedger: async () => 'stopped', films: down(status) }, signal), /Voice-overs/)
  const says = value => ({ stopServices: async () => value })
  assert.equal(s.readServices({ installed: false }, f.readMoney), 'off')
  assert.equal(await s.stopAll({ stopLedger: async () => 'stopped', films: says('off') }, signal), 'The services are stopped.')
  // stopped, but the work list was not emptied, not read, or not empty
  for (const over of [{ emptied: false }, { messages: null }, { messages: 1 }]) assert.match(await s.stopAll({ stopLedger: async () => 'stopped', films: says(read({ ...STOPPED, ...over })) }, signal), /^Not confirmed as fully stopped: Voice-overs/)
  assert.match(await s.stopAll({ stopLedger: async () => 'stopped', films: says(read({ ...STOPPED, running: 1, running_until: '2026-12-30T20:17:00+00:00' })) }, signal), /ends before its next paid step/)
  assert.equal(await s.stopAll({ stopLedger: async () => 'stopped' }, signal), 'The services are stopped.')
})

test('each part is read on its own', async () => {
  const films = { services: async () => { throw Object.assign(new Error('x'), { status: 503 }) } }
  const seen = await s.look({ readLedger: async () => ledger(), films }, signal)
  assert.deepEqual([seen.ledger, seen.extras], [ledger(), null])
  films.services = async () => { throw Object.assign(new Error('x'), { status: 404 }) }
  assert.equal((await s.look({ readLedger: async () => { throw new Error('x') }, films }, signal)).extras, null)
  assert.match(words({ ledger: ledger(), extras: read({ ...STOPPED, money: null }) })[1], /A setting on the server is not valid/)
})
