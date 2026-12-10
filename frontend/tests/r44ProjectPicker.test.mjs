import assert from 'node:assert/strict'
import test from 'node:test'
import { readFile } from 'node:fs/promises'
import {
  createVideoApi, PAID_ONE_CLIP_PROFILE, validateJob, validateProjectLimits,
} from '../src/secureJourney.mjs'

const PROJECT = '01234567-0123-4123-8123-0123456789ab'
const OWNER = 'a0234567-0123-4123-8123-0123456789ab'
const JOB_OWNER = 'b0234567-0123-4123-8123-0123456789ab'
const JOB = 'c0234567-0123-4123-8123-0123456789ab'
const apiFor = doc => createVideoApi({ tokenProvider: async () => 'fixture', fetcher: async () => Response.json(doc) })
const safe = { project_id: PROJECT, project_limit_cents: 1000, project_available_cents: 900,
  global_available_cents: 5000, available_cents: 900, duration_limit_s: 30,
  remaining_duration_s: 20, paid_path_enabled: true }

test('picker preserves bounded project data without treating it as job ownership', async () => {
  const row = { id: PROJECT, name: 'Preview project', owner_id: OWNER, short_description: 'One render preview.' }
  assert.deepEqual(await apiFor({ projects: [{ ...row, accidental: 'ignore' }] }).myProjects(), [row])
  assert.deepEqual(await apiFor({ projects: [{ id: PROJECT, name: 'Old project' }] }).myProjects(),
    [{ id: PROJECT, name: 'Old project' }])
  assert.deepEqual(await apiFor({ projects: [{ ...row, short_description: null }] }).myProjects(),
    [{ ...row, short_description: null }])
  for (const delta of [{ owner_id: OWNER + '\n' }, { owner_id: OWNER.toUpperCase() },
    { short_description: 'unexpected\nbreak' }, { short_description: 'x'.repeat(241) },
    { short_description: '\u202eDirection control' }]) {
    await assert.rejects(apiFor({ projects: [{ ...row, ...delta }] }).myProjects(), { status: 502 })
  }
  const job = { job_id: JOB, owner_id: JOB_OWNER, prompt: 'Scene', status: 'created', created_at: 'today' }
  assert.equal(validateJob(job).owner_id, JOB_OWNER)
  assert.throws(() => validateJob({ ...job, owner_id: 'guess' }), { status: 502 })
})

test('limits are an exact scoped delegated GET with no default assumptions', async () => {
  const api = createVideoApi({
    tokenProvider: async interactive => {
      assert.equal(interactive, false)
      return 'fixture-token'
    },
    fetcher: async (url, options) => {
      assert.equal(url, '/projects/' + PROJECT + '/limits')
      assert.equal(options.method, 'GET')
      assert.equal(options.body, undefined)
      assert.equal(options.cache, 'no-store')
      assert.equal(options.headers.Authorization, 'Bearer fixture-token')
      return Response.json(safe)
    },
  })
  assert.deepEqual(await api.projectLimits(PROJECT), safe)
  assert.equal(validateProjectLimits({ ...safe, paid_path_enabled: false }, PROJECT).paid_path_enabled, false)
})

test('limits reject missing, stale project and inconsistent spend or duration values', () => {
  const { available_cents: _omitted, ...incomplete } = safe
  void _omitted
  for (const row of [incomplete, [], null, { ...safe, project_id: OWNER },
    { ...safe, project_available_cents: 5000 }, { ...safe, global_available_cents: 50 },
    { ...safe, remaining_duration_s: 31 }, { ...safe, available_cents: -1 },
    { ...safe, available_cents: '900' }, { ...safe, available_cents: 1.1 },
    { ...safe, paid_path_enabled: 'true' }, { ...safe, extra: true }]) {
    assert.throws(() => validateProjectLimits(row, PROJECT), { status: 502 })
  }
})

