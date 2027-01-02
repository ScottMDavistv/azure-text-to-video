// R184 (protocol v3): Studio's ledger preview, owner-token approve and ledger cancel.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createVideoApi, readSetupPreview } from '../src/secureJourney.mjs'
import { readLedgerPreview, readLedgerApproval, readLedgerCancellation, stopNotice } from '../src/longVideoDraft.mjs'

const PROJECT = '2f5544c3-264e-42d4-8efc-89dd73a22f16'
const QUOTE_ID = '11111111-2222-4333-8444-555555555555'
const QD = 'a'.repeat(64)
const CONFIRM = 'c'.repeat(64)
const CUTOFF = '2026-12-20T04:00:00.123456+00:00'
const OWNER = 'eyJhbGciOiJSUzI1NiJ9.eyJzY3AiOiJMZWRnZXIuT3duZXIifQ.c2lnbmF0dXJlLWJ5dGVz'
const quote = () => ({ id: QUOTE_ID, digest: QD, expires: Date.now() + 600000, model_id: 'wan26-720p',
  duration_s: 30, estimated_cents: 150, shots: [{ position: 1, duration_s: 15 }, { position: 2, duration_s: 15 }] })
const SUMMARY = { quote_id: QUOTE_ID, project_id: PROJECT, confirm: CONFIRM, cutoff: CUTOFF, quote_digest: QD,
  endpoints: ['wan/v2.6/text-to-video'], quote_expires_at: '2026-12-19T22:10:00+00:00', max_charge_nano: '1500000001',
  shot_count: 2, shot_seconds: 30, shapes: { 'wan26-720p-15s': 2 } }
const json = (status, doc) => new Response(JSON.stringify(doc), { status, headers: { 'content-type': 'application/json' } })

function api(answers, { r184Ledger = true, owner = async () => OWNER } = {}) {
  const calls = []
  const client = createVideoApi({ tokenProvider: async () => 'api-token', r184Ledger, ownerTokenProvider: owner,
    fetcher: async (url, init) => { calls.push([url, init]); return answers.shift() } })
  return { client, calls }
}

test('the preview summary is read strictly and the charge ceiling rounds up to whole cents', () => {
  const p = readLedgerPreview(SUMMARY, PROJECT, quote())
  assert.deepEqual(p, { confirm: CONFIRM, cutoff: CUTOFF, endpoints: ['wan/v2.6/text-to-video'], maxChargeCents: 151, shotCount: 2, shotSeconds: 30 })
  for (const bad of [{ ...SUMMARY, quote_digest: 'b'.repeat(64) }, { ...SUMMARY, project_id: QUOTE_ID },
    { ...SUMMARY, cutoff: '2026-12-20T04:00:00Z' }, { ...SUMMARY, max_charge_nano: '0' }, { ...SUMMARY, shot_count: 3 },
    { ...SUMMARY, shot_seconds: 31 }, { ...SUMMARY, confirm: 'x' }, { ...SUMMARY, shapes: [] }, null]) {
    assert.throws(() => readLedgerPreview(bad, PROJECT, quote()), /did not match/)
  }
})

test('preview is bodyless with no owner token; approve sends the token once with the confirmed body', async () => {
  const { client, calls } = api([json(200, SUMMARY), json(200, { state: 'approved', approval_id: QUOTE_ID, project_id: PROJECT })])
  const hold = await client.longVideoLedgerPreview(PROJECT, quote())
  assert.match(calls[0][0], /\/long-video\/quotes\/11111111-2222-4333-8444-555555555555\/ledger-preview$/)
  assert.equal(calls[0][1].method, 'POST')
  assert.equal(calls[0][1].body, undefined)
  assert.equal(calls[0][1].headers['X-Ledger-Owner-Token'], undefined)
  assert.equal(await client.longVideoLedgerApprove(PROJECT, quote(), hold), 'approved')
  assert.match(calls[1][0], /\/approve$/)
  assert.deepEqual(JSON.parse(calls[1][1].body), { quote_digest: QD, confirm: CONFIRM, cutoff: CUTOFF })
  assert.equal(calls[1][1].headers['X-Ledger-Owner-Token'], OWNER)
  assert.equal(calls[1][1].headers.Authorization, 'Bearer api-token')
})

