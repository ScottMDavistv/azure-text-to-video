import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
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

test('runner accepts no arbitrary command, live mode, or inherited mutation mode', () => {
  for (const [args, env, message] of [
    [[], {}, /choose browser or harness/],
    [['browser', '/bin/true'], {}, /choose browser or harness/],
    [['r11-only'], {}, /choose browser or harness/],
    [['browser'], { C1_LIVE: '1' }, /live or mutation mode/],
    [['harness'], { C1_MUTATION_MODE: '1' }, /live or mutation mode/],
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

// The C1 steps from #74 head b3e346b4 (workflow blob
// 138776f80f3c56f5d69b9c9835eee5ff54d9fc12), copied verbatim. Release 4 checks
// them into the workflow; this copy is the reference the workflow must match.
const proposedWiring = `
      - name: Run exact-head offline C1 browser regressions and security mutations
        working-directory: frontend
        timeout-minutes: 15
        env:
          C1_LIVE: '0'
          C1_UNCONFIGURED: '0'
          C1_MUTATION_MODE: '0'
          C1_PR_HEAD: \${{ github.event.pull_request.head.sha || github.sha }}
        run: |
          # The PR head is tested directly; avoid validating only a synthetic merge commit.
          # Read-only checkout, zero secrets, zero Entra/Azure/FAL requests.
          git checkout --detach "$C1_PR_HEAD"
          npm install --no-save --ignore-scripts --no-audit --no-fund @playwright/test@1.65.1
          # Fail if the extra install drifted any locked dependency (PR #71 review F-1).
          node e2e/c1-lockfile-check.mjs
          sudo apt-get update
          sudo apt-get install -y --no-install-recommends xvfb xauth iproute2
          npx playwright install --with-deps chromium
          bash ../tools/c1-harness/tests/run-ci-fixtures-isolated.sh browser
          node e2e/c1-lockfile-check.mjs
          git checkout --detach "$GITHUB_SHA"

  c1-harness:
    name: C1 harness syntax, ShellCheck and regression suites
    runs-on: ubuntu-24.04
    timeout-minutes: 15
    permissions:
      contents: read
    steps:
      - name: Checkout exact head without write credentials
        uses: actions/checkout@v4
        with:
          ref: \${{ github.event.pull_request.head.sha || github.sha }}
          fetch-depth: 0
          persist-credentials: false
      - name: Set up Node.js 22
        uses: actions/setup-node@v4
        with:
          node-version: '22'
      - name: Run offline harness gates
        run: |
          set -euo pipefail
          if [[ ! -d tools/c1-harness ]]; then
            echo 'C1 harness is absent at this head.'
            exit 0
          fi
          sudo apt-get update
          sudo apt-get install -y --no-install-recommends shellcheck xvfb x11vnc novnc websockify fluxbox xauth iproute2
          mapfile -d '' -t scripts < <(find tools/c1-harness -type f -name '*.sh' -print0; printf '%s\0' frontend/e2e/c1-webrtc-chromium.sh)
          for script in "\${scripts[@]}"; do
            bash -n "$script"
          done
          shellcheck --severity=error --external-sources --source-path=SCRIPTDIR "\${scripts[@]}"
          bash tools/c1-harness/tests/run-ci-fixtures-isolated.sh harness
`

test('proposed C1 wiring stages dependencies before the isolated runners, with no direct C1 fixture invocation', () => {
  const browserJob = proposedWiring.split('\n  c1-harness:\n')[0]
  const harnessJob = proposedWiring.split('\n  c1-harness:\n')[1]
  assert.ok(harnessJob, 'fixture must contain the proposed c1-harness job')
  assert.match(browserJob, /playwright install --with-deps chromium\n +bash \.\.\/tools\/c1-harness\/tests\/run-ci-fixtures-isolated\.sh browser\n/)
  assert.match(harnessJob, /apt-get install[^\n]* iproute2[\s\S]*\n +bash tools\/c1-harness\/tests\/run-ci-fixtures-isolated\.sh harness\n/)
  assert.doesNotMatch(proposedWiring, /^\s+(?:bash|npx|node|xvfb-run)\b[^\n]*(?:c1-session\.sh|test_c1_|c1-webrtc-udp-check|run-browser-mutations|c1-mutation-check|playwright test)/m)
  assert.match(payload, /xvfb-run -a node e2e\/c1-webrtc-udp-check\.mjs/)
  assert.match(payload, /test "\$rc" -eq 78/)
})

test('proposed-wiring checks still reject direct C1 invocation and unstaged runners', () => {
  const direct = proposedWiring.replace('bash tools/c1-harness/tests/run-ci-fixtures-isolated.sh harness', 'bash tools/c1-harness/tests/test_c1_lib.sh')
  assert.match(direct, /^\s+bash tools\/c1-harness\/tests\/test_c1_lib\.sh/m)
  const unstaged = proposedWiring.replace('npx playwright install --with-deps chromium\n', '')
  assert.doesNotMatch(unstaged.split('\n  c1-harness:\n')[0], /playwright install --with-deps chromium\n +bash \.\.\/tools\/c1-harness\/tests\/run-ci-fixtures-isolated\.sh browser\n/)
})

// R4 (claude/r4-c1-ci-wiring): the hosted C1 wiring held back from #74 is now
// checked in, byte-for-byte as proposed (workflow blob 138776f8 at #74 head
// b3e346b4). It runs only offline fixtures through the isolated runner, with
// no secrets, no Entra, Azure or Fal access, and C1_LIVE=0.
test('the checked-in workflow carries exactly the reviewed #74 C1 wiring', () => {
  // The fixture is a template literal: undo its \${ and \0 escapes to get the file bytes.
  const expected = proposedWiring.replaceAll('\\${', '${').replaceAll('\u0000', '\\0')
  const [browserBlock, harnessBlock] = expected.split('\n  c1-harness:\n')
  // Whole blocks, byte for byte: removing a runner call or changing a step fails.
  assert.ok(workflow.includes(browserBlock.replace(/^\n/, '')), 'browser wiring differs from #74')
  assert.ok(workflow.includes('  c1-harness:\n' + harnessBlock), 'harness job differs from #74')
  assert.equal((workflow.match(/run-ci-fixtures-isolated\.sh/g) || []).length, 2)
  assert.match(workflow, /C1_LIVE: '0'/)
  assert.equal((workflow.match(/persist-credentials: false/g) || []).length >= 1, true)
  assert.doesNotMatch(workflow, /pull_request_target/)
  assert.doesNotMatch(workflow, /:\s*write\b/)
  assert.doesNotMatch(workflow, /secrets\./)
  assert.doesNotMatch(workflow, /^\s+(?:bash|npx|node|xvfb-run)\b[^\n]*(?:c1-session\.sh|test_c1_|c1-webrtc-udp-check|run-browser-mutations|c1-mutation-check|playwright test)/m)
})
