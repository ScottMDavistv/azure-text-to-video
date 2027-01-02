// Release 5.3: Build Video once, status for a returning owner, a starting service, and a hands-free Resume.
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { afterEach, test } from 'node:test'
import { runInNewContext } from 'node:vm'
import ts from 'typescript'
import * as b from '../src/longVideoBuild.mjs'
import * as draft from '../src/longVideoDraft.mjs'
import * as downloads from '../src/longVideoDownload.mjs'
import * as resume from '../src/ledgerResume.mjs'
import * as secure from '../src/secureJourney.mjs'

const require = createRequire(import.meta.url)
const { OwnerSignInError, createVideoApi } = secure
const PROJECT = '2f5544c3-264e-42d4-8efc-89dd73a22f16'
const Q = '11111111-2222-4333-8444-555555555555'
const Q2 = '21111111-2222-4333-8444-555555555555'
const T = '2026-12-28T07:00:00.123456+00:00'
class VideoApiError extends secure.VideoApiError { constructor(status, message, code) { super(status, message); if (code) this.code = code } }
const settle = async () => { for (let i = 0; i < 6; i += 1) await new Promise(resolve => setImmediate(resolve)) }

const STATUS = { quote_id: Q, project_id: PROJECT, as_of: T, phase: 'rendering', reason: 'provider_rendering', shot: 2,
  shot_count: 2, max_charge_nano: '3000000001', charged_nano: '1500000000', held_nano: '1500000000', approved_at: T,
  closed_at: null, cutoff: '2026-12-28T13:00:00+00:00', settling: true, stopped: false,
  film: [{ duration_s: 10, shot: 1 }, { duration_s: 10, shot: 2 }],
  shots: [{ position: 1, duration_s: 10, state: 'saved', charged_nano: '1500000000', held_nano: '0' },
    { position: 2, duration_s: 10, state: 'rendering', charged_nano: '0', held_nano: '1500000000' }] }
const LIST = { project_id: PROJECT, as_of: T, readiness: { state: 'waiting', reasons: ['another_build_open'], available_nano: '5' },
  builds: [{ quote_id: Q, phase: 'rendering', reason: null, approved_at: T, closed_at: null, opened_at: null, max_charge_nano: '3000000000' }] }
const ACCOUNT = { as_of: T, evidence: 'fresh', balance_nano: '4000000000', observed_at: T, counted_nano: '4000000000',
  held_nano: '0', unmatched_nano: '1', recent_nano: '1000000000', reserve_nano: '2000000000', capacity_nano: '999999999',
  quote_id: Q, quote_max_nano: '1500000000', quote_short_nano: '500000001', baseline_nano: '20000000000', lowest_nano: '4000000000',
  posted_nano: '17500000000', billed_nano: '9000000001', baseline_set: true, ready: true, plan_open: false,
  admission_stopped: false, dispatch_stopped: false, collector_epoch: 3, collector_generation: 41, open_conflicts: 0, open_bill_anomalies: 0 }
const READY = { ...LIST, readiness: { state: 'ready', reasons: [], available_nano: '5' }, builds: [] }
const status = over => b.readBuildStatus({ ...STATUS, ...over }, PROJECT, Q)
const unconfirmed = () => status({ phase: 'unconfirmed', reason: null, shot: null, shots: [], max_charge_nano: null,
  charged_nano: null, held_nano: null, approved_at: null, cutoff: null, settling: false })
const notApproved = () => ({ ...unconfirmed(), phase: 'not_approved' })

test('the server’s words are read strictly, and money rounds up to whole cents', () => {
  const s = status()
  assert.deepEqual([s.phase, s.shot, s.maxCents, s.chargedCents, s.heldCents], ['rendering', 2, 301, 150, 150])
  for (const bad of [{ phase: 'constructor' }, { reason: 'free text' }, { reason: 'toString' }, { shot: 3 }, { shots: STATUS.shots.slice(1) },
    { held_nano: '-1' }, { held_nano: 5 }, { extra: 1 }, { project_id: Q }, { quote_id: Q2 }, { as_of: null }, { settling: 1 },
    { shots: [STATUS.shots[0], { ...STATUS.shots[1], blobKey: 'x' }] }]) assert.throws(() => status(bad), /verified/)
  assert.equal(b.readBuildList(LIST, PROJECT).builds[0].maxCents, 300)
  for (const bad of [{ builds: [{ ...LIST.builds[0], quote_id: 'x' }] }, { readiness: { ...LIST.readiness, state: 'ready' } },
    { readiness: { ...LIST.readiness, reasons: ['valueOf'] } }, { project_id: Q }, { builds: null }]) {
    assert.throws(() => b.readBuildList({ ...LIST, ...bad }, PROJECT), /verified/)
  }
})

