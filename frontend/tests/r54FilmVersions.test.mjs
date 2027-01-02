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
  const seen = { kind: 'film', quote_id: id(9), settings_digest: SHA, maximum_micro: 5, probably_too_long: [], money: MONEY, approve_before: T }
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
  const refused = Object.assign(new VideoApiError(422, 'x'), { code: 'daily_limit_reached' }), named = Object.assign(new VideoApiError(503, 'x'), { code: 'versions_unavailable' })
  await assert.rejects(f.approveOnce(films([refused]), {}, {}, 'three'), refused)
  assert.equal(calls.length, 5)
  await assert.rejects(f.approveOnce(films([named, named]), {}, {}, 'named'), e => e.lost === true)                 // a 503 with a name is as unsure as one without
  await assert.rejects(f.approveOnce(films([Object.assign(new VideoApiError(503, 'x'), { intakePaused: true })]), {}, {}, 'paused'), e => e.intakePaused)
  // after a lost answer even a clear refusal of the second request proves nothing about the first
  await assert.rejects(f.approveOnce(films([new TypeError('network'), refused]), {}, {}, 'four'), e => e.lost === true)
})

const at = ms => new Date(ms).toISOString()
/** A server that makes one version for one ID and one of a film at a time, by its own clock, as the real one does. */
function server() {
  const made = new Map(), s = { made, sent: 0, lose: 0, down: 0, now: 1e12, late: [], async list() { return { versions: [], money: null, asOf: at(s.now) } },
    read: async id => { if (!made.has(id)) throw new VideoApiError(404, 'x'); return made.get(id) },
    preview: async ask => ({ digest: ask.logo.image, maxMicro: 5, tooLong: [], before: at(s.now + 900000) }),
    arrive(ask, seen, id) {
      if (made.has(id)) return made.get(id)
      if ([...made.values()].some(v => v.video === ask.quote_id && v.state === 'approved')) throw Object.assign(new VideoApiError(409, 'x'), { code: 'another_being_made' })
      if (s.now >= Date.parse(seen.before) - 60000) throw Object.assign(new VideoApiError(422, 'x'), { code: 'approval_too_late' })
      made.set(id, { id, video: ask.quote_id, state: 'approved' })
      return made.get(id)
    },
    approve: async (ask, seen, id) => {
      s.sent++
      if (s.down > 0) { s.down--; s.late.push(() => s.arrive(ask, seen, id)); throw new TypeError('network') }
      const v = s.arrive(ask, seen, id)
      if (s.lose > 0) { s.lose--; throw Object.assign(new VideoApiError(503, 'x'), { code: 'versions_unavailable' }) }
      return v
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

const wait = () => new Promise(done => setTimeout(done, 40))
/** Tabs of one browser: they share its storage and hear of each other's changes. */
function browser(s, owner = 'me', store = memory()) {
  const looks = new Set()
  const open = store.open, told = () => ({ ...open(), setItem: (k, v) => { open().setItem(k, v); for (const l of looks) setImmediate(l) }, removeItem: k => { open().removeItem(k); for (const l of looks) setImmediate(l) } })
  return { store, tab() {
    const t = { shown: [], changed: 0 }
    t.api = f.createApprovals({ films: s, storage: told, owner, project: 'p', publish: w => t.shown.push(w.map(x => x.id)), changed: () => { t.changed++ }, listen: (_, l) => { looks.add(l); return () => looks.delete(l) },
      sleep: () => new Promise(done => setTimeout(done, 5)) })
    t.api.start()
    return t
  } }
}
const OTHER = { ...ASK, logo: { image: 'c'.repeat(64) } }

test('an approval that was made, but answered 503 with a name, is found by its ID', async () => {
  const s = server(), b = browser(s), t = b.tab(), seen = await f.prepare(s, 'p', ASK)
  s.lose = 2
  await assert.rejects(t.api.send(seen), e => e.lost)
  assert.ok(t.shown.some(x => x[0] === seen.id))
  await wait()
  assert.deepEqual([s.made.size, t.shown.at(-1), t.changed, b.store.map.size], [1, [], 1, 0])
  t.api.close()
})

test('a request that is still on its way is never given up by this computer’s clock', async () => {
  const s = server(), b = browser(s), t = b.tab(), seen = await f.prepare(s, 'p', ASK)
  s.down = 2
  await assert.rejects(t.api.send(seen), e => e.lost)
  assert.ok(!JSON.stringify([...b.store.map]).includes(SHA))                                   // the browser keeps the ID, not the settings
  const real = Date.now
  try { Date.now = () => real() + 9e9; await wait() } finally { Date.now = real }
  assert.deepEqual(t.shown.at(-1), [seen.id])                                                  // a missing record and a late local clock decide nothing
  t.api.close()
  const again = b.tab(); await wait()                                                           // the page is opened again
  assert.deepEqual(again.shown.at(-1), [seen.id])
  s.late[0](); await wait()                                                                     // now it arrives
  assert.deepEqual([again.shown.at(-1), s.made.size], [[], 1])
  again.api.close()
})

test('only the server’s clock ends the wait, and then the late request makes nothing', async () => {
  const s = server(), b = browser(s), t = b.tab(), seen = await f.prepare(s, 'p', ASK)
  s.down = 2
  await assert.rejects(t.api.send(seen), e => e.lost)
  s.now = Date.parse(seen.preview.before) + 60000; await wait()
  assert.deepEqual(t.shown.at(-1), [seen.id])
  s.now += 61000; await wait()
  assert.deepEqual(t.shown.at(-1), [])
  assert.throws(() => s.late[0](), e => e.code === 'approval_too_late')
  assert.equal(s.made.size, 0)
  t.api.close()
})

test('a second tab with other settings waits for the first one’s approval', async () => {
  const s = server(), b = browser(s), one = b.tab(), two = b.tab()
  const first = await f.prepare(s, 'p', ASK), second = await f.prepare(s, 'p', OTHER)           // both have a price already
  s.down = 2
  await assert.rejects(one.api.send(first), e => e.lost)
  await tick(); await tick()
  assert.deepEqual(two.shown.at(-1), [first.id])                                               // the other tab knows at once
  const sent = s.sent
  await assert.rejects(two.api.send(second), e => e.code === 'unconfirmed' && !e.lost)
  assert.equal(s.sent, sent)                                                                    // nothing left this browser
  s.late[0](); await wait()
  await assert.rejects(two.api.send(second), e => e.code === 'another_being_made')              // and the server says the same to any browser
  assert.deepEqual([s.made.size, two.shown.at(-1)], [1, []])
  s.made.get(first.id).state = 'ready'
  assert.equal((await two.api.send(second)).id, second.id)
  one.api.close(); two.api.close()
  const stranger = browser(s, 'someone else', b.store).tab()
  assert.deepEqual(stranger.shown.at(-1), [])
  stranger.api.close()
})

test('the same question to a service is asked and paid once', async () => {
  const s = server(), run = () => f.smallTask(s, 'p', ASK, { sleep: async () => { for (const v of s.made.values()) v.state = 'ready' } })
  const [a, b] = [await run(), await run()]
  assert.deepEqual([a.id === b.id, s.sent], [true, 1])
})

test('an accepted request is never called lost, however long it stands in line', async () => {
  let n = 0
  const waited = [], looks = []
  const read = async () => ({ state: ++n > 900 ? 'ready' : 'approved', reason: null })                 // 45 minutes and more
  assert.equal((await f.finished(read, 'x', { sleep: async ms => { waited.push(ms) }, waits: k => looks.push(k) })).state, 'ready')
  assert.deepEqual([n, waited[0], waited.at(-1), looks.length], [901, 3000, 9000, 900])
  assert.ok(waited.reduce((a, b) => a + b, 0) > 45 * 60000)
  const stop = new AbortController()
  await assert.rejects(f.finished(async () => ({ state: 'approved', reason: null }), 'x', { signal: stop.signal, sleep: async () => { stop.abort() } }), e => e.name === 'AbortError')
})

test('the line in front counts what is waited for, never a description', () => {
  const at = m => `2026-12-31T15:${String(m).padStart(2, '0')}:00+00:00`
  const v = (n, m, over = {}) => f.readVersion(words(n, { state: 'approved', files: [], created_at: at(m), ended_at: null, settings: { words: { task: 'translate', script: SHA, to: ['fr'] } }, ...over }))
  const all = [v(1, 1, { settings: { words: { task: 'describe', script: SHA } } }), v(2, 2), v(3, 3), v(4, 4), v(5, 1, { state: 'ready', files: [{ name: 'words.json', size_bytes: 1 }] })]
  assert.deepEqual([f.ahead(all, id(3)), f.ahead(all, id(2)), f.ahead(all, id(9))], [1, 0, null])
})

test('every reason the server can give has its own words', async () => {
  const { readFile } = await import('node:fs/promises')
  const source = await readFile(new URL('../../gateway/studio_durable_gateway/versions.py', import.meta.url), 'utf8')
  const block = source.slice(source.indexOf('REASONS = frozenset'), source.indexOf('STATES = frozenset'))
  const codes = [...block.matchAll(/"([a-z_]+)"/g)].map(m => m[1])
  assert.ok(codes.length > 45)
  const general = f.reasonText('something_new')
  assert.deepEqual(codes.filter(c => f.reasonText(c) === general), [])
  assert.deepEqual([f.reasonCode('version_unexpected'), f.reasonCode(null), f.reasonCode('<b>')], ['version_unexpected', 'none', 'none'])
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

test('5.4.2: a part that is not turned on is said as such and not asked for again', async () => {
  const off = [[404, true], [405, false], [405, true]]
  for (const [status, reading] of off) assert.equal(f.notTurnedOn(new VideoApiError(status, 'x'), reading), true)
  assert.equal(f.notTurnedOn({ status: 503, code: 'versions_off' }), true)
  // a real refusal, a missing video and a lost answer are not "off"
  for (const cause of [{ status: 404, code: 'not_found' }, { status: 503 }, { status: 0 }, { status: 403 }, undefined]) assert.equal(f.notTurnedOn(cause, true), false)
  assert.equal(f.notTurnedOn({ status: 404 }), false)
  assert.equal(f.versionProblem({ status: 405 }), 'This is not turned on yet.')
  assert.equal(f.versionProblem({ status: 0 }), 'This could not be confirmed. Try again; asking twice is safe.')
  for (const status of [404, 405]) {
    const shown = [], timers = []
    const watch = f.createVersionWatch({ list: async () => { throw new VideoApiError(status, 'x') }, publish: v => shown.push(v), setTimer: (fn, ms) => { timers.push([fn, ms]); return timers.length }, clearTimer() {} })
    watch.refresh(); await tick(); await tick()
    assert.deepEqual([shown.at(-1).off, shown.at(-1).problem, timers.length], [true, '', 0])
    watch.close()
  }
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
  let known = new Set(), on = true, n = 0
  return { rows, async baseline(kind, ids) { if (known.has(kind)) return false; known.add(kind); for (const x of ids) rows.set(x, 'done'); return true },
    async claim(x) { if (rows.has(x)) return null; rows.set(x, ++n); return n }, async done(x, mine) { if (rows.get(x) !== mine) return false; rows.set(x, 'done'); return true },
    async release(x, mine) { if (rows.get(x) === mine) rows.delete(x) }, async mark(x) { rows.set(x, 'done') },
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

test('a tab that wakes up late, a hand download and another person each save nothing more', async () => {
  const b = book(), saved = []
  let go
  const slow = f.createAutoDownload({ ledger: Promise.resolve(b), saveFile: () => saved.push('slow') }), quick = f.createAutoDownload({ ledger: Promise.resolve(b), saveFile: () => saved.push('quick') })
  await slow.offer('build', [])
  const first = slow.offer('build', [item(1, () => new Promise(done => { go = done }))]); await tick(); await tick()
  b.rows.delete('b:1')                                                                          // its claim was too old and is taken over
  await quick.offer('build', [item(1)])
  go('late'); await first
  assert.deepEqual([saved, b.rows.get('b:1')], [['quick'], 'done'])
  const second = slow.offer('build', [item(2, () => new Promise(done => { go = done }))]); await tick(); await tick()
  await quick.mark('b:2'); go('late'); await second
  assert.deepEqual([saved, b.rows.get('b:2')], [['quick'], 'done'])
  const gone = f.createAutoDownload({ ledger: Promise.resolve(b), saveFile: () => saved.push('gone'), allowed: async () => false })
  await gone.offer('build', [item(3)])
  assert.deepEqual([saved, b.rows.has('b:3')], [['quick'], false])
  // signed out, or the page closed, while the browser was writing its note
  for (const [n, end] of [[4, 'signed out'], [5, 'closed']]) {
    let signedIn = true, write
    const late = { ...b, done: async (x, mine) => { await new Promise(done => { write = done }); return b.done(x, mine) } }
    const page = f.createAutoDownload({ ledger: Promise.resolve(late), saveFile: () => saved.push(end), allowed: async () => signedIn })
    const job = page.offer('build', [item(n)])
    while (!write) await tick()
    if (end === 'closed') page.close(); else signedIn = false
    write(); await job
    assert.deepEqual([saved, b.rows.get('b:' + n)], [['quick'], 'done'], end)
  }
})

test('Studio sends exactly the approved settings and reads a refusal’s line, never its text', async () => {
  const sent = []
  let answer = new Response(JSON.stringify(version({ version_id: id(5) })), { status: 202 })
  const api = createVideoApi({ tokenProvider: async () => 'token', fetcher: async (url, o) => { sent.push([url, o]); return answer }, r184Ledger: true, ownerTokenProvider: async () => 'x' })
  const films = api.films(id(1)), ask = { kind: 'film', quote_id: id(9), logo: { image: SHA, appearances: [] }, voice: null, words: null }
  assert.equal((await films.approve(ask, { digest: SHA, maxMicro: 540000, before: T }, id(5))).id, id(5))
  assert.deepEqual(JSON.parse(sent[0][1].body), { ...ask, version_id: id(5), settings_digest: SHA, maximum_micro: 540000, approve_before: T })
  answer = new Response(JSON.stringify(version({ version_id: id(6) })), { status: 202 })
  await assert.rejects(films.approve(ask, { digest: SHA, maxMicro: 540000, before: T }, id(5)))
  answer = new Response(JSON.stringify({ detail: 'secret words', code: 'shot_unknown', line: 3, shot: 'x' }), { status: 422 })
  await assert.rejects(films.preview(ask), e => e.code === 'shot_unknown' && e.line === 3 && e.shot === undefined && f.versionProblem(e) === 'Line 3: The script names a shot that this video does not have.' && !e.message.includes('secret'))
  await assert.rejects(films.uploadLogo({ type: 'image/svg+xml', size: 5 }))
  assert.equal(sent.length, 3)
})

test('the way back from 5.5: every version that its real code wrote is read, and none of it is asked for again', async () => {
  const { readFile } = await import('node:fs/promises')
  const all = JSON.parse(await readFile(new URL('../../gateway/tests/fixtures/r55-versions.json', import.meta.url), 'utf8'))
  const as = name => { const { versions, money, as_of } = all[name][2]; return f.readVersionList({ versions, money, as_of }) }          // as this gateway gives it
  assert.equal(as('old').versions.length, 1)
  const list = as('mixed').versions, n = k => list.find(v => v.id.endsWith(String(k)))
  assert.equal(list.length, 5)
  assert.equal(f.versionTitle(n(2)), 'One file with English, French and Arabic')
  assert.deepEqual([n(2).one.from, n(4).files.includes('voice-all.mp4')], [n(1).id, true])
  assert.deepEqual([1, 3, 4].map(k => f.ownVoice(n(k))), [true, false, true])          // another voice or tone is not kept under a new logo by itself
  assert.throws(() => f.readVersion({ ...all['version 1'][2], kind: 'one' }))
})
