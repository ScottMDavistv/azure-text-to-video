import test from 'node:test'
import assert from 'node:assert/strict'
import { createVideoApi, mergeRecentJobs, recentJobRank, VideoApiError } from '../src/secureJourney.mjs'

const project = 'c7e6a845-cb0c-468c-9a18-1e9df0b20545'
const job = (key, created_at) => ({ job_id: `00000000-0000-4000-8000-${String(key).padStart(12, '0')}`,
  status: 'completed', created_at })
const earlier = job(99, '2026-12-09T00:00:00.000001Z')
const later = job(1, '2026-12-09T00:00:00.000002Z')
const sameTime = job(2, later.created_at)
const undated = job(100, null)

test('My Jobs compares UTC time across scan chunks, then UUID ties, then undated legacy rows', () => {
  assert.deepEqual(mergeRecentJobs([earlier, undated], [later, earlier, sameTime]),
    [sameTime, later, earlier, undated])
  assert.equal(mergeRecentJobs([], Array.from({ length: 50 }, (_, index) => job(index, later.created_at))).length, 26)
})

test('recent history resumes with a bounded read and accepts only sorted, older rows', async () => {
  const calls = []
  const api = createVideoApi({
    tokenProvider: async interactive => {
      assert.equal(interactive, false)
      return 'fixture'
    },
    fetcher: async (url, init) => {
      calls.push({ url, init })
      const jobs = calls.length === 1 ? [later, earlier] : [earlier, undated]
      return new Response(JSON.stringify({ jobs, next_scan: calls.length === 1 ? 'opaque-cursor' : null }),
        { headers: { 'Content-Type': 'application/json' } })
    },
  })
  assert.deepEqual(await api.recentMyJobs(project), { jobs: [later, earlier], next_scan: 'opaque-cursor' })
  assert.deepEqual(await api.recentMyJobs(project, undefined, recentJobRank(later), 'opaque-cursor'),
    { jobs: [earlier, undated], next_scan: null })
  assert.ok(calls.every(({ init }) => init.method === 'GET' && init.body === undefined && init.cache === 'no-store'))
  assert.equal(calls[1].url, '/projects/' + project + '/jobs?history=recent&before=' +
    recentJobRank(later) + '&resume=opaque-cursor')
})

test('recent history refuses a broken order, newer-than-boundary data, and delimiter-bearing cursor', async () => {
  const api = createVideoApi({ tokenProvider: async () => 'fixture',
    fetcher: async () => new Response(JSON.stringify({ jobs: [earlier, later], next_scan: null }),
      { headers: { 'Content-Type': 'application/json' } }) })
  await assert.rejects(api.recentMyJobs(project), VideoApiError)
  await assert.rejects(api.recentMyJobs(project, undefined, recentJobRank(earlier)), VideoApiError)
  await assert.rejects(api.recentMyJobs(project, undefined, null, 'broken&after='), VideoApiError)
})

const jobsPath = '/projects/' + project + '/jobs'
const reply = (body, status = 200) => new Response(JSON.stringify(body), {
  status, headers: { 'Content-Type': 'application/json' },
})
const legacyFirst = Array.from({ length: 25 }, (_, index) => job(index + 1, later.created_at))
const legacyCursor = legacyFirst.at(-1).job_id

test('new Studio accepts the rolled-back API page and uses its original UUID cursor', async () => {
  const calls = []
  const api = createVideoApi({ tokenProvider: async () => 'fixture',
    fetcher: async (url, init) => {
      calls.push(url)
      assert.equal(init.method, 'GET')
      return url === jobsPath + '?history=recent'
        ? reply({ jobs: legacyFirst, next_after: legacyCursor })
        : reply({ jobs: [undated], next_after: null })
    },
  })
  assert.deepEqual(await api.recentMyJobs(project), { jobs: legacyFirst, next_after: legacyCursor })
  assert.deepEqual(await api.myJobs(project, undefined, legacyCursor), { jobs: [undated], next_after: null })
  assert.deepEqual(calls, [jobsPath + '?history=recent', jobsPath + '?after=' + legacyCursor])
})

test('old gateway query refusal permits exactly one authenticated first-page legacy read', async () => {
  const calls = []
  let tokenRequests = 0
  const api = createVideoApi({ tokenProvider: async (interactive) => {
    assert.equal(interactive, false)
    tokenRequests++
    return 'fixture'
  }, fetcher: async (url, init) => {
    calls.push(url)
    assert.equal(init.method, 'GET')
    assert.equal(new Headers(init.headers).get('Authorization'), 'Bearer fixture')
    return url === jobsPath ? reply({ jobs: [undated], next_after: null }) : reply({ detail: 'Bad request.' }, 400)
  } })
  assert.deepEqual(await api.recentMyJobs(project), { jobs: [undated], next_after: null })
  assert.equal(tokenRequests, 2)
  assert.deepEqual(calls, [jobsPath + '?history=recent', jobsPath])
})

test('history compatibility never retries sign-in, denied, missing, or unavailable responses', async () => {
  for (const status of [401, 403, 404, 503]) {
    const calls = []
    const api = createVideoApi({ tokenProvider: async () => 'fixture',
      fetcher: async url => { calls.push(url); return reply({}, status) } })
    await assert.rejects(api.recentMyJobs(project), { status })
    assert.deepEqual(calls, [jobsPath + '?history=recent'])
  }
})

test('the fallback preserves the old gateway’s project denial', async () => {
  const calls = []
  const api = createVideoApi({ tokenProvider: async () => 'fixture',
    fetcher: async url => {
      calls.push(url)
      return url === jobsPath ? reply({}, 403) : reply({}, 400)
    },
  })
  await assert.rejects(api.recentMyJobs(project), { status: 403 })
  assert.deepEqual(calls, [jobsPath + '?history=recent', jobsPath])
})

test('aborted history never starts a fallback read', async () => {
  const controller = new AbortController()
  const calls = []
  const api = createVideoApi({ tokenProvider: async () => 'fixture',
    fetcher: async url => {
      calls.push(url)
      controller.abort()
      return reply({}, 400)
    },
  })
  await assert.rejects(api.recentMyJobs(project, controller.signal), { name: 'AbortError' })
  assert.deepEqual(calls, [jobsPath + '?history=recent'])
})

test('history compatibility never mixes a modern continuation with an old page', async () => {
  for (const response of [
    () => reply({ detail: 'Bad request.' }, 400),
    () => reply({ jobs: [undated], next_after: null }),
  ]) {
    const calls = []
    const api = createVideoApi({ tokenProvider: async () => 'fixture',
      fetcher: async url => { calls.push(url); return response() } })
    await assert.rejects(api.recentMyJobs(project, undefined, null, 'opaque-cursor'), VideoApiError)
    assert.deepEqual(calls, [jobsPath + '?history=recent&resume=opaque-cursor'])
  }
})

test('legacy fallback preserves the old page validation', async () => {
  for (const body of [
    { jobs: [{ ...undated, status: 'draft' }], next_after: null },
    { jobs: [undated], next_after: legacyCursor },
    { jobs: [undated], next_after: null, next_scan: {} },
  ]) {
    const api = createVideoApi({ tokenProvider: async () => 'fixture',
      fetcher: async () => reply(body) })
    await assert.rejects(api.recentMyJobs(project), { status: 502 })
  }
})
