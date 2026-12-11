# Release 5.0.1: hosted long-video staging and rollback runbook

Status: **offline candidate only.** Nothing in this document has been applied to
Azure, Entra or Fal. Every step marked **GATE** needs its own explicit approval,
recorded against the exact candidate commit and image digests. An independent
review of the exact candidate comes before any gate.

Baseline: `v5.0.0` (`4133a7b4ff45230d8b13cb8ad54ca37f4671c52e`). The 4.6 Studio
build, hostname, Entra registration, API audience and single-clip contract are
unchanged by this release.

## 1. What 5.0.1 connects

```
Owner (authenticated test client, inside the VNet)
  │  POST /projects/{p}/long-video/quotes, /approve, /cancel; GET /export
  ▼
API container app (id-lv-api)            internal ingress only
  │  quote + approval + parent hold (jobs table)     export: reads verified receipt,
  │                                                   streams private bytes in ≤2 MiB ranges
  ▼
Jobs table ◄──── worker job (id-lv-worker)        one shot in flight, intent before send,
   ▲             │  render key: fal-render only     acceptance/terminal journal,
   │             ├─► private container: long-videos/{p}/{q}/shots/{nnn}/{attempt}.mp4
   │             └─► sources table: source attestation per shot
   │
   ├──── settlement job (id-lv-settlement)   billing + request-history keys only;
   │       exact request/billing evidence → per-shot settle once (spend + seconds)
   │
   └──── assembly job (id-lv-assembly)       no keys; stages attested shots, FFmpeg,
           guarded publish once → long-videos/{p}/{q}/final.mp4 + verified receipt
```

| Process | Launch command | Identity | Storage | Vault |
|---|---|---|---|---|
| API | `uvicorn main:app` (unchanged) | id-lv-api | jobs table RW; container read | none |
| Worker | `python long_video_worker.py --role worker --run` | id-lv-worker | jobs RW; sources RW; blob write `long-videos/*/shots/*` only | `fal-render` (paid run only) |
| Settlement | `python long_video_worker.py --role settlement --run` | id-lv-settlement | jobs RW; sources read; no blob | `fal-billing-read`, `fal-requests-read` (paid run only) |
| Assembly | `python long_video_worker.py --role assembly --run` | id-lv-assembly | jobs RW; sources read; blob write `long-videos/*/final.mp4` only | none |

No role can delete a blob (ABAC condition). The storage account carries a
`CanNotDelete` lock, blob soft delete and versioning (14 days).

**Private networking.** One VNet: `apps` subnet (Container Apps environment,
internal) and `endpoints` subnet. Private endpoints and DNS zones for blob, table,
Key Vault and ACR. Storage, vault and registry have public network access disabled
and shared-key access off.

**Monitor.** The environment writes console logs to the stack's Log Analytics
workspace (30-day retention, daily cap). With `STUDIO_JOB_TIMELINE=stderr` every
process emits the existing `video.job.timeline.v1` schema. Fields are fixed: no prompt,
key, URL, path or provider body ever reaches them. Correlation key: `job_id` = quote ID
for approval (`confirm`), every role event and the owner's export (`delivery`). The mint
(`intake`) event and refused calls carry `job_id: null` by design: a URL alone never binds
a job. Cancel routes are not yet in the timeline. API events use service `api`. Roles use
`long-video-worker`, `long-video-settlement` and `long-video-assembly`.
Each role runs inside the 4.6 workers' fail-closed console containment (`one_clip_output._quiet`):
SDK logging, warnings, FFmpeg output and tracebacks go nowhere. Timeline events leave only
through the reserved stderr channel, and the heartbeat and the one result line leave through a
receipt descriptor on stdout. The API runs with uvicorn's access log off. Separately verify the selected Dev
log destination and effective diagnostic settings: allow only the intended console/system
categories; exclude raw ingress HTTP logs and any category group that includes them.
Capture source stderr and ingested evidence separately, using dummy data only.
**Known gap:** the existing workspace transformation (`v46-job-timeline-console-transform.kql`)
admits only the 4.6 service/container pairs. Admitting the three long-video services is
Azure-side filter work owned by 5.4. Until then, LV-09 live ingestion of role events is
unproven; the API events already match.

