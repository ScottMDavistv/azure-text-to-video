# Release 3 integrated candidate (A6) — offline, HOLD for gates

Branch `claude/r3-a6-candidate` (local only, not pushed) on Release 2 main
`6b972aac616b22f311d76f710445a779ac153b45`. No push, CI, Azure, Entra, Fal or spend.

## What is integrated

| Source | Commit | Notes |
|---|---|---|
| F4-A one-clip candidate (Wan 2.6, 5 s 720p) | `74068da3` | reviewed privately; branched from older main `1a4c25c` |
| F2 test | `f7011ee8` | patch applied byte-identically |
| A2 unknown submit outcome | `21ffab06` | POST tag `vr-op=<job_id>`, offline tagged-evidence reconciler |
| A4 pinned worker build | `1fc66167` | hashed worker lock, amd64-digest base, non-root, build scripts |
| A5 settlement evidence | `1d21e67f` | re-pinned to Wan: 5 s x $0.10 = 50 cents |
| Integration | this branch | Dockerfile merge, journey stub, receipt source, pilot CLI and job |

Integration-only changes:
- `backend/Dockerfile` (API): both sides appended COPY lines; both kept.
- `test_one_clip_journey.py`: stub follows main's `get_video_resource(job_id, *, authorized_job)` and asserts it receives this completed job.
- `one_clip_billing_source.CapturedBillingSource`: A5's evaluator serves F4-A's `TrustedReceiptSource`; `settle_one_clip` stays the only settlement path.
- `one_clip_pilot_cli.py`: `--check` default (no network); `--run` processes exactly one named job once; requires `--enable-paid-run`, `ENABLE_FAL_ONE_CLIP=true`, `ENABLE_PAID_FAL_WORKER=true` and worker readiness.
- `infra/one-clip-pilot-job.bicep`: separate disposable job. `worker-job.bicep` is unchanged (its tests require inspection-only with no Fal secret).

## Manual job, one-submit guard, disable path

- Job: Manual trigger, parallelism 1, replicaCompletionCount 1, replicaRetryLimit 0, replicaTimeout 1800 s (900 s polling budget plus download, validation and upload). No schedule, event trigger or ingress. Deployed only when the image reference is digest-pinned.
- One submit: durable intent created and atomically claimed before the POST; job claim by ETag; unknown outcomes hold; no resend anywhere (A2 proof: timeout, crash before ID write, redelivery, 2/8/16 concurrent workers).
- Fal key: only `FAL_KEY` from a Key Vault secret reference read by the dedicated pilot identity; never a parameter, argument, log line or output.
- Disable: default container command is `one_clip_pilot_cli.py --check`; paid flags default `false`; a paid run needs an explicit start-time override with `--run --enable-paid-run` and IDs, and readiness, which stays hard-blocked (`durable_cost_enforcement` is hard-coded False). Remove: delete the pilot job.

## Fake Fal and storage scenarios (through the pilot entry point)

Success (one POST, private conditional write, replay verifies only); lost submit acknowledgment (holds three times, one POST, intent stays unresolved); duplicate start (one POST, one write); invalid output (held, no write, no completion); storage failure (lost upload ACK then recovery without rewrite; public container refused); interruption (cut download then completion from the known ID; replica killed after accept then restart holds with zero calls); gates (no `--enable-paid-run`, readiness, missing opt-in all make zero calls).

## Tests run (offline, kernel network namespace, Python 3.13, FFmpeg 6.1.1)

- Backend: 1210 passed, 79 skipped, 12 failed; Release 2 main: 1046 passed, same 12 failures (all `test_dispatch_deployment_readiness`, missing `bicep` CLI here).
- Repository `tests/` (design management, policy): pass on candidate and main.
- Not run: frontend suites (frontend unchanged from main), Bicep compilation, any Azure what-if.

## Dependencies on #60/#74, R11 and live Entra

- **#60 / #74 (C1):** none. They change only `frontend/` and `tools/c1-harness/`; the pilot uses neither. C1 is tracked separately (#97, draft #98).
- **R11:** none. R11 is the supervised C1 Codespaces privacy run; the pilot does not use Codespaces or the C1 harness.
- **Live Entra: real dependency, not bypassed.** A one-clip job must exist in the jobs table with the paid lane and profile, and its creator must be a current project member. Those rows are created only through the authenticated project API, which verifies Entra tokens. The pilot entry point checks current membership from backend tables; it does not create jobs, memberships or identities, and it never constructs an authenticated actor. So the pilot needs one job created through the live, Entra-authenticated API (or an approved, reviewed onboarding path). Seeding rows directly would bypass that boundary and is not offered.

## Open decisions and gaps (HOLD)

1. Readiness: unblocking `require_worker_readiness` for the one-clip lane is a separate reviewed change; until then no real run is possible.
2. Ledger placement: the CLI keeps finance and submission ledgers in the jobs table (distinct partitions); production table layout needs a decision.
3. Egress: the app restricts hosts (queue.fal.run, *.fal.media); platform-level egress control (UDR/firewall or A3's private environment) is not in this template.
4. Role and secret changes: pilot identity needs Key Vault secret read and pilot Storage table/blob data roles; not declared here (separate gate).
5. Fal tag reporting must be enabled by Fal for authoritative reconciliation (A2).
6. Image: A4 built `54b907a4` (manifest `sha256:9802a9f7...`); this candidate's code differs, so the pilot image must be rebuilt from this exact candidate and published to ACR (separate gate).