test('a malformed owner token, expired quote or legacy approve sends nothing', async () => {
  const hold = readLedgerPreview(SUMMARY, PROJECT, quote())
  let r = api([], { owner: async () => 'not a token' })
  await assert.rejects(r.client.longVideoLedgerApprove(PROJECT, quote(), hold), /Owner sign-in/)
  assert.equal(r.calls.length, 0)
  r = api([])
  await assert.rejects(r.client.longVideoLedgerApprove(PROJECT, { ...quote(), expires: Date.now() - 1 }, hold), /fresh quote/)
  await assert.rejects(r.client.longVideoApprove(PROJECT, quote()), /ledger preview/)
  assert.equal(r.calls.length, 0)
  const off = api([], { r184Ledger: false })
  await assert.rejects(off.client.longVideoLedgerPreview(PROJECT, quote()), /not enabled/)
  assert.throws(() => createVideoApi({ tokenProvider: async () => 't', r184Ledger: true }), /Owner token provider/)
})

test('a pending approval is reported as pending, and an unbound answer is refused', () => {
  assert.equal(readLedgerApproval({ state: 'approval_pending_confirmation', approval_id: QUOTE_ID, project_id: PROJECT }, PROJECT, quote()),
    'approval_pending_confirmation')
  for (const bad of [{ state: 'approved', approval_id: PROJECT, project_id: PROJECT },
    { state: 'reserved', approval_id: QUOTE_ID, project_id: PROJECT },
    { state: 'approved', approval_id: QUOTE_ID, project_id: PROJECT, extra: 1 }]) {
    assert.throws(() => readLedgerApproval(bad, PROJECT, quote()), /not confirmed/)
  }
})

test('ledger cancel answers map onto honest stop wording', async () => {
  const { client } = api([json(200, { state: 'complete', approval_id: QUOTE_ID, project_id: PROJECT })])
  const done = await client.longVideoCancel(PROJECT, QUOTE_ID)
  assert.match(stopNotice(done), /already finished/)
  assert.match(stopNotice(readLedgerCancellation({ state: 'cancel_pending_confirmation', approval_id: QUOTE_ID, project_id: PROJECT }, PROJECT, QUOTE_ID)),
    /not confirmed it yet/)
  assert.match(stopNotice(readLedgerCancellation({ state: 'cancelled', approval_id: QUOTE_ID, project_id: PROJECT }, PROJECT, QUOTE_ID)),
    /No new shots will be claimed/)
  assert.throws(() => readLedgerCancellation({ state: 'cancelled', approval_id: PROJECT, project_id: PROJECT }, PROJECT, QUOTE_ID), /not confirmed/)
})

test('a refusal carries only a fixed lower-case reason code from the gateway', async () => {
  const refused = (doc) => new Response(JSON.stringify(doc), { status: 422, headers: { 'content-type': 'application/json' } })
  let r = api([refused({ detail: 'The Studio API refused this action.', code: 'price_unavailable' })])
  await assert.rejects(r.client.longVideoLedgerPreview(PROJECT, quote()), (e) => e.status === 422 && e.code === 'price_unavailable')
  for (const bad of [{ detail: 'x', code: 'Price Unavailable' }, { detail: 'x', code: 7 }, { detail: 'x' }, { code: 'x'.repeat(60) }]) {
    r = api([refused(bad)])
    await assert.rejects(r.client.longVideoLedgerPreview(PROJECT, quote()), (e) => e.status === 422 && e.code === undefined)
  }
})

