// R208: the local page that shows what Microsoft reports about a sign-in. Made-up tokens only.
import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { facts, judge, verdict } from '../sign-in-check/judge.mjs'

const b64 = (o) => Buffer.from(JSON.stringify(o)).toString('base64url')
const token = (claims) => `${b64({ alg: 'RS256' })}.${b64({ ver: '2.0', name: 'Zoë', ...claims })}.c2ln`
const T = 1_798_900_000
const good = {
  before: facts(token({ iat: T + 2, auth_time: T, amr: ['pwd', 'mfa'] })),
  renewed: facts(token({ iat: T + 13, auth_time: T, amr: ['pwd', 'mfa'] })),
  again: facts(token({ iat: T + 41, auth_time: T + 40, amr: ['pwd', 'mfa'] })),
  pressedAt: T + 20.7,
}
const failed = (change) => judge({ ...good, ...change }).filter((p) => !p.ok).length

test('facts hold no name, account or token', () => {
  const raw = token({ iat: T, auth_time: T, amr: ['mfa', 'Scary <b>'], oid: 'someone', preferred_username: 'a@b.c' })
  assert.deepEqual(facts(raw), { version: '2.0', issuedAt: T, signInTime: T, signInTimeKind: 'whole number', problems: [], methods: ['mfa'] })
  for (const bad of ['', 'x', undefined, null]) assert.throws(() => facts(bad), /not a readable token/)
})

test('everything proven is PASS only when ADMIN also saw the second factor', () => {
  const points = judge(good)
  assert.equal(points.length, 7)
  assert.equal(verdict(points, true), 'PASS')
  for (const saw of [false, null, undefined, 'yes']) assert.equal(verdict(points, saw), 'HOLD')
  assert.equal(verdict([], true), 'HOLD')
})

test('what is missing or malformed is named, never shown', () => {
  assert.deepEqual(facts(token({ ver: undefined, auth_time: '5', amr: 'mfa' })).problems, ['ver missing', 'iat missing', 'auth_time malformed', 'amr malformed'])
  assert.equal(failed({ again: facts(token({ ver: '1.0', iat: T + 41, auth_time: T + 40, amr: ['mfa'] })) }), 1)
})

test('one malformed or missing claim in any of the three tokens is never a PASS', () => {
  const base = { before: { iat: T + 2, auth_time: T, amr: ['pwd', 'mfa'] }, renewed: { iat: T + 13, auth_time: T, amr: ['pwd', 'mfa'] }, again: { iat: T + 41, auth_time: T + 40, amr: ['pwd', 'mfa'] } }
  for (const when of Object.keys(base)) for (const bad of [{ ver: undefined }, { ver: 2 }, { iat: undefined }, { iat: '5' }, { auth_time: String(T) }, { amr: ['mfa', 5] }, { amr: ['mfa', ''] }, { amr: [] }, { amr: 'mfa' }]) {
    const f = facts(token({ ...base[when], ...bad }))
    assert.ok(f.problems.length, JSON.stringify(bad))
    assert.equal(verdict(judge({ ...good, [when]: f }), true), 'HOLD', `${when} ${JSON.stringify(bad)}`)
  }
  // even if every other point would hold
  assert.equal(verdict(judge({ ...good, again: { ...good.again, problems: ['amr malformed'] } }), true), 'HOLD')
  assert.equal(verdict(judge({ ...good, again: { ...good.again, problems: undefined } }), true), 'HOLD')
})

test('the script that shows the page allows nothing but the page and Microsoft', async () => {
  const script = await readFile(new URL('../sign-in-check/open_sign_in_check.ps1', import.meta.url), 'utf8')
  assert.match(script, /default-src 'none'/)
  assert.deepEqual([...new Set(script.match(/https:\/\/[^\s;"']+/g))], ['https://login.microsoftonline.com'])
  assert.match(script, /another program already answers/)
})

test('each missing proof holds', () => {
  const f = (claims) => facts(token(claims))
  assert.ok(failed({ again: f({ iat: T + 41, amr: ['mfa'] }) }))                                   // no sign-in time
  assert.ok(failed({ again: f({ iat: T + 41, auth_time: String(T + 40), amr: ['mfa'] }) }))        // as text
  assert.ok(failed({ again: f({ iat: T + 41, auth_time: T + 40 }) }))                              // no methods
  assert.equal(failed({ again: f({ iat: T + 41, auth_time: T + 40, amr: ['pwd'] }) }), 1)          // no second factor
  assert.equal(failed({ again: f({ iat: T + 41, auth_time: T, amr: ['mfa'] }) }), 1)               // the old sign-in
  assert.equal(failed({ renewed: f({ iat: T + 13, auth_time: T + 13, amr: ['mfa'] }) }), 1)        // time moves by itself
  assert.equal(failed({ renewed: good.before }), 1)                                                // not really renewed
})

test('the page is not in the Studio build and keeps nothing', async () => {
  const read = (p) => readFile(new URL(p, import.meta.url), 'utf8')
  assert.doesNotMatch(await read('../index.html') + await read('../src/main.tsx') + await read('../vite.config.ts'), /sign-in-check/)
  const page = await read('../sign-in-check/main.ts') + await read('../sign-in-check/judge.mjs') + await read('../sign-in-check/index.html')
  assert.doesNotMatch(page, /localStorage|sessionStorage|console\.|fetch\(|sendBeacon|innerHTML/)
})