test('hosted paid draft passes model durations exactly and preserves exact recovery', async () => {
  const calls = []
  const synthetic = { job_id: JOB, prompt: 'Preview scene', status: 'draft', created_at: 'today',
    profile: 'synthetic-300s', duration_s: 300, estimated_cents: 0,
    prompt_sha256: 'b'.repeat(64), draft_version: 1 }
  const paid = { ...synthetic, profile: PAID_ONE_CLIP_PROFILE, duration_s: 5, estimated_cents: 50 }
  const api = createVideoApi({
    tokenProvider: async () => 'fixture',
    fetcher: async (_url, options) => {
      calls.push(JSON.parse(options.body))
      const seconds = calls.at(-1).duration_s
      return Response.json(seconds === undefined ? synthetic : {
        ...paid, duration_s: seconds, estimated_cents: seconds * 10,
      })
    },
  })
  await api.submit(PROJECT, paid.prompt, undefined, JOB)
  await api.submit(PROJECT, paid.prompt, undefined, JOB, { hostedPaid: true })
  await api.submit(PROJECT, paid.prompt, undefined, JOB, { hostedPaid: true, recovery: true })
  assert.deepEqual(calls[0], { prompt: paid.prompt, operation_id: JOB })
  assert.deepEqual(calls[1], { ...calls[0], profile: PAID_ONE_CLIP_PROFILE, duration_s: 5 })
  assert.deepEqual(calls[2], calls[1])
  for (const seconds of [10, 15]) {
    const options = { hostedPaid: true, durationSeconds: seconds }
    const { duration_s, estimated_cents } = await api.submit(PROJECT, paid.prompt, undefined, JOB, options)
    assert.deepEqual([duration_s, estimated_cents], [seconds, seconds * 10])
    assert.deepEqual(calls.at(-1), { ...calls[1], duration_s: seconds })
    await api.submit(PROJECT, paid.prompt, undefined, JOB, { ...options, recovery: true })
    assert.deepEqual(calls.at(-1), calls.at(-2))
  }
  for (const invalid of [{ durationSeconds: '10' }, { durationSeconds: 30 }, { confirmDuplicate: true }]) {
    await assert.rejects(api.submit(PROJECT, paid.prompt, undefined, JOB, { hostedPaid: true, ...invalid }), { status: 422 })
  }
  assert.equal(calls.length, 7)
})

test('Studio scopes paid opt-in to current signed-in project and does not auto-queue the hosted job', async () => {
  const source = await readFile(new URL('../src/SecureStudio.tsx', import.meta.url), 'utf8')
  assert.match(source, /!apiOrigin && window\.location\.origin === STUDIO_OWNER_V43_ORIGIN/)
  assert.match(source, /JSON\.stringify\(\[accountIdentity, projectId, limitsRevision\]\)/)
  assert.match(source, /const currentLimitsState = limitsState\?\.key === limitsKey/)
  assert.match(source, /if \(!task\.signal\.aborted\) setLimitsState/)
  assert.match(source, /if \(!hostedPaidJob\) await queueJob/)
  assert.match(source, /Job Owner: <strong>\{job\.owner_id \?\? 'Not available'\}/)
})


test('hosted duration discovery is read-only, validates quotes, and falls back only on a legacy 404', async () => {
  const seen = []
  const options = [5, 10, 15].map(duration_s => ({ duration_s, estimated_cents: duration_s * 10 }))
  let status = 200
  let rows = options
  const api = createVideoApi({
    tokenProvider: async () => 'fixture',
    fetcher: async (url, init) => {
      seen.push(url)
      assert.equal(init.method, 'GET')
      if (url.endsWith('/paid-limits')) {
        return Response.json({ ...safe, paid_clip_options: rows }, { status })
      }
      assert.ok(url.endsWith('/limits'))
      return Response.json(safe)
    },
  })
  assert.deepEqual((await api.hostedProjectLimits(PROJECT)).paid_clip_options, options)
  rows = [{ duration_s: 10, estimated_cents: 50 }]
  await assert.rejects(api.hostedProjectLimits(PROJECT), { status: 502 })
  status = 403
  await assert.rejects(api.hostedProjectLimits(PROJECT), { status: 403 })
  assert.ok(seen.every(url => url.endsWith('/paid-limits')))
  status = 404
  assert.deepEqual((await api.hostedProjectLimits(PROJECT)).paid_clip_options, [options[0]])
  assert.ok(seen.at(-1).endsWith('/limits'))
})

test('a hosted draft fails closed when the server echoes the wrong quote', async () => {
  const api = createVideoApi({
    tokenProvider: async () => 'fixture',
    fetcher: async () => Response.json({
      job_id: JOB, prompt: 'Fixture', status: 'draft', created_at: 'today',
      profile: PAID_ONE_CLIP_PROFILE, duration_s: 10, estimated_cents: 50,
      prompt_sha256: 'b'.repeat(64), draft_version: 1,
    }),
  })
  await assert.rejects(api.submit(PROJECT, 'Fixture', undefined, JOB,
    { hostedPaid: true, durationSeconds: 10 }), { status: 502 })
})
