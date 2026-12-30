import assert from 'node:assert/strict'
import test from 'node:test'
import * as f from '../src/filmVersions.mjs'
import { createVideoApi, VideoApiError } from '../src/secureJourney.mjs'
import { readBuildStatus } from '../src/longVideoBuild.mjs'

const id = n => '00000000-0000-4000-8000-' + String(n).padStart(12, '0')
const SHA = 'a'.repeat(64), T = '2026-12-29T18:00:00+00:00'
const MONEY = { spent_micro: 0, reserved_micro: 0, daily_micro: 2800000, preview_spent_micro: 0, preview_reserved_micro: 0, preview_daily_micro: 250000, stored_bytes: 1, storage_bytes: 100 }
const version = (over = {}) => ({ version_id: id(1), kind: 'film', quote_id: id(9), seconds: 20, state: 'ready', reason: null, created_at: T, ended_at: T, maximum_micro: 540000,
  settings: { logo: { image: SHA, appearances: [] } }, settings_digest: SHA, notes: null, files: [{ name: 'version.mp4', type: 'video/mp4', size_bytes: 5, sha256: SHA }], ...over })
const words = (n, over = {}) => version({ version_id: id(n), kind: 'words', settings: { words: { task: 'describe', script: SHA } }, files: [{ name: 'words.json', size_bytes: 1 }], ...over })
const memory = (start = {}) => { const m = new Map(Object.entries(start)); return { map: m, open: () => ({ getItem: k => m.get(k) ?? null, setItem: (k, v) => { m.set(k, v) }, removeItem: k => { m.delete(k) } }) } }
const tick = () => new Promise(done => setImmediate(done))

test('times, sizes and names', () => {
  assert.deepEqual(['0:00', '1:55', '4', '4.5', 'End', 'end', '2:01', '1:75', 'x', '', '-1'].map(v => f.parseClock(v, 120)), [0, 115000, 4000, 4500, 120000, 120000, null, null, null, null, null])
  assert.deepEqual([0, 4500, 115000, 120000].map(v => f.showClock(v, 120)), ['0:00', '0:04.5', '1:55', 'End'])
  assert.deepEqual([1, 10000, 214999].map(f.smallUsd), ['$0.01', '$0.01', '$0.22'])                                  // never shown as less
  assert.equal(f.fileName('A/B: "park" & <x>…', '.mp4'), 'A B park x.mp4')
  assert.equal(f.fileName('///', '.mp4'), 'video.mp4')
  assert.equal(f.fileName('海のビデオ', '.srt'), '海のビデオ.srt')
  assert.ok(f.shorterBy('en', 'x'.repeat(100), 2000) === 70 && f.shorterBy('en', 'abcdefgh', 60000) === 5)
})

test('the logo form sends exactly what it shows, and comes back the same', () => {
  const first = f.appearanceToSend(f.newAppearance(20), 20), last = f.appearanceToSend(f.newAppearance(20, true), 20)
  assert.deepEqual(first, { start_ms: 0, end_ms: 4000, position: 'bottom-right', width_percent: 18, fade_in_ms: 0, fade_out_ms: 1000, black_from_ms: null, black_to_ms: null })
  assert.deepEqual(last, { start_ms: 15000, end_ms: 20000, position: 'center', width_percent: 48, fade_in_ms: 1000, fade_out_ms: 0, black_from_ms: 15000, black_to_ms: 16000 })
  for (const a of [first, last]) assert.deepEqual(f.appearanceToSend(f.appearanceToShow(a, 20), 20), a)
  for (const bad of [{ from: '0:05' }, { to: '0:21' }, { size: 4 }, { size: '18.5' }, { fade: 6 }, { fade: 'x' }, { from: '0:01', fade: 2 }]) {
    assert.throws(() => f.appearanceToSend({ ...f.newAppearance(20), ...bad }, 20), Error, JSON.stringify(bad))
  }
})

