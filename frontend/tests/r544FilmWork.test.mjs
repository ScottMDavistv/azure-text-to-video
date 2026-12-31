import assert from 'node:assert/strict'
import test from 'node:test'
import * as w from '../src/filmWork.mjs'

const lines = [{ shot: 1, text: { en: 'One.' } }, { shot: 2, text: { en: 'Two.' } }, { shot: null, text: { en: 'After.' } }]
const memory = () => { const m = new Map(); return { m, open: () => ({ getItem: k => m.get(k) ?? null, setItem: (k, v) => { m.set(k, v) }, removeItem: k => { m.delete(k) }, key: i => [...m.keys()][i] ?? null, get length() { return m.size } }) } }

test('one file fills in every language, whoever wrote it', () => {
  const text = '\uFEFFFrench\r\nLine 1: Un.\r\nLine 2:  Deux  et\r\n demi.\r\nLine 3: Après.\r\n\r\n== Japanese ==\nShot 1: 一。\nshot 2: 二。\nLine 3: 後。\n\nde:\nShot 2: Zwei.\nShot 1: Eins.\nLine 3: Danach.\n'
  const file = w.readLanguageFile(text)
  assert.deepEqual(w.matchLanguages(file, lines, 'en'), { fr: ['Un.', 'Deux et demi.', 'Après.'], ja: ['一。', '二。', '後。'], de: ['Eins.', 'Zwei.', 'Danach.'] })
  assert.equal(w.scriptOf(file, 'en'), null)
  const whole = w.readLanguageFile('English\nShot 1: One.\nShot 2: Two.\n\nFrench\nShot 1: Un.\nShot 2: Deux.')
  assert.equal(w.scriptOf(whole, 'en'), 'Shot 1: One.\n\nShot 2: Two.')
  assert.deepEqual(w.matchLanguages(whole, lines.slice(0, 2), 'en'), { fr: ['Un.', 'Deux.'] })
})

test('a file without a language name is a script, as before', () => {
  for (const text of ['Shot 1: One.\nShot 2: Two.', 'Welcome.\n\nit\nis', 'We speak French here.\nShot 1: x']) assert.equal(w.readLanguageFile(text), null, text)
})

test('a file that does not match changes nothing and says where', () => {
  const says = (text, what) => assert.throws(() => w.matchLanguages(w.readLanguageFile(text), lines, 'en'), e => e.file === true && what.test(e.message) && /Nothing was changed/.test(e.message), text)
  says('French\nShot 1: Un.\nLine 3: Après.', /French: no text for shot 2/)
  says('French\nShot 1: Un.\nShot 2:\nLine 3: Après.', /no text for shot 2/)
  says('French\nShot 1: Un.\nShot 2: Deux.\nLine 3: A.\nShot 7: Sept.', /has no shot 7/)
  says('French\nShot 1: Un.\nLine 1: Un.\nShot 2: Deux.\nLine 3: A.', /line 1 is there twice/)
  says('French\nShot 1: Un.\nFrench\nShot 2: Deux.', /in the file twice/)
  says('French\nUn.', /start every text with/)
  says('Hello\nFrench\nShot 1: Un.', /before its first language name/)
  says('English\nShot 1: One.', /only the script/)
  says('French\nShot 1: a\nGerman\nShot 2: b', /French: no text for shot 2, line 3\. German: no text for shot 1, line 3/)
})

test('a downloaded file comes back the same', () => {
  const all = lines.map((l, i) => ({ shot: l.shot, text: { ...l.text, fr: 'F' + i, uk: 'Привіт, ' + i } }))
  const file = w.readLanguageFile(w.writeLanguageFile(all, ['en', 'fr', 'uk']))
  assert.deepEqual(w.matchLanguages(file, all, 'en'), { fr: ['F0', 'F1', 'F2'], uk: ['Привіт, 0', 'Привіт, 1', 'Привіт, 2'] })
})

