import test from 'node:test'
import assert from 'node:assert/strict'
import { applySuggestion, editDistance, suggestSpelling } from '../src/composer/spelling.mjs'
import { focusedQuestions } from '../src/composer/questions.mjs'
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

test('focused questions: the fixed synthetic profile asks nothing it cannot honour', () => {
  const synthetic = { paid: false, duration_s: 300, estimated_cents: 0, segments: [60, 60, 60, 60, 60] }
  assert.deepEqual(focusedQuestions('A cube', synthetic), [])
})

test('focused questions: a short paid prompt gets at most three material questions', () => {
  const qs = focusedQuestions('A cube', { paid: true, duration_s: 15, estimated_cents: 150, segments: [5, 5, 5] })
  assert.deepEqual(qs.map(q => q.id), ['duration', 'aspect', 'style'])
})

test('focused questions: paid asks about duration and cost first', () => {
  const qs = focusedQuestions('A cinematic 16:9 slow pan across a grey ceramic cube on a white table with soft light',
    { paid: true, duration_s: 10, estimated_cents: 100, segments: [5, 5] })
  assert.deepEqual(qs.map(q => q.id), ['duration', 'scenes'])
  assert.match(qs[0].text, /\$1\.00/)
})

test('focused questions: a complete prompt gets no questions', () => {
  const qs = focusedQuestions('A cinematic 16:9 video in three scenes: a sunrise over hills, then a river, then a town',
    { paid: true, duration_s: 15, estimated_cents: 150, segments: [5, 5, 5] })
  assert.deepEqual(qs.map(q => q.id), ['duration'])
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