test('answers are read whole or not at all', () => {
  const v = f.readVersion(version({ state: 'failed', reason: 'line_too_long', files: [], settings: { voice: { languages: [] } }, kind: 'voice',
    notes: { lines: [{ language: 'fr', count: 30, lines: [{ line: 4, over_ms: 900 }] }] } }))
  assert.deepEqual(v.tooLong, [{ language: 'fr', count: 30, lines: [{ line: 4, overMs: 900 }] }])
  for (const bad of [{ version_id: 'x' }, { state: 'done' }, { reason: 'Free text' }, { maximum_micro: -1 }, { files: null }]) assert.throws(() => f.readVersion(version(bad)))
  const ask = { kind: 'film', quote_id: id(9), logo: null, voice: null, words: null }
  const seen = { kind: 'film', quote_id: id(9), settings_digest: SHA, maximum_micro: 5, probably_too_long: [], money: MONEY }
  assert.equal(f.readVersionPreview(seen, ask).maxMicro, 5)
  for (const bad of [{ quote_id: id(8) }, { settings_digest: 'x' }, { probably_too_long: [{ language: 'xx', count: 1, lines: [] }] }]) assert.throws(() => f.readVersionPreview({ ...seen, ...bad }, ask))
  assert.throws(() => f.readOldPrompts({ project_id: id(1), quote_id: id(2), shots: [{ prompt: 'a', same_look: true }] }, id(1), id(3)))
})

test('an old server’s build record still reads, and a new one says when and how it sounds', () => {
  const old = { quote_id: id(9), project_id: id(1), as_of: T, phase: 'ready', reason: null, shot: null, shot_count: 1, shots: [], max_charge_nano: null, charged_nano: null, held_nano: null, approved_at: T, closed_at: T,
    cutoff: null, settling: false, stopped: false, film: [{ duration_s: 10, shot: 1 }, { duration_s: 10, shot: null }] }
  assert.equal(readBuildStatus(old, id(1), id(9)).finishedAt, null)
  const b = readBuildStatus({ ...old, sound: 'silent', finished_at: T }, id(1), id(9))
  assert.equal(f.videoFacts(b), '2 shots, 1 redone and 1 reused, silent')
  assert.throws(() => readBuildStatus({ ...old, sound: 'loud', finished_at: null }, id(1), id(9)))
})

test('a lost answer is asked once more with the same ID; a refusal never is', async () => {
  const calls = []
  const films = fail => ({ approve: async (...a) => { calls.push(a[2]); const e = fail.shift(); if (e) throw e; return 'ok' } })
  assert.equal(await f.approveOnce(films([new VideoApiError(503, 'x')]), {}, {}, 'one'), 'ok')
  assert.equal(await f.approveOnce(films([new TypeError('network')]), {}, {}, 'two'), 'ok')
  assert.deepEqual(calls, ['one', 'one', 'two', 'two'])
  const refused = Object.assign(new VideoApiError(422, 'x'), { code: 'daily_limit_reached' })
  await assert.rejects(f.approveOnce(films([refused]), {}, {}, 'three'), refused)
  assert.equal(calls.length, 5)
  // after a lost answer even a clear refusal of the second request proves nothing about the first
  await assert.rejects(f.approveOnce(films([new TypeError('network'), refused]), {}, {}, 'four'), e => e.lost === true)
})

/** A server that makes one version for one ID, as the real one does. */
function server() {
  const made = new Map(), s = { made, sent: 0, lose: 0, down: 0, read: async id => { if (!made.has(id)) throw new VideoApiError(404, 'x'); return made.get(id) },
    preview: async ask => ({ digest: ask.logo.image, maxMicro: 5, tooLong: [] }),
    approve: async (ask, seen, id) => {
      s.sent++
      if (s.down > 0) { s.down--; throw new TypeError('network') }
      if (!made.has(id)) made.set(id, { id, video: ask.quote_id, state: 'approved' })
      if (s.lose > 0) { s.lose--; throw new TypeError('network') }
      return made.get(id)
    } }
  return s
}
const ASK = { kind: 'film', quote_id: id(9), logo: { image: SHA }, voice: null, words: null }