test('every phase, reason and shot word the server can send has plain words here', async () => {
  const gateway = await readFile(new URL('../../gateway/studio_durable_gateway/app.py', import.meta.url), 'utf8')
  const words = name => [...gateway.match(new RegExp(name + ' = frozenset\\(\\{([\\s\\S]*?)\\}\\)'))[1].matchAll(/"([a-z_]+)"/g)].map(m => m[1]).sort()
  assert.deepEqual(Object.keys(b.PHASES).sort(), words('BUILD_PHASES'))
  assert.deepEqual(Object.keys(b.REASONS).sort(), words('BUILD_REASONS'))
  assert.deepEqual(Object.keys(b.SHOT_WORDS).sort(), words('SHOT_STATES'))
  assert.deepEqual(Object.keys(b.READINESS).sort(), words('READY_REASONS'))
})

test('the account summary is read strictly: what there is rounds down, what is taken rounds up', () => {
  const a = b.readAccount(ACCOUNT)
  assert.deepEqual([a.balanceCents, a.unmatchedCents, a.recentCents, a.reserveCents, a.capacityCents, a.billedCents, a.quote.maxCents, a.quote.shortCents],
    [400, 1, 100, 200, 99, 901, 150, 51])
  assert.deepEqual([-1, -10000000, -10000001].map(n => b.readAccount({ ...ACCOUNT, capacity_nano: String(n) }).capacityCents), [-1, -1, -2])
  assert.equal(b.shortText(a), 'It is short by $0.51.')
  assert.equal(b.shortText(null), '')
  assert.equal(b.shortText(b.readAccount({ ...ACCOUNT, quote_short_nano: '0' })), '')
  assert.equal(b.readBuildList(LIST, PROJECT).account, null)           // an older service
  for (const key of Object.keys(ACCOUNT)) {
    for (const bad of [undefined, ['x'], 'free text', 1.5]) assert.throws(() => b.readAccount({ ...ACCOUNT, [key]: bad }), /verified/, key)
  }
  for (const bad of [{ token: 'x' }, { balance_nano: null }, { quote_id: null }, { evidence: 'unavailable' }]) assert.throws(() => b.readAccount({ ...ACCOUNT, ...bad }), /verified/)
})

// ---------------------------------------------------------------- reading by itself
function watched({ lists, statuses, visible = () => true }) {
  const views = [], timers = []
  const next = q => { const v = q.length > 1 ? q.shift() : q[0]; if (v instanceof Error) throw v; return v }
  const watch = b.createBuildWatch({ list: async () => next(lists), status: async id => ({ ...next(statuses), id }),
    publish: v => views.push(v), now: () => 1000, visible, setTimer: (fn, ms) => { timers.push({ fn, ms }); return timers.length },
    clearTimer: () => {} })
  return { watch, views, timers, last: () => views.at(-1), fire: async () => { timers.at(-1).fn(); await settle() } }
}
const list = b.readBuildList(LIST, PROJECT), ready = b.readBuildList(READY, PROJECT)

test('a starting service is read again by itself, with the last good read still shown', async () => {
  const w = watched({ lists: [list, new VideoApiError(503, 'x'), new VideoApiError(0, 'x'), list], statuses: [status()] })
  w.watch.refresh(); await settle()
  assert.equal(w.last().build.phase, 'rendering')
  assert.equal(w.timers.at(-1).ms, b.ACTIVE_WAIT_MS)
  await w.fire()
  assert.match(w.last().problem, /starting or cannot be reached/)
  assert.equal(w.last().build.phase, 'rendering')
  assert.equal(w.last().lastRead, 1000)
  assert.equal(w.timers.at(-1).ms, 2000)
  await w.fire()
  assert.equal(w.timers.at(-1).ms, 4000)
  await w.fire()
  assert.equal(w.last().problem, '')
  w.watch.close()
})

test('a refusal is explained, never treated as a starting service', async () => {
  const w = watched({ lists: [new VideoApiError(403, 'x')], statuses: [status()] })
  w.watch.refresh(); await settle()
  assert.match(w.last().problem, /project owner/)
  assert.equal(w.timers.at(-1).ms, b.IDLE_WAIT_MS)
})

test('a build sent from here is followed until the server decides', async () => {
  const w = watched({ lists: [ready], statuses: [unconfirmed(), unconfirmed(), status()] })
  w.watch.track(Q); await settle()
  assert.deepEqual([w.last().followed, w.last().build.phase, w.timers.at(-1).ms], [Q, 'unconfirmed', b.ACTIVE_WAIT_MS])
  await w.fire()
  await w.fire()
  assert.equal(w.last().build.phase, 'rendering')
})

test('nothing is read while the page is hidden or after it closes', async () => {
  let shown = false
  const w = watched({ lists: [list], statuses: [status()], visible: () => shown })
  w.watch.refresh(); await settle()
  assert.equal(w.views.length, 0)
  shown = true
  await w.fire()
  assert.equal(w.last().build.phase, 'rendering')
  const n = w.views.length
  w.watch.close(); w.watch.refresh(); w.timers.at(-1).fn(); await settle()
  assert.equal(w.views.length, n)
})

