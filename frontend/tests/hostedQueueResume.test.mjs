import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import {
  hostedQueueAttempted, hostedQueueEligible, PAID_ONE_CLIP_PROFILE, recordHostedQueueAttempt,
} from '../src/secureJourney.mjs'

const JOB = '12300000-1234-4abc-8abc-01234567890a'
const OWNER = '22300000-1234-4abc-8abc-01234567890a'
const PROJECT = '32300000-1234-4abc-8abc-01234567890a'
const job = { job_id: JOB, owner_id: OWNER, profile: PAID_ONE_CLIP_PROFILE, status: 'created',
  duration_s: 5, estimated_cents: 50, prompt_sha256: 'c'.repeat(64), draft_version: 1 }
const project = { id: PROJECT, owner_id: OWNER }
const limits = { project_id: PROJECT, available_cents: 50, remaining_duration_s: 5, paid_path_enabled: true }

test('an exact confirmed hosted job is eligible with exactly enough verified spend and duration', () => {
  assert.equal(hostedQueueEligible(job, project, limits), true)
})

for (const delta of [
  ...['draft', 'queued', 'processing', 'completed', 'failed', 'cancelled'].map(status => ({ status })),
  { profile: 'synthetic-300s' }, { duration_s: '5' }, { duration_s: 10 }, { estimated_cents: 51 },
  { estimated_cents: '50' }, { estimated_cents: 49 }, { owner_id: undefined }, { owner_id: JOB },
  { job_id: JOB.toUpperCase() }, { prompt_sha256: 'corrupt' }, { prompt_sha256: [job.prompt_sha256] },
  { draft_version: 0 },
]) {
  test('hosted queue rejects wrong job evidence ' + JSON.stringify(delta), () => {
    assert.equal(hostedQueueEligible({ ...job, ...delta }, project, limits), false)
  })
}

for (const delta of [{ project_id: JOB }, { paid_path_enabled: false }, { paid_path_enabled: 'true' },
  { available_cents: 49 }, { available_cents: '50' }, { remaining_duration_s: 4 },
  { remaining_duration_s: '5' }]) {
  test('hosted queue rejects wrong project limits ' + JSON.stringify(delta), () => {
    assert.equal(hostedQueueEligible(job, project, { ...limits, ...delta }), false)
  })
}

test('hosted queue requires the verified project owner and a limits snapshot', () => {
  assert.equal(hostedQueueEligible(job, { id: PROJECT }, limits), false)
  assert.equal(hostedQueueEligible(job, project, null), false)
  assert.equal(hostedQueueEligible(job, undefined, limits), false)
})

test('a persistent marker keeps an attempted job held after reopening while another job is distinct', () => {
  const entries = new Map()
  const storage = () => ({ getItem: key => entries.get(key) ?? null, setItem: (k, v) => entries.set(k, v) })
  assert.equal(hostedQueueAttempted(storage, PROJECT, JOB), false)
  assert.equal(recordHostedQueueAttempt(storage, PROJECT, JOB), true)
  assert.equal(hostedQueueAttempted(storage, PROJECT, JOB), true)
  assert.equal(recordHostedQueueAttempt(storage, PROJECT, JOB), false)
  assert.equal(hostedQueueAttempted(storage, PROJECT, OWNER), false)
  assert.equal(entries.size, 1)
  assert.deepEqual([...entries.values()], ['1'])
})

test('blocked or unwritable browser storage cannot authorize a new prepare attempt', () => {
  const blocked = () => { throw Error('storage disabled') }
  assert.equal(hostedQueueAttempted(blocked, PROJECT, JOB), true)
  assert.equal(recordHostedQueueAttempt(blocked, PROJECT, JOB), false)
  assert.equal(recordHostedQueueAttempt(() => ({ getItem: () => null, setItem: () => {} }), PROJECT, JOB), false)
})

test('the application keeps the existing open handler read-only and marks before explicit prepare', async () => {
  const source = await readFile(new URL('../src/SecureStudio.tsx', import.meta.url), 'utf8')
  const open = source.split('async function openSavedJob(')[1].split('async function startCreation(')[0]
  assert.match(open, /await api\.status\(/)
  assert.doesNotMatch(open, /queueJob|api\.queue|api\.submit/)
  assert.match(source, /hostedQueueEligible\(job, selectedProject, limits\)\s*: job\?\.job_id !== readOnlyJobId/)
  const prepare = source.split('async function queueAgain(')[1].split('const draft =')[0]
  assert.match(prepare, /recordHostedQueueAttempt[\s\S]+await queueJob\(project, jobId, task\)/)
})
