import test from 'node:test'
import assert from 'node:assert/strict'
import { createVideoApi, validateProjectId, validateJob, VideoApiError } from '../src/secureJourney.mjs'

const PROJECT = 'c7e6a845-cb0c-468c-9a18-1e9df0b20545'
const JOB = '14588b13-6c3b-4dd0-8e8b-0d22d3e26f2c'
const sample = { job_id: JOB, prompt: 'Morning light', status: 'created', created_at: '2026-11-16T00:00:00Z' }

test('My Jobs reads one project with no mutation or prompt metadata', async () => {
  const calls = []
  const row = { job_id: JOB, status: 'completed', created_at: sample.created_at }
  const api = createVideoApi({ tokenProvider: async () => 'fixture', fetcher: createFetch([
    { json: { jobs: [{ ...row, prompt: 'do not display', url: 'https://private.invalid' }], next_after: null } },
    { json: { jobs: [], next_after: null } },
  ], calls) })
  assert.deepEqual(await api.myJobs(PROJECT), { jobs: [row], next_after: null })
  assert.deepEqual(await api.myJobs(PROJECT, undefined, JOB), { jobs: [], next_after: null })
  assert.equal(calls[0].url, '/projects/' + PROJECT + '/jobs')
  assert.equal(calls[1].url, calls[0].url + '?after=' + JOB)
  assert.ok(calls.every(x => x.init.method === 'GET' && x.init.body === undefined && x.init.cache === 'no-store'))
})

test('My Jobs refuses malformed entries, repeated IDs and invalid cursor', async () => {
  const row = { job_id: JOB, status: 'completed', created_at: null }
  for (const payload of [
    { jobs: [{ ...row, status: 'draft' }], next_after: null },
    { jobs: [row, row], next_after: null },
    { jobs: [row], next_after: JOB },
    { jobs: [{ ...row, created_at: 'not a date' }], next_after: null },
  ]) {
    const api = createVideoApi({ tokenProvider: async () => 'fixture', fetcher: createFetch([{ json: payload }], []) })
    await assert.rejects(api.myJobs(PROJECT), VideoApiError)
  }
})

test('Admin list projects job metadata without accepting prompts or media URLs', async () => {
  const calls = [], interactive = []
  const row = { job_id: JOB, status: 'draft', created_at: null, owner_id: JOB,
    duration_s: 5, estimated_cents: 50, actual_cents: null }
  const api = createVideoApi({ tokenProvider: async value => { interactive.push(value); return 'fixture' }, fetcher: createFetch([
    { json: { admin: true, project_read: true, downloads_enabled: true, project_name: 'Fixture project' } },
    { json: { jobs: [{ ...row, prompt: 'not in list', videoUrl: 'https://private.invalid' }], next_after: null } },
    { json: { ...row, prompt: 'only in opened job' } },
  ], calls) })
  assert.deepEqual(await api.adminAccess(PROJECT), { downloads_enabled: true, project_name: 'Fixture project' })
  assert.deepEqual(await api.adminJobs(PROJECT), { jobs: [row], next_after: null })
  assert.equal((await api.adminJob(PROJECT, JOB)).prompt, 'only in opened job')
  assert.deepEqual(interactive, [false, false, false])
  assert.ok(calls.every(call => call.init.method === 'GET' && call.url.includes('/studio-admin/')))
})

test('Admin preview and download call separate audited media routes', async () => {
  for (const action of ['preview', 'download']) {
    const calls = []
    const blob = new Blob(['fake mp4'], { type: 'video/mp4' })
    const api = createVideoApi({ tokenProvider: async () => 'fixture', fetcher: createFetch([
      { json: { job_id: JOB, status: 'completed', available: true, content_type: 'video/mp4',
        size_bytes: blob.size, url: 'https://private.invalid' } },
      { blob },
    ], calls) })
    assert.equal(await (await api.adminVideo(PROJECT, JOB, action)).text(), 'fake mp4')
    assert.deepEqual(calls.map(call => call.url), ['/projects/' + PROJECT + '/studio-admin/jobs/' + JOB + '/media',
      '/projects/' + PROJECT + '/studio-admin/jobs/' + JOB + '/media/' + action])
  }
})

test('Admin retrieves verified media while processing but refuses other incomplete states', async () => {
  const blob = new Blob(['private fixture'], { type: 'video/mp4' })
  for (const status of ['processing', 'draft', 'failed']) {
    const calls = []
    const api = createVideoApi({ tokenProvider: async () => 'fixture', fetcher: createFetch([
      { json: { job_id: JOB, status, available: true, content_type: 'video/mp4', size_bytes: blob.size } },
      { blob },
    ], calls) })
    if (status === 'processing') {
      assert.equal(await (await api.adminVideo(PROJECT, JOB, 'preview')).text(), 'private fixture')
      assert.equal(calls.length, 2)
    } else {
      await assert.rejects(api.adminVideo(PROJECT, JOB, 'preview'), VideoApiError)
      assert.equal(calls.length, 1)
    }
  }
})

