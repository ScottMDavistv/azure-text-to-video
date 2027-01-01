import assert from 'node:assert/strict'
import test from 'node:test'
import { checkText, createFilmChecks, heldItems, mayBeSeen, readFilmCheck, safetyText, timeLeft } from '../src/contentSafety.mjs'
import { createAutoDownload, versionProblem } from '../src/filmVersions.mjs'
import { createVideoApi, VideoApiError } from '../src/secureJourney.mjs'

const row = over => ({ field: 'shot', number: 3, language: null, category: 'violence', level: 4, ...over })
const refusal = (code, where) => Object.assign(new VideoApiError(422, 'x'), { code, ...(where ? { where } : {}) })

test('a refusal names the field, what was found and how strong, once for each field', () => {
  const t = safetyText(refusal('content_refused', [row({ level: 4 }), row({ level: 6 }), row({ field: 'picture', category: 'sexual', level: 2 }), row({ field: 'line', language: 'fr', number: 4, category: 'self_harm' }), row({ field: 'look', number: null, category: 'hate' })]))
  assert.equal(t, 'Not allowed by the content check. Shot 3, the prompt: violence, high. Shot 3, a reference image: sexual content, low. French, line 4: self-harm, medium. Look and style: hate, medium. Change it, then try again. Nothing was made or charged.')
})
test('not checked reads differently, and no refusal is called a finding', () => {
  const t = safetyText(refusal('content_unchecked', [row({ category: null, level: null }), row({ field: 'line', language: 'uk', number: null, category: null, level: null })]))
  assert.match(t, /^Could not be checked.*Shot 3, the prompt; Ukrainian\..*does not mean that anything is wrong/)
  assert.ok(!/Not allowed/.test(t))
  assert.match(safetyText(refusal('safety_limit_reached')), /midnight UTC/)
  assert.equal(safetyText(refusal('price_changed')), null)
  assert.match(versionProblem(refusal('safety_unavailable')), /content check is not available/)
})
test('the reason and its fields come through the real request path', async () => {
  const where = [row({})], answer = { detail: 'x', code: 'content_refused', where }
  const api = createVideoApi({ apiOrigin: '', tokenProvider: async () => 't', fetcher: async () => new Response(JSON.stringify(answer), { status: 422, headers: { 'content-type': 'application/json' } }) })
  await assert.rejects(api.films('00000000-0000-4000-8000-000000000001').describe('00000000-0000-4000-8000-000000000002'), e => e.code === 'content_refused' && e.where[0].number === 3)
})

