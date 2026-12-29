import assert from 'node:assert/strict'
import { test } from 'node:test'
import { makePreviewPlan, moveDraftShot, pasteShotLines, readDraftPreview } from '../src/longVideoDraft.mjs'
import { createVideoApi } from '../src/secureJourney.mjs'

const project = '72300000-1234-4abc-8abc-01234567890a'
const foreign = '82300000-1234-4abc-8abc-01234567890a'
const shots = [{ prompt: ' Quiet tree ', duration_s: 5 }, { prompt: ' Evening light ', duration_s: 10 }]
const plan = makePreviewPlan('Dusk', shots)
const now = Date.now()
const quote = () => ({
  project_id: project, state: 'quote_preview', submission_authorized: false, profile: 'wan26-720p',
  currency: 'USD', expires_at: new Date(now + 60_000).toISOString(), concurrency: 1,
  estimated_cents: 150, quote_ceiling_cents: 150, shot_count: 2, duration_s: 15,
  shots: [{ position: 1, duration_s: 5, estimated_cents: 50 }, { position: 2, duration_s: 10, estimated_cents: 100 }],
})

test('pasting and reorder preserve sequence without mutating the prior draft', () => {
  const rows = pasteShotLines('\r\n open field\r\n riverbank \r\n', 2)
  assert.deepEqual(rows.map(s => s.prompt), ['open field', 'riverbank'])
  assert.deepEqual(moveDraftShot(rows, 0, 1).map(s => s.prompt), ['riverbank', 'open field'])
  assert.equal(rows[0].prompt, 'open field')
  assert.equal(moveDraftShot(rows, 0, -1), rows)
  assert.throws(() => pasteShotLines('a\nb', 1), /shot limit/)
  assert.throws(() => pasteShotLines(' \n ', 1), /nonempty prompt/)
})

test('builds only the fixed single-concurrency plan with ordered, normalized prompts', () => {
  assert.deepEqual(plan, { shared_brief: 'Dusk', shots: [{ prompt: 'Quiet tree', duration_s: 5 },
    { prompt: 'Evening light', duration_s: 10 }], concurrency: 1 })
  const extra = makePreviewPlan('', [{...shots[0], provider: 'another-provider', estimate: 0}])
  assert.deepEqual(extra, { shared_brief: '', shots: [{ prompt: 'Quiet tree', duration_s: 5 }], concurrency: 1 })
  assert.doesNotThrow(() => makePreviewPlan('', [{ prompt: '😀'.repeat(2000), duration_s: 5 }]))
  for (const body of [
    [null, shots], ['', []], ['', Array(257).fill(shots[0])], ['', Array(256).fill({ prompt: '😀'.repeat(2000), duration_s: 5 })],
    ['a'.repeat(1996), shots], ['', [{ prompt: ' ', duration_s: 5 }]], ['', [{ prompt: 'a', duration_s: 6 }]],
    ['', [{ prompt: 'a\u0000', duration_s: 5 }]], ['', [{ prompt: '\uD800', duration_s: 5 }]],
  ]) assert.throws(() => makePreviewPlan(...body))
})

test('valid previews keep estimate fields only and never expose quote IDs or bodies', () => {
  assert.deepEqual(readDraftPreview({ ...quote(), quote_id: 'dummy', quote_digest: 'a'.repeat(64), prompt: 'private' },
    project, plan, now),
  { shots: quote().shots, currency: 'USD', duration_s: 15, estimated_cents: 150, expires: now + 60_000 })
})

test('foreign, stale, authorized, wrong profile or contradictory responses are refused', () => {
  for (const doc of [
    null, {}, { ...quote(), project_id: foreign }, { ...quote(), profile: 'other-model' },
    { ...quote(), submission_authorized: true }, { ...quote(), state: 'approved' }, { ...quote(), currency: 'EUR' },
    { ...quote(), expires_at: new Date(now).toISOString() }, { ...quote(), expires_at: new Date(now + 3_600_000).toISOString() },
    { ...quote(), estimated_cents: 0 }, { ...quote(), quote_ceiling_cents: 151 },
    { ...quote(), duration_s: 16 }, { ...quote(), concurrency: 2 },
    { ...quote(), shots: quote().shots.reverse() },
    { ...quote(), shots: [{ position: 1, estimated_cents: 51, duration_s: 5 }, quote().shots[1]] },
  ]) assert.throws(() => readDraftPreview(doc, project, plan, now))
})

