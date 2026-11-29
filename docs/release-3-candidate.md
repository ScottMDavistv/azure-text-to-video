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

## Review fixes (ChatGPT A6 review, CHANGES REQUESTED A6-01..07)

| ID | Fix |
|---|---|
| A6-01 | `reservation_covers_profile`: open USD reservation for this job and project of at least 50 cents, checked at admission and again immediately before the POST. |
| A6-02 | `POST /projects/{id}/one-clip-jobs` (`one_clip_intake_routes.py`): off unless `ENABLE_ONE_CLIP_INTAKE`, the two Entra project-route flags, and `ONE_CLIP_INTAKE_OWNER_ID` naming the caller, who must hold the project owner role. Creates the fixed-profile USD paid-lane job create-only and reserves 50 cents once; a retry with the same `operation_id` reconciles and never re-reserves. It does not queue or submit. `provision_limit(..., currency='USD')` added (admin-only, additive) because no production path could create the USD limit those reservations require. The worker authorizer now also requires the owner role. |
| A6-03 | Review bundle built from full-history main; imports cleanly into an empty repository and passes `git fsck --strict`. |
| A6-04 | Template deploys only for `<ACR login server>/textvideo-worker@sha256:<64 lowercase hex>`; `scripts/one_clip_pilot_preflight.py` runs `worker-image-digest.py` validation and the registry match before any what-if, and never runs Azure. |
| A6-05 | `fal_capture_envelope.py`: every page carries its exact canonical request URL; later pages must follow the previous `next_cursor`; `captured_by` and freshness bound. Settlement evaluator and A2 reconciler both use it. Owner-run `fal_billing_capture.py` (billing-only `FAL_BILLING_KEY`, GET, no redirects) and `one_clip_settle_cli.py`, which calls `settle_one_clip`, the single settlement path. The A5 `settle()`/`verifier()` helpers are removed; the worker never reads the billing key. |
| A6-06 | One run polls GET-only (10 s interval, 900 s budget) until terminal; only the first pass can POST. |
| A6-07 | CLI defaults to `--check`; argument errors print a fixed line and echo nothing. |

## Re-review fixes (ChatGPT re-review of 9bc62c8c: A6-01, -04, -05, -06 PARTIAL)

| ID | Fix |
|---|---|
| A6-01 | After the intent claim and before the POST, `submit_once` re-verifies the reservation and calls `fence_reservation_for_submit`: one ETag-conditional batch that marks the exact checked reservation row `submissionFence=<job_id>` plus an audit row. A release, reduction or scope change before the fence makes it fail; the claim is recorded `abandoned_unsent` and zero POSTs leave. Both release steps refuse a fenced reservation, so a release after the fence cannot succeed. |
| A6-04 | Template bound to the one approved registry (`approvedRegistryServer`, same value as `worker-image-digest.py` LOGIN); another ACR supplied in both fields deploys nothing. |
| A6-05 | Repeated cursors rejected in validation (`HOLD_EVIDENCE_SCOPE`) and in capture (stops before a second request on the loop). `captured_by` remains a label: before live settlement the owner must verify the Fal account and the billing key's scope (A7 item). |
| A6-06 | Each pass starts only inside the budget; sleep is bounded by the remaining time; after waking past the deadline no further status GET. |

## Second re-review fixes (ChatGPT review of 8530044a: A6-05 Low, A6-06 Medium)

| ID | Fix |
|---|---|
| A6-05 | Capture requires a terminal page to have exactly `has_more: false` and a present `next_cursor` key whose value is null (an omitted key is rejected); any other terminal page stops the capture. Verifying the Fal account, billing-only key scope and evidence custody is an accepted A7 pre-live gate. |
| A6-06 | The run's remaining budget is carried to the provider-call boundary: before each status or result GET, no budget left means no GET (`provider_pending`), otherwise the request timeout is capped by the remaining time (never above the client's 30 s). Covers a pass that starts in time and then stalls on a ledger read. Media download after a completed result keeps its own bounded timeouts inside the 1800 s replica limit. |

## Manual job, one-submit guard, disable path

- Job: Manual trigger, parallelism 1, replicaCompletionCount 1, replicaRetryLimit 0, replicaTimeout 1800 s (900 s polling budget plus download, validation and upload). No schedule, event trigger or ingress. Deployed only when the image reference is digest-pinned.
- One submit: durable intent created and atomically claimed before the POST; job claim by ETag; unknown outcomes hold; no resend anywhere (A2 proof: timeout, crash before ID write, redelivery, 2/8/16 concurrent workers).
- Fal key: only `FAL_KEY` from a Key Vault secret reference read by the dedicated pilot identity; never a parameter, argument, log line or output.
- Disable: default container command is `one_clip_pilot_cli.py --check`; paid flags default `false`; a paid run needs an explicit start-time override with `--run --enable-paid-run` and IDs, and readiness, which stays hard-blocked (`durable_cost_enforcement` is hard-coded False). Remove: delete the pilot job.

