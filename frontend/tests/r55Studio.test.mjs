import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import * as f from '../src/filmVersions.mjs'
import { placedLogo, shownPart, treatPixels } from '../src/logoLook.mjs'
import { wakingWait } from '../src/studioProjectCache.mjs'
import { checkDone } from '../src/ledgerResume.mjs'
import { VideoApiError } from '../src/secureJourney.mjs'

const id = n => '00000000-0000-4000-8000-' + String(n).padStart(12, '0'), SHA = 'a'.repeat(64), T = '2026-12-29T18:00:00+00:00'
const MONEY = { spent_micro: 0, reserved_micro: 0, daily_micro: 1, preview_spent_micro: 0, preview_reserved_micro: 0, preview_daily_micro: 1, stored_bytes: 1, storage_bytes: 100 }
const one = (over = {}) => ({ version_id: id(2), kind: 'one', quote_id: id(9), seconds: 20, state: 'ready', reason: null, created_at: T, ended_at: T, maximum_micro: 200000, settings_digest: SHA, notes: null,
  settings: { one: { from: id(1), languages: ['en', 'fr'], captions: true, files: [] } }, files: [{ name: 'voice-all.mp4', size_bytes: 5 }], ...over })

test('the one file of a finished voice-over is read with its source and languages', () => {
  const v = f.readVersion(one())
  assert.deepEqual(v.one, { from: id(1), languages: ['en', 'fr'], captions: true })
  assert.equal(f.versionTitle(v), 'One file with English and French')
  for (const bad of [{ settings: {} }, { kind: 'voice' }, { settings: { one: { from: 'x', languages: ['en'], captions: true } } }, { settings: { one: { from: id(1), languages: ['xx'], captions: true } } }]) assert.throws(() => f.readVersion(one(bad)))
})

test('a server without the new parts reads as before', () => {
  const list = over => f.readVersionList({ versions: [], money: MONEY, as_of: T, ...over })
  assert.deepEqual([list().oneFile, list().filmMicro, list().hd], [false, null, null])
  assert.deepEqual([list({ one_file: true }).oneFile, list({ prices: { film: 5 } }).filmMicro], [true, 5])
})

test('a version that was not made is shown only while it is the last one tried, and can be put away', () => {
  const v = (n, state, day) => ({ id: n, state, createdAt: `2026-12-${day}T00:00:00Z` })
  const ids = (...a) => f.shownVersions(...a).map(x => x.id)
  assert.deepEqual(ids([v('c', 'failed', 31), v('b', 'ready', 30), v('a', 'failed', 29)]), ['c', 'b'])
  assert.deepEqual(ids([v('d', 'approved', 31), v('c', 'failed', 30)]), ['d'])
  assert.deepEqual(ids([v('c', 'expired', 31), v('b', 'failed', 30)], new Set(['c'])), [])
  assert.deepEqual(ids([v('b', 'ready', 30)], new Set(['b'])), ['b'])                       // only messages can be put away
})

test('a server that is starting is read again for about three minutes, a refusal never', () => {
  let n = 0, all = 0
  for (let w; (w = wakingWait(new VideoApiError(503, 'x'), n)) !== null; n++) all += w
  assert.ok(all > 150000 && all < 240000)
  for (const status of [400, 401, 403, 404, 409, 422, 500]) assert.equal(wakingWait(new VideoApiError(status, 'x'), 0), null)
  assert.ok(wakingWait(new TypeError('network'), 0) && wakingWait(new Error('session changed'), 0) === null)
})

