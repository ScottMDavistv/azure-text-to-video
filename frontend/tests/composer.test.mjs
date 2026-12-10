import test from 'node:test'
import assert from 'node:assert/strict'
import { applySuggestion, editDistance, suggestSpelling } from '../src/composer/spelling.mjs'
import { answersKey, focusedQuestions, openQuestions, readyToConfirm } from '../src/composer/questions.mjs'
import { normalizeBrandTerms } from '../src/composer/brandTerms.mjs'

test('suggests corrections without changing the prompt', () => {
  const prompt = 'A slow camra pan acros a gray cube'
  const frozen = String(prompt)
  const items = suggestSpelling(prompt)
  assert.equal(prompt, frozen)
  const words = items.map(i => i.word)
  assert.deepEqual(words, ['camra', 'acros'])
  assert.ok(items[0].suggestions.includes('camera'))
  assert.ok(items[1].suggestions.includes('across'))
})

test('applying is explicit, single-occurrence and verified against the current text', () => {
  const prompt = 'camra one, camra two'
  const [first] = suggestSpelling(prompt)
  assert.equal(applySuggestion(prompt, first, 'camera'), 'camera one, camra two')
  assert.throws(() => applySuggestion(prompt, first, 'anything-else'), /offered/)
  assert.throws(() => applySuggestion('changed ' + prompt, first, 'camera'), /changed/)
})

test('brand terms, mixed-case names and short tokens are never flagged', () => {
  const prompt = 'Starvng Man Design SMD Studio logo, VideoRendr intro, McKinsey style, ok'
  const flagged = suggestSpelling(prompt, { brandTerms: ['Starvng Man Design', 'SMD'] }).map(i => i.word)
  assert.ok(!flagged.includes('Starvng'))
  assert.ok(!flagged.includes('VideoRendr'))
  assert.ok(!flagged.includes('McKinsey'))
  assert.ok(!flagged.includes('ok'))
})

test('R29 approved project vocabulary distinguishes an intentional brand spelling from typos', () => {
  const prompt = 'A slow camra pan acros a gray cube for Starvng Man Design'
  assert.ok(suggestSpelling(prompt).some(item => item.word === 'Starvng'))
  const suggestions = suggestSpelling(prompt, { brandTerms: ['Starvng Man Design'] })
  assert.ok(!suggestions.some(item => item.word === 'Starvng'))
  const camera = suggestions.find(item => item.word === 'camra')
  assert.ok(camera?.suggestions.includes('camera'))
  assert.ok(suggestions.find(item => item.word === 'acros')?.suggestions.includes('across'))
  assert.equal(applySuggestion(prompt, camera, 'camera'),
    'A slow camera pan acros a gray cube for Starvng Man Design')
})

test('preserves capitalisation in suggestions and ignores correct words', () => {
  assert.deepEqual(suggestSpelling('A quiet lake at dawn'), [])
  const [item] = suggestSpelling('Mountian view')
  assert.equal(item.suggestions[0], 'Mountain')
})

test('edit distance handles transpositions and caps work', () => {
  assert.equal(editDistance('acros', 'across'), 1)
  assert.equal(editDistance('teh', 'the'), 1)
  assert.equal(editDistance('abcdef', 'uvwxyz', 2), 3)
})

test('rejects malformed brand term lists', () => {
  assert.throws(() => normalizeBrandTerms('SMD'))
  assert.throws(() => normalizeBrandTerms(['']))
})

const WAN = 'wan26-single-5s-720p-v1'

test('focused questions: the fixed synthetic profile asks nothing it cannot honour', () => {
  const synthetic = { profile: 'synthetic-300s', paid: false, duration_s: 300, estimated_cents: 0, segments: [60, 60, 60, 60, 60] }
  assert.deepEqual(focusedQuestions('A cube', synthetic), [])
  assert.deepEqual(focusedQuestions('A vertical 9:16 cartoon in three scenes', synthetic), [])
})

test('focused questions: Wan asks only what its fixed 1280x720 single-segment profile honours', () => {
  const qs = focusedQuestions('A cube', { profile: WAN, paid: true, duration_s: 5, estimated_cents: 50, segments: [5] })
  assert.deepEqual(qs.map(q => q.id), ['duration', 'style'])  // no aspect, no scenes
  assert.equal(qs[0].material, true)
  assert.equal(qs[1].material, false)
  assert.match(qs[0].text, /\$0\.50/)
})

test('focused questions: a complete Wan prompt still confirms cost explicitly', () => {
  const qs = focusedQuestions('A cinematic slow pan across a grey ceramic cube on a white table with soft light',
    { profile: WAN, paid: true, duration_s: 5, estimated_cents: 50, segments: [5] })
  assert.deepEqual(qs.map(q => q.id), ['duration'])
})

test('focused questions: an unknown profile asks nothing', () => {
  assert.deepEqual(focusedQuestions('A cube', { profile: 'unknown', paid: true, duration_s: 5, estimated_cents: 50 }), [])
})

test('material questions need an answer or an accepted default; optional ones can be skipped', () => {
  const qs = focusedQuestions('A cube', { profile: WAN, paid: true, duration_s: 5, estimated_cents: 50, segments: [5] })
  assert.equal(readyToConfirm(qs, new Map()), false)
  assert.equal(readyToConfirm(qs, new Map([['duration', 'skipped']])), false)
  assert.equal(readyToConfirm(qs, new Map([['duration', 'accepted-default']])), true)
  assert.equal(readyToConfirm(qs, new Map([['duration', 'answered'], ['style', 'skipped']])), true)
  assert.deepEqual(openQuestions(qs, new Map([['duration', 'accepted-default']])).map(q => q.id), ['style'])
})

test('answers are scoped to one draft version', () => {
  const job = { job_id: 'j', draft_version: 1 }
  assert.notEqual(answersKey(job), answersKey({ ...job, draft_version: 2 }))
  assert.throws(() => answersKey({ job_id: 'j' }))
})

test('contractions, possessives and hyphenated words are not flagged', () => {
  assert.deepEqual(suggestSpelling("don't touch the man's well-lit camra").map(i => i.word), ['camra'])
})

test('a worst-case 2,000-character prompt is scanned quickly', () => {
  const prompt = Array.from({ length: 220 }, (_, i) => 'zqxv' + String.fromCharCode(97 + (i % 26)) + 'k').join(' ').slice(0, 2000)
  const started = performance.now()
  const items = suggestSpelling(prompt)
  assert.ok(performance.now() - started < 1500, 'spelling scan too slow')
  assert.ok(items.length <= 25)
})
