// Release 5.2.2 (pre-review of cd46453, Low 6): the real TSX wiring of the
// long-video download. Same approach as hostedQueueResumeComponent: the TSX
// runs with fixture hooks, and handlers are called on the rendered tree.
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { test } from 'node:test'
import { runInNewContext } from 'node:vm'
import ts from 'typescript'
import * as secure from '../src/secureJourney.mjs'
import * as draft from '../src/longVideoDraft.mjs'
import * as builds from '../src/longVideoBuild.mjs'
import * as downloads from '../src/longVideoDownload.mjs'
import * as journey from '../src/mockJourney.mjs'

const require = createRequire(import.meta.url)
const A = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
const B = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'
const PROJECT = '10234567-0123-4123-8123-0123456789ab'
const OWNER = '20234567-0123-4123-8123-0123456789ab'
const account = 'fixture-owner'
const settle = () => new Promise(resolve => setImmediate(resolve))

async function transpile(file) {
  const source = (await readFile(new URL('../src/' + file, import.meta.url), 'utf8'))
    .replaceAll('import.meta.env', '__studioEnv')
    .replace(/const \[(\w+), (\w+)\] = useState(?:<[\s\S]*?>)?\(/g,
      (_match, slot, setter) => `const [${slot}, ${setter}] = useState(${JSON.stringify(slot)}, `)
  return ts.transpileModule(source, { compilerOptions: {
    module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2022,
  } }).outputText
}
const longVideoJs = await transpile('LongVideoStudio.tsx')
const secureStudioJs = await transpile('SecureStudio.tsx')

function find(node, predicate) {
  if (Array.isArray(node)) {
    for (const child of node) { const yes = find(child, predicate); if (yes) return yes }
  } else if (node && typeof node === 'object') {
    if (predicate(node)) return node
    return find(node.props?.children, predicate)
  }
  return undefined
}
const text = node => Array.isArray(node) ? node.map(text).join('') :
  node && typeof node === 'object' ? text(node.props?.children) : node == null || node === false ? '' : String(node)

// Fixture hooks: keyed state, positional refs, and effects that run during render
// when their dependencies change (cleanup first), as React would after commit.
function hooks(states, { runEffects = true } = {}) {
  const refs = []
  const effects = []
  let cursor = 0
  let effectCursor = 0
  const react = {
    useState(key, initial) {
      if (!states.has(key)) states.set(key, typeof initial === 'function' ? initial() : initial)
      return [states.get(key), next => states.set(key, typeof next === 'function' ? next(states.get(key)) : next)]
    },
    useRef(value) { const n = cursor++; return refs[n] ?? (refs[n] = { current: value }) },
    useMemo(fn) { return fn() },
    useCallback(fn) { return fn },
    useEffect(fn, deps) {
      if (!runEffects) return     // SecureStudio: explicit calls stand in for its effects
      const n = effectCursor++
      const old = effects[n]
      if (old && deps && old.deps && deps.length === old.deps.length && deps.every((v, i) => v === old.deps[i])) return
      old?.cleanup?.()
      effects[n] = { deps, cleanup: fn() }
    },
    useLayoutEffect() {},
  }
  return {
    react,
    begin() { cursor = 0; effectCursor = 0 },
    unmount() { for (const e of effects) e?.cleanup?.() },
    // Effects torn down and re-run with state and refs kept (React <Activity> hide/show).
    remount() { for (const e of effects) e?.cleanup?.(); effects.length = 0 },
  }
}

function longVideo({ download } = {}) {
  const states = new Map()
  const h = hooks(states)
  const exports = {}
  runInNewContext(longVideoJs, { exports, require: name => ({
    react: h.react, 'react/jsx-runtime': require('react/jsx-runtime'),
    './longVideoDraft.mjs': draft, './secureJourney.mjs': secure, './longVideoDownload.mjs': downloads,
    './longVideoBuild.mjs': builds, './LongVideoBuilds': { LongVideoBuilds: () => null },
    './LongVideoMoney': { LongVideoMoney: () => null }, './LongVideoRedo': { LongVideoRedo: () => null },
    './LongVideoShotImages': { LongVideoShotImages: () => null },
    './StudioSpending': { StudioSpending: () => null }, './LongVideoStudio.css': {}, './contentSafety.mjs': { safetyText: () => null }, './StudioRelease': { StudioReleaseItems: () => null }, './StudioPages': { StudioPages: () => null },
  })[name] ?? assert.fail('unmocked module: ' + name), window: { setTimeout: () => 0, clearTimeout() {} },
  URL: { createObjectURL: () => 'blob:fixture-' + Math.random(), revokeObjectURL() {} }, performance, AbortController })
  const props = { projectName: 'Fixture', estimate: async () => assert.fail('no estimate'), onClose() {}, download }
  // An approved quote B is on screen, so the "Download this video…" shortcut shows.
  const quote = { id: B, digest: 'd'.repeat(64), model_id: 'wan26-720p', duration_s: 120, estimated_cents: 1200,
    currency: 'USD', expires: Date.now() + 600000, shots: [] }
  states.set('preview', quote).set('quote', quote).set('approval', 'reserved')
  const render = () => { h.begin(); return exports.default(props) }
  const section = () => find(render(), n => n.props?.['aria-labelledby'] === 'long-video-download-heading')
  return {
    states, render, unmount: h.unmount, remount: h.remount,
    type(value) { find(section(), n => n.type === 'input').props.onChange({ target: { value } }) },
    get: () => find(section(), n => n.type === 'button').props.onClick(),
    shortcut: () => find(render(), n => n.type === 'button' && text(n) === 'Download this video…').props.onClick(),
    shown: () => text(section()),
  }
}

test('the approved-quote shortcut aborts the other quote’s download and never shows its error', async () => {
  const pending = {}
  const ui = longVideo({ download: (id, signal) => new Promise((_resolve, reject) => {
    pending[id] = { reject, signal }
  }) })
  ui.render()
  ui.type(A)
  ui.render()
  ui.get()
  ui.render()
  assert.ok(pending[A])
  ui.shortcut()                                     // switch to B while A downloads
  ui.render()
  assert.equal(pending[A].signal.aborted, true)
  pending[A].reject(new secure.VideoApiError(404, 'fixture'))
  await settle()
  assert.equal(ui.states.get('downloadId'), B)
  assert.doesNotMatch(ui.shown(), /not published yet/)
  assert.equal(ui.states.get('downloadView').notice, null)
  ui.unmount()
})

test('typing a different quote drops the finished video', async () => {
  const ui = longVideo({ download: async () => new Blob(['v']) })
  ui.render()
  ui.type(A)
  ui.render()
  ui.get()
  await settle()
  ui.render()
  assert.match(ui.shown(), /Save MP4/)
  ui.type(B)
  ui.render()
  assert.doesNotMatch(ui.shown(), /Save MP4/)
  assert.equal(ui.states.get('downloadView').video, null)
  ui.unmount()
})

test('effects re-run with the quote still typed: no revoked video shown, and Get video works', async () => {
  const calls = []
  const ui = longVideo({ download: async id => { calls.push(id); return new Blob(['v']) } })
  ui.render()
  ui.type(A)
  ui.render()
  ui.get()
  await settle()
  assert.match(ui.shown(), /Save MP4/)
  ui.remount()                                      // the old slot closes and revokes its URL
  ui.render()
  assert.doesNotMatch(ui.shown(), /Save MP4/)
  ui.get()
  await settle()
  ui.render()
  assert.deepEqual(calls, [A, A])
  assert.match(ui.shown(), /Save MP4/)
  ui.unmount()
})

// ---- SecureStudio: the account is rechecked before any URL is made ----------

function secureStudio({ readAccount }) {
  const states = new Map([
    ['projectId', PROJECT], ['projects', [{ id: PROJECT, name: 'Fixture project', owner_id: OWNER }]],
    ['draftProject', PROJECT],
  ])
  const h = hooks(states, { runEffects: false })
  const LongVideoScreen = () => null
  const exports = {}
  const api = { longVideoExport: async () => new Blob(['v']) }
  const fixtures = {
    react: h.react, 'react/jsx-runtime': require('react/jsx-runtime'),
    './entraAuth': { getSignedInAccount: readAccount, acquireApiToken: async () => ({ accessToken: 'fixture' }) },
    './entraAuthCore': { STUDIO_OWNER_V43_ORIGIN: 'https://studio.invalid' },
    './secureJourney.mjs': { ...secure, createVideoApi: () => api },
    './mockJourney.mjs': journey, './statusPolling.mjs': {},
    './composer/questions.mjs': { readyToConfirm: () => true },
    './composer/brandTerms.mjs': { DEFAULT_BRAND_TERMS: [] },
    './firstVisit.mjs': { afterFirstRead: () => ({}) }, './studioProjectCache.mjs': { readProjects: () => null, rememberProjects() {} }, './studioSavedJob': { readSavedStudioJob: () => null, rememberSavedStudioJob() {}, forgetSavedStudioJob() {} },
    './StudioJobList': { StudioJobList: () => null }, './StudioAdmin': { StudioAdmin: () => null }, './StudioStart': { __esModule: true, default: () => null },
    './LongVideoStudio': { __esModule: true, default: LongVideoScreen },
    './moneyReading': { MoneyReading: ({ value, children }) => { assert.equal(value, null); return children }, WorkReading: ({ value, children }) => { assert.equal(value, null); return children } },
    './FalKeys': { __esModule: true, default() { throw new Error('The default-off Fal keys page must not mount') } },
    './LedgerSetup': { __esModule: true, default() { throw new Error('The default-off Ledger setup must not mount') } },
  }
  runInNewContext(secureStudioJs, { exports, require: name => {
    assert.ok(Object.hasOwn(fixtures, name), 'unmocked module: ' + name)
    return fixtures[name]
  }, AbortController, window: {
    location: { origin: 'https://other.invalid', hostname: 'other.invalid' },
    localStorage: { getItem: () => null, setItem() {} },
    sessionStorage: { getItem: () => null, setItem() {} },
  }, __studioEnv: { VITE_ENABLE_STUDIO_PROJECT_PICKER: 'true', VITE_ENABLE_LONG_VIDEO_DRAFT: 'true',
    VITE_ENABLE_LONG_VIDEO_EXPORT: 'true' } })
  h.begin()
  const tree = exports.default({ accountIdentity: account })
  const screen = find(tree, node => node.type === LongVideoScreen)
  assert.ok(screen?.props.download, 'the long-video screen did not get a download function')
  return screen.props.download
}

test('a download finishing after the account changed is refused, as for one-clip', async () => {
  let current = { homeAccountId: account }
  const download = secureStudio({ readAccount: async () => current })
  const ok = await download(A, new AbortController().signal)
  assert.equal(ok.size, 1)
  current = { homeAccountId: 'another-account' }
  await assert.rejects(download(A, new AbortController().signal), /Authentication session changed/)
})
