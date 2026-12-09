# v4.3 acceptance runbook draft

**Status: offline candidate. Not an execution plan or permission to run it.**

The goal is one signed-in synthetic prompt-to-download with private Azure
dependencies, then return Studio to the previously approved 4.1 route. Fal,
manual provider replay, new invitations, and Azure resource deletion are
out of scope. Record actuals separately from forecasts.

## Before bringing up a window

- Pin current source, immutable API and worker digests, Studio build, and the
  non-secret target record. Record the working 4.1 route before changing
  anything. The last verified workflow used a Windows/WSL Studio and API with
  Azure data services. Do not assume the historical Azure app is running 4.1.
- Identify both routes by actual origin, exact serving build, configuration,
  identity, jobs, and data boundaries. An Azure route has ARM ID, revision and
  digest; a local route needs independently verified process/build pins and
  the local admission fence. The Azure-specific restore reducer does not
  certify a local rollback target. Use the separate local check with captured
  WSL process, source-tree and closed-config evidence.
- Confirm the Windows browser handoff works before cutting over. The thin
  launcher opens only the existing loopback Studio URL; it never installs
  dependencies, starts the stack, enrolls a user, or reads a secret.
- Pin one browser artifact independently of the A18 host. Keep the browser on
  the registered loopback origin, with an explicit run-local proxy target.
  A18 mode accepts only the exact approved HTTPS app origin; it refuses drift
  instead of falling back. This mechanism is not an approval or a route switch.