test('a held video says where and what, and never what was said or seen', () => {
  const t = checkText({ state: 'refused', findings: [{ field: 'frame', number: 68, language: null, category: 'violence', level: 4 }, { field: 'sound', number: null, language: 'fr', category: 'hate', level: 2 }] })
  assert.equal(t, 'Held back by the content check. Picture at 1:07: violence, medium. Sound, French: hate, low. It cannot be played, downloaded or used. Nothing was deleted.')
  assert.equal(checkText({ state: 'passed', findings: [] }), null)
  assert.match(checkText({ state: 'unchecked', findings: [] }), /not mean that anything is wrong/)
  for (const s of ['checking', 'refused', 'unchecked', 'waiting', undefined]) assert.equal(mayBeSeen(s && { state: s, findings: [] }), false)
  for (const s of ['before', 'passed', 'released']) assert.equal(mayBeSeen({ state: s, findings: [] }), true)
})
test('an answer about another video or with an unknown state is refused', () => {
  const good = { quote_id: 'a', version_id: null, state: 'passed', findings: [] }
  assert.equal(readFilmCheck(good, 'a', null).state, 'passed')
  for (const [d, v] of [[{ ...good, quote_id: 'b' }, null], [good, 'v'], [{ ...good, state: 'ok' }, null], [{ ...good, findings: [{ field: 'x' }] }, null], [null, null]]) assert.throws(() => readFilmCheck(d, 'a', v))
})
test('each video is asked about until it is final, and again only when somebody asks', async () => {
  const answers = { a: ['checking', 'passed'], b: ['unchecked', 'checking', 'passed'], c: [null, 'refused'] }, asked = [], timers = []
  let seen
  const settle = async () => { for (let i = 0; i < 20; i++) await null }
  const mine = createFilmChecks({ publish: m => { seen = m }, setTimer: f => timers.push(f), clearTimer: () => { timers.length = 0 },
    check: async (quote, version, again) => { asked.push(quote + (again ? '!' : '')); const s = answers[quote].shift(); if (!s) throw new Error('lost'); return { state: s, findings: [] } } })
  const items = ['a', 'b', 'c'].map(k => ({ key: k, quote: k, version: null }))
  mine.feed(items); await settle()
  assert.deepEqual([...seen].map(([k, v]) => k + v.state), ['achecking', 'bunchecked', 'cwaiting'])
  mine.feed([...items]); await settle()
  assert.equal(asked.length, 3)                                      // the same list again asks nothing
  timers.pop()(); await settle()
  assert.deepEqual(asked.slice(3), ['a', 'c'])
  assert.equal(timers.length, 0)                                     // everything is final: no more questions
  mine.again('b'); await settle()
  assert.deepEqual(asked.slice(5), ['b!'])
  timers.pop()(); await settle()
  assert.deepEqual(asked.slice(6), ['b'])
  assert.equal(seen.get('b').state, 'passed')
  mine.close()
})
test('what is held back does not download by itself, and is not forgotten', async () => {
  const claimed = [], saved = [], book = { baseline: async () => false, isOn: async () => true, claim: async id => (claimed.push(id), id), done: async () => true, release: async () => {} }
  const auto = createAutoDownload({ ledger: Promise.resolve(book), saveFile: (b, name) => saved.push(name) })
  await auto.offer('build', [{ id: 'x', name: 'x', held: true, get: async () => 1 }])
  assert.deepEqual([claimed, saved], [[], []])
  await auto.offer('build', [{ id: 'x', name: 'x', held: false, get: async () => 1 }])
  assert.deepEqual(saved, ['x'])
})
test('only what the server lets go of is offered, by the place a person sees', () => {
  const a = 'a'.repeat(64), b = 'b'.repeat(64), c = refusal('content_refused', [row({ item: a, kind: 'text' }), row({ item: b, kind: 'text' }), row({ item: a, kind: 'text' }), row({ number: 4 }), row({ number: 5, item: a, kind: 'text' }), row({ number: 5, level: 6 })])
  assert.deepEqual(heldItems(c), [{ place: 'Shot 3, the prompt', items: [{ kind: 'text', item: a }, { kind: 'text', item: b }] }])
  for (const other of [null, refusal('content_unchecked', [row({ item: a, kind: 'text' })]), refusal('content_refused', [row({ item: 'x', kind: 'text' })]), refusal('content_refused')]) assert.deepEqual(heldItems(other), [])
})
test('the new sign-in’s token is used for every step of a release, and the page’s own token for none', async () => {
  const id = '00000000-0000-4000-8000-000000000001', item = 'c'.repeat(64), sent = []
  const api = createVideoApi({ tokenProvider: async () => 'page', freshTokenProvider: async () => 'fresh', fetcher: async (url, o) => {
    sent.push([o.method, url.split('/').slice(3).join('/'), o.headers.Authorization, o.body ?? ''])
    return new Response(JSON.stringify(url.endsWith('viewings') ? { viewing_id: id, item, ends_at: '2027-01-01T00:00:00+00:00' } : { item, released: true }), { status: 200, headers: { 'content-type': 'application/json' } }) } }).films(id)
  const fresh = await api.signInAgain()
  await api.releaseItem({ kind: 'text', item, reason: 'a kite' }, fresh)
  await api.beginViewing(id, null, item, fresh)
  await api.releaseFilm(id, item, 'a kite', fresh)
  assert.deepEqual(sent.map(r => r.slice(0, 3)), [['POST', 'content-overrides', 'Bearer fresh'], ['POST', 'film-viewings', 'Bearer fresh'], ['POST', `film-viewings/${id}/release`, 'Bearer fresh']])
  assert.equal(JSON.parse(sent[2][3]).looked, true)
  assert.ok(sent.every(r => !r[1].includes('fresh') && !r[3].includes('fresh')))
  await assert.rejects(createVideoApi({ tokenProvider: async () => 'page' }).films(id).signInAgain())
})
test('seconds in a row are said once', () => {
  const frame = (number, over) => ({ field: 'frame', number, language: null, category: 'violence', level: 4, ...over })
  const t = checkText({ state: 'refused', findings: [frame(1), frame(2), frame(2), frame(3), frame(9), frame(3, { category: 'hate', level: 2 })] })
  assert.match(t, /^Held back by the content check\. Picture from 0:00 to 0:02: violence, medium\. Picture at 0:08: violence, medium\. Picture at 0:02: hate, low\. It cannot/)
})
test('a picture too large to be checked says which one and what to do', () => {
  assert.match(safetyText(refusal('picture_too_large_to_check', [row({ field: 'picture', number: 2, category: null, level: null })])), /^Shot 2, a reference image: too large.*smaller picture/)
})
test('a private look ends by itself after twenty minutes, whatever the clock does', () => {
  const asked = Date.parse('2027-01-01T10:00:00Z')
  assert.equal(timeLeft(asked, asked), 1200000)
  assert.equal(timeLeft(asked, asked + 1199999), 1)
  for (const now of [asked + 1200000, asked + 9e9, asked - 1]) assert.equal(timeLeft(asked, now), 0)
})
test('one press of "Check again" asks once, also when the answer is lost', async () => {
  const asked = [], timers = [], settle = async () => { for (let i = 0; i < 20; i++) await null }
  const mine = createFilmChecks({ publish: () => {}, setTimer: f => timers.push(f), clearTimer: () => { timers.length = 0 },
    check: async (quote, version, again) => { asked.push(again); if (again) throw new Error('lost'); return { state: 'unchecked', findings: [] } } })
  mine.feed([{ key: 'a', quote: 'a', version: null }]); await settle()
  mine.again('a'); await settle()
  while (timers.length) { timers.pop()(); await settle() }
  assert.deepEqual(asked, [false, true, false])
  mine.close()
})
test('what could not be checked beside a refusal is called that, not a finding', () => {
  assert.match(safetyText(refusal('content_refused', [row({}), row({ number: 4, category: null, level: null })])), /Shot 3, the prompt: violence, medium\. Shot 4, the prompt: could not be checked\./)
})