test('waiting for a price ends before the quote does, and a refusal ends it at once', async () => {
  let t = 0
  const opts = { until: 40000, now: () => t, sleep: async ms => { t += ms }, waitFor: c => c.code === 'price_unavailable' }
  const answers = [new VideoApiError(503, 'x'), new VideoApiError(422, 'x', 'price_unavailable'), 'ok']
  const read = async () => { const v = answers.shift(); if (v instanceof Error) throw v; return v }
  assert.equal(await b.readWhenReady(read, opts), 'ok')
  t = 0
  let reads = 0
  await assert.rejects(b.readWhenReady(async () => { reads += 1; throw new VideoApiError(503, 'x') }, opts))
  assert.ok(t < 40000 && reads > 3)
  reads = 0
  await assert.rejects(b.readWhenReady(async () => { reads += 1; throw new VideoApiError(422, 'x', 'lane_disabled') }, opts))
  assert.equal(reads, 1)
})

// ---------------------------------------------------------------- the client
test('the status reads are GETs with no owner token, and a sign-in that did not finish sends nothing', async () => {
  const calls = []
  const answers = [LIST, STATUS]
  const make = owner => createVideoApi({ tokenProvider: async () => 'api-token', r184Ledger: true, ownerTokenProvider: owner,
    fetcher: async (url, init) => { calls.push([url, init]); return new Response(JSON.stringify(answers.shift()), { status: 200, headers: { 'content-type': 'application/json' } }) } })
  const api = make(async () => { throw new Error('popup closed') })
  assert.equal((await api.longVideoBuilds(PROJECT)).builds.length, 1)
  assert.equal((await api.longVideoBuild(PROJECT, Q)).phase, 'rendering')
  assert.match(calls[0][0], /\/long-video\/builds$/)
  assert.match(calls[1][0], new RegExp('/long-video/quotes/' + Q + '/build$'))
  for (const [, init] of calls) {
    assert.ok(!init.method || init.method === 'GET')
    assert.equal(init.headers['X-Ledger-Owner-Token'], undefined)
  }
  const quote = { id: Q, digest: 'a'.repeat(64), expires: Date.now() + 60000 }
  await assert.rejects(api.longVideoLedgerApprove(PROJECT, quote, { confirm: 'c'.repeat(64), cutoff: 'x' }), OwnerSignInError)
  assert.equal(calls.length, 2)
})

// ---------------------------------------------------------------- the page
const open = []
afterEach(() => { for (const p of open.splice(0)) p.unmount() })

async function transpile(file, own = '') {
  const source = (await readFile(new URL('../src/' + file, import.meta.url), 'utf8'))
    .replace(/const \[(\w+), (\w+)\] = useState(?:<[\s\S]*?>)?\(/g,
      (_match, slot, setter) => `const [${slot}, ${setter}] = useState(${JSON.stringify(own + slot)}, `)
  return ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2022 } }).outputText
}
const pageJs = await transpile('LongVideoStudio.tsx'), panelJs = await transpile('LongVideoBuilds.tsx'), redoJs = await transpile('LongVideoRedo.tsx'), moneyJs = await transpile('LongVideoMoney.tsx', 'money.')

function find(node, yes) {
  if (Array.isArray(node)) { for (const c of node) { const got = find(c, yes); if (got) return got } } else if (node && typeof node === 'object') {
    return yes(node) ? node : find(typeof node.type === 'function' ? node.type(node.props) : node.props?.children, yes)
  }
  return undefined
}
const text = node => Array.isArray(node) ? node.map(text).join('') : node && typeof node === 'object'
  ? text(typeof node.type === 'function' ? node.type(node.props) : node.props?.children) : node == null || node === false || node === true ? '' : String(node)