## 2. Configuration reference

Every role refuses to start unless all of these hold. Default configuration
(no flags) refuses with `long_video_disabled`.

* `ENABLE_V50_LONG_VIDEO_QUOTES=true`, `ENABLE_V50_LONG_VIDEO_RESERVATIONS=true`
* exactly one of `ENABLE_V50_LONG_VIDEO_WORKER|SETTLEMENT|ASSEMBLY=true` and
  `V50_LONG_VIDEO_ROLE` naming the same role. `ENABLE_V50_LONG_VIDEO_EXPORT` off.
* all legacy one-clip and hosted single-clip flags off; no `FAL_*` key variables
* binding: `V50_LONG_VIDEO_PROJECT_ID`, `_OWNER_ID`, `_QUOTE_ID`, `_QUOTE_DIGEST`.
  The quote must still have its exact reserved parent hold.
* storage: `AZURE_STORAGE_ACCOUNT`, `AZURE_JOBS_TABLE`, `V50_LONG_VIDEO_SOURCE_TABLE`
  (must differ from the jobs table), `V50_LONG_VIDEO_CONTAINER`, `AZURE_CLIENT_ID`
* provider mode is bound twice:
  * per stack: the template's table names carry the mode (`LvJobsS…` synthetic,
    `LvJobsF…` Fal), so approvals, holds and accounting never share a ledger;
  * per quote: before the first claim the worker writes a create-only
    `long-provider-binding:<quote>` row. Every later poll, drain and settlement must
    match it, or it holds with `provider_mode_mismatch`.
* paid cutoff, two checks:
  * At the claim: the claim's write deadline is capped at cutoff − 45 s send margin −
    15 s recheck budget. With less than 5 s left, it holds `paid_window_closing` with no
    intent written, so cancel can still release the slot. Residual risk: post-claim
    rechecks running longer than 15 s can still leave a never-sent intent held at
    dispatch. That fails safe and needs manual reconciliation.
  * At dispatch: the send must start at least 45 s before the cutoff. This bounds when
    a send begins, not when Fal's side finishes. A shot held here as
    `paid_window_closed_before_send` keeps an intent that is never sent.
* `provider` is a required template parameter with no default. Every redeploy must
  name the ledger it targets.
* drain mode (worker only): `V50_LONG_VIDEO_DRAIN=true` polls already-accepted
  shots to their terminal record and never admits a new shot. It refuses the paid
  flag and needs no permit window, so it works after the window ends. It still
  needs the render key in a paid stack, because status and result reads are
  authenticated. In the template, set `drainWorker=true` (with `armedRole=none`).
* worker/settlement: `V50_LONG_VIDEO_PROVIDER` = `synthetic` or `fal`.
  Assembly must not have a provider or any vault variable.
* synthetic: no paid flag, no vault variable, no provider key. As defence in depth the
  Python process installs a DNS fence that refuses every host except this account's
  table/blob hosts and the loopback identity endpoint. It covers Python name lookups
  only, not subprocesses or raw socket connects. The stack has no egress firewall;
  adding one for the synthetic window is an open follow-up.
* paid worker: `ENABLE_V50_LONG_VIDEO_PAID_SUBMIT=true`,
  `V50_LONG_VIDEO_APPROVED_CENTS` equal to the quote's cents, and
  `V50_LONG_VIDEO_NOT_AFTER` (UTC, ≤8 h ahead). Render vault variables only.
* paid settlement: settlement vault variables only; no paid flag.

The API refuses to start when `ENABLE_V50_LONG_VIDEO_EXPORT=true` and the export
configuration is incomplete, or when any provider/vault/role variable is present.

## 3. Prerequisites (clean test subscription)