test('Admin reads redacted evidence and explicitly queues only one bound settlement request', async () => {
  const calls = []
  const timeline = { job_id: JOB, request_id: PROJECT, artifact_verified_at: sample.created_at,
    reserved_cents: 50, actual_cents: null, ledger: 'not_written', billing_check: 'finished',
    admin_check: 'not_requested', can_verify_and_settle: true }
  const api = createVideoApi({ tokenProvider: async () => 'fixture', fetcher: createFetch([
    { json: { ...timeline, raw_payload: 'internal', signed_url: 'omit' } },
    { json: { job_id: JOB, status: 'queued' } },
  ], calls) })
  assert.deepEqual(await api.adminSettlement(PROJECT, JOB), timeline)
  assert.equal(calls.length, 1)
  assert.equal(calls[0].init.method, 'GET')
  await api.requestAdminSettlement(PROJECT, JOB, timeline.request_id)
  assert.deepEqual(calls.map(c => c.url), Array(2).fill('/projects/' + PROJECT + '/studio-admin/jobs/' + JOB + '/settlement'))
  assert.equal(calls[1].init.method, 'POST')
  assert.deepEqual(JSON.parse(calls[1].init.body), { request_id: PROJECT })
})

test('Admin displays expired evidence only, never a settlement action', async () => {
  const timeline = { job_id: JOB, request_id: PROJECT, artifact_verified_at: sample.created_at,
    reserved_cents: 50, actual_cents: null, ledger: 'not_written', billing_check: 'finished',
    admin_check: 'expired', can_verify_and_settle: false }
  const calls = []
  const api = createVideoApi({ tokenProvider: async () => 'fixture', fetcher: createFetch([
    { json: { ...timeline, raw_payload: 'omit' } },
    { json: { ...timeline, can_verify_and_settle: true } },
  ], calls) })
  assert.deepEqual(await api.adminSettlement(PROJECT, JOB), timeline)
  await assert.rejects(api.adminSettlement(PROJECT, JOB), VideoApiError)
  assert.deepEqual(calls.map(call => call.init.method), ['GET', 'GET'])
})

test('Admin refuses a misleading verify affordance or contradictory ledger result', async () => {
  const timeline = { job_id: JOB, request_id: PROJECT, artifact_verified_at: null, reserved_cents: 50,
    actual_cents: null, ledger: 'uncertain', billing_check: 'finished',
    admin_check: 'not_requested', can_verify_and_settle: false }
  for (const row of [
    { ...timeline, can_verify_and_settle: true },
    { ...timeline, ledger: 'committed' },
    { ...timeline, ledger: 'committed', actual_cents: 51 },
    { ...timeline, artifact_verified_at: 'unparseable' },
  ]) {
    const api = createVideoApi({ tokenProvider: async () => 'fixture', fetcher: createFetch([{ json: row }], []) })
    await assert.rejects(api.adminSettlement(PROJECT, JOB), VideoApiError)
  }
})

function createFetch(steps, calls) {
  return async (url, init) => {
    calls.push({ url, init })
    const next = steps.shift()
    return {
      ok: next.ok !== false,
      status: next.status ?? 200,
      headers: { get: name => name === 'content-type' ? (next.contentType ?? 'video/mp4') : name === 'content-length' ? (next.contentLength ?? (next.blob ? String(next.blob.size) : null)) : null },
      json: async () => next.json,
      blob: async () => next.blob,
      body: next.blob?.stream(),
    }
  }
}

test('rejects invalid project/job identifiers and untrusted responses', () => {
  assert.equal(validateProjectId(PROJECT), PROJECT)
  for (const value of ('../jobs', 'abc', '', 'javascript:alert(1)')) {
    assert.throws(() => validateProjectId(value), VideoApiError)
  }
  assert.throws(() => validateJob({ status: 'completed', job_id: '../foo' }), VideoApiError)
})

test('rejects insecure API origins and embedded credentials', () => {
  const tokenProvider = async () => 'private-token'
  for (const origin of ['http://evil.example', 'https://user:pass@api.example',
    'https://api.example/redirect', 'javascript:alert(1)']) {
    assert.throws(() => createVideoApi({ baseUrl: origin, tokenProvider }))
  }
})

test('submits, queues and polls only with scoped bearer token', async () => {
  const calls = []
  const steps = [
    { json: { ...sample, status: 'draft', profile: 'synthetic-300s', duration_s: 300, estimated_cents: 0, prompt_sha256: 'b'.repeat(64), draft_version: 1 } },
    { json: { job_id: JOB, status: 'queued', dispatched: true } },
    { json: { ...sample, status: 'processing' } },
  ]
  const api = createVideoApi({ tokenProvider: async () => 'scoped-access', fetcher: createFetch(steps, calls) })
  assert.equal((await api.submit(PROJECT, 'Morning light')).job_id, JOB)
  assert.equal((await api.queue(PROJECT, JOB)).status, 'queued')
  assert.equal((await api.status(PROJECT, JOB)).status, 'processing')
  assert.ok(calls.every(x => x.init.headers.Authorization === 'Bearer scoped-access'))
  assert.ok(calls.every(x => x.init.redirect === 'error' && x.init.credentials === 'omit'))
  assert.equal(calls[0].init.body, JSON.stringify({ prompt: 'Morning light' }))
  assert.ok(calls.every(x => x.url.startsWith('/projects/' + PROJECT + '/jobs')))
})

