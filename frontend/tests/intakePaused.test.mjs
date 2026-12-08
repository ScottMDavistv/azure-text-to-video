// M1/L1 (4.3 durable Studio): the API's exact intake-closed answer is a
// definite no-write; every other 503 or lost response stays uncertain. The
// duplicate override is never offered on the durable Studio origin.
import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { createVideoApi, duplicateOverrideOffered, isIntakePausedAnswer } from '../src/secureJourney.mjs'

const PROJECT = 'c7e6a845-cb0c-468c-9a18-1e9df0b20545'
const JOB = '14588b13-6c3b-4dd0-8e8b-0d22d3e26f2c'
const OPERATION = '00000000-0000-4000-8000-000000000111'
const DURABLE = 'https://ca-textvideo-studio-owner-v43.livelystone-efc4330f.eastus.azurecontainerapps.io'
const PAUSED = { detail: { code: 'studio_intake_paused' } }
const draft = { job_id: JOB, prompt: 'Morning light', status: 'draft', created_at: '2026-11-16T00:00:00Z',
  profile: 'synthetic-300s', duration_s: 300, estimated_cents: 0, prompt_sha256: 'a'.repeat(64), draft_version: 1 }

function answer(status, json, contentType = 'application/json') {
  return { ok: false, status, headers: { get: name => name === 'content-type' ? contentType : null },
    json: async () => { if (json instanceof Error) throw json; return json } }
}

function client(reply) {
  const calls = []
  const api = createVideoApi({ tokenProvider: async () => 'synthetic',
    fetcher: async (url, init) => { calls.push({ url, init }); return typeof reply === 'function' ? reply() : reply } })
  return { api, calls }
}

const ACTIONS = {
  create: api => api.submit(PROJECT, 'Morning light', undefined, OPERATION),
  revise: api => api.reviseDraft(PROJECT, draft, 'Morning lights'),
  confirm: api => api.confirm(PROJECT, draft),
  queue: api => api.queue(PROJECT, JOB),
}

for (const [name, run] of Object.entries(ACTIONS)) {
  test(`exact intake-closed answer on ${name} is definite: one request, no reconciliation`, async () => {
    const { api, calls } = client(answer(503, PAUSED))
    await assert.rejects(run(api), error => error.status === 503 && error.intakePaused === true &&
      error.outcomeUnknown !== true && error.message === 'Studio intake is closed. Nothing was created or changed.' &&
      !/reconcile|operator|outcome unknown/i.test(error.message))
    assert.equal(calls.length, 1)
  })
}

const LOOKALIKES = {
  'generic 503': answer(503, undefined),
  'gateway unconfirmed 502': answer(502, { detail: 'Action outcome unconfirmed. Check the existing job before doing anything else.' }),
  'string detail': answer(503, { detail: 'studio_intake_paused' }),
  'extra detail key': answer(503, { detail: { code: 'studio_intake_paused', retry: true } }),
  'extra top-level key': answer(503, { ...PAUSED, note: 'x' }),
  'other code': answer(503, { detail: { code: 'studio_intake_pause' } }),
  'array detail': answer(503, { detail: ['studio_intake_paused'] }),
  'not JSON type': answer(503, PAUSED, 'text/html'),
  'unparseable body': answer(503, new SyntaxError('bad json')),
  'right body, wrong status': answer(500, PAUSED),
}

for (const [label, reply] of Object.entries(LOOKALIKES)) {
  test(`create stays uncertain for a lookalike: ${label}`, async () => {
    const { api, calls } = client(reply)
    await assert.rejects(api.submit(PROJECT, 'Morning light', undefined, OPERATION),
      error => error.outcomeUnknown === true && error.intakePaused !== true)
    assert.equal(calls.length, 1)
  })
}

test('create stays uncertain when the response is lost after dispatch', async () => {
  const { api, calls } = client(() => { throw new TypeError('Failed to fetch') })
  await assert.rejects(api.submit(PROJECT, 'Morning light', undefined, OPERATION),
    error => error.outcomeUnknown === true && error.intakePaused !== true)
  assert.equal(calls.length, 1)
})

test('queue lookalike is not reported as intake closed', async () => {
  const { api } = client(answer(503, { detail: { code: 'studio_intake_paused', x: 1 } }))
  await assert.rejects(api.queue(PROJECT, JOB), error => error.status === 503 && error.intakePaused !== true)
})

test('a read never turns a 503 into a definite intake answer', async () => {
  const { api } = client(answer(503, PAUSED))
  await assert.rejects(api.metadata(PROJECT, JOB), error => error.status === 503 && error.intakePaused !== true)
})

test('isIntakePausedAnswer accepts only the exact document', () => {
  const ok = { headers: { get: () => 'application/json' } }
  assert.equal(isIntakePausedAnswer(ok, PAUSED), true)
  assert.equal(isIntakePausedAnswer({ headers: { get: () => 'application/json; charset=utf-8' } }, PAUSED), true)
  for (const bad of [null, [], 'studio_intake_paused', { detail: null }, { detail: { code: 'x' } }]) {
    assert.equal(isIntakePausedAnswer(ok, bad), false)
  }
  assert.equal(isIntakePausedAnswer(null, PAUSED), false)
})

test('duplicate override is never offered on the durable Studio origin or in the paid lane', () => {
  assert.equal(duplicateOverrideOffered(DURABLE, DURABLE, false), false)
  assert.equal(duplicateOverrideOffered('http://localhost:5173', DURABLE, false), true)
  assert.equal(duplicateOverrideOffered('http://localhost:5173', DURABLE, true), false)
})

test('Studio wiring: override gated, intake-closed keeps recovery, no automatic retry', async () => {
  const source = await readFile(new URL('../src/SecureStudio.tsx', import.meta.url), 'utf8')
  const core = await readFile(new URL('../src/entraAuthCore.ts', import.meta.url), 'utf8')
  assert.ok(core.includes(`export const STUDIO_OWNER_V43_ORIGIN =\n  '${DURABLE}'`))
  assert.match(source, /const duplicateOverride = duplicateOverrideOffered\(window\.location\.origin, STUDIO_OWNER_V43_ORIGIN, studioOneClip\)/)
  // The only override control renders behind the gate, and the handler re-checks it.
  assert.equal(source.match(/Yes, create another/g).length, 1)
  assert.match(source, /\{duplicateOverride \? <button[^\n]*startCreation\(true\)\}>Yes, create another<\/button> : null\}/)
  assert.match(source, /if \(confirmDuplicate && !duplicateOverride\) return/)
  assert.match(source, /\{durableStudio \? <p className="muted">This Studio does not create a second job/)
  // "Open the earlier job" (recovery of the existing job) is unchanged.
  assert.match(source, /onClick=\{openEarlierJob\}>Open the earlier job<\/button>/)
  // Only outcomeUnknown puts a project on hold; intake-closed is definite.
  assert.match(source, /'outcomeUnknown' in cause && cause\.outcomeUnknown === true/)
  assert.match(source, /\('contention' in cause \|\| 'duplicate' in cause \|\| 'intakePaused' in cause\)/)
  assert.match(source, /Try recovery again after intake reopens\./)
})
