import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdtempSync, mkdirSync, readFileSync } from 'node:fs'
import { createHash } from 'node:crypto'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'

const runner = fileURLToPath(new URL('./run-ci-fixtures-isolated.sh', import.meta.url))
const workflow = readFileSync(new URL('../../../.github/workflows/frontend-quality-gates.yml', import.meta.url), 'utf8')
const script = readFileSync(runner, 'utf8')
const payload = script.split("<<'FIXTURES'\n")[1].split('\nFIXTURES\n')[0]

function call(args, flags = {}) {
  const env = { PATH: '/usr/bin:/bin', HOME: '/tmp', ...flags }
  return spawnSync('/bin/bash', [runner, ...args], { encoding: 'utf8', env, timeout: 3000 })
}

const candidate = mkdtempSync(join(tmpdir(), 'c1-candidate-'))
mkdirSync(join(candidate, 'frontend'))
mkdirSync(join(candidate, 'tools', 'c1-harness'), { recursive: true })

test('runner accepts no arbitrary command, live mode, or inherited mutation mode', () => {
  for (const [args, env, message] of [
    [[], {}, /choose browser or harness/],
    [['browser'], {}, /choose browser or harness/],
    [['browser', candidate, '/bin/true'], {}, /choose browser or harness/],
    [['r11-only', candidate], {}, /choose browser or harness/],
    [['browser', candidate], { C1_LIVE: '1' }, /live or mutation mode/],
    [['harness', candidate], { C1_MUTATION_MODE: '1' }, /live or mutation mode/],
  ]) {
    const result = call(args, env)
    assert.equal(result.status, 1, result.error?.message)
    assert.match(result.stderr, message)
  }
})

test('fixture payload refuses the parent namespace before touching fixture paths', () => {
  const net = spawnSync('/usr/bin/readlink', ['/proc/self/ns/net'], { encoding: 'utf8' })
  assert.equal(net.status, 0)
  const result = spawnSync('/bin/bash', ['-c', payload, 'fixture-test', net.stdout.trim(), '/missing-fixtures', 'harness'], {
    encoding: 'utf8', timeout: 3000,
  })
  assert.equal(result.status, 1, result.error?.message)
  assert.equal(result.stdout, '')
  assert.match(result.stderr, /runner is root or still in the parent network namespace/)
})

// R4 verdict M1: the candidate checkout is an explicit argument that must be
// a real, canonical directory distinct from the trusted launcher's own tree.
test('runner refuses a candidate that is relative, missing, a symlink or its own tree', () => {
  const own = fileURLToPath(new URL('../../..', import.meta.url)).replace(/\/$/, '')
  for (const [dir, message] of [
    ['relative/path', /absolute, real directory/],
    ['/missing-candidate', /absolute, real directory/],
    [candidate + '/frontend/..', /canonical/],
    [own, /trusted launcher tree/],
  ]) {
    const result = call(['harness', dir], {})
    assert.equal(result.status, 1, result.error?.message)
    assert.match(result.stderr, message)
  }
  const bare = mkdtempSync(join(tmpdir(), 'c1-bare-'))
  const result = call(['harness', bare], {})
  assert.equal(result.status, 1)
  assert.match(result.stderr, /lacks the C1 fixtures/)
})

const sha256 = (path) => createHash('sha256').update(readFileSync(new URL(path, import.meta.url))).digest('hex')
const pinned = (name) => (workflow.match(new RegExp('^  ' + name + ': (\\S+)$', 'm')) || [])[1]