test('ChatGPT P9d H1: an approve refusal never reads as "not approved", even after a lost committed reply', async () => {
  const { approveRefusal } = await import('../src/longVideoDraft.mjs')
  const known = new Set(['price_unavailable', 'quote_expired', 'confirm_mismatch'])
  // first approve committed but its reply was lost; the retry with a second preview is refused
  for (const [status, code] of [[422, 'price_unavailable'], [422, 'quote_expired'], [409, 'confirm_mismatch'],
                                [422, 'unknown_code'], [502, undefined], [undefined, undefined]]) {
    const r = approveRefusal(status, code, known)
    assert.equal(r.approval, 'unknown')
    assert.match(r.notice, /check the existing quote/)
    assert.doesNotMatch(r.notice, /Nothing was approved|request a fresh quote/i)
  }
  assert.match(approveRefusal(422, 'price_unavailable', known).notice, /\(price unavailable\)/)
  assert.doesNotMatch(approveRefusal(422, 'unknown_code', known).notice, /unknown code/)
})

// R184 P11 (12-22): the ledger setup page's calls.
function setupApi(answers, opts = {}) {
  const calls = []
  const client = createVideoApi({ tokenProvider: async () => 'api-token', r184Ledger: true, r184Setup: true,
    ownerTokenProvider: async () => OWNER, ...opts,
    fetcher: async (url, init) => { calls.push([url, init]); return answers.shift() } })
  return { client, calls }
}
const SPREVIEW = { command: 'freeze_for_baseline', objects: ['account'], values: { scopeKey: 'scope' }, confirm: CONFIRM }

test('setup preview sends no owner token; the step sends it once with the preview confirm', async () => {
  const { client, calls } = setupApi([json(200, SPREVIEW),
    json(200, { state: 'committed', command: 'freeze_for_baseline', result: { freezeId: 'f'.repeat(32) } })])
  const p = await client.ledgerSetupPreview(PROJECT, 'freeze-for-baseline', {})
  assert.match(calls[0][0], /\/ledger\/setup\/freeze-for-baseline\/preview$/)
  assert.deepEqual(JSON.parse(calls[0][1].body), { args: {} })
  assert.equal(calls[0][1].headers['X-Ledger-Owner-Token'], undefined)
  const r = await client.ledgerSetupRun(PROJECT, 'freeze-for-baseline', {}, p)
  assert.deepEqual(r, { state: 'committed', result: { freezeId: 'f'.repeat(32) } })
  assert.match(calls[1][0], /\/ledger\/setup\/freeze-for-baseline$/)
  assert.match(p.attempt, /^[0-9a-f]{32}$/)
  assert.deepEqual(JSON.parse(calls[1][1].body), { args: {}, confirm: CONFIRM, attempt: p.attempt })
  assert.equal(calls[1][1].headers['X-Ledger-Owner-Token'], OWNER)
})

test('setup answers are checked strictly and unknown steps never leave the browser', async () => {
  for (const bad of [{ ...SPREVIEW, command: 'resume' }, { ...SPREVIEW, extra: 1 }, { ...SPREVIEW, confirm: 'x' }]) {
    const { client } = setupApi([json(200, bad)])
    await assert.rejects(client.ledgerSetupPreview(PROJECT, 'freeze-for-baseline', {}), /did not match/)
  }
  for (const bad of [{ state: 'committed', command: 'freeze_for_baseline', result: { nonce: 'x' } },
    { state: 'done', command: 'freeze_for_baseline', result: null },
    { state: 'committed', command: 'resume', result: null }]) {
    const { client } = setupApi([json(200, bad)])
    await assert.rejects(client.ledgerSetupRun(PROJECT, 'freeze-for-baseline', {}, { ...SPREVIEW, attempt: 'a'.repeat(32) }), /not confirmed/)
  }
  const { client, calls } = setupApi([])
  await assert.rejects(client.ledgerSetupPreview(PROJECT, 'approve', {}), /Unknown ledger setup step/)
  await assert.rejects(client.ledgerSetupRun(PROJECT, 'freeze-for-baseline', {}, { confirm: 'x' }), /Preview the step/)
  await assert.rejects(client.ledgerSetupRun(PROJECT, 'freeze-for-baseline', {}, SPREVIEW), /Preview the step/)   // no attempt ID
  assert.equal(calls.length, 0)
  assert.throws(() => createVideoApi({ tokenProvider: async () => 't', r184Setup: true }), /needs the capacity ledger/)
  const off = setupApi([], { r184Setup: false })
  await assert.rejects(off.client.ledgerSetupStatus(PROJECT), /not enabled/)
})

