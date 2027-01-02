// R205 to R212, R244: the Fal keys page's logic. Made-up keys only.
import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { activate, createFalKeys, createPaste, fingerprint, formProblem, mayTryAgain, seal, waitForCheck, WORDS } from '../src/falKeys.mjs'

const KEY = '11112222-3333-4444-5555-666677778888:0123456789abcdef-made-up'
const CHECK = 'c'.repeat(32), HEX = 'a'.repeat(64), PERMIT = 'b'.repeat(64)
const PASSED = { purpose: 'billing', state: 'passed', reason: null, checkedAt: '2027-01-01T00:00:00+00:00', expiresAt: '2027-03-01T00:00:00+00:00', permissions: ['x:read'], recheck: false }
const pair = await crypto.subtle.generateKey({ name: 'RSA-OAEP', modulusLength: 3072, publicExponent: new Uint8Array([1, 0, 1]), hash: 'SHA-256' }, true, ['encrypt', 'decrypt'])
const PUBLIC = Buffer.from(await crypto.subtle.exportKey('spki', pair.publicKey)).toString('base64')
const refusal = code => Object.assign(new Error('refused'), { status: 422, code })

/** Studio's request, with every body and answer written down. */
function world(answers = {}) {
  const sent = []
  const request = async (path, options) => {
    sent.push({ path, ...options, signal: undefined })
    const name = path.endsWith('/fal-keys') ? 'status' : path.split('/').at(-1) === CHECK ? 'result' : path.split('/').at(-1)
    const answer = answers[name] ?? { checks: { checkId: CHECK }, result: PASSED, preview: { purpose: 'billing', expiresAt: PASSED.expiresAt, confirm: HEX },
      permit: { permit: PERMIT, expiresAt: PASSED.expiresAt, key: PUBLIC }, save: { state: 'saved' } }[name]
    const value = typeof answer === 'function' ? answer() : answer
    if (value instanceof Error) throw value
    return value
  }
  const api = createFalKeys({ request, project: 'p' })
  const signIns = []
  return { sent, api, signIns, paste: createPaste({ api, signIn: async () => { signIns.push(sent.length); return 'owner-token' } }) }
}

test('what is not a key is refused before anything is sent', async () => {
  for (const [text, words] of [['', /Paste/], ['https://fal.ai/dashboard/keys', /web address/], ['a b:c', /space/], [KEY + '\n', /space/], ['only-one-part', /two parts/],
    ['a:b:c', /two parts/], ['a:' + 'b'.repeat(101), /two parts/], ['ä:b', /two parts/]]) {
    assert.match(formProblem(text), words)
    const w = world()
    assert.equal((await w.paste.check('billing', text)).ok, false)
    assert.deepEqual([w.sent.length, w.paste.held()], [0, false])
  }
  assert.equal(formProblem(KEY), '')
})

test('the key leaves only sealed, for one permit, after the check and a new sign-in', async () => {
  const w = world()
  assert.equal((await w.paste.check('billing', KEY)).ok, true)
  assert.deepEqual(w.sent[0].body, { purpose: 'billing', fingerprint: await fingerprint(KEY) })
  assert.equal(w.signIns.length, 0)
  assert.equal(await w.paste.save(), 'saved')
  assert.equal(w.signIns[0], w.sent.findIndex(r => r.path.endsWith('/permit')), 'nothing is sent between the click and the sign-in')
  const packet = w.sent.at(-1).body.packet
  assert.equal(packet.length, 512)
  const open = label => crypto.subtle.decrypt({ name: 'RSA-OAEP', label: new TextEncoder().encode(label) }, pair.privateKey, Buffer.from(packet, 'base64'))
  assert.equal(new TextDecoder().decode(await open(PERMIT)), KEY)
  await assert.rejects(open('0'.repeat(64)))
  const all = JSON.stringify(w.sent)
  for (const part of [KEY, ...KEY.split(':')]) assert.ok(!all.includes(part))
  assert.equal(w.paste.held(), false)
  await assert.rejects(w.paste.save(), /Paste the key again/)
})

test('a date goes with a new billing key only when the page gives one', async () => {
  const w = world()
  await w.paste.check('billing', KEY, { endsOn: '2027-06-01' })
  assert.deepEqual(w.sent[0].body, { purpose: 'billing', fingerprint: await fingerprint(KEY), endsOn: '2027-06-01' })
})

test('a refused key is forgotten, and the reason is said in plain words', async () => {
  for (const [answer, words] of [[{ ...PASSED, state: 'refused', reason: 'key_not_from_account' }, WORDS.key_not_from_account],
    [{ ...PASSED, state: 'refused', reason: 'something_new' }, /does not allow/], [{ ...PASSED, state: 'unanswered' }, /not read in time/]]) {
    const w = world({ result: answer })
    const got = await w.paste.check('billing', KEY)
    assert.equal(got.ok, false)
    typeof words === 'string' ? assert.equal(got.text, words) : assert.match(got.text, words)
    assert.equal(w.paste.held(), false)
    await assert.rejects(w.paste.save(), /Paste/)
  }
})

