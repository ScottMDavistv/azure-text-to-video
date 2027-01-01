import assert from 'node:assert/strict'
import test from 'node:test'
import { safetyText } from '../src/contentSafety.mjs'
import { versionProblem } from '../src/filmVersions.mjs'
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