## Fake Fal and storage scenarios (through the pilot entry point)

Success (one POST, private conditional write, replay verifies only); lost submit acknowledgment (holds three times, one POST, intent stays unresolved); duplicate start (one POST, one write); invalid output (held, no write, no completion); storage failure (lost upload ACK then recovery without rewrite; public container refused); interruption (cut download then completion from the known ID; replica killed after accept then restart holds with zero calls); gates (no `--enable-paid-run`, readiness, missing opt-in all make zero calls).

## Tests run (offline, kernel network namespace, Python 3.13, FFmpeg 6.1.1)

- Backend: 1280 passed, 79 skipped, 12 failed; Release 2 main: 1046 passed, same 12 failures (all `test_dispatch_deployment_readiness`, missing `bicep` CLI here).
- Mutation checks: dropping the canonical-URL/cursor check, `captured_by`, the owner allowlist, or reserving 1 cent short each fails tests; so does removing the pre-POST fence, the release-side fence refusal, cursor-reuse rejection, both deadline checks, the call-boundary budget check, or the terminal-page check.
- Repository `tests/` (design management, policy): pass on candidate and main.
- Not run: frontend suites (frontend unchanged from main), Bicep compilation (the A6-04 guard is covered by a line-for-line Python mirror and text assertions; compile in CI), any Azure what-if.

## Dependencies on #60/#74, R11 and live Entra

- **#60 / #74 (C1):** none. They change only `frontend/` and `tools/c1-harness/`; the pilot uses neither. C1 is tracked separately (#97, draft #98).
- **R11:** none. R11 is the supervised C1 Codespaces privacy run; the pilot does not use Codespaces or the C1 harness.
- **Live Entra: real dependency, not bypassed.** The only way to create the paid job and its reservation is the A6-02 intake route, which verifies an Entra token through the existing project verifier and reads owner membership from backend tables. So the pilot needs live Entra sign-in for the owner, an active project with the owner's membership, and USD budget limits provisioned by a verified admin. Seeding rows directly would bypass that boundary and is not offered.

## Open decisions and gaps (HOLD)

1. Readiness (BLOCKER2): `one_clip_readiness()` is lane-only. It needs `ENABLE_ONE_CLIP_PILOT_READINESS`, `ENABLE_FAL_ONE_CLIP`, `ENABLE_PAID_FAL_WORKER` and `ACKNOWLEDGE_PROVIDER_BILLING_RISK`, each exactly `true`, plus the Fal credential and the storage account, with generic consumption and live rendering off. All template switches default to `false`. The general `worker_readiness()` is unchanged and stays hard-blocked for every other paid path.
2. Ledger placement: intake, worker and settlement keep finance and submission ledgers in the jobs table (distinct partitions); production table layout needs a decision.
7. Settlement runs as an owner step with two separate read-only Fal keys, because Fal's dashboard cannot combine the Billing preset with Requests READ in one key:
   - `FAL_BILLING_KEY`: the Billing preset, for billing events;
   - `FAL_REQUESTS_KEY`: custom, Requests READ only, for request records.
   Settlement readiness requires both, distinct from each other and from any render key; the worker never reads either.
   **They are never stored** (Scott, 2026-11-29: no Key Vault copy). `one_clip_settle_cli.py --enable-settlement` asks for both with hidden input, or reads exactly two complete piped lines with `--keys-stdin`. It refuses to run if `FAL_BILLING_KEY`, `FAL_REQUESTS_KEY` or `FAL_KEY` is set at all, even empty. It keeps the keys in memory only and passes them explicitly to the settlement readiness gate and the two captures. They are never placed in the environment, so no child process (such as the Azure CLI credential) can inherit them. Every failure prints a fixed HOLD line and nothing on stderr; the keys are never printed. Issuing them is still a Fal-side change (BLOCKER5), and their account and scope must be verified before live settlement.
3. Egress: the app restricts hosts (queue.fal.run, *.fal.media); platform-level egress control (UDR/firewall or A3's private environment) is not in this template.
4. Role and secret changes: pilot identity needs Key Vault secret read and pilot Storage table/blob data roles; not declared here (separate gate).
5. Fal tag reporting must be enabled by Fal for authoritative reconciliation (A2).
6. Image: A4 built `54b907a4` (manifest `sha256:9802a9f7...`); this candidate's code differs, so the pilot image must be rebuilt from this exact candidate and published to ACR (separate gate).