const DRAFT = { script: 'x', lines, source: 'en', chosen: ['fr'], approved: [], speaker: 'male', scene: 30, captions: true, task: { id: '00000000-0000-4000-8000-000000000001', to: ['fr'], at: 5 } }
test('a draft survives a reload, belongs to one account, project and video, and goes at sign-out', () => {
  const s = memory(), of = (owner, video = 'v') => w.voiceDraft({ storage: s.open, owner, project: 'p', video })
  assert.ok(of('me').works() && s.m.size === 0)
  of('me').write(DRAFT)
  assert.deepEqual(of('me').read(), DRAFT)
  assert.deepEqual([of('you').read(), of('me', 'other').read()], [null, null])
  s.m.set('something.else', '1')
  w.forgetDrafts(s.open)
  assert.deepEqual([...s.m.keys()], ['something.else'])
})
test('a changed or broken draft is not used, and a browser without storage is no error', () => {
  const s = memory(), d = w.voiceDraft({ storage: s.open, owner: 'me', project: 'p', video: 'v' })
  for (const bad of [{ source: 'xx' }, { chosen: ['en'] }, { chosen: ['fr', 'fr'] }, { lines: [] }, { lines: [{ shot: 1, text: { fr: 'x' } }] }, { scene: 101 }, { speaker: 'x' }, { task: { id: 'x', to: [], at: 1 } }, { captions: 1 }]) {
    d.write({ ...DRAFT, ...bad }); assert.equal(d.read(), null, JSON.stringify(bad))
  }
  d.write({ ...DRAFT, script: 'x'.repeat(1_100_000) }); assert.equal(d.read(), null)
  const none = w.voiceDraft({ storage: () => { throw new Error('blocked') }, owner: 'me', project: 'p', video: 'v' })
  none.write(DRAFT); none.clear(); w.forgetDrafts(() => { throw new Error('blocked') })
  assert.deepEqual([none.works(), none.read()], [false, null])
})

const LIKE = { from: '0:00', to: '0:04', position: 'top-left', size: 20, fade: 1, black: true }
test('shots become times, from their real lengths, and neighbours share one appearance', () => {
  const shots = [5, 10, 3, 10, 2]
  const got = w.appearancesForShots(shots, new Set([3, 5, 1, 4]), LIKE).map(r => [r.from, r.to, r.fade, r.position, r.black])
  assert.deepEqual(got, [['0:00', '0:05', 1, 'top-left', false], ['0:15', 'End', 1, 'top-left', false]])
  assert.deepEqual(w.appearancesForShots(shots, new Set([3]), LIKE).map(r => [r.from, r.to]), [['0:15', '0:18']])
  assert.deepEqual(w.appearancesForShots(shots, new Set([1, 2, 3, 4, 5]), LIKE).map(r => [r.from, r.to]), [['0:00', 'End']])
  assert.equal(w.appearancesForShots([10, 1, 10], new Set([2]), { ...LIKE, fade: 5 })[0].fade, 0.5)
  assert.throws(() => w.appearancesForShots(shots, new Set(), LIKE), /at least one shot/)
  const many = Array(26).fill(2)
  assert.equal(w.appearancesForShots(many, new Set(many.flatMap((_, i) => i % 2 || i > 23 ? [] : [i + 1])), LIKE).length, 12)
  assert.throws(() => w.appearancesForShots(many, new Set(many.flatMap((_, i) => i % 2 ? [] : [i + 1])), LIKE), /at most 12/)
})

test('a reading that failed tries again by itself, a little later each time, until it worked', async () => {
  const shown = [], timers = [], answers = [null, null, 'key', null]
  const r = w.createReading({ read: async () => { const a = answers.shift(); if (!a) throw new Error('starting'); return a }, publish: v => shown.push(v), setTimer: (f, ms) => { timers.push([f, ms]); return timers.length }, clearTimer: () => {} })
  const settle = () => new Promise(done => setImmediate(done))
  r.refresh(); await settle()
  assert.deepEqual(shown, [{ value: null, busy: true, failed: false }, { value: null, busy: false, failed: true }])
  timers[0][0](); await settle(); timers[1][0](); await settle()
  assert.deepEqual([timers.map(t => t[1]), shown.at(-1)], [[4000, 8000], { value: 'key', busy: false, failed: false }])
  r.refresh(); await settle()
  assert.deepEqual(shown.at(-1), { value: 'key', busy: false, failed: true })                  // what was read stays on the page
  r.close(); r.refresh(); await settle()
  assert.equal(answers.length, 0)
})

test('leaving the page during a look asks nothing more and leaves no loose error behind', async () => {
  const { finished } = await import('../src/filmVersions.mjs')
  const { createVideoApi } = await import('../src/secureJourney.mjs')
  const stop = new AbortController(), looks = [], loose = [], seen = e => loose.push(e)
  await assert.rejects(finished(async () => { stop.abort(); throw stop.signal.reason }, 'x', { signal: stop.signal, sleep: async () => {}, waits: n => looks.push(n) }), e => e.name === 'AbortError')
  assert.deepEqual(looks, [])
  process.on('unhandledRejection', seen)
  try {
    const api = createVideoApi({ tokenProvider: async () => 'synthetic', fetcher: async () => { throw new Error('nothing is sent') } })
    await assert.rejects(api.myProjects(stop.signal), e => e.name === 'AbortError')
    await new Promise(done => setTimeout(done, 20))
  } finally { process.off('unhandledRejection', seen) }
  assert.deepEqual(loose, [])
})
