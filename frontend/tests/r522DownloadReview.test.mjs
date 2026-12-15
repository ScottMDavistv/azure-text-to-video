// Release 5.2.2: fixes for the ChatGPT review of ed6f317 (Studio download).
// Medium 5: switching quotes mid-download; Low: whole 200 only, cancelled bodies.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createDownloadSlot } from '../src/longVideoDownload.mjs'
import { createVideoApi } from '../src/secureJourney.mjs'

const A = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
const B = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'

function harness() {
  const pending = {}
  const views = []
  const made = []
  const revoked = []
  let n = 0
  const slot = createDownloadSlot({
    download: (quoteId, signal) => new Promise((resolve, reject) => {
      pending[quoteId] = { resolve, reject, signal }
      signal.addEventListener('abort', () => reject(signal.reason ?? new Error('aborted')), { once: true })
    }),
    describe: cause => 'problem: ' + cause.message,
    publish: view => views.push(view),
    makeUrl: () => { const url = 'blob:' + ++n; made.push(url); return url },
    revokeUrl: url => revoked.push(url),
  })
  return { slot, pending, views, made, revoked, last: () => views.at(-1) }
}

const tick = () => new Promise(resolve => setTimeout(resolve, 0))

test('switching to B while A downloads aborts A and never shows A’s error under B', async () => {
  const h = harness()
  h.slot.select(A)
  const runA = h.slot.start()
  assert.equal(h.last().busy, true)
  h.slot.select(B)                                  // the approved-quote shortcut
  assert.equal(h.pending[A].signal.aborted, true)
  assert.deepEqual(h.last(), { selected: B, busy: false, notice: null, video: null })
  h.pending[A].reject(Object.assign(new Error('not published'), { status: 404 }))
  await runA
  assert.deepEqual(h.last(), { selected: B, busy: false, notice: null, video: null })
  assert.ok(h.views.every(v => !v.notice || v.notice.quote === v.selected))
})

test('a late success for A is never shown under B and never makes a URL', async () => {
  const h = harness()
  h.slot.select(A)
  const runA = h.slot.start()
  const resolveA = h.pending[A].resolve
  h.slot.select(B)
  resolveA(new Blob(['a']))
  await runA
  assert.deepEqual(h.made, [])
  assert.equal(h.last().video, null)
})

test('switching away from a finished video revokes its URL', async () => {
  const h = harness()
  h.slot.select(A)
  const run = h.slot.start()
  h.pending[A].resolve(new Blob(['a']))
  await run
  assert.deepEqual(h.last().video, { quote: A, url: 'blob:1' })
  h.slot.select(B)
  assert.deepEqual(h.revoked, ['blob:1'])
  assert.equal(h.last().video, null)
})

test('downloading again revokes the earlier URL first; close revokes and stops publishing', async () => {
  const h = harness()
  h.slot.select(A)
  let run = h.slot.start()
  h.pending[A].resolve(new Blob(['a']))
  await run
  run = h.slot.start()
  assert.deepEqual(h.revoked, ['blob:1'])
  h.pending[A].resolve(new Blob(['a2']))
  await run
  const count = h.views.length
  h.slot.close()
  assert.deepEqual(h.revoked, ['blob:1', 'blob:2'])
  h.slot.select(B)
  await h.slot.start()
  assert.equal(h.views.length, count)
})

test('closing mid-download aborts it and publishes nothing afterwards', async () => {
  const h = harness()
  h.slot.select(A)
  const run = h.slot.start()
  const count = h.views.length
  h.slot.close()
  assert.equal(h.pending[A].signal.aborted, true)
  await run
  await tick()
  assert.equal(h.views.length, count)
  assert.deepEqual(h.made, [])
})

test('an error belongs to its own quote', async () => {
  const h = harness()
  h.slot.select(A)
  const run = h.slot.start()
  h.pending[A].reject(new Error('x'))
  await run
  assert.deepEqual(h.last().notice, { quote: A, text: 'problem: x' })
})

test('one download at a time, and only for a valid selected quote', async () => {
  const h = harness()
  h.slot.select('not-a-quote')
  await h.slot.start()
  assert.deepEqual(Object.keys(h.pending), [])
  h.slot.select(A.toUpperCase() + '  ')
  void h.slot.start()
  void h.slot.start()
  assert.deepEqual(Object.keys(h.pending), [A])
})

// ---- Low: the client takes only a whole 200, and cancels refused bodies ----

const project = '11111111-2222-4333-8444-555555555555'

test('a 206 answer is refused as a long-video download, and its body is cancelled', async () => {
  let cancelled = false
  let pulled = 0
  // Exactly the declared 10 bytes: only the status can refuse this answer.
  const body = new ReadableStream({ pull(c) { pulled++; c.enqueue(new Uint8Array(10)); c.close() },
    cancel() { cancelled = true } }, { highWaterMark: 0 })
  const api = createVideoApi({ tokenProvider: async () => 'fixture', fetcher: async () => new Response(body, {
    status: 206, headers: { 'content-type': 'video/mp4', 'content-length': '10', 'content-range': 'bytes 0-9/100' },
  }) })
  await assert.rejects(api.longVideoExport(project, A), error => error.status === 502)
  await tick()
  assert.equal(cancelled, true)
  assert.equal(pulled, 0)
})

test('a header refusal cancels the body before anything is read', async () => {
  for (const headers of [{ 'content-type': 'video/webm', 'content-length': '10' },
    { 'content-type': 'video/mp4', 'content-length': '0' }, { 'content-type': 'video/mp4' }]) {
    let cancelled = false
    let pulled = 0
    const body = new ReadableStream({ pull(c) { pulled++; c.enqueue(new Uint8Array(10)); c.close() },
      cancel() { cancelled = true } }, { highWaterMark: 0 })
    const api = createVideoApi({ tokenProvider: async () => 'fixture',
      fetcher: async () => new Response(body, { status: 200, headers }) })
    await assert.rejects(api.longVideoExport(project, A), error => error.status === 502)
    await tick()
    assert.equal(cancelled, true)
    assert.equal(pulled, 0)
  }
})

// ---- Pre-review of cd46453: Lows 4 and 5 ----

test('re-selecting the same quote keeps its download running and its video shown', async () => {
  const h = harness()
  h.slot.select(A)
  const run = h.slot.start()
  h.slot.select(A.toUpperCase())                   // the shortcut for the same quote
  assert.equal(h.pending[A].signal.aborted, false)
  h.pending[A].resolve(new Blob(['a']))
  await run
  h.slot.select(A + ' ')
  assert.deepEqual(h.last().video, { quote: A, url: 'blob:1' })
  assert.deepEqual(h.revoked, [])
})

test('reset takes over a kept selection with a cleared view, so start works', async () => {
  const h = harness()
  h.slot.reset(B)
  assert.deepEqual(h.last(), { selected: B, busy: false, notice: null, video: null })
  void h.slot.start()
  assert.deepEqual(Object.keys(h.pending), [B])
})
