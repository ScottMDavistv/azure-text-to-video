// npm lockfile integrity check for C1 runs (PR #71 review F-1; R4 verdict M2).
// CI runs the TRUSTED, hash-pinned copy of this file (never the candidate's)
// with the candidate's frontend directory as the working directory, after a
// fresh `npm ci --ignore-scripts` of that tree. It verifies:
//   - every lockfile entry is registry-resolved with an integrity hash;
//   - every installed package matches its locked version exactly;
//   - locked non-optional packages are all present;
//   - there are NO extra top-level packages: Playwright is pinned in the lock;
//   - the locked @playwright/test is exactly the trusted pinned version;
//   - package.json and package-lock.json are unmodified (git).
// With --before-install (R4 re-review R4-12) it runs BEFORE `npm ci`, checking
// only the lock itself and the registry policy: lockfile v2+, every entry from
// https://registry.npmjs.org/ with an integrity hash, no git/file/link
// sources, Playwright pinned, and no .npmrc in the candidate tree that could
// redirect the registry or re-enable scripts.
import { readFileSync, existsSync, readdirSync } from 'node:fs'
import { join } from 'node:path'
import { execFileSync } from 'node:child_process'

const frontend = process.cwd()
const beforeInstall = process.argv.includes('--before-install')
const lock = JSON.parse(readFileSync(join(frontend, 'package-lock.json'), 'utf8'))
const PLAYWRIGHT_VERSION = '1.65.1'
const problems = []
for (const name of ['@playwright/test', 'playwright', 'playwright-core']) {
  const entry = lock.packages?.['node_modules/' + name]
  if (!entry || entry.version !== PLAYWRIGHT_VERSION) problems.push(name + ': not locked at ' + PLAYWRIGHT_VERSION)
}

if (lock.lockfileVersion < 2) problems.push('lockfileVersion ' + lock.lockfileVersion + ' lacks a packages map')
let checked = 0
for (const rc of [join(frontend, '.npmrc'), join(frontend, '..', '.npmrc')]) {
  if (existsSync(rc)) problems.push(rc + ': candidate .npmrc not allowed (registry policy)')
}
for (const [path, entry] of Object.entries(lock.packages ?? {})) {
  if (path === '') continue
  if (entry.link) { problems.push(path + ': linked (non-registry) package'); continue }
  if (!/^https:\/\/registry\.npmjs\.org\//.test(entry.resolved ?? '')) problems.push(path + ': non-registry resolved')
  if (!/^sha(?:512|384|256)-/.test(entry.integrity ?? '')) problems.push(path + ': missing integrity')
  if (beforeInstall) continue
  const manifest = join(frontend, path, 'package.json')
  if (!existsSync(manifest)) {
    if (!entry.optional && !entry.devOptional) problems.push(path + ': locked package not installed')
    continue
  }
  const installed = JSON.parse(readFileSync(manifest, 'utf8')).version
  if (installed !== entry.version) problems.push(path + ': installed ' + installed + ' != locked ' + entry.version)
  checked++
}

const locked = new Set(Object.keys(lock.packages ?? {}))
const top = join(frontend, 'node_modules')
for (const name of beforeInstall ? [] : readdirSync(top)) {
  if (name.startsWith('.')) continue
  const names = name.startsWith('@') ? readdirSync(join(top, name)).map(n => name + '/' + n) : [name]
  for (const pkg of names) {
    if (locked.has('node_modules/' + pkg)) continue
    const version = existsSync(join(top, pkg, 'package.json')) ? JSON.parse(readFileSync(join(top, pkg, 'package.json'), 'utf8')).version : 'unknown'
    problems.push('node_modules/' + pkg + '@' + version + ': not in lockfile')
  }
}

try {
  execFileSync('git', ['diff', '--quiet', 'HEAD', '--', 'package.json', 'package-lock.json'], { cwd: frontend, stdio: 'pipe' })
} catch {
  problems.push('package.json or package-lock.json modified relative to HEAD')
}

if (problems.length) {
  console.error('C1 LOCKFILE INTEGRITY: FAIL\n  ' + problems.slice(0, 40).join('\n  '))
  process.exit(1)
}
if (beforeInstall) {
  console.log('C1 LOCKFILE PRE-INSTALL: PASS (' + Object.keys(lock.packages ?? {}).length + ' lock entries from registry.npmjs.org with integrity; no .npmrc)')
  process.exit(0)
}
console.log('C1 LOCKFILE INTEGRITY: PASS (' + checked + ' installed packages match package-lock.json; @playwright/test ' + PLAYWRIGHT_VERSION + ' locked; no extras)')
