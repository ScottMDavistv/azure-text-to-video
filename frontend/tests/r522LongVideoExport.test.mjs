// Release 5.2.2 C3: the owner's private download of a published long video.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createVideoApi, LONG_VIDEO_MAX_BYTES } from '../src/secureJourney.mjs'

const project = '11111111-2222-4333-8444-555555555555'
const quoteId = '99999999-8888-4777-8666-555555555555'
const url = '/projects/' + project + '/long-video/quotes/' + quoteId + '/export'

const mp4 = (bytes, headers = {}) => new Response(bytes, {
  status: 200, headers: { 'content-type': 'video/mp4', 'content-length': String(bytes.byteLength), ...headers },
})

test('download is one bearer GET of the export and returns exactly the declared bytes', async () => {
  const requests = []
  const bytes = new Uint8Array(70000).map((_, i) => i % 251)
  const api = createVideoApi({
    tokenProvider: async interactive => { assert.equal(interactive, false); return 'fixture-token' },
    fetcher: async (path, options) => {
      requests.push([path, options.method, options.headers.Authorization, options.body])
      assert.equal(options.redirect, 'error')
      assert.equal(options.credentials, 'omit')
      return mp4(bytes)
    },
  })
  const blob = await api.longVideoExport(project, quoteId)
  assert.equal(blob.type, 'video/mp4')
  assert.deepEqual(new Uint8Array(await blob.arrayBuffer()), bytes)
  assert.deepEqual(requests, [[url, 'GET', 'Bearer fixture-token', undefined]])
})

test('invalid IDs are refused before any request', async () => {
  let count = 0
  const api = createVideoApi({ tokenProvider: async () => 'fixture', fetcher: async () => { count++; return mp4(new Uint8Array(1)) } })
  await assert.rejects(api.longVideoExport(project, 'not-a-quote'))
  await assert.rejects(api.longVideoExport('not-a-project', quoteId))
  assert.equal(count, 0)
})

test('a body that is not exactly the declared MP4 within the limit is discarded', async () => {
  const body = new Uint8Array(1000)
  const cases = [
    () => new Response(body, { headers: { 'content-type': 'video/mp4' } }),                          // no length
    () => mp4(body, { 'content-length': '999' }),                                                    // longer than declared
    () => mp4(body, { 'content-length': '1001' }),                                                   // shorter than declared
    () => mp4(body, { 'content-length': '0' }),
    () => mp4(body, { 'content-length': String(LONG_VIDEO_MAX_BYTES + 1) }),
    () => mp4(body, { 'content-length': '1e3' }),
    () => mp4(body, { 'content-type': 'application/json' }),
    () => mp4(body, { 'content-type': 'video/webm' }),
  ]
  for (const make of cases) {
    const api = createVideoApi({ tokenProvider: async () => 'fixture', fetcher: async () => make() })
    await assert.rejects(api.longVideoExport(project, quoteId), error => error.status === 502)
  }
})

test('refusals keep their status and never echo the server body', async () => {
  for (const status of [401, 403, 404, 409, 503]) {
    const api = createVideoApi({ tokenProvider: async () => 'fixture',
      fetcher: async () => Response.json({ detail: { code: 'private fixture detail' } }, { status }) })
    await assert.rejects(api.longVideoExport(project, quoteId),
      error => error.status === status && !error.message.includes('private fixture'))
  }
})

test('only the download read gets the longer time limit', async () => {
  const slow = (answer) => () => new Promise(resolve => setTimeout(() => resolve(answer()), 60))
  const api = createVideoApi({ tokenProvider: async () => 'fixture', requestTimeoutMs: 20,
    fetcher: slow(() => mp4(new Uint8Array(10))) })
  assert.equal((await api.longVideoExport(project, quoteId)).size, 10)
  const status = createVideoApi({ tokenProvider: async () => 'fixture', requestTimeoutMs: 20,
    fetcher: slow(() => Response.json({})) })
  await assert.rejects(status.longVideoStopStatus(project, quoteId), error => error.status === 0)
  const write = createVideoApi({ tokenProvider: async () => 'fixture', requestTimeoutMs: 20,
    fetcher: slow(() => Response.json({})) })
  await assert.rejects(write.longVideoCancel(project, quoteId), error => error.status === 0)
})