test('the same settings are the same operation in every page, tab and visit', async () => {
  const s = server(), a = await f.prepare(s, 'p', ASK), b = await f.prepare(s, 'p', ASK)
  assert.equal(a.id, b.id)
  assert.match(a.id, /^[0-9a-f]{8}-[0-9a-f]{4}-5[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/)
  await Promise.all([f.approveOnce(s, ASK, a.preview, a.id), f.approveOnce(s, ASK, b.preview, b.id)])
  assert.equal(s.made.size, 1)
  assert.equal((await f.prepare(s, 'p', ASK)).same.state, 'approved')                       // coming back shows it, and offers no second one
  s.made.get(a.id).state = 'failed'
  const again = await f.prepare(s, 'p', ASK)
  assert.ok(again.id !== a.id && again.same === null)                                       // after a failure, a new try is a new one
  assert.notEqual((await f.prepare(s, 'p', { ...ASK, logo: { image: 'b'.repeat(64) } })).id, a.id)
  assert.notEqual((await f.prepare(s, 'q', ASK)).id, a.id)
})

test('an approval whose answer was lost is followed by its ID, also after a reload, and is never sent as another', async () => {
  const s = server(), store = memory(), shown = []
  let at = 1000, changed = 0
  const make = () => f.createApprovals({ films: s, storage: store.open, owner: 'me', project: 'p', publish: w => shown.push(w.length), changed: () => { changed++ }, now: () => at, sleep: () => new Promise(done => setTimeout(done, 5)) })
  const wait = () => new Promise(done => setTimeout(done, 40))
  let page = make()
  const seen = await f.prepare(s, 'p', ASK)
  s.lose = 2                                                                                  // it arrived, but both answers were lost
  await assert.rejects(page.send(seen), e => e.lost)
  await wait()
  assert.deepEqual([s.made.size, shown.at(-1), changed, store.map.size], [1, 0, 1, 0])
  const other = await f.prepare(s, 'p', { ...ASK, logo: { image: 'c'.repeat(64) } })
  s.down = 2                                                                                  // it never arrived
  await assert.rejects(page.send(other), e => e.lost)
  await wait()
  assert.equal(shown.at(-1), 1)
  assert.ok(!JSON.stringify([...store.map]).includes('c'.repeat(64)))                         // the browser keeps the ID, not the settings
  page.close(); page = make(); page.start(); await wait()                                      // the page is opened again
  assert.equal(shown.at(-1), 1)
  at += 17 * 60000; await wait()                                                              // too late for it to be approved any more
  assert.deepEqual([shown.at(-1), store.map.size, s.made.size], [0, 0, 1])
  page.close()
  const stranger = f.createApprovals({ films: s, storage: store.open, owner: 'someone else', project: 'p', publish: w => shown.push(w.length) })
  stranger.start(); stranger.close()
  assert.equal(shown.at(-1), 0)
})

test('the same question to a service is asked and paid once', async () => {
  const s = server(), run = () => f.smallTask(s, 'p', ASK, { sleep: async () => { for (const v of s.made.values()) v.state = 'ready' } })
  const [a, b] = [await run(), await run()]
  assert.deepEqual([a.id === b.id, s.sent], [true, 1])
})

test('waiting for a small task reads only, and says why it failed', async () => {
  const states = [null, 'approved', 'ready'], read = async () => { const s = states.shift(); if (!s) throw new VideoApiError(503, 'x'); return { state: s, reason: null } }
  assert.equal((await f.finished(read, 'x', { sleep: async () => {} })).state, 'ready')
  await assert.rejects(f.finished(async () => ({ state: 'failed', reason: 'service_unavailable' }), 'x', { sleep: async () => {} }), e => e.code === 'service_unavailable')
  await assert.rejects(f.finished(async () => { throw new VideoApiError(403, 'x') }, 'x', { sleep: async () => {} }))
})

test('the list is read again by itself only while something is being made', async () => {
  const shown = [], timers = []
  let answer = { versions: [f.readVersion(version({ state: 'approved', files: [] }))], money: null }, reads = 0
  const watch = f.createVersionWatch({ list: async () => { reads++; if (answer instanceof Error) throw answer; return answer }, publish: v => shown.push(v), setTimer: (fn, ms) => { timers.push([fn, ms]); return timers.length }, clearTimer() {} })
  watch.refresh(); watch.refresh(); await tick(); await tick(); await tick()
  assert.equal(reads, 2)
  assert.equal(timers.at(-1)[1], f.OPEN_WAIT_MS)
  answer = new VideoApiError(503, 'x')
  timers.at(-1)[0](); await tick(); await tick()
  assert.ok(shown.at(-1).problem && shown.at(-1).versions.length === 1)                                                 // the last good list stays
  answer = { versions: [f.readVersion(version())], money: null }
  timers.at(-1)[0](); await tick(); await tick()
  const n = timers.length
  assert.equal(shown.at(-1).problem, '')
  await tick()
  assert.equal(timers.length, n)
  watch.close()
})

test('a description is asked for once a page and read once', async () => {
  const asked = [], read = []
  let names = new Map()
  const d = f.createDescriptions({ describe: async v => { asked.push(v); if (v === id(8)) throw new Error('limit'); return f.readVersion(words(1, { state: 'approved', files: [] })) }, words: async w => { read.push(w); return { task: 'describe', name: 'Park', about: 'A day.' } }, publish: n => { names = n } })
  let more = 0
  d.feed([id(9), id(8)], [], () => { more++ }); await tick(); await tick()
  d.feed([id(9), id(8)], [f.readVersion(words(1, { state: 'approved', files: [] }))]); await tick()
  assert.deepEqual([asked, more], [[id(9), id(8)], 1])
  d.feed([id(9)], [f.readVersion(words(1))]); d.feed([id(9)], [f.readVersion(words(1))]); await tick(); await tick()
  assert.deepEqual([read, names.get(id(9))], [[id(1)], { name: 'Park', about: 'A day.' }])
  // the server knows one that no list shows any more: it is read, not made again
  const e = f.createDescriptions({ describe: async () => f.readVersion(words(4)), words: async w => { read.push(w); return { task: 'describe', name: 'Old', about: 'One.' } }, publish: n => { names = n } })
  e.feed([id(7)], []); await tick(); await tick()
  assert.deepEqual([read.at(-1), names.get(id(7)).name], [id(4), 'Old'])
})

test('the player shows one video at a time and gives every private address back', async () => {
  const live = new Set(), views = []
  let n = 0
  const p = f.createPlayer({ publish: v => views.push(v), describe: () => 'no', makeUrl: () => { live.add(++n); return n }, revokeUrl: u => live.delete(u) })
  let slow
  const first = p.load('a', () => new Promise(done => { slow = done }))
  await p.load('b', async () => ({ video: 1, captions: 2 }))
  slow({ video: 1 }); await first
  assert.deepEqual([views.at(-1).key, live.size], ['b', 2])                                                              // the late one is dropped
  await p.load('c', async () => { throw new Error('x') })
  assert.deepEqual([views.at(-1).notice, live.size], ['no', 0])
  await p.load('d', async () => ({ video: 1 })); p.close()
  assert.equal(live.size, 0)
})

/** The rules of the real one, which the browser test proves against IndexedDB. */
function book(rows = new Map()) {
  let known = new Set(), on = true
  return { rows, async baseline(kind, ids) { if (known.has(kind)) return false; known.add(kind); for (const x of ids) rows.set(x, 'done'); return true },
    async claim(x) { if (rows.has(x)) return false; rows.set(x, 'claimed'); return true }, async done(x) { rows.set(x, 'done') }, async release(x) { if (rows.get(x) === 'claimed') rows.delete(x) },
    async isOn() { return on }, async setOn(v) { on = v; if (v) known = new Set() }, close() {} }
}
const item = (n, get = async () => 'blob' + n) => ({ id: 'b:' + n, name: n + '.mp4', get })

test('automatic download: never the past, each new video once, and off means off', async () => {
  const b = book(), saved = [], make = () => f.createAutoDownload({ ledger: Promise.resolve(b), saveFile: (_, name) => saved.push(name) })
  let a = make()
  await a.offer('build', [item(1), item(2)])
  assert.deepEqual(saved, [])
  void a.offer('build', [item(1), item(2), item(3)]); await a.offer('build', [item(3)])
  assert.deepEqual(saved, ['3.mp4'])
  await a.offer('version', [item('v1')])
  assert.deepEqual(saved, ['3.mp4'])                                                          // each kind starts with its own past
  await a.offer('build', [item(4, async () => { throw new Error('offline') })])
  a.close(); a = make()                                                                       // the page is opened again
  await a.offer('build', [item(3), item(4)])
  assert.deepEqual(saved, ['3.mp4', '4.mp4'])
  await b.setOn(false); await a.offer('build', [item(5)])
  await b.setOn(true); await a.offer('build', [item(5)])                                     // on again: from now on
  await a.mark('b:6'); await a.offer('build', [item(5), item(6), item(7)])
  assert.deepEqual(saved, ['3.mp4', '4.mp4', '7.mp4'])
})

test('two open pages save a video once, and a browser that cannot remember saves nothing by itself', async () => {
  const b = book(), saved = [], pages = [1, 2].map(() => f.createAutoDownload({ ledger: Promise.resolve(b), saveFile: (_, n) => saved.push(n) }))
  await pages[0].offer('build', [])
  await Promise.all(pages.map(p => p.offer('build', [item(1)])))
  assert.deepEqual(saved, ['1.mp4'])
  assert.equal(await f.openDownloadLedger({ owner: 'me', project: 'p', idb: undefined }), null)
  assert.equal(await f.openDownloadLedger({ owner: 'me', project: 'p', idb: { open() { throw new Error('blocked') } } }), null)
  const none = f.createAutoDownload({ ledger: Promise.resolve(null), saveFile: () => saved.push('no') })
  await none.offer('build', []); await none.offer('build', [item(2)])
  assert.deepEqual(saved, ['1.mp4'])
})

test('Studio sends exactly the approved settings and reads a refusal’s line, never its text', async () => {
  const sent = []
  let answer = new Response(JSON.stringify(version({ version_id: id(5) })), { status: 202 })
  const api = createVideoApi({ tokenProvider: async () => 'token', fetcher: async (url, o) => { sent.push([url, o]); return answer }, r184Ledger: true, ownerTokenProvider: async () => 'x' })
  const films = api.films(id(1)), ask = { kind: 'film', quote_id: id(9), logo: { image: SHA, appearances: [] }, voice: null, words: null }
  assert.equal((await films.approve(ask, { digest: SHA, maxMicro: 540000 }, id(5))).id, id(5))
  assert.deepEqual(JSON.parse(sent[0][1].body), { ...ask, version_id: id(5), settings_digest: SHA, maximum_micro: 540000 })
  answer = new Response(JSON.stringify(version({ version_id: id(6) })), { status: 202 })
  await assert.rejects(films.approve(ask, { digest: SHA, maxMicro: 540000 }, id(5)))
  answer = new Response(JSON.stringify({ detail: 'secret words', code: 'shot_unknown', line: 3, shot: 'x' }), { status: 422 })
  await assert.rejects(films.preview(ask), e => e.code === 'shot_unknown' && e.line === 3 && e.shot === undefined && f.versionProblem(e) === 'Line 3: The script names a shot that this video does not have.' && !e.message.includes('secret'))
  await assert.rejects(films.uploadLogo({ type: 'image/svg+xml', size: 5 }))
  assert.equal(sent.length, 3)
})