function page({ ledger, stored = null }) {
  const states = new Map(), refs = [], effects = [], keep = new Map(stored ? [['studio.longVideoBuild.' + PROJECT, stored]] : [])
  let cursor = 0, effectCursor = 0
  const react = {
    useState(key, initial) {
      if (!states.has(key)) states.set(key, typeof initial === 'function' ? initial() : initial)
      return [states.get(key), next => states.set(key, typeof next === 'function' ? next(states.get(key)) : next)]
    },
    useRef(value) { const n = cursor++; return refs[n] ?? (refs[n] = { current: value }) },
    useEffect(fn, deps) {
      const n = effectCursor++, old = effects[n]
      if (old && deps && old.deps && deps.every((v, i) => v === old.deps[i])) return
      old?.cleanup?.()
      effects[n] = { deps, cleanup: fn() }
    },
  }
  const storage = { getItem: k => keep.get(k) ?? null, setItem: (k, v) => keep.set(k, v), removeItem: k => keep.delete(k) }
  const load = (js, extra) => {
    const exports = {}
    runInNewContext(js, { exports, require: name => ({ react, 'react/jsx-runtime': require('react/jsx-runtime'),
      './longVideoDraft.mjs': draft, './secureJourney.mjs': secure, './longVideoDownload.mjs': downloads, './longVideoBuild.mjs': b,
      './StudioSpending': { StudioSpending: () => null }, './LongVideoStudio.css': {}, './contentSafety.mjs': { safetyText: () => null }, './StudioRelease': { StudioReleaseItems: () => null }, './StudioPages': { StudioPages: () => null }, './LongVideoShotImages': { LongVideoShotImages: () => null }, ...extra })[name] ?? assert.fail('unmocked module: ' + name),
    window: { setTimeout: (fn, ms) => (ms === 0 ? setImmediate(fn) : 0), clearTimeout() {}, localStorage: storage },
    document: { visibilityState: 'visible', addEventListener() {}, removeEventListener() {} },
    URL: { createObjectURL: () => 'blob:x', revokeObjectURL() {} }, performance, AbortController, Intl })
    return exports
  }
  const { LongVideoBuilds } = load(panelJs, {}), { LongVideoRedo } = load(redoJs, {}), { LongVideoMoney } = load(moneyJs, { './LongVideoShotMoney': { LongVideoShotMoney: () => null }, './WorkList': { WorkList: () => null } })
  const Page = load(pageJs, { './LongVideoBuilds': { LongVideoBuilds }, './LongVideoRedo': { LongVideoRedo }, './LongVideoMoney': { LongVideoMoney } }).default
  const calls = { mint: 0, preview: 0, approve: 0 }
  const quote = { id: Q, digest: 'd'.repeat(64), model_id: 'happywan-720p', duration_s: 10, estimated_cents: 110, currency: 'USD',
    expires: Date.now() + 600000, shots: [{ position: 1, duration_s: 10, estimated_cents: 110 }] }
  const hold = { confirm: 'c'.repeat(64), cutoff: '2026-12-28T13:00:00+00:00', endpoints: ['x'], maxChargeCents: 150, shotCount: 1, shotSeconds: 10 }
  const props = { projectName: 'Fixture', estimate: async () => assert.fail('no estimate'), onClose() {}, download: async () => new Blob(['v']),
    stop: async () => assert.fail('no stop'), quoteConnection: { fixture: false, approve: async () => assert.fail('old approve'),
      mint: async () => { calls.mint += 1; return quote },
      ledger: { projectId: PROJECT, preview: async () => { calls.preview += 1; return hold }, list: async () => ready,
        ...ledger, approve: async (...a) => { calls.approve += 1; return ledger.approve(...a) } } } }
  const render = () => { cursor = 0; effectCursor = 0; return Page(props) }
  const button = name => find(render(), n => n.type === 'button' && text(n) === name)
  const self = { states, keep, calls, render, button, shown: () => text(render()),
    unmount() { for (const e of effects) e?.cleanup?.() },
    async quote() {
      render(); await settle()
      states.set('shots', [{ id: 1, prompt: 'a red kite', duration_s: 10 }])
      find(render(), n => n.type === 'form').props.onSubmit({ preventDefault() {} }); await settle()
    },
    async press(name) { const x = button(name); assert.ok(x && !x.props.disabled, 'no button: ' + name); x.props.onClick(); await settle() } }
  open.push(self)
  return self
}

test('one quote, one maximum, one Build Video; then the server’s status is shown', async () => {
  let phase = unconfirmed
  const p = page({ ledger: { approve: async () => { phase = status; return 'approved' }, status: async () => phase() } })
  await p.quote()
  assert.match(p.shown(), /Most this video can cost: \$1\.50/)
  assert.match(p.shown(), /not guaranteed/)
  assert.equal(p.button('Review the ledger hold'), undefined)
  await p.press('Build Video')
  assert.deepEqual(p.calls, { mint: 1, preview: 1, approve: 1 })
  assert.match(p.shown(), /Shot 2 of 2\. Fal is rendering this shot\./)
  assert.match(p.shown(), /You can close this page/)
  assert.equal(p.button('Build Video'), undefined)
  assert.equal(p.keep.size, 0)
})

test('a plan that does not fit says by how much, and fits by itself once Fal shows more money', async () => {
  let account = ACCOUNT, previews = 0
  const list = async () => b.readBuildList({ ...LIST, readiness: { state: 'ready', reasons: [], available_nano: '5' }, builds: [], account }, PROJECT)
  const p = page({ ledger: { list, status: async () => unconfirmed(), approve: async () => assert.fail('nothing was pressed'),
    preview: async () => { previews += 1; return { confirm: 'c'.repeat(64), cutoff: '2026-12-28T13:00:00+00:00', endpoints: ['x'], maxChargeCents: 150, shotCount: 1, shotSeconds: 10 } } } })
  await p.quote(); p.render(); await settle()
  assert.match(p.shown(), /Fal balance\$4\.00Held for open work\$0\.00New bills from Fal\$1\.00Bills not matched to a shot yet\$0\.01Always kept back\$2\.00Can be used for a new video\$0\.99/)
  assert.match(p.shown(), /it counts by itself within a few minutes.*short by \$0\.51/)
  assert.equal(p.button('Build Video').props.disabled, true)
  account = { ...ACCOUNT, balance_nano: '29000000000' }
  p.button('Refresh').props.onClick(); await settle()
  assert.match(p.shown(), /counts after the next reading/)
  assert.equal(p.button('Build Video').props.disabled, true)
  account = { ...account, counted_nano: '29000000000', capacity_nano: '25999999999', quote_short_nano: '0' }
  p.button('Refresh').props.onClick(); await settle()
  assert.equal(p.button('Build Video').props.disabled, false)
  assert.equal(previews, 1)                                             // the same quote and maximum: nothing to redo or confirm
  assert.doesNotMatch(p.shown(), /deposit/i)
})