test('only one authorized preview request is sent, with no token popup, route fallback or retry', async () => {
  const requests = []
  const api = createVideoApi({
    tokenProvider: async interactive => { assert.equal(interactive, false); return 'fixture-token' },
    fetcher: async (path, options) => {
      requests.push([path, options.method])
      assert.equal(options.headers.Authorization, 'Bearer fixture-token')
      assert.equal(options.redirect, 'error')
      assert.equal(options.credentials, 'omit')
      assert.equal(options.cache, 'no-store')
      assert.deepEqual(JSON.parse(options.body), plan)
      return Response.json(quote())
    },
  })
  const response = await api.longVideoPreview(project, plan)
  assert.equal(response.estimated_cents, 150)
  assert.deepEqual(requests, [['/projects/' + project + '/long-video/quote', 'POST']])
  await assert.rejects(api.longVideoPreview('not-a-project', plan))
  await assert.rejects(api.longVideoPreview(project, {...plan, shots: []}))
  assert.equal(requests.length, 1)
})

test('gate or transport failures cannot fabricate a quote or retry', async () => {
  for (const status of [401, 403, 404, 405, 422, 503]) {
    let count = 0
    const api = createVideoApi({ tokenProvider: async () => 'fixture',
      fetcher: async () => { count++; return Response.json({ detail: 'private fixture' }, { status }) } })
    await assert.rejects(api.longVideoPreview(project, plan), error => error.status === status &&
      !error.message.includes('private fixture'))
    assert.equal(count, 1)
  }
  let count = 0
  const api = createVideoApi({ tokenProvider: async () => 'fixture', requestTimeoutMs: 10,
    fetcher: () => { count++; return new Promise(() => {}) } })
  await assert.rejects(api.longVideoPreview(project, plan))
  assert.equal(count, 1)
})

// Release 5.2.1: the owner's stop (cancel) is one POST with no body, no retry,
// and only a checked answer counts as confirmed.
const quoteId = '6f0c1d2e-0000-4000-8000-0000000000b2'
// Exactly the API's requested-phase answer (long_video_cancel._status): amounts are null.
const cancelDoc = (over = {}) => ({ project_id: project, quote_id: quoteId, state: 'cancellation_requested',
  released_cents: null, released_seconds: null, released_shots: null, running_attempts_stopped: false,
  submission_authorized: false, automatic_retry_allowed: false, ...over })

test('stop sends exactly one bodiless owner cancel and reads a checked answer', async () => {
  const requests = []
  const api = createVideoApi({
    tokenProvider: async interactive => { assert.equal(interactive, false); return 'fixture-token' },
    fetcher: async (path, options) => {
      requests.push([path, options.method])
      assert.equal(options.body, undefined)
      assert.equal(options.headers['Content-Type'], undefined)
      assert.equal(options.redirect, 'error')
      return Response.json(cancelDoc())
    },
  })
  assert.deepEqual(await api.longVideoCancel(project, quoteId),
    { state: 'cancellation_requested', released_cents: null })
  assert.deepEqual(requests, [['/projects/' + project + '/long-video/quotes/' + quoteId + '/cancel', 'POST']])
  await assert.rejects(api.longVideoCancel(project, 'not-a-quote'))
  await assert.rejects(api.longVideoCancel('not-a-project', quoteId))
  assert.equal(requests.length, 1)
})