const fill = (w, h, at) => { const p = new Uint8ClampedArray(w * h * 4); for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) p.set(at(x, y), (y * w + x) * 4); return p }
const inside = (x, y) => x > 1 && x < 8 && y > 1 && y < 8
test('the page knows a see-through logo, a plain background, a busy one and a white box', () => {
  const both = { remove_background: true, white: true }, none = { remove_background: false, white: false }
  const clear = fill(10, 10, (x, y) => inside(x, y) ? [200, 0, 0, 255] : [0, 0, 0, 0])
  const plain = fill(10, 10, (x, y) => inside(x, y) ? [200, 0, 0, 255] : [255, 255, 255, 255])
  const busy = fill(10, 10, (x, y) => [x * 25, y * 25, 0, 255])
  let t = treatPixels(clear, 10, 10, { remove_background: true, white: false })
  assert.deepEqual([t.clear, t.busy, t.box], [true, false, false])
  assert.deepEqual(t.pixels, clear)                                                           // nothing is taken away
  assert.deepEqual(shownPart(clear, 10, 10), { x: 2, y: 2, width: 6, height: 6 })
  t = treatPixels(plain, 10, 10, both)
  assert.deepEqual([t.clear, t.box], [false, false])
  assert.deepEqual([...t.pixels.slice(0, 4)], [255, 255, 255, 0])
  assert.deepEqual([...t.pixels.slice(33 * 4, 33 * 4 + 4)], [255, 255, 255, 255])
  assert.equal(treatPixels(plain, 10, 10, { remove_background: false, white: true }).box, true)
  assert.deepEqual([treatPixels(busy, 10, 10, both).busy, treatPixels(busy, 10, 10, both).box], [true, true])
  assert.deepEqual(treatPixels(plain, 10, 10, none).pixels, plain)
  assert.equal(shownPart(new Uint8ClampedArray(400), 10, 10), null)
})

test('the logo stands on the page where the server puts it', () => {
  // the same numbers as backend/tests/test_r55_studio.py
  assert.deepEqual(placedLogo({ width: 400, height: 100 }, 20, 'bottom-right'), { x: 973, y: 605, width: 256, height: 64 })
  assert.deepEqual(placedLogo({ width: 301, height: 51 }, 18, 'top-left'), { x: 51, y: 51, width: 230, height: 38 })
  assert.deepEqual(placedLogo({ width: 100, height: 100 }, 48, 'center'), { x: 333, y: 53, width: 614, height: 614 })
  assert.equal(placedLogo({ width: 100, height: 200 }, 80, 'center'), null)
})

test('a key check that is still open is waited for and only read', async () => {
  const end = new Date(Date.now() + 60000).toISOString(), says = []
  const look = [{ renderAttested: false, policyAttested: false }, null, { renderAttested: true, policyAttested: false }, { renderAttested: true, policyAttested: true }]
  const api = { status: async () => { const c = look.shift(); if (!c) throw new VideoApiError(503, 'x'); return { check: { challengeId: 'c', expiresAt: end, ...c } } } }      // no run and no preview: they would throw
  assert.equal(await checkDone(api, 'c', { signal: new AbortController().signal, onProgress: t => says.push(t), sleep: async () => {} }), 'c')
  assert.equal(says.length, 3)
  await assert.rejects(checkDone({ status: async () => ({ check: null }) }, 'c', { signal: new AbortController().signal }))
})

test('a part is shown only when the server says plainly that it is on', async () => {
  const { readVersionList } = await import('../src/filmVersions.mjs')
  const plain = { versions: [], as_of: '2027-01-02T03:00:00+00:00', money: { spent_micro: 0, reserved_micro: 0, daily_micro: 1, preview_spent_micro: 0, preview_reserved_micro: 0, preview_daily_micro: 1, stored_bytes: 0, storage_bytes: 1 } }
  const on = d => { const { segments, work, amounts, keys } = readVersionList({ ...plain, ...d }); return [segments, work, amounts, keys] }
  assert.deepEqual(on({}), [false, false, false, false])
  assert.deepEqual(on({ work: 'true', amounts: 1, keys: null }), [false, false, false, false])
  for (const [i, k] of ['segments', 'work', 'amounts', 'keys'].entries()) assert.deepEqual(on({ [k]: true }), [0, 1, 2, 3].map(n => n === i))
})

test('Studio, the release notes and the scripts name the same two folders that must stay on ADMIN\'s PC', () => {
  const read = p => readFileSync(new URL(p, import.meta.url), 'utf8')
  const page = read('../src/FilesOnPc.tsx'), notes = read('../../docs/release-5.5.0.md'), pages = read('../src/StudioPages.tsx')
  for (const [folder, script] of [['.r55-rollout', '../../deploy/r55/Rollout.psm1'], ['.r55-voice-back', '../../deploy/r55/voice_job.ps1']]) {
    assert.ok(page.includes(`'${folder}'`) && notes.includes(`\`${folder}\``) && read(script).includes(`'${folder}'`), folder)
  }
  assert.ok(page.includes('Never delete') && notes.includes('Never delete') && /page === 'money'[\s\S]{0,900}<FilesOnPc \/>/.test(pages))
})