test('why a build is not going on is said: Fal refused, or the money no longer covers it', () => {
  assert.match(b.REASONS.fal_refused, /Fal refused a shot.*Nothing is sent again or paid automatically/)
  assert.match(b.REASONS.waiting_for_funds, /continues by itself/)
})

test('stale and unreadable spending details are said plainly', async () => {
  for (const [account, words] of [[{ ...ACCOUNT, evidence: 'stale' }, /Out of date/], [null, /not available right now/],
    [{ ...ACCOUNT, evidence: 'unavailable', balance_nano: null, observed_at: null }, /has not been read yet/]]) {
    const p = page({ ledger: { list: async () => b.readBuildList({ ...READY, account }, PROJECT), status: async () => unconfirmed() } })
    p.render(); await settle()
    assert.match(p.shown(), words)
  }
})

test('a lost answer is never sent again: the server’s record decides, even in a new page', async () => {
  const p = page({ ledger: { approve: async () => { throw new VideoApiError(0, 'timed out') }, status: async () => unconfirmed() } })
  await p.quote()
  await p.press('Build Video')
  assert.equal(p.calls.approve, 1)
  assert.match(p.shown(), /Checking whether this build was approved\. Do not build it again/)
  assert.equal(p.button('Build Video'), undefined)
  assert.equal([...p.keep.values()][0], Q)                          // survives closing the browser

  const later = page({ stored: Q, ledger: { approve: async () => assert.fail('never again'), status: async () => status() } })
  later.render(); await settle()
  assert.match(later.shown(), /Fal is rendering/)
  assert.deepEqual([later.calls.approve, later.keep.size], [0, 0])

  const never = page({ stored: Q, ledger: { approve: async () => assert.fail('never again'), status: async () => notApproved() } })
  never.render(); await settle()
  assert.match(never.shown(), /not approved\. Nothing was held or charged\. Get a fresh quote/)
  assert.equal(never.states.get('approval'), 'idle')
})

test('after a refusal only the server’s permanent record ends the tracking', async () => {
  const refuse = async () => { throw new VideoApiError(409, 'x', 'confirm_mismatch') }
  const p = page({ ledger: { approve: refuse, status: async () => notApproved() } })
  await p.quote()
  await p.press('Build Video')
  assert.equal(p.states.get('approval'), 'idle')
  assert.match(p.shown(), /price or plan changed.*Nothing was approved.*fresh quote/)
  assert.equal(p.button('Build Video'), undefined)                   // that quote is closed; a new one shows a new maximum
  for (const answer of [async () => unconfirmed(), async () => { throw new VideoApiError(503, 'x') }]) {   // ChatGPT 5.3 H3
    const q = page({ ledger: { approve: refuse, status: answer } })
    await q.quote()
    await q.press('Build Video')
    assert.equal(q.states.get('approval'), 'unknown')
    assert.equal(q.button('Build Video'), undefined)
    assert.equal(q.keep.size, 1)
  }
  const done = page({ ledger: { approve: refuse, status: async () => status() } })
  await done.quote()
  await done.press('Build Video')
  assert.match(done.shown(), /Fal is rendering/)                     // an earlier approval had committed
})

test('a fresh browser finds a sent build in the server’s list and cannot start another', async () => {   // ChatGPT 5.3 H2
  const sent = b.readBuildList({ ...LIST, readiness: { state: 'waiting', reasons: ['build_unconfirmed'], available_nano: '5' },
    builds: [{ ...LIST.builds[0], phase: 'unconfirmed', approved_at: null, opened_at: T, max_charge_nano: null }] }, PROJECT)
  const asked = []
  const p = page({ ledger: { approve: async () => assert.fail('no'), list: async () => sent, status: async id => { asked.push(id); return unconfirmed() } } })
  assert.equal(p.keep.size, 0)
  await p.quote()
  assert.equal(asked[0], Q)
  assert.match(p.shown(), /Checking whether this build was approved/)
  assert.equal(p.button('Build Video').props.disabled, true)
  assert.match(p.shown(), /earlier build was sent and is still being checked/)
})

test('a quote that was only priced is shown, never followed, and a sent one is tracked until decided', async () => {   // ChatGPT round 2 H2
  const row = { ...LIST.builds[0], phase: 'prepared', approved_at: null, opened_at: T, max_charge_nano: null }
  const priced = b.readBuildList({ ...LIST, readiness: { state: 'ready', reasons: [], available_nano: '5' }, builds: [row] }, PROJECT)
  const prepared = () => ({ ...unconfirmed(), phase: 'prepared' })
  const fresh = page({ ledger: { approve: async () => assert.fail('no'), list: async () => priced, status: async () => assert.fail('nothing to follow') } })
  fresh.render(); await settle()
  assert.match(fresh.shown(), /priced earlier has not been built.*may still arrive.*closes it for good/)
  const p = page({ ledger: { approve: async () => { throw new VideoApiError(0, 'timed out') }, list: async () => priced, status: async () => prepared() } })
  await p.quote()
  assert.doesNotMatch(p.shown(), /priced earlier/)                    // this page's own quote
  await p.press('Build Video')
  assert.match(p.shown(), /has not reached the server/)
  assert.deepEqual([p.button('Build Video'), p.states.get('approval'), p.keep.size], [undefined, 'unknown', 1])
})