test('never calls network without an Entra API token', async () => {
  let invoked = false
  const api = createVideoApi({
    tokenProvider: async () => '',
    fetcher: async () => { invoked = true; throw new Error('network should not be called') },
  })
  await assert.rejects(api.submit(PROJECT, 'Morning light'), { status: 401 })
  assert.equal(invoked, false)
})

test('local paid Studio sends only the exact prompt and single-clip draft profile', async () => {
  const calls = []
  const profile = 'wan26-single-5s-720p-v1'
  const draft = { ...sample, status: 'draft', profile, duration_s: 5, estimated_cents: 50,
    prompt_sha256: 'b'.repeat(64), draft_version: 1 }
  const api = createVideoApi({ studioOneClip: true, tokenProvider: async () => 'fixture',
    fetcher: createFetch([{ json: draft }, { json: { ...draft, estimated_cents: 0 } }], calls) })
  assert.equal((await api.submit(PROJECT, sample.prompt, undefined, JOB)).status, 'draft')
  assert.deepEqual(JSON.parse(calls[0].init.body), { prompt: sample.prompt, profile,
    duration_s: 5, operation_id: JOB })
  await assert.rejects(api.submit(PROJECT, sample.prompt, undefined, JOB), { outcomeUnknown: true })
  assert.ok(calls.every(call => call.url.endsWith('/jobs')))
})

test('blocks unavailable backend rather than pretending completion', async () => {
  const api = createVideoApi({
    tokenProvider: async () => 'signed-token',
    fetcher: createFetch([{ ok: false, status: 503 }], []),
  })
  await assert.rejects(api.submit(PROJECT, 'Morning light'), { status: 503 })
})

test('requires metadata endpoint be same authorized project/job', async () => {
  const calls = []
  const metadata = { job_id: JOB, available: true, status: 'completed', content_type: 'video/mp4',
    size_bytes: 1200, download_endpoint: '/projects/' + PROJECT + '/jobs/' + JOB + '/video' }
  const api = createVideoApi({ tokenProvider: async () => 'signed-token',
    fetcher: createFetch([{ json: metadata }], calls) })
  assert.equal((await api.metadata(PROJECT, JOB)).available, true)
  const wrong = createVideoApi({ tokenProvider: async () => 'signed-token',
    fetcher: createFetch([{ json: { ...metadata, download_endpoint: 'https://evil.example/mp4' } }], []) })
  await assert.rejects(wrong.metadata(PROJECT, JOB), { status: 502 })
})

test('video retrieved with authorization is verified MP4 with bounded size', async () => {
  const metadata = { job_id: JOB, available: true, status: 'completed', content_type: 'video/mp4', size_bytes: 3,
    download_endpoint: '/projects/' + PROJECT + '/jobs/' + JOB + '/video' }
  const calls = []
  const api = createVideoApi({ tokenProvider: async () => 'signed-token',
    fetcher: createFetch([{ json: metadata },
      { contentType: 'video/mp4', blob: new Blob(['mp4'], { type: 'video/mp4' }) }], calls) })
  const blob = await api.download(PROJECT, JOB)
  assert.equal(blob.size, 3)
  assert.equal(calls[1].init.headers.Authorization, 'Bearer signed-token')
  assert.equal(calls[1].init.redirect, 'error')
})

test('rejects HTML video response and excessive blob', async () => {
  const metadata = { job_id: JOB, available: true, status: 'completed', content_type: 'video/mp4', size_bytes: 3,
    download_endpoint: '/projects/' + PROJECT + '/jobs/' + JOB + '/video' }
  const api = createVideoApi({ tokenProvider: async () => 'signed-token',
    fetcher: createFetch([{ json: metadata },
      { contentType: 'text/html', blob: new Blob(['bad']) }], []) })
  await assert.rejects(api.download(PROJECT, JOB), { status: 502 })
})

test('project MP4 blocks corrupted or mismatched content length', async () => {
  const metadata = { job_id: JOB, status: 'completed', available: true,
    content_type: 'video/mp4', size_bytes: 3,
    download_endpoint: '/projects/' + PROJECT + '/jobs/' + JOB + '/video' }
  for (const bad of [
    { size: 4, claimed: '3' },
    { size: 3, claimed: '4' },
    { size: 3, claimed: 'garbage' },
  ]) {
    const fetcher = async (_url, _options) => {
      if (!fetcher.second) { fetcher.second = true; return {
        ok: true, json: async () => metadata,
      } }
      return { ok: true, headers: { get: name => name === 'content-type'
        ? 'video/mp4' : name === 'content-length' ? bad.claimed : null },
        blob: async () => new Blob(['x'.repeat(bad.size)], { type: 'video/mp4' }) }
    }
    const api = createVideoApi({ tokenProvider: async () => 'signed', fetcher })
    await assert.rejects(api.download(PROJECT, JOB), { status: 502 })
  }
})
test('rejects video metadata when job is not completed', async () => {
  const metadata = { job_id: JOB, status: 'processing', available: true,
    content_type: 'video/mp4', size_bytes: 3,
    download_endpoint: '/projects/' + PROJECT + '/jobs/' + JOB + '/video' }
  const api = createVideoApi({ tokenProvider: async () => 'signed',
    fetcher: createFetch([{json: metadata}], []) })
  await assert.rejects(api.metadata(PROJECT, JOB), { status: 502 })
})

