// Exercise the real TSX handlers with a fixture account, API, and hook state.
// The portable browser runner in e2e covers DOM/focus when Chromium is available.
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { test } from 'node:test'
import { runInNewContext } from 'node:vm'
import ts from 'typescript'
import * as secure from '../src/secureJourney.mjs'
import * as journey from '../src/mockJourney.mjs'

const require = createRequire(import.meta.url)
const source = (await readFile(process.env.STUDIO_QUEUE_BASELINE_SOURCE ||
  new URL('../src/SecureStudio.tsx', import.meta.url), 'utf8'))
  .replaceAll('import.meta.env', '__studioEnv')
  .replace(/const \[(\w+), (\w+)\] = useState(?:<[^\n]*?>)?\(/g,
    (_match, slot, setter) => `const [${slot}, ${setter}] = useState(${JSON.stringify(slot)}, `)
const js = ts.transpileModule(source, { compilerOptions: {
  module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2022,
} }).outputText
const savedJobJs = ts.transpileModule(await readFile(new URL('../src/studioSavedJob.ts', import.meta.url), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText

const PROJECT = '10234567-0123-4123-8123-0123456789ab'
const OWNER = '20234567-0123-4123-8123-0123456789ab'
const JOB = '30234567-0123-4123-8123-0123456789ab'
const account = 'fixture-owner'
const origin = 'https://studio.invalid'
const label = 'Prepare this job for the approved render'
const MyJobs = () => null
const authenticated = { homeAccountId: account }

function find(node, predicate) {
  if (Array.isArray(node)) {
    for (const child of node) { const yes = find(child, predicate); if (yes) return yes }
  } else if (node && typeof node === 'object') {
    if (predicate(node)) return node
    return find(node.props?.children, predicate)
  }
  return undefined
}

function fixture({ entries = new Map(), fail = false, paid = true, synthetic = false, owner = OWNER } = {}) {
  const states = new Map([
    ['projectId', PROJECT], ['projects', [{ id: PROJECT, name: 'Fixture project', owner_id: OWNER }]],
    ['limitsState', { key: JSON.stringify([account, PROJECT, 0]), limits: {
      project_id: PROJECT, available_cents: 1000, remaining_duration_s: 30, paid_path_enabled: paid,
    } }],
  ])
  const refs = []
  let cursor = 0
  const calls = []
  const api = {
    async status(id, job) {
      calls.push(['read', id, job])
      return { job_id: JOB, owner_id: owner, status: 'created', created_at: 'fixture', prompt: 'Fixture scene',
        profile: synthetic ? 'synthetic-300s' : secure.PAID_ONE_CLIP_PROFILE,
        duration_s: synthetic ? 300 : 5, estimated_cents: synthetic ? 0 : 50, draft_version: 1,
        prompt_sha256: 'a'.repeat(64) }
    },
    async queue(id, job) {
      calls.push(['queue', id, job])
      if (fail) throw new secure.VideoApiError(503, 'Fixture did not confirm the queue result.')
      return { job_id: JOB, status: 'queued', dispatched: false }
    },
  }
  const react = {
    useState(key, initial) {
      if (!states.has(key)) states.set(key, typeof initial === 'function' ? initial() : initial)
      return [states.get(key), next => states.set(key, typeof next === 'function' ? next(states.get(key)) : next)]
    },
    useRef(value) { const n = cursor++; return refs[n] ?? (refs[n] = { current: value }) },
    useMemo(fn) { return fn() },
    useCallback(fn) { return fn },
    useEffect() {},   // Explicit fixture reads stand in for the status polling timer.
  }
  const savedJobExports = {}
  const savedJobs = new Map()
  runInNewContext(savedJobJs, { exports: savedJobExports, sessionStorage: {
    getItem: key => savedJobs.get(key) ?? null, setItem: (key, value) => savedJobs.set(key, value),
  } })
  const fixtures = {
    react, 'react/jsx-runtime': require('react/jsx-runtime'),
    './entraAuth': { getSignedInAccount: async () => authenticated, acquireApiToken: async () => ({ accessToken: 'fixture' }) },
    './entraAuthCore': { STUDIO_OWNER_V43_ORIGIN: origin },
    './secureJourney.mjs': { ...secure, createVideoApi: () => api },
    './mockJourney.mjs': journey,
    './statusPolling.mjs': {},
    './composer/questions.mjs': { readyToConfirm: () => true },
    './composer/brandTerms.mjs': { DEFAULT_BRAND_TERMS: [] },
    './studioSavedJob': savedJobExports,
    './StudioJobList': { StudioJobList: MyJobs },
    './StudioAdmin': { StudioAdmin: () => null },
  }
  const exports = {}
  runInNewContext(js, { exports, require: name => {
    assert.ok(Object.hasOwn(fixtures, name), 'unmocked module: ' + name)
    return fixtures[name]
  }, AbortController, window: {
    location: { origin, hostname: 'studio.invalid' },
    localStorage: { getItem: key => entries.get(key) ?? null, setItem: (key, value) => entries.set(key, value) },
  }, __studioEnv: { VITE_ENABLE_STUDIO_PROJECT_PICKER: 'true' } })
  const render = () => { cursor = 0; return exports.default({ accountIdentity: account }) }
  const button = text => find(render(), node => node.type === 'button' && node.props.children === text)
  return { calls, entries, button, states,
    async reopen() {
      find(render(), node => node.type === MyJobs).props.open(JOB)
      await new Promise(resolve => setImmediate(resolve))
    },
  }
}

test('My Jobs only reads, then a separate action queues that same confirmed hosted job once', async () => {
  const ui = fixture()
  await ui.reopen()
  assert.deepEqual(ui.calls, [['read', PROJECT, JOB]])
  assert.equal(ui.states.get('readOnlyJobId'), JOB)
  const prepare = ui.button(label)
  assert.ok(prepare && !prepare.props.disabled, 'reopened paid job is missing its explicit prepare action')
  await Promise.all([prepare.props.onClick(), prepare.props.onClick()])
  assert.deepEqual(ui.calls, [['read', PROJECT, JOB], ['queue', PROJECT, JOB]])
  assert.equal(ui.states.get('job').status, 'queued')
  assert.equal(ui.button(label), undefined)
})

test('an ambiguous result stays held after fresh mount, with no second queue', async () => {
  const ui = fixture({ fail: true })
  await ui.reopen()
  await ui.button(label).props.onClick()
  assert.match(ui.states.get('queueError'), /original outcome reconciled/)
  const reopened = fixture({ entries: ui.entries })
  await reopened.reopen()
  assert.equal(reopened.button(label), undefined)
  assert.deepEqual(reopened.calls, [['read', PROJECT, JOB]])
})

for (const [name, flags] of [['closed intake', { paid: false }], ['wrong owner', { owner: JOB }],
  ['synthetic history', { synthetic: true }]]) {
  test(name + ' does not offer a queue action from history', async () => {
    const ui = fixture(flags)
    await ui.reopen()
    assert.equal(ui.button(label), undefined)
    assert.equal(ui.button('Retry synthetic queue'), undefined)
    assert.deepEqual(ui.calls, [['read', PROJECT, JOB]])
  })
}

for (const [name, change] of [
  ['missing snapshot', () => null],
  ['unavailable ledger', snapshot => ({ ...snapshot, limits: null })],
  ['stale signed-in context', snapshot => ({ ...snapshot, key: JSON.stringify(['another-account', PROJECT, 0]) })],
]) {
  test('R98: ' + name + ' holds reopened paid job without a write or budget reset', async () => {
    const ui = fixture()
    ui.states.set('limitsState', change(ui.states.get('limitsState')))
    const heldSnapshot = ui.states.get('limitsState')
    await ui.reopen()
    assert.equal(ui.button(label), undefined)
    assert.equal(ui.button('Retry synthetic queue'), undefined)
    assert.deepEqual(ui.calls, [['read', PROJECT, JOB]])
    assert.strictEqual(ui.states.get('limitsState'), heldSnapshot)
    assert.equal(ui.entries.size, 0)
    assert.equal(ui.states.get('job').status, 'created')
  })
}
