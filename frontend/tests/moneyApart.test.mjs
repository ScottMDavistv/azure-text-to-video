// R188, R168.08: held, booked and billed are read strictly and never mixed.
import test from 'node:test'
import assert from 'node:assert/strict'
import { MONEY_WORDS, moneyText, readMoneyApart } from '../src/moneyApart.mjs'
import { createVideoApi } from '../src/secureJourney.mjs'

const P = '00000000-0000-4000-8000-000000000002', Q = '00000000-0000-4000-8000-000000000001'
const row = (position, state, held, booked, billed) => ({ position, state, held_nano: held, booked_nano: booked, billed_nano: billed })
const DOC = { quote_id: Q, project_id: P, as_of: '2027-01-01T00:00:00+00:00', max_nano: '1500000000', held_nano: '500000000', booked_nano: '1000000000', billed_nano: '750000001',
  shots: [row(1, 'settled', '0', '500000000', '250000000'), row(2, 'settled', '0', '500000000', '500000001'), row(3, 'held', '500000000', '0', '0')] }

test('each amount keeps its own column, and the totals are the sum of the shots', () => {
  const m = readMoneyApart(DOC, P, Q)
  assert.deepEqual([m.maxCents, m.heldCents, m.bookedCents, m.billedCents], [150, 50, 100, 76])
  assert.deepEqual(m.shots[0], { position: 1, state: 'settled', heldCents: 0, bookedCents: 50, billedCents: 25 })
  for (const bad of [{ billed_nano: '1' }, { extra: 1 }, { shots: [] }, { max_nano: 5 }, { as_of: 'x' }, { shots: [row(1, 'paid', '0', '0', '0')] }]) {
    assert.throws(() => readMoneyApart({ ...DOC, ...bad }, P, Q), /verified/)
  }
  assert.throws(() => readMoneyApart(DOC, Q, Q), /verified/)
})

test('a video is called settled only when no shot is open, in question or without a bill', () => {
  const text = (...states) => moneyText({ shots: states.map(state => ({ state })) })
  assert.match(text('settled', 'none'), /^Settled/)
  for (const state of Object.keys(MONEY_WORDS).filter(x => !['settled', 'none'].includes(x))) assert.doesNotMatch(text('settled', state), /Settled/, state)
})

test('switched off at the server means no amounts, and another fault stays a fault', async () => {
  for (const [status, off] of [[404, true], [405, true], [502, false]]) {
    const api = createVideoApi({ tokenProvider: async () => 't', ownerTokenProvider: async () => 't', r184Ledger: true, fetcher: async () => new Response('{}', { status, headers: { 'content-type': 'application/json' } }) })
    if (off) assert.equal(await api.longVideoMoney(P, Q), null)
    else await assert.rejects(api.longVideoMoney(P, Q))
  }
})