test('a sign-in that did not finish sent nothing, so Build Video stays', async () => {
  const p = page({ ledger: { approve: async () => { throw new OwnerSignInError() }, status: async () => unconfirmed() } })
  await p.quote()
  await p.press('Build Video')
  assert.match(p.shown(), /nothing was sent/)
  assert.ok(p.button('Build Video'))
  assert.equal(p.keep.size, 0)
})

test('Build Video waits, with the reason, while the ledger is not ready', async () => {
  const p = page({ ledger: { approve: async () => assert.fail('no'), status: async () => status({ phase: 'finishing', reason: 'joining_video', shot: null }), list: async () => list } })
  await p.quote()
  assert.equal(p.button('Build Video').props.disabled, true)
  assert.match(p.shown(), /Another build is still open/)
})

test('a finished build plays from the list with no ID typed', async () => {
  const done = status({ phase: 'ready', reason: null, shot: null, settling: false, held_nano: '0' })
  const p = page({ ledger: { approve: async () => assert.fail('no'), status: async () => done,
    list: async () => ({ ...ready, builds: [{ ...list.builds[0], phase: 'ready' }] }) } })
  p.render(); await settle()
  assert.match(p.shown(), /Costs are final\. Nothing is held\./)
  assert.equal(find(p.render(), n => n.type === 'input'), undefined)
  await p.press('Play or download')
  assert.match(p.shown(), /Save MP4/)
})

// ---------------------------------------------------------------- redo chosen shots of a finished video
const FILM = [{ seconds: 10, shot: 1 }, { seconds: 10, shot: 2 }, { seconds: 5, shot: 3 }]
const row = (prompt, seconds = 10, images = []) => ({ prompt, seconds, images })
const redoAnswer = over => ({ state: 'quoted', submission_authorized: false, project_id: PROJECT, quote_id: Q2, quote_digest: 'd'.repeat(64),
  profile: 'happywan-720p', model_id: 'happywan-720p', endpoint_id: 'alibaba/happy-wan/text-to-video', resolution: '720p', currency: 'USD',
  pricing_version: 'v', expires_at: new Date(Date.now() + 500000).toISOString().replace('Z', '+00:00'), shot_count: 1, duration_s: 10,
  concurrency: 1, estimated_cents: 100, quote_ceiling_cents: 100, shots: [{ position: 1, duration_s: 10, estimated_cents: 100, reference_images: 0 }], sound: 'silent',
  base_quote_id: Q, silent: true, film: [{ duration_s: 10, shot: null }, { duration_s: 10, shot: 1 }, { duration_s: 5, shot: null }], ...over })

test('a redo asks only for the chosen shots, and its quote must match them exactly', () => {
  const body = draft.makeRedoRequest(FILM, new Map([[2, row(' a new kite ')]]), 'silent')
  assert.deepEqual(body, { replacements: [{ position: 2, prompt: 'a new kite', duration_s: 10 }], silent: true, sound: 'silent' })
  assert.equal(draft.makeRedoRequest(FILM, new Map([[2, row('x')]]), 'all', ' dusk ').shared_brief, 'dusk')
  assert.throws(() => draft.makeRedoRequest(FILM, new Map(), 'silent'), /at least one shot/)
  assert.throws(() => draft.makeRedoRequest(FILM, new Map([[2, row(' ')]]), 'silent'), /Shot 2 needs/)
  assert.throws(() => draft.makeRedoRequest(FILM, new Map([[1, row('a')], [2, row('b')], [3, row('c')]]), 'silent'), /Keep at least one/)
  const q = draft.readRedoQuote(redoAnswer(), PROJECT, Q, FILM, body)
  assert.deepEqual([q.id, q.base, q.silent, q.duration_s, q.estimated_cents, q.film.map(p => p.shot)], [Q2, Q, true, 10, 100, [null, 1, null]])
  const film = redoAnswer().film
  for (const bad of [{ base_quote_id: Q2 }, { quote_id: Q }, { silent: false }, { film: undefined }, { film: film.slice(1) },
    { film: [{ duration_s: 10, shot: 1 }, { duration_s: 10, shot: null }, film[2]] }, { film: [film[0], film[1], { duration_s: 10, shot: null }] },
    { film: [{ ...film[0], sha256: 'x' }, film[1], film[2]] }, { model_id: 'other' },
    { shots: [{ position: 1, duration_s: 5, estimated_cents: 100, reference_images: 0 }] }, { sound: 'all' }, { sound: undefined },
    { shots: [{ position: 1, duration_s: 10, estimated_cents: 100, reference_images: 1 }] }]) {
    assert.throws(() => draft.readRedoQuote(redoAnswer(bad), PROJECT, Q, FILM, body), undefined, JSON.stringify(bad))
  }
})