1. A clean resource group in the approved test subscription. Pass its full ID
   (`expectedResourceGroupId=/subscriptions/<sub>/resourceGroups/<rg>`) and the
   approved tenant (`expectedTenantId`). Any other subscription, group or tenant gives
   `guardPassed=false` and changes nothing.
2. The existing 4.6 Entra tenant ID and API client ID (audience) only. No
   registration change. The test client gets tokens for that same audience.
3. Images built from the exact candidate in the Codespace (Docker Hub and the
   Debian snapshot are unreachable from the offline sandbox):
   ```bash
   git checkout <candidate commit>
   docker build --platform linux/amd64 -f backend/Dockerfile -t lv-api backend
   docker build --platform linux/amd64 -f backend/Dockerfile.worker -t lv-worker backend
   docker run --rm lv-worker python long_video_worker.py --role worker --check     # expect refused
   docker run --rm lv-worker /usr/bin/ffmpeg -version                               # expect 5.1.x
   ```
   Then push to the stack's ACR under `v501/api` and `v501/worker` during the
   phase-1 push window (step 4) and record both `@sha256:` digests.
   The API base pins the Docker Official `python:3.12-slim` linux/amd64 manifest
   (`4a68d316…`). Smoke-test both real built images before publication.
4. **GATE G1, two-phase foundation apply (dark).**
   * Phase 1: `deployRuntime=false`, `registryPushIp=<Codespace egress IPv4>`. This
     creates the network, data, vault, registry and identities, plus every role
     grant. The registry is reachable only from that one IP. Push both images and
     record their digests.
   * Phase 2: `deployRuntime=true`, `registryPushIp=''` (closes the registry), and
     the two digests, with `armedRole=none`, `longVideoApiEnabled=false` and
     `intakePaused=true`. The API app and jobs depend on the AcrPull and storage
       grants. Expected outputs: `guardPassed=true` and `runtimeDeployed=true`.
   * Run `az deployment group what-if` before each `create`.
   * **Read back the live state after every apply.** Do not rely on outputs: when
     `guardPassed=false` nothing was changed and an existing stack keeps its old
     settings. Proceed only if all of these match the approved values:
     ```bash
     Q="properties.template.containers[0].{image:image,args:args,env:env[?starts_with(name,'ENABLE_V50')||starts_with(name,'V50_LONG_VIDEO_P')||name=='STUDIO_INTAKE_PAUSED'||name=='AZURE_JOBS_TABLE']}"
     az containerapp show -g <rg> -n ca-lv-api-<runId> --query "$Q"
     for r in worker settlement assembly; do az containerapp job show -g <rg> -n job-lv-$r-<runId> --query "$Q"; done
     ```
     Check all of these against the approved values:
     * the image digests;
     * `AZURE_JOBS_TABLE` is the intended ledger (`LvJobsS…` or `LvJobsF…`) on every
       app and job;
     * the API args include `--no-access-log`.
   * `registryPushIp` takes one public IPv4 address (no CIDR). Never re-run phase 1
     with a push IP once phase 2 is deployed: an incremental deployment would reopen
     the registry while the apps run. To update images later, run a new phase-1
     push window only after disarming (`armedRole=none`), and close it again before
     any run.
   * The ABAC blob-path conditions have not been accepted by Azure yet. What-if
     and apply validate them; if Azure rejects the grammar, stop.
