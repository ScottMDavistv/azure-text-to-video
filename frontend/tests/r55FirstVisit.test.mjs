import assert from 'node:assert/strict'
import test from 'node:test'
import { afterFirstRead } from '../src/firstVisit.mjs'
import { VideoApiError } from '../src/secureJourney.mjs'

const named = (name, message = 'x') => Object.assign(new Error(message), { name })

test('a permission that Microsoft still wants is asked for, not shown as a failure', () => {
  assert.deepEqual(afterFirstRead(named('InteractionRequiredAuthError'), 0), { ask: true })
  assert.deepEqual(afterFirstRead(named('InteractionRequiredAuthError'), 5), { ask: true })
})

test('a sign-in hiccup is read again three times, then it is a failure', () => {
  for (const cause of [named('BrowserAuthError'), new Error('Authentication session changed')]) {
    assert.deepEqual([0, 1, 2].map(n => afterFirstRead(cause, n)), [1000, 2000, 4000].map(wait => ({ wait, waking: false })))
    assert.deepEqual(afterFirstRead(cause, 3), {})
  }
})

test('a starting server is waited for, and a refusal or a wrong answer is never repeated', () => {
  assert.deepEqual(afterFirstRead(new VideoApiError(503, 'x'), 0), { wait: 2000, waking: true })
  assert.equal(afterFirstRead(new TypeError('network'), 4).waking, true)
  for (const status of [400, 401, 403, 404, 409, 422, 500]) assert.deepEqual(afterFirstRead(new VideoApiError(status, 'x'), 0), {})
  assert.deepEqual(afterFirstRead(named('AbortError'), 0), {})
  assert.deepEqual(afterFirstRead(null, 0), {})
})