test('5.4: a redone shot may have a new length and images, and the quote must show both', () => {
  const pic = 'e'.repeat(64)
  const body = draft.makeRedoRequest(FILM, new Map([[2, row('kite', 7, [pic])]]), 'scene')
  assert.deepEqual(body.replacements, [{ position: 2, prompt: 'kite', duration_s: 7, images: [pic] }])
  const good = { duration_s: 7, estimated_cents: 70, quote_ceiling_cents: 70, sound: 'scene', silent: false,
    shots: [{ position: 1, duration_s: 7, estimated_cents: 70, reference_images: 1 }],
    film: [{ duration_s: 10, shot: null }, { duration_s: 7, shot: 1 }, { duration_s: 5, shot: null }] }
  const q = draft.readRedoQuote(redoAnswer(good), PROJECT, Q, FILM, body)
  assert.deepEqual([q.duration_s, q.images, q.sound], [7, [1], 'scene'])
  assert.throws(() => draft.readRedoQuote(redoAnswer({ ...good, film: redoAnswer().film }), PROJECT, Q, FILM, body))
  for (const r of [row('k', 11), row('k', 1), row('k', 2.5), row('k', 7, [pic, pic]), row('k', 7, ['https://x']), row('k', 7, ['a', 'b', 'c', 'd', 'e'].map(c => c.repeat(64)))]) {
    assert.throws(() => draft.makeRedoRequest(FILM, new Map([[2, r]]), 'scene'))
  }
})

test('the owner picks shots of a finished video and builds only those', async () => {
  const done = status({ phase: 'ready', reason: null, shot: null, settling: false, held_nano: '0',
    film: FILM.slice(0, 2).map(p => ({ duration_s: p.seconds, shot: p.shot })) })
  const asked = []
  const quote = { id: Q2, base: Q, silent: true, digest: 'd'.repeat(64), model_id: 'wan26-720p', duration_s: 10, estimated_cents: 100, currency: 'USD',
    expires: Date.now() + 600000, shots: [{ position: 1, duration_s: 10, estimated_cents: 100 }], film: [{ seconds: 10, shot: null }, { seconds: 10, shot: 1 }] }
  const p = page({ ledger: { approve: async q => { asked.push(q.id); return 'approved' }, status: async id => id === Q ? done : unconfirmed(),
    redo: async (id, film, body) => { asked.push([id, film.length, body]); return quote },
    list: async () => ({ ...ready, builds: [{ ...list.builds[0], phase: 'ready' }] }) } })
  p.render(); await settle()
  await p.press('Redo some shots…')
  assert.match(p.shown(), /The video you have now is kept/)
  assert.equal(p.button('Get exact quote').props.disabled, true)
  find(p.render(), n => n.type === 'input' && n.props.type === 'checkbox' && n.props.checked === false).props.onChange({ target: { checked: true } })
  find(p.render(), n => n.type === 'textarea').props.onChange({ target: { value: 'a new kite' } })
  assert.match(p.shown(), /1 of 2 shots to redo, 10 new seconds/)
  find(p.render(), n => n.type === 'form').props.onSubmit({ preventDefault() {} }); await settle()
  assert.deepEqual(JSON.parse(JSON.stringify(asked)), [[Q, 2, { replacements: [{ position: 1, prompt: 'a new kite', duration_s: 10 }], silent: true, sound: 'silent' }]])
  assert.match(p.shown(), /2 shots, 20 seconds, silent\. You pay only for the 1 new shot\./)
  assert.match(p.shown(), /Shot 1: 10 seconds, reused, \$0\.00/)
  await p.press('Build Video')
  assert.deepEqual([asked[1], p.calls.approve, p.calls.mint], [Q2, 1, 0])
})

test('a redo in progress shows where its shots sit in the finished video', async () => {
  const s = status({ film: [{ duration_s: 10, shot: null }, { duration_s: 10, shot: 1 }, { duration_s: 10, shot: null }, { duration_s: 10, shot: 2 }] })
  const p = page({ ledger: { approve: async () => assert.fail('no'), status: async () => s, list: async () => list } })
  p.render(); await settle()
  assert.match(p.shown(), /Shot 4 \(new shot 2 of 2\)\. Fal is rendering/)
  assert.match(p.shown(), /1 of 2 new shots saved\. 2 reused from an earlier video\./)
  assert.match(p.shown(), /Shot 1: 10 seconds, reused/)
  for (const film of [[], undefined, [{ duration_s: 10, shot: 2 }, { duration_s: 10, shot: 1 }], [{ duration_s: 10, shot: 1 }]]) assert.throws(() => status({ film }), /verified/)
})

// ---------------------------------------------------------------- Resume with nothing to copy
const soon = () => new Date(Date.now() + 600000).toISOString()
const check = over => ({ challengeId: 'c'.repeat(32), purpose: 'reverify', expiresAt: soon(), renderAttested: false, policyAttested: false, ...over })