test('setup status and stop', async () => {
  const st = { account: null, cutover: null, freeze: null, activation: null, check: null, policy: null }
  const { client, calls } = setupApi([json(200, st), json(200, { state: 'stopped' })])
  assert.deepEqual(await client.ledgerSetupStatus(PROJECT), st)
  assert.equal(calls[0][1].method ?? 'GET', 'GET')
  assert.equal(await client.ledgerSetupStop(PROJECT), 'stopped')
  assert.equal(calls[1][1].body, undefined)
})

test('P11 H1: the activation preview must carry the attested team and key, and only the activation', () => {
  const base = { command: 'record_activation', objects: ['challenge:' + 'a'.repeat(32)],
    values: { dashboard: { teamFp: 't', keyIdFp: 'k' } }, confirm: 'c'.repeat(64) }
  const good = { ...base, attested: { teamFp: 't', keyIdFp: 'k' } }
  assert.deepEqual(readSetupPreview(good, 'record-activation').attested, { teamFp: 't', keyIdFp: 'k' })
  assert.throws(() => readSetupPreview(base, 'record-activation'), /did not match/)
  assert.throws(() => readSetupPreview({ ...good, attested: { teamFp: 't', keyIdFp: 'k', nonce: 'n' } }, 'record-activation'), /did not match/)
  assert.throws(() => readSetupPreview({ ...good, command: 'resume' }, 'resume'), /did not match/)
})

test('P11 kit H2: every preview gets a fresh attempt ID', async () => {
  const { client } = setupApi([json(200, SPREVIEW), json(200, SPREVIEW)])
  const a = await client.ledgerSetupPreview(PROJECT, 'freeze-for-baseline', {})
  const b = await client.ledgerSetupPreview(PROJECT, 'freeze-for-baseline', {})
  assert.equal(a.confirm, b.confirm)
  assert.notEqual(a.attempt, b.attempt)
})

test('R184 browser creates a separate correlation ID for each preview and sends no owner token on preview', async () => {
  const { client, calls } = setupApi([json(200, SPREVIEW), json(200, SPREVIEW)])
  await client.ledgerSetupPreview(PROJECT, 'freeze-for-baseline', {})
  await client.ledgerSetupPreview(PROJECT, 'freeze-for-baseline', {})
  const values=calls.map(c=>c[1].headers['X-Video-Trace-Id'])
  assert.match(values[0], /^[0-9a-f-]{36}$/)
  assert.match(values[1], /^[0-9a-f-]{36}$/)
  assert.notEqual(values[0],values[1])
  assert.equal(calls[0][1].headers['X-Ledger-Owner-Token'],undefined)
})
test('5.5 (R248): what the maximum rests on is said in words, and an odd basis approves nothing', () => {
  const row = { shots: 2, endpoint: 'alibaba/happy-wan/text-to-video', resolution: '720p', unit: 'second', units: 5, usd_per_unit: '0.10', source: 'Fal’s price page',
    checked_at: '2027-01-02T00:00:00+00:00', expires_at: '2027-02-01T00:00:00+00:00', estimate_nano: '500000000', shot_max_nano: '500000000' }
  const p = readLedgerPreview({ ...SUMMARY, price_basis: [row] }, PROJECT, quote())
  assert.deepEqual(p.basis, ['2 shots of 5 seconds in 720p, at most $0.50 each. Our price card: $0.10 a second, checked Jan 2, 2027, valid until Feb 1, 2027 (Fal’s price page). Fal’s own estimate: $0.50 a shot. Model: alibaba/happy-wan/text-to-video.'])
  for (const bad of [[], [{ ...row, shots: 1 }], [{ ...row, source: '' }], [{ ...row, estimate_nano: '0.5' }], [{ ...row, checked_at: 'soon' }], {}, null]) {
    assert.throws(() => readLedgerPreview({ ...SUMMARY, price_basis: bad }, PROJECT, quote()), /did not match/)
  }
})