test('rejects malicious declared MP4 size before buffering response', async () => {
  const metadata = { job_id: JOB, status: 'completed', available: true,
    content_type: 'video/mp4', size_bytes: 3,
    download_endpoint: '/projects/' + PROJECT + '/jobs/' + JOB + '/video' }
  let blobRead = false
  let count = 0
  const fetcher = async () => {
    count += 1
    if (count === 1) return { ok: true, json: async () => metadata }
    return {
      ok: true,
      headers: { get: name => name === 'content-type' ? 'video/mp4'
        : name === 'content-length' ? '104857601' : null },
      blob: async () => { blobRead = true; throw new Error('body should not be buffered') },
    }
  }
  const api = createVideoApi({ tokenProvider: async () => 'signed', fetcher })
  await assert.rejects(api.download(PROJECT, JOB), { status: 502 })
  assert.equal(blobRead, false)
})

test('rejects missing MP4 length before buffering', async () => {
  const metadata = { job_id: JOB, status: 'completed', available: true,
    content_type: 'video/mp4', size_bytes: 3,
    download_endpoint: '/projects/' + PROJECT + '/jobs/' + JOB + '/video' }
  let attempts = 0
  let buffered = false
  const fetcher = async () => {
    if (++attempts === 1) return { ok: true, json: async () => metadata }
    return {
      ok: true,
      headers: { get: name => name === 'content-type' ? 'video/mp4' : null },
      blob: async () => { buffered = true; return new Blob(['mp4']) },
    }
  }
  const api = createVideoApi({ tokenProvider: async () => 'signed', fetcher })
  await assert.rejects(api.download(PROJECT, JOB), { status: 502 })
  assert.equal(buffered, false)
})


test('aborted operation never sends a request after token acquisition', async () => {
  const controller = new AbortController()
  let network = false
  const api = createVideoApi({
    tokenProvider: async () => {
      controller.abort()
      return 'signed-token'
    },
    fetcher: async () => { network = true; throw new Error('unexpected fetch') },
  })
  await assert.rejects(api.submit(PROJECT, 'Morning', controller.signal),
    { name: 'AbortError' })
  assert.equal(network, false)
})

test('cancellation signal is passed into queue and metadata/download requests', async () => {
  const controller = new AbortController()
  const calls = []
  const metadata = {
    job_id: JOB, available: true, status: 'completed', content_type: 'video/mp4',
    size_bytes: 3, download_endpoint: '/projects/' + PROJECT + '/jobs/' + JOB + '/video',
  }
  const api = createVideoApi({
    tokenProvider: async () => 'signed-token',
    fetcher: createFetch([
      { json: { job_id: JOB, status: 'queued', dispatched: true } },
      { json: metadata },
      { blob: new Blob(['mp4'], { type: 'video/mp4' }) },
    ], calls),
  })
  await api.queue(PROJECT, JOB, controller.signal)
  await api.download(PROJECT, JOB, controller.signal)
  assert.equal(calls.length, 3)
  assert.ok(calls.every(call => call.init.signal instanceof AbortSignal && !call.init.signal.aborted))
})

for (const phase of ['token', 'fetch', 'json', 'blob']) {
  test(`deadline covers stalled ${phase} without retry or leaking errors`, async () => {
    const never = () => new Promise(() => {})
    let calls = 0
    let signal
    const metadata = { job_id: JOB, status: 'completed', available: true,
      content_type: 'video/mp4', size_bytes: 3,
      download_endpoint: `/projects/${PROJECT}/jobs/${JOB}/video` }
    const api = createVideoApi({ requestTimeoutMs: 10,
      tokenProvider: phase === 'token' ? never : async () => 'synthetic',
      fetcher: async (_url, options) => {
        calls++; signal = options.signal
        if (phase === 'fetch') return never()
        return { ok: true,
          json: phase === 'json' ? never : async () => metadata,
          headers: { get: name => name === 'content-type' ? 'video/mp4' : '3' },
          blob: never, body: new ReadableStream({ pull: never }) }
      } })
    await assert.rejects(phase === 'blob' ? api.download(PROJECT, JOB) : api.submit(PROJECT, 'Test'),
      error => error instanceof VideoApiError && /outcome (?:may be )?unknown/i.test(error.message))
    assert.equal(calls, phase === 'token' ? 0 : phase === 'blob' ? 2 : 1)
    if (signal) assert.equal(signal.aborted, true)
  })
}