4a. **Private operator, synthetic only.** No credential relay or setup job is deployed.
    Use a clean Dev resource group. An incremental ARM apply does not remove old jobs:
    if prior token-bearing client/setup jobs, secrets, public routes or unexpected grants
    exist, stop. Do not reuse them. Cleanup requires its own approval.

    Separately approve a private operator host and, only for this synthetic window,
    `privateOperatorIngress=true`. The Container Apps environment stays **internal**:
    the app becomes reachable at the environment's private VNet load balancer, not from
    the Internet. TLS verification stays on. Confirm Azure's read-back, the exact API
    FQDN and image, private DNS, no public reachability and a clean operator network.
    A workstation without the approved private VNet route is not a test client.

    Run `long_video_client.py preflight` from that host with no sign-in. Set
    `LV_OPERATOR_DEV_ONLY=true`, `LV_RUN_ID`, the explicitly approved Dev API HTTPS address
    in `LV_APPROVED_API_BASE` and `LV_API_BASE`, and the planned project UUID in
    `V50_LONG_VIDEO_PROJECT_ID`. The check verifies the app's health response and
    exactly two bearer-free 503 `studio_intake_paused` responses. Platform 404,
    connection error, or 401 is not proof of this gate.

    Positive checks use a separately approved Dev-only user, not a routine 4.6
    Studio identity or administrator. Obtain delegated authorization through an
    isolated native Azure CLI login profile on the private host. The tool gets and
    verifies the native credential in memory; no bearer goes into a job secret,
    configuration, input file, argument, pasted prompt or console. The native login
    tool manages its own cache in the isolated profile; close the session after use.
    Set `LV_OWNER_CLI_PROFILE` and the approved issuer/subject digest
    `LV_OWNER_SUBJECT_DIGEST`, plus exact `PROJECT_OIDC_*` issuer, JWKS and audience.
    Use `LV_NONOWNER_CLI_PROFILE` and `LV_NONOWNER_SUBJECT_DIGEST` for a distinct
    authorized test identity without owner rights. If the existing client cannot
    obtain that delegated API scope with the existing registration, stop. Do not
    extract a Studio token, fall back to a privileged account or change Entra to
    pass the test. This run does not pass LV-07.

5. **Owner and limits, synthetic Dev only.** Run `long_video_stack_setup.py` locally
   on the approved private host, never on a Container Apps job. An approved
   host managed identity needs a temporary table data grant to the exact
   `LvJobsS<runId>` table only, verified by read-back. Don't use the 4.6 CLIs.
   Set `ENABLE_V50_LONG_VIDEO_SETUP=true`, `LV_APPROVED_DEV_SUBSCRIPTION`,
   `LV_APPROVED_DEV_TENANT`, `LV_APPROVED_RG_ID`, `LV_APPROVED_TABLE_ID`,
   the three `PROJECT_OIDC_*` values and the exact account, table and client ID
   (`AZURE_STORAGE_ACCOUNT`, `AZURE_JOBS_TABLE`, `AZURE_CLIENT_ID`).
   Enroll through the existing independent-administrator flow:
   `enroll-propose --enrollment E --project-name N` as Dev admin A,
   `enroll-approve --enrollment E` as distinct Dev admin B, then
   `enroll-execute --enrollment E` as the approved operator, with the target
   Dev owner present for propose/execute. Each administrator uses their own
   native profile and verified subject digest (`LV_ADMIN_CLI_PROFILE`,
   `LV_ADMIN_SUBJECT_DIGEST`, `LV_ADMIN_DIGESTS`). No one shares tokens or
   operates another person's signed-in profile. If the independently approved
   Dev identities or secure private operator session are unavailable, stop.
   Use returned `project_id` and `user_id` as the exact project and owner pins.
   Run `limits --enrollment E --project P --cents 600 --seconds 60`; it verifies
   enrollment, approved admin and owner membership, and rejects a different
   ceiling rather than treating an existing row as approval.
6. Vault secrets for a paid run only: created separately (GATE G5) with the
   shortest expiry, then granted per secret with
   `infra/studio-fal-vault-access.bicep` (render principal → `fal-render`;
   settlement principal → `fal-billing-read`, `fal-requests-read`).

## 4. Staging sequence