- No preview against Azure before pins exist. The narrowly approved read-only
  preflight should record the exact Azure what-if for all intended scopes and
  report current inventory, budget for the window, and carry cost for retained
  resources. Compare the complete proposed creation payloads, not just resource
  IDs and change types. Reject any unexpected resource, digest, role, delete, tenant or
  subscription. Preview permission does not allow applying.
  If the fresh window group does not exist, preview the subscription-scoped
  group creation and its resource-group modules; do not create a group as a
  way to make what-if run. Compare the release plan's full inventory against
  the observed changes. A skipped module, unresolved resource, diagnostic,
  or unexpected scope/change holds; it is not evidence of no change.
  See [Microsoft's what-if limitations](https://learn.microsoft.com/en-us/azure/azure-resource-manager/bicep/deploy-what-if#short-circuiting).
- Get an independent exact-candidate review and standard CI before live work.
  Share the full plan, cost, forward cutoff and rollback reserve with Scott.
  A live window and spend require separate approval. No automatic resubmit.

## Stage dark; prove each dependency

A18 must not take Studio traffic yet. Deploy the exact approved image and
scope. The API accepts mutations only when the permitted owner route and the
server fence are both explicitly open. The synthetic worker is manual and
credential-free. Use distinct identities and a new set of data fixtures.

| Dependency | Inside proof | Denials |
| --- | --- | --- |
| Blob | Worker writes and verifies the isolated artifact; API reads it over the pinned private endpoint | Same fixture via unapproved network; wrong-identity role |
| Table | API and worker read/write only an isolated run table | Same fixture via unapproved network; wrong-identity role |
| Queue | API sends; worker receives only the isolated test message | Same fixture via unapproved network; wrong-identity role |
| Key Vault | Dedicated probe reads the exact version of a disposable secret; never save its value | Same version via unapproved network; wrong identity including the API |
| ACR | Intended identities pull the approved digest through the private path; bind manifest and layer evidence | Same access outside the permitted path and using a wrong identity |

Prove DNS and the actual peer against the linked endpoint, not just a lookup.
Blob, Table and Queue each need their own normal service hostname and
separate private endpoint evidence from the workload. On each negative, change
only one thing: origin with the same verified identity, or verified identity
while remaining inside. Retain the service status and bounded sanitized
denial reason, never a token, raw response body, or secret value. A bare
403 does not distinguish network denial from missing permission, and
unrecognized reason codes hold. The negative ACR and Vault probes must still
address the same requested digest or exact dummy-secret version as the
positive. Do not export a managed-identity token to emulate the outside
source; hold if the authorized outside context cannot prove the same identity.

Do not change network access on shared storage, Key Vault, or ACR if it could
break 4.1 while staging. Separate test rows are not a network boundary by
themselves. If the dependency cannot demonstrate an outside denial without
changing a shared setting, HOLD and preview an isolated dependency or a
different ordered plan for Scott. Do not reuse a real Fal secret as a probe.

When a fresh test reuses an existing isolated A18 foundation, the approved
private-path plan must explicitly bind the three fields together:
"foundationRunId" (existing run-owned Storage, Vault and ACR names), "testRunId"
(new Blob/Table/Queue scopes and image repository namespace), and "canaryVersionId"
(the exact version of "a18-proof-<testRunId>"). The same approved plan hash
covers all three fields and all 34 required operations. The launcher and image reject
mismatched hosts, fixtures or versions before opening credentials. Missing
split fields do not make old run paths valid for a new run. The single-run
legacy contract keeps its original strict naming. No change to the private
peer, identity, evidence-freshness, deny, or one-start rules is implied.

The selected publishing design uses two run-specific repositories in the
existing authenticated Basic dev registry as a temporary staging source.
Storage and network settings on the working 4.1 environment stay unchanged.
The staging registry's existing network endpoint is publicly reachable and
authenticated; this one hop is not a private-path proof. Dev-registry token
and scope-map creation is an explicit, separately approved staging exception.
Preview and approve those exact resources separately; the isolated group
preview must continue to reject all dev changes.

Use an expiring scoped staging writer and a separate staging reader. Run one
manually triggered, bounded publisher inside A18 using pinned tooling that does
not depend on the destination registry already containing an image. Pin the
approved bootstrap source, outbound path and secret delivery before applying.
Use a distinct destination writer scoped to the same two repositories and
separate API/worker pull-only identities. Keep public network and trusted
services bypass disabled at the destination. Use `scripts/v43_image_chain.py ACCESS.json APPROVED_ARCHIVES.json` in the
trusted build-evidence session to assemble the release record. For each of
`api`, `worker`, and `publisher`, supply an absolute evidence directory, the
original source commit, and the original approved SHA-256 values
(`archiveSha256`, `smokeSha256`, `testedIdSha256`). Retain the original OCI,
verified archive JSON, tested immutable image ID and smoke output for each role.
The assembler checks the manifest, config and layers from the exact archive
and binds their receipt to the release digests. Do not re-pin changed evidence
to make the check pass. The approval must bind the resulting release bytes.

Stage the isolated foundation and publisher first. After the publisher copy,
stage the API and worker with Studio traffic still off. Before advancing `images_readback`, obtain fresh
ARM GETs of the exact API, its latest ready revision and the exact worker job.
Use their response bodies as the `api`, `apiRevision` and `worker` fields in
the capture, with `releaseSha256`, `windowPlanSha256`, the publisher
`executionId`, and UTC `observedAtUtc`. The read-back verifies the staged
digest references, API identity and closed intake; it does not prove a worker
execution or a private pull. Prove private peers and layer transfer separately
from the intended runtimes, not merely registry login. A full uncached layer
size/hash check is deferred; the transfer test does not certify it. When done or held, stop the publisher,
disable the staging credentials, remove its exact temporary grants as approved,
and record retained resources and cost. No registry admin, Fal
calls, or resource deletion. See [ACR repository tokens](
https://learn.microsoft.com/en-us/azure/container-registry/container-registry-repository-scoped-permissions)
and [ACR Private Link](
https://learn.microsoft.com/en-us/azure/container-registry/container-registry-private-endpoints).

The publisher job definition in `infra/a18-publisher-job.bicep` is default off,
manual only, and consumes a digest-pinned tool image from the isolated staging
repository. Its platform image pull secret is distinct from the source-only
auth file mounted for the publisher. The destination uses only the A18
publisher identity. No password is in arguments, environment variables or
outputs. Starting the job with an override is not supported by this runbook;
treat Azure job start permission as privileged and use only an approved exact
start request. Deploy a fresh publisher named `job-v43-pub-<first 16 hex of the
release SHA-256>`. Bind the full release SHA-256 to the plan and runtime args.
Before deployment, require exact-name absence. Before its one start, require
the whole new job history to be empty, with no continuation page. After start,
require its whole history to contain exactly the execution from the original
response. Preserve the old publisher and all historic executions; never filter
them to reuse the old job or overwrite a name collision. Historical receipts
can be rechecked with their originally pinned verifier. Do not treat a deployed
job as permission to start it.

The isolated template tests use synthetic secret values. Before approval,
verify a safe parameter handoff with no values in git, evidence, process
arguments, or logs. Bind the exact non-secret preview and read-back plus the
secret names and secure delivery method; never use a real token in a saved
snapshot. The immutable tool image, runtime copy adapter, and a live private
read-back are separate deliverables. Do not start until all three are pinned.

The isolated Table needs the minimum verified existing project, membership and
identity mapping before Studio lists projects. The read-only planner rejects
partial or conflicting copies. Do not write the source table or invite anyone.
The Vault canary has a separate identity and one versioned disposable secret;
its read receipt proves the version, not the peer address or the denial cases.

The imported A18 verifier is from the older design (public-off before
probes, anonymous Vault challenge, and old intake restored before the Studio
origin). Its passing legacy receipts **do not** certify the v4.3 order. The
new private-path reducer checks consistency of supplied evidence; it cannot
authenticate JSON or verify a claimed bearer principal on its own. For this
window the authorized operator must capture direct observations and retain
their source, exact target, UTC time, and raw hash. Do not turn a typed PASS,
an unverified listing, or a missing result into a receipt.

* `staged_dark`: capture ARM configuration of the exact isolated resources,
  closed intake and no public Studio route, before publisher dispatch.
* `baseline_fenced`: capture exact 4.1 listeners, closed intake flags and
  refusal probes, plus a complete baseline writer inventory before switching.
* `a18_drained`: capture the exact staged API/worker/publisher and complete
  execution/deployment listings. Account for every in-flight action and hold
  if any dispatch, listing, or writer is uncertain. Never reopen on a guess.

These are operator collection steps, not general-purpose automated collectors.
Before recording `synthetic_journey_verified`, use the named worker execution
GET and `verify_synthetic_execution_image` to compare the actual execution
template and status with the tested image and one approved dispatch. A saved
job definition cannot rule out a start-time override. Reuse this one execution;
do not launch a second job for evidence.

The local restore verifier also requires the exact approved target record, its
hash, and the same 4.1 tree and origins in the restore plan. The full live
coordination path is not certified by these validators.

During the separately approved staging window, capture sanitized positive and
negative samples for each dependency before switching Studio. Record the HTTP
status, service reason, route and verified principal (never the token or test
secret). The Vault wrong-identity sample must use the staged API principal.
Unexpected ACR/Key Vault codes or ambiguous origin/authentication mean HOLD;
do not broaden accepted codes until the service response is understood.

The old grant checker requires unconditioned legacy ACR grants. It intentionally
cannot authorize removal of the three new conditioned A18 registry assignments.
Do not use it for those grants. The offline `v43_grant_closeout` verifier now
matches all ten expected destination grants for a fully staged window: six
storage grants, three registry grants and one canary secret grant. It requires
independently pinned opening evidence and exact absence before create, the
same restore attempt, fresh ownership (including the condition and marker),
and exact-ID 404 read-back. It cannot remove anything or emit the
`grants_gone` event by itself. The offline `v43_staging_token_closeout`
checker also matches sanitized ARM metadata for all three exact staging
tokens and their scope maps. It reports the disabled metadata separately
from the destination role receipt. A disabled status does not prove that
previously issued registry sessions are no longer usable. The combined
receipt cannot produce `grants_gone` or authorize reopening. Trusted live
collection, proof for grants or tokens never created during a partial
stage, and proof of issued credential closure remain separate. Failed,
ambiguous or incomplete closure must hold.

## Cutover and synthetic Studio walkthrough

After all five pre-cutover checks pass, fence the 4.1 writers and account for
every in-flight job and deployment. A conflict or ambiguous acknowledgement
is not evidence of no dispatch. Do not cut over with incomplete inventories.
Show Scott the fresh read-back and exact A18 origin. Switch only after his
live approval. A failed gate or the cutoff ends forward work.

Scott signs in with Microsoft and completes MFA. With verified browser
control, WorkSpace selects an existing allowed project, checks that spelling
only changes on acceptance and that an approved brand term stays intact, and
confirms one synthetic job. Observe one dispatch, one terminal job, private
playback and byte-identical download. Scott confirms playback/download.
Verify signed-out and unauthorized access separately, with test identities
approved in advance. Save the job ID, artifact digest, no-Fal evidence and
denial evidence privately. A missing result is a hold, never a resubmit.

## Restore 4.1, then ask to reopen

1. Follow only the preapproved restore steps at completion, a failed gate,
   or the cutoff. Stop A18 intake, settle execution evidence, and show that
   its writers cannot take new work. Never replay provider work.
2. Restore the exact old Studio route and required supporting settings with
   the server intake fence still on and the job triggers fenced. This is
   **Restore**, not **Reopen**. A 4.1 image without a separately tested,
   effective server-side fence cannot pass this procedure.
   For the local WSL fallback, set the six closed launch flags in
   `local_fence_environment` and remove the legacy API token and all Fal
   credentials. This keeps health available but intentionally disables project
   browsing while fenced. Do not use the A18 pause flag alone on 4.1.
3. Verify fresh origin and workload read-back, health, and a definite
   server-side intake refusal from the expected origin without sending a
   real job. Verify exact, complete writer inventories and no unresolved
   dispatches. The restore receipt always returns no reopen permission.
   The local collector checks the process snapshot on both sides of three
   fixed loopback GETs: API health, project refusal through the Studio proxy,
   and legacy refusal directly at the API. Bind the actual offline mutation
   rehearsal, the exact source tree, and the verified drain for this attempt.
   The read-only WSL reader ties both listening sockets to the launcher’s
   exact process pins and independently checks the tracked source bytes. It
   refuses an extra/non-loopback listener, identity drift, unverified local
   writer inventory or a configuration override. Its disposable Linux
   integration test does not certify the real Windows/WSL launcher, actual
   route switch, or live writer inventory. Rehearse those separately.
4. Verify private evidence is recoverable before closing temporary access.
   Remove only the exact temporary role assignments authorized for the
   window, with fresh ownership proof and exact-ID not-found read-back.
   Record retained resources and their estimated carry cost. No resource
   deletion or ACR downgrade in this window.
5. Show the fresh evidence to Scott. **Reopen** is a separate approval and
   separately checked action. Stale or ambiguous evidence keeps intake closed.

## Readiness remaining

This is a checkpoint, not a v4.3 live candidate. Outstanding: capture and
verify both actual target bindings; isolate the five negative checks without
disrupting 4.1; implement the trusted capture/rollback coordinator against
the chosen rollback target; build and pin the three release artifacts; meet
exact-head CI and independent review; and get the live decisions above.

### Owner disposition: outside-network registry checks (2026-12-07)

Scott Davis accepted the observed denials for API execution
`job-v43a-be6336ff-03-77vuowu` and worker execution
`job-v43a-be6336ff-05-ussz527` and removed those two checks from the required
repeat matrix. Both jobs used their intended identities from the isolated
outside network and received HTTP 403 / DENIED at the registry OAuth exchange.
The redacted receipts indicate a client-IP denial; the exact wording did not
match the checker and Azure Monitor did not return a correlating login record.
This is owner acceptance of the observed OAuth denials, not independent proof
of the firewall reason. Neither job sent a manifest request. Do not relabel
either receipt as a successful manifest-denial test. No registry setting or
permission changes follow from this decision. All other checks, exact-run
binding and cutover approval rules remain in effect.

For the required outside Vault row, use the already live-proven all-address
rule: the public DNS set must be bounded and stable, and every resolved TLS
peer must return the exact ForbiddenByConnection denial. No generic 403.

### Stage 3 timing: historical proof vs. cutover readiness (offline, 2026-12-07)

Batch `d0b05d41d28d` (plan `4340337e…3e62`, schedule `a88329b7…4bf0`) recorded
34 verified observations in ten successful named executions, 146.726878 s from
first to last. The live gate correctly held it as stale. That batch stays a
formal HOLD under the live rule; it is not a failed probe. The four phases run
as sequential waves of manual Container Apps jobs, so a repeat of the same
design is unlikely to finish inside 120 s either. The owner OAuth disposition
for the two outside ACR rows above is separate and unchanged.

The 120 s rule in `v43_private_collect` / `verify_named_receipts` is unchanged.
`scripts/v43_stage3_history.py` adds two separate, offline-only checks:

1. **Historical execution proof** (`verify_historical_batch`). This re-verifies the saved,
   immutable files with their original timestamps: plan hash; canonical
   schedule hash and schedule rules; batch permit; one journal intent and ack
   per job; exact receipt/execution/scope binding; sanitized rows; complete,
   nonduplicate 34-row inventory; wave order; the full service-result reducer
   evaluated at the instant of the last observation; and private-reader and
   access closeout. It accepts only a batch whose sole live failure was
   freshness. The span is reported and not judged. Bound: every observation
   must fall inside the plan window, after its own start request and inside
   its own execution. Missing retained evidence yields `HOLD` with a named
   list. Integrity failures raise. Output is labeled historical:
   `dataPlaneProofFresh: false`, `cutoverAuthorized: false`.
2. **Current readiness** (`verify_cutover_readiness`). This requires a verified
   historical record, an owner intended-state record with an explicit
   `historyReuseUntilUtc` (no default) plus the permissions, network and route
   baseline, and an independently captured read-only control-plane snapshot
   whose oldest contributing read is no more than 120 s old at the decision
   (exactly 120 s is allowed; future captures hold). The
   snapshot must bind the same history, plan, schedule and batch. It must
   cover workloads, endpoints, fixtures, registry, permissions, network and
   route. Snapshot schema `v43.stage3.readiness-snapshot/2` requires
   `sectionObservedAtUtc`, one UTC timestamp per section, using the **earliest
   contributing read** for each section. Keep that timestamp at the read, not
   at serialization. All seven reads must be later than the historical batch
   and no later than `capturedAtUtc`. Do not construct a new snapshot by
   retimestamping an old file. The approved read-only collector remains
   responsible for recording genuine, complete observations. Any difference
   or missing section holds. A consistent snapshot reports
   `dataPlaneProofRenewed: false`: it shows no drift; it is never a new
   data-plane result or authorization to switch.

**Future batches:** Collect the complete matrix in one uninterrupted pinned
window. Stops, missing rows, pin changes, evidence from a second batch and
resumed or retried starts do not qualify as that batch. Do not restart an
otherwise valid run just to fit its data-plane rows into two minutes. Use
`verify` to adjudicate the closed batch as historical proof only. Separately,
use `readiness HISTORY.json INTENDED.json SNAPSHOT.json` on the offline
verifier to apply the two-minute current-setting gate at the decision; if
the readback ages out, refresh the readback without repeating the matrix.
This does not amend the previous live verdict, treat missing records as
proof, or replace any separate owner decision.

Saved-evidence result: every saved-evidence integrity check passes, and the
verdict is **HOLD**. The live runner checked execution metadata, replicas, job
definitions and the closing registry read, but kept only their outcomes. The
permissions, network and route baselines needed for drift comparison are also
not part of the scoped evidence. A fixture PASS is not live clearance.

**Authoritative source for each historical field** (`scripts/v43_stage3_sources.py`).
Each field is accepted only from the source that can state it. Raw Azure JSON is
reduced by the `sanitize` subcommand, so env values, secret references, claims
and callers are never stored.

| Category | Fields | Accepted source |
|---|---|---|
| Execution facts | status, startTime, endTime, container name and image | ARM execution GET |
| One start | the job's complete history is exactly this execution | ARM execution list with no `nextLink`, plus the journal intent/ack and the pre-start `executions: 0` record |
| Replica | exactly one replica named `<execution>-…` | ARM replica list |
| Job definition | environment, identity attachment, principal/client, manual one-replica zero-retry trigger | see below |
| Registry closeout | authorization mode and ARM audience at batch end | the original closing read only |

An execution GET does not return environment or identity, so these are never
taken from the schedule or from today's job definition. The live code checked
them before the start (`jobs-staged-verified`) and again after each execution,
before writing each receipt, and kept only the result. That result is accepted
only when all of these hold:

- the runner code is retained and hash-chained (owner wrapper → stage-and-run →
  run-once → reader);
- the retained reader's checking functions are AST-identical to the reviewed
  reader;
- an Activity Log for each job shows no job write or delete from the opening
  registry read to the plan cutoff.

The live reader that ran (`v43_private_arm_readback.py`, sha256 `b3fe7ef5…`) is
in no commit of this repository and is not in the handoff, so this category
stays HOLD until it is retained and compared.

Registry closeout: the closing read was not retained and cannot be recreated.
A registry Activity Log is reported only as supplementary context
(`substitutesForClosingRead: false`); a registry configuration write in the
window raises. Accepting that log instead of the closing read for this batch is
an owner decision, and would need its own reviewed change.

Run the standard-library-only wrapper from the approved checkout, for example:

```bash
python -I -S -B scripts/v43_stage3_verify.py verify --help
python -I -S -B scripts/v43_stage3_verify.py sanitize execution-get < raw.json
```

From another directory, use the absolute path to the same wrapper; evidence
paths in the arguments still resolve relative to your shell's working
directory. The wrapper ignores ambient `PYTHONPATH` and loads
`backend/v43_private_probe/v43_private_paths.py` ahead of the legacy
`scripts/v43_private_paths.py`. Do not execute the inner
`scripts/v43_stage3_history.py` directly. The original repository-root
`PYTHONPATH=backend/v43_private_probe:scripts python -B -m v43_stage3_history ...`
entry point remains available for callers that already pin that import path.

The history cases run in an isolated process (`backend/tests/test_v43_stage3_history.py`)
for the same reason.

### Local 4.1 restore binding (offline, 2026-12-07)

The running WSL checkout had no resolvable Git HEAD, so its identity is content.
`scripts/v43_local_restore_binding.py` measures the working files without Git
against an approved tree manifest (path, mode, blob ID; missing, changed or extra
files, links and `.env` overrides hold). It returns the same tree ID the
existing restore checker uses, through the new `source_fingerprint` hook in
`read_local_processes`. It also pins named runtime/build artifacts and the
launcher bytes, and adds a one-writer gate: complete inventories of old and test
writers, in-flight jobs, deployments and unresolved dispatches, ≤60 s old;
a missing inventory, a second enabled writer, any in-flight job or unresolved
dispatch, or an unsettled deployment holds. Restore never returns reopen
permission. The disposable rehearsal (opt-in, `V43_RUN_DISPOSABLE_LOOPBACK=1`)
proves the correct route is healthy with intake closed and that a wrong source,
launcher or Studio upstream is refused. It does not certify the real launcher,
route, process pins or writer inventory. Those need an approved read-only
capture.