test('after a failed sign-in the checked key may be tried again; after anything else it is gone', async () => {
  for (const code of Object.keys(WORDS)) {
    const w = world({ permit: () => refusal(code) })
    await w.paste.check('billing', KEY)
    await assert.rejects(w.paste.save(), { code })
    assert.equal(w.paste.held(), mayTryAgain(code), code)
    assert.ok(!w.sent.some(r => r.path.endsWith('/save')))
  }
  assert.equal(mayTryAgain('key_service_unavailable'), false)           // the check is used up by then
})

test('a closed sign-in window sends nothing and keeps the checked key for another try', async () => {
  const w = world()
  const paste = createPaste({ api: w.api, signIn: async () => { throw new Error('user_cancelled') } })
  await paste.check('billing', KEY)
  const before = w.sent.length
  await assert.rejects(paste.save(), /user_cancelled/)
  assert.deepEqual([w.sent.length, paste.held()], [before, true])
  paste.forget()
  assert.equal(paste.held(), false)
})

test('a lost answer after sending is said as unclear, and the packet is never sent twice', async () => {
  for (const cause of [Object.assign(new Error('lost'), { status: 502 }), new TypeError('network')]) {
    const w = world({ save: () => cause })
    await w.paste.check('billing', KEY)
    assert.equal(await w.paste.save(), 'unclear')
    assert.equal(w.sent.filter(r => r.path.endsWith('/save')).length, 1)
    assert.equal(w.paste.held(), false)
  }
  const w = world({ save: () => refusal('key_not_the_checked_one') })
  await w.paste.check('billing', KEY)
  await assert.rejects(w.paste.save(), { code: 'key_not_the_checked_one' })
  assert.equal(w.paste.held(), false)
})

test('waiting for Fal reads only, survives a server that is waking up, and stops when the page closes', async () => {
  let n = 0
  const api = { result: async () => { n += 1; if (n === 1) throw Object.assign(new Error(), { status: 503 }); return n < 4 ? { state: 'open' } : { state: 'passed' } } }
  assert.equal((await waitForCheck(api, CHECK, { sleep: async () => {} })).state, 'passed')
  const stop = new AbortController()
  const waiting = waitForCheck({ result: async () => ({ state: 'open' }) }, CHECK, { signal: stop.signal })
  setTimeout(() => stop.abort(), 5)
  await assert.rejects(waiting, { name: 'AbortError' })
  await assert.rejects(waitForCheck({ result: async () => { throw refusal('invalid_request') } }, CHECK, {}), { code: 'invalid_request' })
})

test('a saved render key is turned on with the existing steps, and the ledger is never resumed', async () => {
  const run = async (check, state = 'committed') => {
    const steps = []
    const note = name => async (...args) => { steps.push([name, ...args.slice(1, 3).filter(x => typeof x === 'string' || x?.challenge_id)]); return name === 'confirm' ? { state } : name === 'preview' ? {} : 'id-1' }
    await activate({ status: async () => ({ check, activation: { activationId: 'activation:old' } }) }, { signal: undefined,
      runCheck: note('runCheck'), checkDone: note('checkDone'), previewChecked: note('preview'), confirmChecked: note('confirm') })
    return steps
  }
  const args = { challenge_id: 'id-1', replaces: 'activation:old' }
  assert.deepEqual(await run(null), [['runCheck'], ['preview', 'record-activation', args], ['confirm', 'record-activation', args]])
  const open = { purpose: 'replace', expiresAt: new Date(Date.now() + 60000).toISOString(), challengeId: 'id-0' }
  assert.equal((await run(open))[0][0], 'checkDone')                     // after a closed page: goes on, opens no second check
  assert.equal((await run({ ...open, expiresAt: '2020-01-01T00:00:00Z' }))[0][0], 'runCheck')
  await assert.rejects(run(null, 'pending_confirmation'), /not confirmed yet/)
  assert.doesNotMatch(await readFile(new URL('../src/falKeys.mjs', import.meta.url), 'utf8'), /'resume'/)
})

test('the page keeps nothing and logs nothing', async () => {
  for (const name of ['falKeys.mjs', 'FalKeys.tsx']) {
    const text = await readFile(new URL('../src/' + name, import.meta.url), 'utf8')
    assert.doesNotMatch(text, /localStorage|sessionStorage|indexedDB|console\.|document\.cookie|dangerouslySetInnerHTML/, name)
  }
})