| Step | Gate | Action | Pass criterion | Stop/rollback trigger |
|---|---|---|---|---|
| S0 | review | Independent review of the exact candidate and evidence | no open High/Medium | any finding |
| S1 | G1 | Foundation apply (dark) | outputs above; `--check` jobs print `refused`/`configuration_ok` | any public endpoint, any vault grant |
| S2 | G2 | Redeploy with `longVideoApiEnabled=true`, intake **still paused**; read back state | private bearer-free `preflight`: health 200; preview and mint both 503 `studio_intake_paused`; no enrollment or token required | any 2xx write, any other 5xx |
| S3 | G3 | Approved test window: open test intake for the dedicated project; client `preview` (200, no prompt echoed), then `mint` and `approve` a six-by-10 s quote (`$6.00` hold, 60 s); `status` | `reserved`, `submission_authorized:false` | any second reservation |
| S4 | G4 | Synthetic 60 s run, **Fal off**: arm worker (`provider=synthetic`), start the job once; then settlement; then assembly | worker `shots_complete`, 6 synthetic sends, `fence_refusals:0`; settlement `all_settled` (synthetic ledger); one `final.mp4`; streamed owner size/SHA matches verified assembly receipt; both ranges 206, invalid range 416, signed-out 401/non-owner 403 and zero media | any `provider unknown`, any second send for one attempt, any second final commit |
| S5 | — | Disarm (`armedRole=none`), keep intake paused and set `privateOperatorIngress=false`; separately close the test login/grants | all jobs back to `--check` | — |
| S6 | G5, G6 | **Only if S4 is green**, separately approved: one paid multi-shot run with Fal on. Exact plan and cap, permit window, render/settlement secret versions | one Fal request per shot; per-shot settlement matches billing; private MP4 verified | any held unknown → stop and do **not** restart the worker |

With the positively verified owner profile, invoke
`verify-export --quote Q --bytes <assembly size> --digest <assembly SHA-256>`.
The oracle is the verified assembly receipt, not a checksum supplied by the
download itself. Then run `deny-signed-out --quote Q` and
`deny-wrong-owner --quote Q`. Verify the correlated API events for this
Dev quote. Use separately approved large media for the >100 MiB live proof;
the same streaming check can verify that media without a full-file buffer.
A missed mutation response holds for read-back, never a retry.

Synthetic settlement is labeled synthetic: its evidence comes from the
synthetic ledger and never from Fal. It proves the accounting path only, not
Fal billing.

**Cancel versus final publication.** Assembly commits a durable publication fence
(`long-publish-intent:<quote>`) against the parent hold's ETag before the final MP4
commit:
* A cancel that lands first wins. The fence batch fails, assembly holds
  `plan_cancelled`, and nothing is published.
* A cancel that arrives after the fence gets `409 original_cancel_publication_committed`.
  By then every shot is settled, so there is nothing left to release. The verified
  private MP4 is still owner-only.

## 5. Unchanged 4.6 route

The 4.6 Studio bundle, its hostname, its gateway and the 4.6 API revision keep
serving single clips exactly as before. This stack adds a **separate** internal
API app. Nothing routes Studio traffic to it. "Switching back" therefore means
disarming and fencing the 5.x stack (below). It never means redeploying 4.6. If
a future change does point a route at the 5.x API, the rollback is to restore
the previous revision/route captured before that change (record it first).

## 6. Fence and drain in-flight 5.x work before switching back

Order matters. The durable fence (cancellation) comes first, because a running
worker reads intake from its start-time environment, and pausing intake also
blocks the cancel POST.

1. **Cancel the plan first** (owner `POST …/cancel`, while intake is still open).
   Cancellation is durable and is checked on every admission, including inside a
   worker execution that is already running. It releases only proved-unattempted
   positions. An intent with unknown outcome and any accepted shot keep their
   hold. Confirm with `GET …/cancel` (works with intake paused). After a lost
   acknowledgment use the GET, never a second POST.
2. **Stop running executions** (`az containerapp job stop` on the worker job). A
   stop leaves at worst an intent, which holds without resubmission. Then set
   `STUDIO_INTAKE_PAUSED=true` on the API and all jobs. That affects new
   executions only.
3. **Drain known work.** Redeploy phase 2 with `drainWorker=true` and `armedRole=none`.
   This sets `--run` and `V50_LONG_VIDEO_DRAIN=true` with no paid flag and no permit
   window, and keeps the render vault variables. Start the worker job once. It polls known request IDs to a terminal
   record and cannot admit or submit. Then run settlement until `all_settled`,
   `settled_after_cancellation` or `settled_plan_blocked`.