test('workflow runs only the pinned, hash-checked trusted launcher and lockfile checker', () => {
  assert.match(pinned('C1_TRUSTED_REF'), /^[0-9a-f]{40}$/)
  // Changing the launcher or checker without updating the pins fails here.
  assert.equal(pinned('C1_LAUNCHER_SHA256'), sha256('./run-ci-fixtures-isolated.sh'))
  assert.equal(pinned('C1_LOCKCHECK_SHA256'), sha256('../../../frontend/e2e/c1-lockfile-check.mjs'))
  assert.equal((workflow.match(/sha256sum --check --strict/g) || []).length, 2)
  const launches = workflow.match(/^.*run-ci-fixtures-isolated\.sh" (?:browser|harness).*$/gm) || []
  assert.equal(launches.length, 2)
  for (const line of launches) {
    assert.match(line, /bash "\$GITHUB_WORKSPACE\/c1-trusted\/tools\/c1-harness\/tests\/run-ci-fixtures-isolated\.sh" (?:browser|harness) "\$GITHUB_WORKSPACE\/c1-candidate"$/)
  }
  for (const line of workflow.match(/^.*c1-lockfile-check\.mjs.*$/gm) || []) {
    if (/^\s+(?:node|bash)\b/.test(line)) assert.match(line, /c1-trusted\/frontend\/e2e\/c1-lockfile-check\.mjs/)
  }
})

test('candidate gets its own fresh integrity-locked install and trees are never switched', () => {
  // Re-review R4-12: the trusted pre-install check runs before npm ci, with
  // the registry and script policy set by the workflow, not the candidate.
  const install = workflow.split('Install candidate dependencies')[1].split('- name:')[0]
  assert.match(install, /npm_config_registry: https:\/\/registry\.npmjs\.org\//)
  assert.match(install, /npm_config_ignore_scripts: 'true'/)
  const pre = install.indexOf('c1-lockfile-check.mjs" --before-install')
  const ci = install.indexOf('npm ci --ignore-scripts --no-audit --no-fund')
  assert.ok(pre > 0 && ci > pre, 'pre-install lock check must precede npm ci')
  assert.doesNotMatch(workflow, /git checkout --detach/)
  assert.doesNotMatch(workflow, /npm install --no-save/)
  assert.match(workflow, /npx --yes "playwright@\$C1_PLAYWRIGHT_VERSION" install --with-deps chromium/)
  assert.match(pinned('C1_PLAYWRIGHT_VERSION'), /^1\.65\.1$/)
  const lock = JSON.parse(readFileSync(new URL('../../../frontend/package-lock.json', import.meta.url), 'utf8'))
  assert.equal(lock.packages['node_modules/@playwright/test'].version, pinned('C1_PLAYWRIGHT_VERSION'))
  assert.match(lock.packages['node_modules/@playwright/test'].integrity, /^sha512-/)
})

test('a missing required harness fails the job instead of passing it', () => {
  const harnessJob = workflow.split('\n  c1-harness:\n')[1]
  assert.ok(harnessJob)
  const absent = harnessJob.split("if [[ ! -d tools/c1-harness ]]; then")[1].split('fi')[0]
  assert.match(absent, /exit 1/)
  assert.doesNotMatch(absent, /exit 0/)
})

test('regression: an exit-0 harness-absent branch would be caught', () => {
  const regressed = workflow.replace(/(if \[\[ ! -d tools\/c1-harness \]\]; then[\s\S]*?)exit 1/, '$1exit 0')
  const absent = regressed.split('\n  c1-harness:\n')[1].split("if [[ ! -d tools/c1-harness ]]; then")[1].split('fi')[0]
  assert.match(absent, /exit 0/)
})

test('workflow keeps the non-deploying security boundary', () => {
  assert.match(workflow, /C1_LIVE: '0'/)
  assert.ok((workflow.match(/persist-credentials: false/g) || []).length >= 4)
  assert.doesNotMatch(workflow, /pull_request_target/)
  assert.doesNotMatch(workflow, /:\s*write\b/)
  assert.doesNotMatch(workflow, /secrets\./)
  assert.doesNotMatch(workflow, /^\s+(?:bash|npx|node|xvfb-run)\b[^\n]*(?:c1-session\.sh|test_c1_|c1-webrtc-udp-check|run-browser-mutations|c1-mutation-check|playwright test)/m)
  assert.match(payload, /xvfb-run -a node e2e\/c1-webrtc-udp-check\.mjs/)
  assert.match(payload, /test "\$rc" -eq 78/)
})

// Pre-review M-A: no candidate code runs on the C1 browser runner before the
// trusted launcher is checked out and hash-verified.
test('C1 browser fixtures run in their own job with nothing from the candidate before the trusted launcher', () => {
  const quality = workflow.split('\n  frontend-quality:\n')[1].split('\n  c1-browser:\n')[0]
  const browser = workflow.split('\n  c1-browser:\n')[1].split('\n  c1-harness:\n')[0]
    .split('\n').filter(line => !/^\s*#/.test(line)).join('\n')
  assert.ok(browser, 'c1-browser job missing')
  assert.doesNotMatch(quality, /run-ci-fixtures-isolated|c1-candidate|c1-trusted/)
  const verified = browser.indexOf('sha256sum --check --strict')
  const firstCandidate = browser.indexOf('c1-candidate')
  assert.ok(verified > 0 && firstCandidate > verified, 'candidate referenced before the trusted launcher is verified')
  assert.doesNotMatch(browser.slice(0, verified), /npm (?:ci|test|install|run)|npx /)
  assert.doesNotMatch(browser, /npm test|npm run /)
})