test('expired token acquisition cannot later send a mutation', async () => {
  let finish
  let calls = 0
  const api = createVideoApi({ requestTimeoutMs: 10,
    tokenProvider: () => new Promise(resolve => { finish = resolve }),
    fetcher: async () => { calls++; throw new Error('unexpected request') } })
  await assert.rejects(api.submit(PROJECT, 'Test'), VideoApiError)
  finish('synthetic')
  await new Promise(resolve => setTimeout(resolve, 0))
  assert.equal(calls, 0)
})

test('explicit cancellation settles a stalled token request', async () => {
  const controller = new AbortController()
  const api = createVideoApi({ tokenProvider: () => new Promise(() => {}) })
  const result = api.status(PROJECT, JOB, controller.signal)
  controller.abort()
  await assert.rejects(result, { name: 'AbortError' })
})

test('request deadline cannot be disabled or made unbounded', () => {
  for (const requestTimeoutMs of [0, -1, Infinity, NaN, 120001, '100', null]) {
    assert.throws(() => createVideoApi({ tokenProvider: async () => 'synthetic', requestTimeoutMs }))
  }
})


test('status cannot switch the session to a different otherwise valid job', async () => {
  const api = createVideoApi({ tokenProvider: async () => 'synthetic',
    fetcher: createFetch([{ json: { ...sample, job_id: PROJECT, status: 'completed' } }], []) })
  await assert.rejects(api.status(PROJECT, JOB), { status: 502 })
})

test('canonical requested job identity is retained by status', async () => {
  const api = createVideoApi({ tokenProvider: async () => 'synthetic',
    fetcher: createFetch([{ json: sample }], []) })
  assert.equal((await api.status(PROJECT, JOB.toUpperCase())).job_id, JOB)
})


for (const [name, parts] of [['oversized', ['abc', 'secret-overflow']], ['truncated', ['ab']]]) {
  test(`stream rejects ${name} MP4 before constructing the result`, async () => {
    let cancelled = false
    let count = 0
    const body = new ReadableStream({
      pull(controller) {
        if (count < parts.length) controller.enqueue(new TextEncoder().encode(parts[count++]))
        else controller.close()
      }, cancel() { cancelled = true },
    }, { highWaterMark: 0 })
    const metadata = { job_id: JOB, status: 'completed', available: true,
      content_type: 'video/mp4', size_bytes: 3,
      download_endpoint: `/projects/${PROJECT}/jobs/${JOB}/video` }
    let requests = 0
    const api = createVideoApi({ tokenProvider: async () => 'synthetic', fetcher: async () => {
      if (++requests === 1) return { ok: true, json: async () => metadata }
      return { ok: true, headers: new Headers({ 'Content-Type': 'video/mp4', 'Content-Length': '3' }), body }
    } })
    await assert.rejects(api.download(PROJECT, JOB), { status: 502 })
    assert.equal(requests, 2)
    if (name === 'oversized') assert.equal(cancelled, true)
  })
}


test('owner can observe a cancelled job returned by the authenticated status route', async () => {
  const cancelled = { ...sample, status: 'cancelled' }
  assert.equal(validateJob(cancelled).status, 'cancelled')
  const api = createVideoApi({ tokenProvider: async () => 'synthetic',
    fetcher: createFetch([{json: cancelled}], []) })
  assert.equal((await api.status(PROJECT, JOB)).status, 'cancelled')
})


test('committed creation with lost response is marked uncertain and never retried', async () => {
  const durableRows = new Map()
  const calls = []
  const api = createVideoApi({ requestTimeoutMs: 10, tokenProvider: async () => 'synthetic',
    fetcher: async (url, options) => {
      calls.push(url)
      // Commit the synthetic row BEFORE withholding the response.
      durableRows.set(JOB, {project: PROJECT, prompt: JSON.parse(options.body).prompt})
      return new Promise(() => {})
    } })
  await assert.rejects(api.submit(PROJECT, '  Preserved prompt  '), error =>
    error.outcomeUnknown === true && /authorized operator/.test(error.message))
  assert.equal(durableRows.size, 1)
  // R4 A21/A22: the exact text is sent; nothing is trimmed.
  assert.deepEqual(durableRows.get(JOB), {project:PROJECT, prompt:'  Preserved prompt  '})
  assert.deepEqual(calls, [`/projects/${PROJECT}/jobs`])
})

test('malformed create response and unavailable server preserve uncertainty without private details', async () => {
  for (const response of [{ok:true,json:async()=>({})}, {ok:false,status:503}]) {
    const api = createVideoApi({ tokenProvider: async () => 'synthetic', fetcher: async () => response })
    await assert.rejects(api.submit(PROJECT, 'Test'), error => error.outcomeUnknown === true)
  }
  const api = createVideoApi({ tokenProvider: async () => 'synthetic',
    fetcher: async () => { throw new Error('private diagnostic sentinel') } })
  await assert.rejects(api.submit(PROJECT, 'Test'), error =>
    error.outcomeUnknown === true && !error.message.includes('sentinel'))
})