4. **Held unknowns stay held.** A row reported `submit_outcome_unknown` or
   `acceptance_unrecorded` is never resubmitted. Search Fal's request
   history for the attempt-ID tag (`vr-op=<attempt>`) using the settlement
   keys. Record a found request as evidence for a separate, approved
   reconciliation. If nothing is found, the hold remains until that
   separate decision.
5. **Disarm** (`armedRole=none`, `longVideoApiEnabled=false`). Every job returns to `--check`.

Rollback triggers (any one → steps 1–5): a `provider unknown` event; a fence
refusal in a synthetic run; any settlement hold other than "evidence pending"
lasting past the billing window; any delivery 5xx; any export SHA mismatch;
any unexpected identity or vault access in the activity log; cost above the
approved window cap.

## 7. Recover private artifacts without another submit or charge

* Completed shots stay at `long-videos/{p}/{q}/shots/{nnn}/{attempt}.mp4`. Their
  attestations are in the sources table. Settled charges stay in the jobs table.
  Cancellation never deletes them.
* A published export with a verified receipt is served by `GET …/export`.
* A publication claim without a verified receipt (`publication_unconfirmed`):
  run `long_video_publisher.reconcile_existing` (verifies and certifies an
  existing final object without writing it). Use `resume_unsealed_publication`
  only for an unsealed claim. Never issue a second final write.
* Deleted or overwritten objects: restore from blob soft delete or versioning
  (14 days). The `CanNotDelete` lock prevents resource deletion until a separately
  approved cleanup.
* None of these paths calls Fal or the settlement ledger.

## 8. Estimated cost (test stack, East US, list prices; verify in the calculator)

| Item | Basis | 2-day window |
|---|---|---|
| ACR Premium | ≈$1.67/day | ≈$3.35 |
| 4 private endpoints | ≈$0.01/h each | ≈$1.92 |
| 4 private DNS zones | ≈$0.50/zone/month, billed monthly | ≈$2.00 |
| Log Analytics | ≤0.2 GB/day cap × ≈$2.30/GB | ≤$0.92 |
| Container Apps (consumption) | short jobs, API min 0 replicas | ≈$0.10 (likely within free grant) |
| Storage, Key Vault, egress | a few hundred MB, few hundred operations | <$0.20 |
| **Azure total incl. cleanup** | cleanup itself is free; soft-deleted vault/blobs cost ~0 | **≈$8.50 (budget $12)** |
| Fal, paid run S6 only | 6 × 10 s × $0.10/s at the quoted rate | **$6.00 hold** |

The synthetic run (S4) has no Fal cost. The estimate does not include provisioning a new operator host, VPN or Bastion; document and approve that separately if needed. Leaving the stack up costs about
$3/day (mostly ACR Premium and private endpoints).

## 9. Synthetic accounting

* Synthetic charges land only in the synthetic-mode tables (`LvJobsS…`). Their
  project and `global:fal` counters are separate from the Fal-mode tables.
* The per-quote provider binding stops Fal evidence or a Fal worker from touching a
  synthetic quote, and the reverse.
* Before production, narrow the four roles' write access to the shared jobs table.
  Today Table RBAC is table-wide, so any role identity could write any row.

## 10. Approvals needed later

1. Independent fixes-only review verdict on the exact patch and focused tests.
2. Image build in the Codespace and push (records the two digests).
3. G1 foundation apply in the named clean subscription/resource group.
4. Separately scoped private operator host/route, dedicated Dev identities and temporary exact-table grant; then G2 closed-intake preflight and G3 opening test intake for one seeded synthetic project. No credential handoff.
5. G4 the synthetic 60 s run with Fal off (no spend beyond the Azure window).
6. G5 Fal key creation and per-secret vault grants (paid run only).
7. G6 one paid multi-shot run: exact plan, `$6.00` cap, permit window.
8. Cleanup/teardown (removes the lock): separate approval.
