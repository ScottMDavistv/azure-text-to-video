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