test('an unexpected or failed stop answer is never shown as confirmed', async () => {
  for (const doc of [
    cancelDoc({ state: 'open' }), cancelDoc({ quote_id: project }), cancelDoc({ project_id: quoteId }),
    cancelDoc({ submission_authorized: true }), cancelDoc({ running_attempts_stopped: true }),
    cancelDoc({ automatic_retry_allowed: true }), cancelDoc({ released_cents: 300 }),
    cancelDoc({ released_shots: 1 }), cancelDoc({ state: 'cancelled' }),
    cancelDoc({ state: 'cancelled', released_cents: -1, released_seconds: 0, released_shots: 0 }), {},
  ]) {
    const api = createVideoApi({ tokenProvider: async () => 'fixture', fetcher: async () => Response.json(doc) })
    await assert.rejects(api.longVideoCancel(project, quoteId))
  }
  const done = createVideoApi({ tokenProvider: async () => 'fixture',
    fetcher: async () => Response.json(cancelDoc({ state: 'cancelled', released_cents: 300,
      released_seconds: 30, released_shots: 3 })) })
  assert.equal((await done.longVideoCancel(project, quoteId)).state, 'cancelled')
  for (const status of [401, 403, 404, 405, 409, 503]) {
    let count = 0
    const api = createVideoApi({ tokenProvider: async () => 'fixture',
      fetcher: async () => { count++; return Response.json({ detail: 'private fixture' }, { status }) } })
    await assert.rejects(api.longVideoCancel(project, quoteId), error => error.status === status)
    assert.equal(count, 1)
  }
})

test('stop status is a read-only GET that also accepts not_cancelled', async () => {
  const requests = []
  const api = createVideoApi({
    tokenProvider: async () => 'fixture',
    fetcher: async (path, options) => {
      requests.push([path, options.method ?? 'GET', options.body])
      return Response.json(cancelDoc({ state: 'not_cancelled' }))
    },
  })
  assert.equal((await api.longVideoStopStatus(project, quoteId)).state, 'not_cancelled')
  assert.deepEqual(requests, [['/projects/' + project + '/long-video/quotes/' + quoteId + '/cancel', 'GET', undefined]])
  // The write path never accepts not_cancelled as a stop.
  const write = createVideoApi({ tokenProvider: async () => 'fixture',
    fetcher: async () => Response.json(cancelDoc({ state: 'not_cancelled' })) })
  await assert.rejects(write.longVideoCancel(project, quoteId))
  for (const doc of [cancelDoc({ state: ['cancelled'] }), cancelDoc({ quote_id: project }), cancelDoc({ state: 'open' })]) {
    const bad = createVideoApi({ tokenProvider: async () => 'fixture', fetcher: async () => Response.json(doc) })
    await assert.rejects(bad.longVideoStopStatus(project, quoteId))
  }
})

test('stop wording never promises a recall, a charge or a release the receipt did not show', async () => {
  const { stopNotice } = await import('../src/longVideoDraft.mjs')
  const requested = stopNotice({ state: 'cancellation_requested', released_cents: null })
  assert.match(requested, /No new shots will be claimed/)
  assert.match(requested, /may still be submitted/)
  assert.doesNotMatch(requested, /Released unused budget/)
  assert.match(requested, /No unused budget release has been verified/)
  assert.match(stopNotice({ state: 'cancelled', released_cents: 300 }), /\$3\.00/)
  const none = stopNotice({ state: 'not_cancelled', released_cents: null })
  assert.match(none, /as of this check/)
  assert.match(none, /again is safe/)
  assert.doesNotMatch(none, /Nothing was changed/)
})

test('5.4: whole seconds from 2 to 10, sound and images are per model, and the quote must repeat them', () => {
  const pic = 'e'.repeat(64)
  const plan = makePreviewPlan('', [{ prompt: 'a', duration_s: 3 }, { prompt: 'b', duration_s: 7, images: [pic] }], 'happywan-720p', 'scene')
  assert.deepEqual(plan.shots, [{ prompt: 'a', duration_s: 3 }, { prompt: 'b', duration_s: 7, images: [pic] }])
  assert.equal(plan.sound, 'scene')
  for (const [shot, model, sound] of [[{ duration_s: 11 }, 'happywan-720p'], [{ duration_s: 1 }, 'happywan-720p'], [{ duration_s: 15 }, 'happywan-720p'],
    [{ duration_s: 3 }, 'wan26-720p'], [{ duration_s: 5, images: [pic] }, 'wan26-720p'], [{ duration_s: 5 }, 'wan26-720p', 'scene'],
    [{ duration_s: 5 }, 'happywan-720p', 'music'], [{ duration_s: 5, images: ['https://a'] }, 'happywan-720p'], [{ duration_s: 5, images: [pic, pic] }, 'happywan-720p']]) {
    assert.throws(() => makePreviewPlan('', [{ prompt: 'a', ...shot }], model, sound), undefined, JSON.stringify([shot, model, sound]))
  }
})
