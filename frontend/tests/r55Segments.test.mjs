import assert from 'node:assert/strict'
import test from 'node:test'
import * as s from '../src/filmSegments.mjs'
import { createVideoApi, VideoApiError } from '../src/secureJourney.mjs'

const P = '00000000-0000-4000-8000-000000000001', Q = '00000000-0000-4000-8000-000000000002', T = '2026-12-31T18:00:00+00:00', SHA = 'a'.repeat(64)
const clip = (over = {}) => ({ position: 2, duration_s: 10, state: 'saved', size_bytes: 5e6, sha256: SHA, saved_at: T, until: null, ...over })
const LIST = { project_id: P, as_of: T, bytes: 5e6, left_out: 0, videos: [{ quote_id: Q, approved_at: T, clips: 2, binned: 0, bytes: 5e6, newest_at: T }] }

test('odd answers are never shown as clips', () => {
  assert.equal(s.readSegmentList(LIST, P).videos[0].id, Q)
  assert.deepEqual([s.readSegmentList(LIST, P).noFiles, s.readSegmentList({ ...LIST, no_files: true }, P).noFiles], [false, true])
  assert.deepEqual([s.readSegmentList(LIST, P).ledgerCut, s.readSegmentList({ ...LIST, ledger_cut: true }, P).ledgerCut], [false, true])
  for (const bad of [null, { ...LIST, no_files: 'no' }, { ...LIST, ledger_cut: false }, { ...LIST, project_id: Q }, { ...LIST, videos: [{ ...LIST.videos[0], clips: -1 }] }, { ...LIST, bytes: '5' }, { ...LIST, left_out: null }]) assert.throws(() => s.readSegmentList(bad, P))
  for (const bad of [{ state: 'x' }, { position: 0 }, { sha256: 'x' }, { state: 'binned', until: T }, { size_bytes: null }, { until: 'soon' }]) assert.throws(() => s.readClip(clip(bad)))
  assert.throws(() => s.readVideoSegments({ quote_id: P, clips: [] }, Q))
  assert.throws(() => s.readUses({ quote_id: Q, position: 1, in_use: false, confirm: SHA, used_by: [] }, Q, 2))
  assert.throws(() => s.readChanged({ quote_id: Q, clip: clip({ position: 3 }) }, Q, 2))
})

test('a person reads what became of a clip and how long there still is', () => {
  const now = Date.parse(T), day = 86400000, at = ms => new Date(now + ms).toISOString()
  assert.equal(s.clipState(s.readClip(clip()), now), 'Saved')
  assert.match(s.clipState(s.readClip(clip({ state: 'binned' })), now), /take it back at any time/)
  assert.match(s.clipState(s.readClip(clip({ state: 'not_saved', size_bytes: null, sha256: null, saved_at: null, until: at(day) })), now), /for 1 day at most; we did not ask whether it is still there\.$/)
  assert.match(s.clipState(s.readClip(clip({ state: 'missing' })), now), /did not delete it/)
  assert.deepEqual([s.size(900), s.size(5.4e6), s.size(2.25e9)], ['1 KB', '5 MB', '2.3 GB'])
})

test('a refusal has words of its own, and an unknown one never looks like success', () => {
  for (const code of ['segment_missing', 'segment_gone', 'segment_in_use', 'segment_in_bin', 'segment_not_in_bin', 'segment_unproven', 'segment_not_checked', 'confirm_mismatch'])
    assert.ok(!s.segmentProblem(Object.assign(new VideoApiError(409, 'x'), { code })).includes('_'))
  assert.match(s.segmentProblem(new VideoApiError(503, 'x')), /starting or busy/)
})

test('each call goes to its own address, and only the two changes are sent as changes', async () => {
  const seen = []
  const answers = { '': LIST, [`/${Q}`]: { quote_id: Q, clips: [clip()] }, [`/${Q}/2/uses`]: { quote_id: Q, position: 2, in_use: false, confirm: SHA, used_by: [{ quote_id: Q, finished_at: T }] },
    [`/${Q}/2/bin`]: { quote_id: Q, clip: clip({ state: 'binned' }) }, [`/${Q}/2/back`]: { quote_id: Q, clip: clip() } }
  const api = createVideoApi({ baseUrl: 'https://studio.example', tokenProvider: async () => 't', fetcher: async (url, o) => {
    const tail = url.split('/film-segments')[1]
    seen.push([o.method ?? 'GET', tail, o.body ?? null])
    return new Response(JSON.stringify(answers[tail]), { status: 200, headers: { 'content-type': 'application/json' } })
  } }).segments(P)
  await api.list(); await api.video(Q); const uses = await api.uses(Q, 2)
  assert.equal((await api.toBin(Q, 2, uses.confirm)).state, 'binned')
  assert.equal((await api.back(Q, 2)).state, 'saved')
  assert.deepEqual(seen, [['GET', '', null], ['GET', `/${Q}`, null], ['GET', `/${Q}/2/uses`, null], ['POST', `/${Q}/2/bin`, JSON.stringify({ confirm: SHA })], ['POST', `/${Q}/2/back`, null]])
  await assert.rejects(api.video('../x')); await assert.rejects(api.uses(Q, 0))
  assert.equal(seen.length, 5)
})