test('pre-dispatch timeout and explicit refusal do not mark a committed outcome', async () => {
  const before = createVideoApi({ requestTimeoutMs:10, tokenProvider: () => new Promise(() => {}) })
  await assert.rejects(before.submit(PROJECT, 'Test'), error => error.outcomeUnknown !== true)
  for (const status of [400,401,403,404,405,413,422]) {
    const api = createVideoApi({ tokenProvider:async ()=>'synthetic', fetcher:async()=>({ok:false,status}) })
    await assert.rejects(api.submit(PROJECT, 'Test'), error => error.status === status && error.outcomeUnknown !== true)
  }
})

test('explicit same-operation replay recovers a committed job with one row and no queue', async () => {
  const rows = new Map()
  const calls = []
  const operation = '44d9a967-223e-4bb9-ac60-8d5a37563b19'
  const api = createVideoApi({ requestTimeoutMs:10, tokenProvider:async()=> 'synthetic',
    fetcher:async (url,options)=>{
      calls.push({url,body:JSON.parse(options.body)})
      const body=JSON.parse(options.body)
      if (rows.has(body.operation_id)) return {ok:true,json:async()=>rows.get(body.operation_id)}
      rows.set(body.operation_id,{...sample,prompt:body.prompt})
      return new Promise(()=>{}) // durable-equivalent commit precedes response loss
    } })
  await assert.rejects(api.submit(PROJECT,'Immutable original',undefined,operation), error=>error.outcomeUnknown===true)
  assert.equal(calls.length,1)
  const recovered=await api.submit(PROJECT,'Immutable original',undefined,operation,{ recovery: true })
  assert.equal(recovered.job_id,JOB)
  assert.equal(rows.size,1)
  assert.deepEqual(calls,[0,1].map(()=>({url:`/projects/${PROJECT}/jobs`,body:{prompt:'Immutable original',operation_id:operation}})))
})

test('optional operation rejects invalid ID before dispatch and mismatched response prompt', async () => {
  let calls=0
  const api=createVideoApi({tokenProvider:async()=>'synthetic',fetcher:async()=>{
    calls++;return {ok:true,json:async()=>sample}
  }})
  await assert.rejects(api.submit(PROJECT,'Test',undefined,'bad'),VideoApiError)
  assert.equal(calls,0)
  await assert.rejects(api.submit(PROJECT,'Different',undefined,PROJECT),error=>error.outcomeUnknown===true)
  assert.equal(calls,1)
})

// --- R4 A21/A22: drafts, exact prompts, confirmation --------------------------
import { validateDraft } from '../src/secureJourney.mjs'
const DIGEST = 'a'.repeat(64)
const draftJob = { job_id: JOB, prompt: '  Morning light ', status: 'draft', created_at: '2026-12-01T00:00:00Z',
  profile: 'synthetic-300s', duration_s: 300, estimated_cents: 0, prompt_sha256: DIGEST, draft_version: 1 }

test('submit sends the exact prompt and accepts a draft', async () => {
  const calls = []
  const api = createVideoApi({ tokenProvider: async () => 't', fetcher: createFetch([{ json: draftJob }], calls) })
  const job = await api.submit(PROJECT, '  Morning light ', new AbortController().signal)
  assert.equal(JSON.parse(calls[0].init.body).prompt, '  Morning light ')
  assert.equal(job.status, 'draft')
})

test('submit refuses a server response that changed the prompt', async () => {
  const api = createVideoApi({ tokenProvider: async () => 't',
    fetcher: createFetch([{ json: { ...draftJob, prompt: 'Morning light' } }], []) })
  await assert.rejects(api.submit(PROJECT, '  Morning light ', new AbortController().signal), VideoApiError)
})

test('confirm sends exactly the reviewed values and never queues', async () => {
  const calls = []
  const api = createVideoApi({ tokenProvider: async () => 't',
    fetcher: createFetch([{ json: { ...draftJob, status: 'created' } }], calls) })
  const job = await api.confirm(PROJECT, draftJob, new AbortController().signal)
  assert.equal(job.status, 'created')
  assert.equal(calls.length, 1)
  assert.match(calls[0].url, /\/confirm$/)
  assert.deepEqual(JSON.parse(calls[0].init.body),
    { prompt_sha256: DIGEST, profile: 'synthetic-300s', duration_s: 300, estimated_cents: 0, draft_version: 1 })
})

test('confirm refuses a non-draft or malformed draft before any request', async () => {
  const calls = []
  const api = createVideoApi({ tokenProvider: async () => 't', fetcher: createFetch([], calls) })
  await assert.rejects(api.confirm(PROJECT, { ...draftJob, status: 'created' }), VideoApiError)
  await assert.rejects(api.confirm(PROJECT, { ...draftJob, prompt_sha256: 'x' }), VideoApiError)
  assert.equal(calls.length, 0)
  assert.throws(() => validateDraft({ ...draftJob, estimated_cents: -1 }), VideoApiError)
})