test('Resume starts the check, waits for both jobs, and tells the ID to nobody', async () => {
  const seen = [], ran = []
  const states = [new VideoApiError(503, 'x'), { check: check() }, { check: check({ renderAttested: true }) }, { check: check({ renderAttested: true, policyAttested: true }) }]
  const api = { preview: async step => ({ step }), run: async (step, args) => { ran.push([step, args]); return { state: 'committed', result: { challengeId: 'c'.repeat(32) } } },
    status: async () => { const s = states.shift(); if (s instanceof Error) throw s; return s } }
  const id = await resume.runCheck(api, { signal: new AbortController().signal, onProgress: t => seen.push(t), sleep: async () => {} })
  assert.equal(id, 'c'.repeat(32))
  assert.deepEqual(ran, [['activation-challenge', { purpose: 'reverify' }]])
  assert.equal(seen.length, 3)
  assert.ok(!seen.join().includes(id))
})

test('5.4: a Fal key that ends soon is named, and it blocks nothing', () => {
  const at = '2027-03-18T12:00:00+00:00', now = Date.parse('2027-03-10T00:00:00Z')
  const got = ends => b.readBuildList({ ...LIST, readiness: { state: 'ready', reasons: [], available_nano: '5', key_ends: ends } }, PROJECT).readiness
  assert.deepEqual(got({ key: 'read', at }), { state: 'ready', reasons: [], keyEnds: { key: 'read', at } })
  assert.equal(b.readBuildList(LIST, PROJECT).readiness.keyEnds, null)                 // a service before 5.4
  for (const bad of [{ key: 'read' }, { key: 'x', at }, { key: 'read', at: 'soon' }, 'x']) assert.throws(() => got(bad), /verified/)
  assert.match(b.keyEndsText({ key: 'read', at }, now), /reads prices or results ends on .*18.* Replace it before then/)
  assert.match(b.keyEndsText({ key: 'read', at }, Date.parse(at) + 1), /ended on .* If it was not replaced, builds stop/)
  assert.match(b.keyEndsText({ key: 'render', at }, now), /starts clips ends on .* Replace it in Ledger setup/)
})

test('5.4: the page names the one next step, from the ledger\u2019s own status', () => {
  const key = { activationId: 'x', state: 'active', expiresAt: new Date(Date.now() + 864e5).toISOString() }
  const policy = { acceptedAt: '2026-12-29T00:00:00+00:00' }
  const s = (account, activation, p = policy) => ({ account: { baselineSet: true, admissionStopped: false, dispatchStopped: false, ...account }, activation, policy: p })
  const off = { admissionStopped: true, dispatchStopped: true }
  const old = { ...key, expiresAt: new Date(Date.now() + 6e5).toISOString() }
  for (const [status, step] of [[null, 'none'], [s({}, key), 'open'], [s(off, key), 'resume'], [s({ dispatchStopped: true }, key), 'resume'],
    [s({}, old), 'stop'], [s(off, old), 'end-key'], [s(off, { ...key, state: 'revoked' }), 'new-key'], [s(off, null), 'new-key'],
    [s(off, null, { acceptedAt: null }), 'accept'], [s({}, key, { acceptedAt: null }), 'accept'], [s({ ...off, baselineSet: false }, null), 'baseline']]) {
    assert.equal(resume.nextStep(status), step)
  }
})

test('a Stop or an expired check ends Resume', async () => {
  for (const c of [null, check({ challengeId: 'd'.repeat(32) }), check({ expiresAt: '2020-01-01T00:00:00Z' })]) {
    const api = { preview: async () => ({}), run: async () => ({ state: 'committed', result: { challengeId: 'c'.repeat(32) } }), status: async () => ({ check: c }) }
    await assert.rejects(resume.runCheck(api, { signal: new AbortController().signal, sleep: async () => {} }), /Start the check again/)
  }
})

test('the confirmed Resume repeats itself only while a balance reading is under way', async () => {
  const shown = { confirm: 'c'.repeat(64) }, sent = []
  const answers = [new VideoApiError(422, 'x', 'evidence_incomplete'), new VideoApiError(422, 'x', 'evidence_incomplete'), { state: 'committed' }]
  const run = async (step, args, preview) => { sent.push(preview); const a = answers.shift(); if (a instanceof Error) throw a; return a }
  const opts = { signal: new AbortController().signal, sleep: async () => {} }
  assert.equal((await resume.confirmResume({ run }, 'i', shown, opts)).state, 'committed')
  assert.ok(sent.length === 3 && sent.every(p => p === shown))
  for (const cause of [new VideoApiError(422, 'x', 'confirm_mismatch'), new VideoApiError(0, 'timed out'), new VideoApiError(503, 'x')]) {
    let n = 0
    await assert.rejects(resume.confirmResume({ run: async () => { n += 1; throw cause } }, 'i', shown, opts))
    assert.equal(n, 1)
  }
})

test('the setup page never shows or asks for a check ID', async () => {
  const source = await readFile(new URL('../src/LedgerSetup.tsx', import.meta.url), 'utf8')
  assert.doesNotMatch(source, /ledger-challenge|Check ID|setChallengeId/)
})