test('reviseDraft resends profile and duration with the expected digest', async () => {
  const calls = []
  const api = createVideoApi({ tokenProvider: async () => 't',
    fetcher: createFetch([{ json: { ...draftJob, prompt: 'Morning lights', draft_version: 2 } }], calls) })
  const job = await api.reviseDraft(PROJECT, draftJob, 'Morning lights', new AbortController().signal)
  assert.equal(job.prompt, 'Morning lights')
  assert.equal(calls[0].init.method, 'PUT')
  assert.deepEqual(JSON.parse(calls[0].init.body), { prompt: 'Morning lights', profile: 'synthetic-300s',
    duration_s: 300, expected_draft_version: 1 })
})

test('reviseDraft refuses a response that changed profile or duration', async () => {
  const api = createVideoApi({ tokenProvider: async () => 't',
    fetcher: createFetch([{ json: { ...draftJob, prompt: 'x y', duration_s: 5, profile: 'wan26-single-5s-720p-v1', draft_version: 2 } }], []) })
  await assert.rejects(api.reviseDraft(PROJECT, draftJob, 'x y'), VideoApiError)
})


test('a fresh create must return a draft; only an explicit recovery may return a confirmed job', async () => {
  const created = { ...draftJob, status: 'created' }
  const api = createVideoApi({ tokenProvider: async () => 't', fetcher: createFetch([{ json: created }, { json: created }], []) })
  await assert.rejects(api.submit(PROJECT, '  Morning light ', new AbortController().signal), VideoApiError)
  const recovered = await api.submit(PROJECT, '  Morning light ', new AbortController().signal, JOB, { recovery: true })
  assert.equal(recovered.status, 'created')
})


// --- ChatGPT verdict M5 (composer): versioned drafts -------------------------
test('reviseDraft requires the server to advance the draft version by exactly one', async () => {
  for (const version of [1, 3]) {
    const api = createVideoApi({ tokenProvider: async () => 't',
      fetcher: createFetch([{ json: { ...draftJob, prompt: 'Morning lights', draft_version: version } }], []) })
    await assert.rejects(api.reviseDraft(PROJECT, draftJob, 'Morning lights'), VideoApiError)
  }
})

test('a draft without a version is not a valid draft', () => {
  const { draft_version, ...unversioned } = draftJob
  assert.throws(() => validateDraft(unversioned), VideoApiError)
  assert.throws(() => validateDraft({ ...draftJob, draft_version: 0 }), VideoApiError)
})

test('confirm refuses a response for a different draft version or plan', async () => {
  for (const change of [{ draft_version: 2 }, { duration_s: 5 }, { estimated_cents: 1 }]) {
    const api = createVideoApi({ tokenProvider: async () => 't',
      fetcher: createFetch([{ json: { ...draftJob, status: 'created', ...change } }], []) })
    await assert.rejects(api.confirm(PROJECT, draftJob), VideoApiError)
  }
})

test('recovery accepts a draft revised since creation, a fresh create never does', async () => {
  const revised = { ...draftJob, prompt: 'Revised elsewhere', draft_version: 2 }
  const api = createVideoApi({ tokenProvider: async () => 't', fetcher: createFetch([{ json: revised }, { json: revised }], []) })
  await assert.rejects(api.submit(PROJECT, '  Morning light ', new AbortController().signal), VideoApiError)
  const recovered = await api.submit(PROJECT, '  Morning light ', new AbortController().signal, JOB, { recovery: true })
  assert.equal(recovered.prompt, 'Revised elsewhere')
  const unrevised = createVideoApi({ tokenProvider: async () => 't',
    fetcher: createFetch([{ json: { ...draftJob, prompt: 'Different', draft_version: 1 } }], []) })
  await assert.rejects(unrevised.submit(PROJECT, '  Morning light ', new AbortController().signal, JOB, { recovery: true }), VideoApiError)
})

// --- Scott 2026-12-02: the same prompt within 60 s is asked first -------------
test('a duplicate-prompt answer is a definite refusal with the earlier job, not an unknown outcome', async () => {
  const api = createVideoApi({ tokenProvider: async () => 't', fetcher: createFetch([{ ok: false, status: 409,
    json: { detail: { code: 'duplicate_recent_prompt', job_id: JOB, seconds_ago: 23, window_seconds: 60, message: 'x' } } }], []) })
  await assert.rejects(api.submit(PROJECT, 'Same prompt', new AbortController().signal, PROJECT), error =>
    error.status === 409 && error.duplicate?.job_id === JOB && error.duplicate.seconds_ago === 23 && !error.outcomeUnknown)
})

test('a malformed 409 is not treated as a duplicate', async () => {
  const api = createVideoApi({ tokenProvider: async () => 't', fetcher: createFetch([{ ok: false, status: 409,
    json: { detail: { code: 'duplicate_recent_prompt', job_id: 'not-a-uuid', seconds_ago: 1 } } }], []) })
  await assert.rejects(api.submit(PROJECT, 'Same prompt', new AbortController().signal, PROJECT), error =>
    error.duplicate === undefined)
})

test('confirmDuplicate sends the explicit flag only when asked', async () => {
  const calls = []
  const api = createVideoApi({ tokenProvider: async () => 't', fetcher: createFetch([{ json: draftJob }, { json: draftJob }], calls) })
  await api.submit(PROJECT, '  Morning light ', new AbortController().signal)
  await api.submit(PROJECT, '  Morning light ', new AbortController().signal, undefined, { confirmDuplicate: true })
  assert.equal('confirm_duplicate' in JSON.parse(calls[0].init.body), false)
  assert.equal(JSON.parse(calls[1].init.body).confirm_duplicate, true)
})

// --- ChatGPT R4-03 / R4-16 ------------------------------------------------------
test('contention is a typed, definite refusal that is safe to retry', async () => {
  const api = createVideoApi({ tokenProvider: async () => 't', fetcher: createFetch([{ ok: false, status: 409,
    json: { detail: { code: 'duplicate_check_contention', message: 'x' } } }], []) })
  await assert.rejects(api.submit(PROJECT, 'Same prompt', new AbortController().signal, PROJECT), error =>
    error.status === 409 && error.contention === true && !error.outcomeUnknown)
})

test('only a 60-second duplicate answer is accepted', async () => {
  for (const detail of [
    { code: 'duplicate_recent_prompt', job_id: JOB, seconds_ago: 60, window_seconds: 60 },
    { code: 'duplicate_recent_prompt', job_id: JOB, seconds_ago: 5, window_seconds: 3600 },
    { code: 'duplicate_recent_prompt', job_id: JOB, seconds_ago: 5 },
  ]) {
    const api = createVideoApi({ tokenProvider: async () => 't', fetcher: createFetch([{ ok: false, status: 409, json: { detail } }], []) })
    await assert.rejects(api.submit(PROJECT, 'Same prompt', new AbortController().signal, PROJECT), error =>
      error.duplicate === undefined)
  }
})

test('a recovery replay carries the approved duplicate choice', async () => {
  const calls = []
  const api = createVideoApi({ tokenProvider: async () => 't', fetcher: createFetch([{ json: draftJob }], calls) })
  await api.submit(PROJECT, '  Morning light ', new AbortController().signal, JOB, { recovery: true, confirmDuplicate: true })
  assert.equal(JSON.parse(calls[0].init.body).confirm_duplicate, true)
})

test('Studio sends the chosen duration, shows the positive server quote and rejects duration drift', async () => {
  const calls = []
  const draft = { ...sample, status: 'draft', profile: 'wan26-single-5s-720p-v1',
    duration_s: 10, estimated_cents: 100, prompt_sha256: 'b'.repeat(64), draft_version: 1 }
  const api = createVideoApi({ studioOneClip: true, tokenProvider: async () => 'fixture',
    fetcher: createFetch([{ json: draft }, { json: { ...draft, duration_s: 5 } }], calls) })
  assert.equal((await api.submit(PROJECT, sample.prompt, undefined, JOB, { durationSeconds: 10 })).estimated_cents, 100)
  assert.equal(JSON.parse(calls[0].init.body).duration_s, 10)
  await assert.rejects(api.submit(PROJECT, sample.prompt, undefined, JOB, { durationSeconds: 10 }), { outcomeUnknown: true })
  await assert.rejects(api.submit(PROJECT, sample.prompt, undefined, JOB, { durationSeconds: 7 }), { status: 422 })
  assert.equal(calls.length, 2)
})

test('Studio discovery is read-only and uses the delegated identity', async () => {
  const id = '01234567-0123-4123-8123-0123456789ab'
  const requests = []
  const api = createVideoApi({
    tokenProvider: async interactive => { assert.equal(interactive, false); return 'fixture-token' },
    fetcher: async (url, options) => {
      requests.push([url, options.method, options.headers.Authorization])
      return new Response(JSON.stringify({ projects: [{ id, name: 'Preview project', unexpected: 'not exposed' }] }))
    },
  })
  assert.deepEqual(await api.myProjects(), [{ id, name: 'Preview project' }])
  assert.deepEqual(requests, [['/projects/studio-projects', 'GET', 'Bearer fixture-token']])
})

test('Studio discovery refuses ambiguous or malformed records', async () => {
  const id = '01234567-0123-4123-8123-0123456789ab'
  for (const projects of [
    [{ id, name: 'One' }, { id, name: 'Two' }],
    [{ id: id + '\n', name: 'Extra character' }],
    [{ id, name: '' }],
    [{ id: id.toUpperCase(), name: 'Noncanonical' }],
    null,
  ]) {
    const api = createVideoApi({
      tokenProvider: async () => 'fixture-token',
      fetcher: async () => new Response(JSON.stringify({ projects })),
    })
    await assert.rejects(api.myProjects(), error => error.status === 502)
  }
})

test('4.3 owner entry: a refused write reads as read-only with no committed outcome', async () => {
  const api = createVideoApi({ tokenProvider:async ()=>'synthetic', fetcher:async()=>({ok:false,status:405}) })
  await assert.rejects(api.submit(PROJECT, 'Test'), error =>
    error.status === 405 && error.outcomeUnknown !== true &&
    error.message === 'This Studio entry is read-only. Nothing was sent to the video service.')
})
