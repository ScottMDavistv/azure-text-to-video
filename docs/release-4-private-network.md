# Release 4 · A18: private Blob + VNet for the Studio/API/worker path (round 3, combined with A25)

Status: **OFFLINE DESIGN, TEMPLATES AND CHECK TOOL ONLY.** Nothing here has been deployed. Every live step is its own approval, and no window opens until the A18 window runner (§10) is written and reviewed.

- **Decisions it rests on:**
  - D10: ACR Premium with a private endpoint, only in test windows.
  - D11: IP-restricted API ingress with Entra sign-in.
  - D29: test windows.
  - D32 (Scott, 2026-12-03 ~20:27 MT): the first window is capped at **$6.50 all-in, one day**.
  - D35: rollback proven in the first window, before any retirement.
  - D44: every window resource in its own resource group.
  - D-speed-1: one runner per window.
  - D62: Low findings are queued for Scott, not fixed by default. L-06 (one grant-absence rule) is marked Fix and is in this round.
  - **Scott, 2026-12-03 evening** (`release-4-decisions-2026-12-03-a18-rebuild.md`):
    - Q1: the rollback rehearsal **ends on the verified old path**;
    - Q2: Queue and Key Vault prove **reachability only**;
    - Q3: **disposable window data scopes**.
- **Round 3** answers ChatGPT verdict `edf79a4` (H1–H4, M1–M6, L1, Q1–Q3) and combines the A25 delivery changes into this branch (ChatGPT Q3). §11 maps each finding to its fix.

## 1. Facts that shape the design
- **The current environment can't be converted.** A Container Apps environment's network type is fixed at creation, and NAT egress needs a workload-profiles environment. So the private path is a **new** environment, `cae-textvideo-priv`, in a new VNet. `cae-textvideo-dev` changes only through the reversible ingress and trigger steps in §5.
- **One run, one receipt.** `plan` generates a **run ID** (12 hex characters) before anything changes. It goes on:
  - the window group;
  - every created resource, as the `a18Run` tag (the A25 apps too);
  - every grant's description;
  - the names (and, where supported, the metadata) of the disposable data scopes.

  Teardown deletes only what carries this run's ID. It classifies every target as **confirmed absent**, **owned**, or **unknown**. Any unknown is a HOLD that deletes nothing.
- **The window has its own resource group (D44).** Everything the window creates is in `rg-textvideo-r4-window`, which must not exist when the window opens. Nothing in `rg-textvideo-dev` is created, re-tagged or deleted by the network template.
- **Window identities, not the live ones.** The window API and worker run as two new identities in the window group: `id-textvideo-api-win` and `id-textvideo-synthetic-worker`. The old API identity `id-textvideo-api-dev` (used by the rollback target) gets nothing new.
- **Disposable data scopes (Q3).** The window never writes to `videos` or `VideoJobs`. It gets its own container `r4w-<run>`, table `R4w<run>` and queue `r4w-<run>` inside the existing account. The roles template, `backend-app.bicep` (window profile) and `synthetic-worker-job.bicep` all **derive** these names from the one run ID, so they cannot drift. All three are absent at preflight, granted to only the two window identities, and deleted by exact ID at teardown with everything written into them.
- **New apps, new IDs.** `ca-textvideo-api-priv` and `caj-textvideo-synthetic-priv` are new resources in the window group. Nothing is moved by a same-name redeploy.
- **The window API is the D11 app or nothing (A25 window profile).** With `a18RunId` set, `backend-app.bicep` deploys only as: the window identity, the private environment and name, the Studio journey on, external ingress allow-only for the owner's /32, Entra settings on, and no secret of any kind. Any other combination deploys nothing.
- **ACR private endpoints need Premium (D10).** An owner step switches the registry to Premium before the apply. After the endpoint is gone, the registry returns to **the SKU in the step-0 snapshot**.
- **Public network access** on storage, vault and registry is switched by separate reversible owner commands. The templates never re-PUT an existing resource.

## 2. Dependency map
| # | Dependency | Caller (identity) | DNS name and route | Data operation | Role (exact scope) |
|---|---|---|---|---|---|
| 1 | Blob: window container `r4w-<run>` | API `id-textvideo-api-win` (stream); worker `id-textvideo-synthetic-worker` (write) | `sttextvideo1794671698.blob.core.windows.net` → `privatelink.blob.core.windows.net` → `pe-textvideo-blob` NIC | API: read and stream. Worker: create and write | API: Blob Data Reader. Worker: Blob Data Contributor. Both on the window container only |
| 2 | Table: window table `R4w<run>` | API; worker | `…table.core.windows.net` → `privatelink.table…` → `pe-textvideo-table` NIC | Read, create, conditional update | Table Data Contributor (window table), each |
| 3 | Queue: window queue `r4w-<run>` | API (send); worker (receive, renew visibility, delete) | `…queue.core.windows.net` → `privatelink.queue…` → `pe-textvideo-queue` NIC | API: send. Worker: receive, update, delete | API: Queue Message Sender. Worker: Queue Data Contributor (window queue) |
| 4 | Key Vault | **No caller on the R4 path.** Settlement keys are owner-entered and never read from Key Vault | `kv-textvideo-1794671698.vault.azure.net` → `privatelink.vaultcore.azure.net` → `pe-textvideo-vault` NIC | None | **None** |
| 5 | ACR | Image pulls by the API and worker identities | `acrtextvideo1794671698.azurecr.io` (manifests) and `acrtextvideo1794671698.eastus.data.azurecr.io` (layers) → `privatelink.azurecr.io` → `pe-textvideo-registry` NIC | Pull by digest | AcrPull (registry), each |
| 6 | Entra ID | API (JWKS); Studio | Public, via the NAT egress IP | Read signing keys | None |
| 7 | Azure Monitor / Log Analytics | Environment platform | Public platform ingestion (no AMPLS in R4) | Write logs | Platform |
| 8 | Fal | **Nothing in R4** | — | None | None |
| 9 | Studio SPA → API ingress | Scott's browser | D11: external ingress, app-level allow-only rule for Scott's /32 (the subnet NSG is a second, subnet-level control), Entra bearer | HTTPS 443 | Owner membership, seeded in the window table by the probe |

`videos`, `VideoJobs`, `oneclip-pilot`, `r3-evidence` and the legacy `textvideo-jobs` queue get **no** window grant.

## 3. Checks per dependency: DNS, connectivity and least privilege
`verify-probe` checks these. Each dependency is checked **separately**.

**Endpoint binding (R4-07).** `verify-network` reads each endpoint and its NIC by exact ID and builds an FQDN → IP → NIC map from **the NIC itself** (`ipConfigurations[].properties.privateLinkConnectionProperties.fqdns` and `privateIPAddress`). It never uses the endpoint's `customDnsConfigs`, which can be empty once a zone group is attached. Every planned A record must be present and point at that same NIC address only. That covers all six hosts, including **both ACR hosts**. The inside probe records, for every row, the address the name resolved to **and** the peer address the connection actually used. Both must equal that host's own NIC address. Any address in 10.40.4.x is not enough.

**Inside (probe job `caj-textvideo-r4-probe`, planned by exact ID, runs as each window identity).** Every row carries the probe execution's exact ID. The execution must have succeeded and must have started **after** the `verify-public-off` configuration read-back. Each (identity, dependency, operation) appears exactly once. These must succeed with a **2xx**:
- worker writes and reads a blob in the window container; API reads it;
- API and worker write a row in the window table;
- API sends to the window queue; worker receives it, renews its visibility and deletes it;
- each identity pulls its image manifest from the **login host** and a layer blob from the **data host** (a measured connection to each ACR host);
- an anonymous request reaches the vault (reachability only; the 401 challenge).

These must be **denied with `AuthorizationPermissionMismatch`** (RBAC, not network):
- API writes a blob;
- API receives from the queue;
- either identity reads `r3-evidence`;
- either identity reads `VideoJobs`.

**Outside pairs (Scott's PC; identical command, identity and fixture; the before row is timed after the `verify-full` read-back and before the `verify-public-off` read-back (L-19) and the after row after it):**

| Dependency | Pair | Before | After public-off (service-specific network error) |
|---|---|---|---|
| Blob | Authenticated (Scott, Blob Data Reader on `r3-evidence`) | Download a manifest-listed blob: 2xx | 403 `AuthorizationFailure` |
| Table | Authenticated (Scott's existing G10 role on `VideoJobs`) | Read one known entity: 2xx | 403 `AuthorizationFailure` |
| ACR | Authenticated (Scott, Owner) | `az acr manifest list-metadata`: 2xx | `DENIED` with "client with IP … is not allowed access" |
| Queue | **Reachability only (Q2)**, anonymous | The service answers with an auth error that is not a network error | 403 `AuthorizationFailure` |
| Key Vault | **Reachability only (Q2)**, anonymous | 401 challenge | 403 with inner code `ForbiddenByFirewall` |

- **RBAC errors never count.** A generic 403, an RBAC code (`AuthorizationPermissionMismatch`), or an ACR denial without the client-IP text is never counted as a network denial. An authenticated 401 is never a baseline success.
- **Queue and Key Vault are reported as "reachability only", not as same-identity proof (Q2).**
- **Effective roles (least privilege).** `verify-roles` and `verify-full` compare each window principal's full assignment list (`--assignee-object-id … --all`) with its four planned grant IDs. Any extra or missing entry refuses.

## 4. Keep / protect inventory (D130: window one removes only the role grants)
| Class | What | How it goes | Verified by |
|---|---|---|---|
| **A. Window-created, in the window group** | 2 identities, NAT IP, NAT gateway, 2 NSGs, VNet, environment, 5 endpoints, 5 NICs (fixed names), 5 private DNS zones, the two A25 apps and the probe job | **Kept** in window one (D130); removed later in A18.7 | `teardown-ready` (the group body is bound by ID and type and carries this run's tags; every listed resource carries them; each NIC belongs to its planned endpoint; the exact identity reads agree with the group listing); listed in `keptForLater` (D130); `verify-gone` checks the kept endpoints' connections |
| **A′. Children (provider APIs, per parent)** | 2 subnets, 5 VNet links (bound to this VNet, no auto-registration), 5 zone groups (each to its own zone), the SOA record and the A records the zone groups create (only the planned host names) | With their parents | `verify-network` (every parent present, every planned child present) and `teardown-ready` (each present parent needs its complete child listing; children under an absent parent, or a present parent without a listing, are unknown) |
| **B. Window-created, outside the group** | 8 grants (planned GUIDs, run ID in the description); window container, table and queue (run-named; container and queue carry run metadata). The table carries no metadata and Azure can't tell a recreated table from the run's original, so it is **held for Scott (D73)**: listed under `heldForOwner`, never deleted by the runner | Window one (D130): **only the grants** are removed, by exact ID. The container and queue are **kept** (`keptForLater`) for A18.7; the table stays held for Scott (journaled `owner-table-decision`) | At A18.7, the container and queue must read back 404 with **the same code recorded at preflight**; in window one they are kept and not checked for absence. Grants follow the **one grant-absence rule** (L1): a 404 with `RoleAssignmentNotFound`, `ResourceNotFound` or `ParentResourceNotFound`, everywhere (preflight, teardown, verify-gone and the runner), because the code can change once the parent scope is gone |
| **C. Platform-created** | The environment group `rg-textvideo-r4-window-infra`; endpoint connections on storage (3), vault (1) and registry (1) | Kept in window one with the endpoints and environment (D130); removed by Azure at A18.7 | `teardown-ready` (absent, or exactly this group, managed by this run's environment); `verify-gone`: the window's connections are exactly the endpoints teardown-ready kept, each Approved, and none when it kept none |
| **C′. Recorded, not owned** | Network Watcher in eastus, if Azure creates one | Never deleted by the window | Preflight records the exact watcher IDs; `verify-gone` reports any new one |
| **D. Changed, then restored** | Storage `publicNetworkAccess`; vault `publicNetworkAccess`; registry `publicNetworkAccess`, `networkRuleBypassOptions`, `anonymousPullEnabled`, `sku`; old API ingress; **every old job's trigger**; **the Studio origin** | From the step-0 snapshot (digest pinned in the plan) | `verify-restore`, field by field, per stage |
| **E. Left intact** | Storage `networkRuleSet`; vault `networkAcls`; registry `networkRuleSet` and `dataEndpointEnabled`; the old API's route flags | Not touched | `verify-public-off` and `verify-restore` read them back equal to the snapshot |
| **F. Protected** | `rg-textvideo-dev`; storage account; `videos`, `oneclip-pilot`, **`r3-evidence`**; `VideoJobs`; `textvideo-jobs`; vault; registry; Log Analytics; `cae-textvideo-dev`; `ca-textvideo-api-dev`; `id-textvideo-api-dev`; every old job (exact IDs in the plan) | Never | `preflight` (present before) and `verify-gone` (present after) |
| **G. Retirement (A18.7)** | Deferred R3 pilot items; the old API identity's vault-wide Secrets User | Separate approval each, after the rollback proof | Exact-ID read-back |

## 5. Window sequence
Under D-speed-1, one runner (§10) does each approved stage in order. It stops at the first refusal and always runs the bound recovery (§8) in a `finally` block.
- Every tool PASS carries `runId`, `planSha256` and the digests of its inputs, from bytes read once.
- **Every receipt the tool consumes must carry the plan's exact `planSha256`** (M4): positional receipts and receipts nested inside a capture (for example `principalRecord`, `quiesceReceipt`). A missing or different digest refuses. The runner keeps the validated chain.
- Each apply uses the exact template and parameter bytes whose digests the preview PASS recorded; the next verify stage takes those bytes and refuses any difference (M1).
- **Run journal (round 4, R3-01/02/03).** The runner appends one entry per action to a hash-chained journal (`seq`, `kind`, `phase`, `atUtc`, `outcome`, `detail`, `prevSha256`; the first entry chains from `sha256("a18-journal:" + runId)`). Every mutation is journaled as an `intent` **before** it is sent and a `done` with outcome `ok`, `failed` or `unknown` after its read-back. The runner is serial: **one mutation in flight at a time**, and only mutation kinds have an `intent` (records such as `smoke`, `probe`, `old-intake-gate`, `old-path-proof`, `owner-table-decision`, `evidence-check` are a single `done`). A restart never guesses: an intent without a `done` is **in flight**, and the runner first reconciles it from a fresh read and journals `done` (usually `unknown`). Stages that decide on recovery or deletion take the journal as capture key `journal`; a broken chain, a reordered time or an open intent refuses or holds.
  - **Round 5 (R4-01, frozen for Lane 1 under D87 Q1: `docs/a18-run-journal.schema.json`).** Every mutation `intent` names its exact dispatch target in `detail.target`: the pinned deployment ID for `network-apply`, `roles-apply` and `apps-apply`; otherwise the exact resource ID, or `studio-origin` for the Studio switch and restore. Its `done` repeats the target.
  - **Round 6 (R5-01, D100 Q1): every dispatch is an attempt.** Each mutation `intent` also names a unique `detail.attemptId`, which the runner sends to Azure as the client request ID (`x-ms-client-request-id`). Its `done` repeats the target and the attemptId and adds `detail.operationId` (the operation or polling reference Azure returned) when it has one. Unresolved work is tracked **per attempt**: a later success on the same resource (a `public-restore` after an unknown `public-off`, a successful retry after an unknown apply) does not settle an earlier attempt.
  - A `done` with outcome `unknown` must carry the fresh read's digest and time (`detail.readSha256`, `detail.readAtUtc`). It closes the journal transaction, **but not the cloud operation**: that attempt stays unresolved until a `reconcile` record for **the same attemptId and target** (`{attemptId, target, readSha256, disposition}`, outcome `ok`): `terminal` with that attempt's `operationId` (from its operation status, or the activity-log entry carrying its client request ID), or `not-sent` with the digest of the evidence that it never reached Azure. **Round 7 (R6-01):** `not-sent` is allowed only when the unknown `done` says `detail.sendState: "unsent"` (the runner's transport recorded that the request was never written) and carries no `operationId`; a missing activity-log row is **not** proof of non-dispatch. A terminal reconcile names the `done`'s own `operationId`, or, when the response was lost, an `operationId` recovered by a **positive** activity-log match on the attempt's client request ID, with that match's digest in `detail.activityLogSha256`. An `operationId` belongs to one attempt only. **`sendState: "unsent"` must be provable after a crash:** the runner's transport persists a durable "write started" marker for the attempt before the first byte goes on the socket; if that marker exists (or the runner can't tell), the done says `sent`. **Owner configuration and data-plane attempts** (`studio-switch`, `studio-restore`, `owner-seed`) have no ARM operation or activity-log row: an unknown one is reconciled `observed`, with a fresh read of the target taken after the attempt (`detail.readAtUtc`) and `detail.observedState` `applied` or `not-applied` (round-7 pre-review H-1). ARM kinds can't use `observed`. `readAtUtc` must not be later than the entry's `atUtc`. The gate and teardown hold while any dispatch is unresolved.
  - Records (`smoke`, `probe`, `old-intake-gate`, `old-path-proof`, `old-route-verified`, `owner-table-decision`, `evidence-check`, `reconcile`) are a single `done` with outcome `ok`: a failed smoke is never journaled as a smoke record (R4-08).
  - **Rollback start (round 7, R6-02; Scott: explicit record).** The rollback begins with one `rollback-start` record, journaled before any rollback mutation (`writer-quiesce`, `public-restore`, `old-reopen`, `studio-restore`, grant removals; D130: no resource delete or `acr-restore` in window one) and before any gate, even when the writer is already stopped and the quiesce is a read-only no-op. It is one-way: after it the journal refuses every forward mutation intent. `gate-old-intake` refuses a journal without it.
  - **Pre-dispatch (round 7, ChatGPT round-6 Q1; Scott: ship it).** Before every Azure change the runner calls `pre-dispatch <plan> <capture>` with `{journal, intent: {kind, atUtc, detail}}`. The checker computes `seq` and `prevSha256`, applies every journal rule to the journal plus that intent, and refuses forward work while any attempt is unresolved. PASS returns the exact entry; the runner persists it, then sends the request. **Round 8 (R7-01/02, D107 Q1): pre-dispatch consumes the authorizing receipt** as capture key `authorization`. A delete (`delete-grant`, `delete-scope`, `delete-group`) needs the current `teardown-ready` receipt: the journal is unchanged up to its head with only deletes and reconciles since, the target is in `deleteInOrder` and not in `heldForOwner`, and a protected shared resource is refused outright. An `old-reopen` needs the current `old-intake-gate` receipt: its record follows the gate's head and observation, only reopen work since, and the intent is later than `gateAtUtc`. The crash-recovery transcript runs both.
  - **Job launches (round 8, R7-04, D107 Q2).** Starting the probe job is its own forward attempt kind, `job-start`, targeting only the planned probe job (so the stop time and the rollback lockout apply before it is sent). Its `ok` done names the exact `executionId`; an unknown one is settled only by a `terminal` reconcile naming the `executionId` and a terminal `executionStatus` — never `observed`. The Table seed write stays `owner-seed`.
  - **Recovered operations (round 8, R7-05).** A terminal reconcile with a recovered `operationId` carries the matching activity-log event itself, `activityLogEvent {clientRequestId = the attemptId, operationId, status Succeeded|Failed|Canceled}`, and `activityLogSha256` = its canonical digest.
  - **Shape (L-44):** the checker refuses at ingress any journal the frozen schema refuses: extra top-level keys or entry keys, a missing `detail`, an outcome on an intent, a done without one, and record details without their digests.
- **Smoke and cutover (R4-08).** The last `smoke` record before the first `old-close` intent must name the smoke receipt, and no forward window mutation (other than the Studio switch) may run between that record and the first close.
- **Stop time (D74).** `plan` records `stopNewWorkUtc` = `windowEndUtc` − 2 hours. Every forward stage (`verify-full`, `verify-smoke`, `verify-public-off`, `verify-probe`) refuses a read-back at or after it, and **the journal refuses a forward mutation intent** (`group-create`, any apply, `acr-premium`, `owner-seed`, `studio-switch`, `old-close`, `public-off`) at or after it (R4-10). The runner checks the stop time before every dispatch and budgets in-flight work against it; the last 2 hours are reserved for §8.

0. **Snapshot and plan (read-only, then one empty group).**
   1. **Snapshot.** Write `r3-network-prechange.json`: class D/E fields; the old API ingress and its route flag `ENABLE_VIDEO_DOWNLOADS`; the **complete job inventory of `cae-textvideo-dev`** (`oldEnvironmentJobInventory`); every old job's concrete trigger configuration; the Studio origin. Record its sha256.
   2. **Plan.** `plan SUBSCRIPTION windowEndUtc INPUTS.json`, where `INPUTS.json` holds the snapshot digest, the D11 owner IP (one canonical IPv4), the rollback targets (old API, old environment, **every old job**, Studio origin) and the approved **api, worker and probe** digests. Refuses a window end that isn't a real UTC instant at least 3 hours (D74: the 2-hour rollback reserve plus 1 hour of work) and at most 24 hours ahead (D32: the window must end within one day). Write `PLAN.json` and `CLEANUP-PENDING.txt` first.
   3. **Preflight.** `preflight PLAN SNAPSHOT CAPTURE`. The snapshot bytes must match the plan's digest and parse as JSON with concrete values: route flags `"true"` or `"false"`, ingress an object with a boolean `external` and an integer `targetPort` (or null), `publicNetworkAccess` `Enabled` or `Disabled`, a registry SKU and flags; the plan needs approved api, worker and probe digests (R3-04). Capture keys: `groups`, `sharedInventory`, `absentReadback` (an exact-ID GET of each of the 11 outside creates), `watchers`, `jobInventory` (`az containerapp job list` across the subscription, full objects). Checks:
      - the window group and platform group are absent;
      - every protected ID and old job is present, and the jobs in `cae-textvideo-dev` are exactly the plan's old jobs (M3);
      - each data scope reads back 404 with a not-found code, which is recorded and becomes the only code `verify-gone` accepts for it; each grant reads back 404 under the one grant rule.
   4. **Create the empty window group** with tags `release`, `windowEndUtc` and `a18Run`. This is the first mutation.
   5. **Deployment names are pinned** (`plan.deployments`, R3-03/R3-05): in the window group `a18-network-<run>`, `a18-api-<run>`, `a18-worker-<run>` and `a18-probe-<run>`; in `rg-textvideo-dev` `a18-roles-<run>` (for example `az deployment group create -g rg-textvideo-r4-window --name a18-network-<run> --mode Incremental …`). Nothing else is deployed into the window group. Every preview and apply records its request `{deploymentId, mode: Incremental, templateSha256, parametersSha256}`; the teardown's ownership and "never created" proofs read these exact names.
1. **Network preview (read-only).** `check-whatif-network PLAN WHATIF TEMPLATE PARAMS` passes only if:
   - every row is a `Create`, with no duplicates, of exactly the 28 planned IDs;
   - every created resource carries this run's tags;
   - each endpoint previews its pinned target and its own subresource, `snet-pe`, its fixed NIC name, and no manual connection;
   - each link previews this VNet without auto-registration;
   - each zone group previews its own zone only;
   - the VNet previews its address space and both subnets (prefix, Container Apps delegation, NAT, NSG, endpoint network policies);
   - both NSGs preview exactly the planned rules (the owner's /32 on 443, the platform exceptions, explicit denies);
   - the environment previews `snet-cae`, external, with the planned platform group, **only** the Consumption workload profile, and logs to **the planned workspace**: the what-if capture adds `logAnalytics` (the exact-ID GET of `log-textvideo-dev`), and the previewed `customerId` must equal its `customerId` (R3-06, R4-07). `verify-network` checks the same on read-back with capture key `logAnalytics`;
   - every regional resource previews `eastus` (DNS zones and links `global`); the NAT gateway is Standard with exactly the planned static Standard IP;
   - the what-if `request` is the pinned network deployment, `Incremental`, with these exact template and parameter digests.

   The PASS records the template and parameter digests and the request. Scott approves that output.
2. **ACR to Premium.** Read back.
3. **Network apply** with the approved bytes, then **`verify-network PLAN WHATIF_RECEIPT TEMPLATE PARAMS CAPTURE`** (H1: **zero grants expected**). Capture keys:
   - `windowGroup` (ARM GET);
   - `identities`: exact-ID GETs of both window identities. **Principal and client IDs come only from these**, never from deployment outputs;
   - `groupResources`;
   - `children`: `parents` (a read-back of the VNet, the five zones and the five endpoints) and the child lists **keyed by parent**: `subnets`, `links`, `recordSets`, `zoneGroups`;
   - `vnet`, `nsgs`, `environment`, `endpoints`, `nics`, `connections` (listed per target, all three targets);
   - `grantReadback`: an exact-ID GET of all 8 planned grants, each 404 under the grant rule;
   - `principalInventory`: both lists **empty**;
   - `applyRequest`: the apply's deployment ID, mode and digests, which must equal the preview's request.

   The PASS **persists the principals and client IDs** (M5). The runner stores it as the first principal record.
4. **Roles preview, only now that the identities exist.** `check-whatif-roles PLAN NETWORK_RECEIPT WHATIF TEMPLATE PARAMS` consumes the network PASS:
   - every grant previews the persisted principal ID, `ServicePrincipal`, its role, no condition, and this run in its description;
   - the container previews `publicAccess: None`; the container and queue carry this run's metadata;
   - any scope a row returns equals the planned scope, and the `request` is the pinned roles deployment, `Incremental`, with these exact digests (R3-06).

   Scott approves it.
5. **Roles apply** with the approved bytes, then **`verify-roles PLAN NETWORK_RECEIPT ROLES_WHATIF_RECEIPT TEMPLATE PARAMS CAPTURE`**. Capture keys:
   - `identities` (unchanged principals and client IDs);
   - `grants` (8 exact-ID GETs: principal, role, scope, no condition, run marker);
   - `dataScopes` (exact-ID read-backs: container private with run metadata, queue with run metadata, table named);
   - `effective` (each principal's full list equals its four planned grants);
   - `applyRequest` (equal to the preview's request).
6. **Apps** from the approved digests (A25 window profile, `a18RunId` = the plan's run ID; the probe job from Lane 1's runner), then **`verify-full PLAN ROLES_RECEIPT CAPTURE`**. Capture keys: `observedAtUtc`, everything `verify-network` reads except `grantReadback` and `principalInventory`, plus `grants`, `effective`, `dataScopes`, `apps`, `apiRevision` (the active revision) and `probeJob`. It checks (H4), for the API, the worker and the probe job:
   - identity type `UserAssigned` only, exactly the window identity (both window identities for the probe), `AZURE_CLIENT_ID` equal to that identity's client ID (API and worker);
   - registry pull by a window identity only, and **no secrets and no `secretRef`**;
   - no init containers, volumes or volume mounts; exactly one container running the approved process (the image entrypoint for the API and the probe; `python synthetic_worker_cli.py --once` for the worker);
   - provisioned, in `cae-textvideo-priv`, the approved digest, the window data scopes, paid switches off, provider disabled; jobs manual, one execution at a time, no retries, no leftover schedule or event trigger.

   For the API it also checks:
   - single-revision mode, the latest revision ready, and the active revision running exactly the app's container (image, process and env) with all traffic;
   - external HTTPS-only ingress on 8000, no additional port, whose **only** rule allows the owner's /32 (D11, app level);
   - CORS for the one Studio origin without credentials;
   - the Entra settings (`REQUIRE_JOB_API_AUTH`, issuer, JWKS, audience; unauthenticated dev off);
   - transport `auto`; CORS methods exactly `GET, POST, PUT`, headers exactly `Authorization, Content-Type`, max age 600; scale 0 to 1 replica (no always-on spend). Jobs time out at 1,200 seconds (R3-07).

   The A25 template refuses (deploys nothing) a window profile whose tenant or API client differs from the pinned platform values, or whose `windowEndUtc` is not shaped `YYYY-MM-DDTHH:MM:SSZ` (R3-07).

   The worker is manual with no retries.
7. **Seed the owner, point Studio at the window API, then `verify-smoke PLAN FULL_RECEIPT SMOKE`, before the old route closes (H3, Q3).** One probe execution first seeds Scott's owner membership in the window table (the journey needs it). Smoke rows, each with the window API host, a canonical IPv4 source address, status and a time later than the `verify-full` read-back:
   - from the owner IP: `/health` 200; an anonymous project route 401; a signed-in owner read 200;
   - the Studio journey: create a job, see it complete, download its video (sha256 and size recorded);
   - from another address: 403 (off-IP denial).

   The Studio switch is journaled (`studio-switch` intent, then done with `{from, to}`), so recovery knows where Studio may point even if the runner stops before it saves the smoke PASS (R3-01). The journey rows are one project's job, created, then completed, then downloaded, in that time order (R3-08). The runner journals `smoke` done with the PASS receipt's `canonical_sha`.
8. **Close and drain the old path:** old API ingress off; old job triggers manual; no running execution. Settlement (A20.5) and A12 must not be in a window: the runner refuses while any B7 receipt or lock exists. Evidence check 1 must pass before this step.
9. **Public access off** (each its own approval):
   ```
   az storage account update -g rg-textvideo-dev -n sttextvideo1794671698 --public-network-access Disabled
   az keyvault update -g rg-textvideo-dev -n kv-textvideo-1794671698 --public-network-access Disabled
   az acr update -g rg-textvideo-dev -n acrtextvideo1794671698 --public-network-enabled false --allow-trusted-services false --anonymous-pull-enabled false
   ```
   Then **`verify-public-off PLAN SMOKE_RECEIPT SNAPSHOT CAPTURE`** (the configuration read-back the outside pairs are timed against, M2). It refuses unless every smoke row is older than this read-back, and unless the journal's `smoke` done entry names this smoke receipt and comes **before** the first `old-close` intent (R3-08); public-off must be journaled done with nothing in flight and this read-back must be later. Capture keys: `observedAtUtc`, `journal`, `readback` (raw ARM bodies, projected by the checker, R3-10) (class D off, class E unchanged, registry Premium, old API ingress closed and route flags unchanged, old jobs manual) and `executions` (no running old execution). A Premium registry may report its untouched open rule set as `{defaultAction: Allow, ipRules: []}` where Basic reported null; the checker treats those two as the same (to confirm at the first read-only live step). Then the inside probe and the outside pairs, and **`verify-probe PLAN FULL_RECEIPT SMOKE_RECEIPT PUBLIC_OFF_RECEIPT PROBE OUTSIDE`** (R3-09): `PROBE.execution` is the execution's ARM GET, every inside row falls between its `startTime` and `endTime` and names its `principal` and `scope`; the outside pairs use the pinned command, identity and fixture per dependency (blob, table and registry as the owner; queue and vault anonymous).
10. **Rollback (§8).** The window ends on the verified old path; window one removes only the temporary role grants and keeps everything else for A18.7 (D130).

## 6. Evidence stays recoverable
- **Location:** container `r3-evidence`. Class F; no window grant names it.
- **Manifest:** the R3 clip (sha256 `A9AB75E4…D88F`, 979,963 bytes) and the receipts, listed in `r3-evidence/SHA256SUMS.txt`. The manifest is pinned at sha256 `9143bb2da8911743cbf3aefec3bc6cc7c56317b7268f72555567badd18ff4e3e` (68 files).
- **Surviving reader:** the owner-run `evidence-check` on Scott's PC, signed in as Scott, with Blob Data Reader on `r3-evidence` only. It downloads **every** listed blob in full and compares byte count and sha256 with the manifest. Its receipt carries the plan's `planSha256` (M4).
- **When it runs:**
  1. before step 8;
  2. never during the window;
  3. after teardown.
- **`complete`** clears `CLEANUP-PENDING.txt` only with three PASS receipts for this run:
  - restore at the final stage;
  - `verify-gone`;
  - evidence check 3 (`stage: after-teardown`, 68 of 68 files matching, the pinned manifest digest).
- **Precondition (Q-C, D61):** `preflight` refuses unless `r3-evidence` exists. The 68-file upload is approved in principle and built by Lane 1 as a one-command window; running it needs Scott's click.

## 7. Cost and the window (D29, D32)
| Item | One day |
|---|---|
| NAT gateway (~$0.045/h) | $1.08 |
| Five private endpoints (~$0.01/h each) | $1.20 |
| Static public IP | $0.12 |
| Five private DNS zones (monthly charge, assume billed once) | $2.50 |
| ACR Premium uplift over Basic | $1.50 |
| Container Apps, Log Analytics, data processing | ≤ $0.10 |
| **Estimate (forward day)** | **≤ $6.50** |

- **D32 (Scott, 2026-12-03 ~20:27 MT): the first window is capped at $6.50 all-in, one day; D74 (Scott, 2026-12-04 04:41 MT) raises the cap to $8.00 all-in** to give a slow cleanup room. The estimate uses eastus list prices, to be confirmed at the preview (A18.3). The preview must price the **whole billable interval**, from the group create through the later A18.7 cleanup (D130: every kept resource until then), including billing increments (the DNS zones' monthly charge, hourly NAT/IP/endpoint billing), and stay within $8.00. A preview over the cap stops the window before any apply; the preview itself needs Scott's separate approval.
- **Hard end.** The plan refuses a window that ends more than 24 hours after it is generated. **D74:** forward work stops at `stopNewWorkUtc` (2 hours before `windowEndUtc`) and the runner starts §8 then at the latest, so recovery has a 2-hour reserve. The estimate covers the whole interval from the first mutation (group create) to `verify-gone`, not only the forward stages.

- **D130 (zero-delete window one):** the kept resources keep billing after the window: the five private endpoints, the NAT gateway and its IP, and ACR Premium while its endpoint exists, plus anything idle in the environment. The A18.3 preview must price **window one plus every kept resource until the A18.7 cleanup**, all inside the $8.00 cap. Lane 2's rough reading (not a price; the preview decides) is that the kept set costs a few dollars per day, so A18.7 has to follow within about a day of the window. **If the preview can't fit window one and the kept interval under $8.00, the window doesn't open.**

## 8. Rollback and teardown sequence (exact order; the window ends on the old path)
`plan` records this order. Each step is read back before the next. It is a **receipt chain** (H3): a later stage refuses without the earlier stage's PASS.
Every §8 stage takes `observedAtUtc` and the run journal (§5). Read-backs are raw ARM bodies; the checker projects them itself (R3-10). `verify-restore PLAN SNAPSHOT CAPTURE` capture keys: `stage`, `observedAtUtc`, `journal`, `readback` (raw storage, vault, registry, old API, old jobs, and `studioOrigin`), plus per stage `publicReceipt`, `gateReceipt`, `fullReceipt`, `oldPathProof` (old-path-proven), `oldPathReceipt` (studio-restored), and `studioReceipt`, `teardownReceipt`, `windowGroupReadback` (acr-sku-restored).
1. **Quiesce the departing writer first.**
   - close `ca-textvideo-api-priv` ingress and stop it;
   - set the window worker and probe jobs to manual;
   - drain (no running execution).

   `verify-quiesce PLAN CAPTURE`. Capture keys (the writer read-back): `observedAtUtc`, `journal`, `windowGroupReadback`, `apps` (read-backs of the API, worker and probe; a 404 counts as fenced, and `ResourceGroupNotFound` counts only when the window group reads back absent) and `executions`. Fenced means **converged** (R3-02): the API `provisioningState` `Succeeded`, `runningStatus` `Stopped` and ingress absent; jobs `Succeeded` and manual. **A failed quiesce never blocks step 2.**
2. **Restore public access** on storage, vault and registry from the snapshot, **whatever step 1 did**. Then `verify-restore` (stage `public-restored`): class D/E fields equal the snapshot, except the registry SKU, which stays Premium in window one (D130; restored at A18.7). This shared-network change is independent and always safe to revert.
3. **Gate old intake.** `gate-old-intake PLAN PUBLIC_RESTORED_RECEIPT CAPTURE`. Capture keys: `journal`, `writer` (the `verify-quiesce` shape), `rolesDeployment`, `windowDeployments` (while the window group exists, as in step 6) and `deploymentsObservedAtUtc`. It passes only when (R3-02, R4-01, R4-04):
   - nothing is in flight and **no unknown dispatch is unreconciled**;
   - the window group reads back 200 or 404 `ResourceGroupNotFound` (anything else is unknown);
   - every pinned deployment is terminal, and **every deployment the journal dispatched** is in those reads (a dispatched one that is missing is not settled);
   - the deployment reads are later than the last journal entry, and the converged writer read is later than the deployment reads;
   - the public-restored receipt is later than the last journaled `public-off`/`public-restore`.

   The receipt records the journal sequence and head digest. **Before any reopen dispatch** the runner journals an `old-intake-gate` record naming the receipt's `canonical_sha` (`detail.gateReceiptSha256`), immediately after that head (R4-02). Without a PASS, old intake stays fenced and the runner holds here.
4. **Restore and prove the old route.** After the gate: re-open the old API's ingress from the snapshot and restore every old job's trigger (journaled `old-reopen`), then prove the old path. `verify-restore PLAN SNAPSHOT CAPTURE` (stage `old-path-proven`) needs `publicReceipt`, `gateReceipt` and, when the journal holds a Studio switch, `fullReceipt` (every switch entry must carry the same `{from: snapshot origin, to: https://<verify-full apiFqdn>}`). It refuses unless (R4-02, R4-04):
   - the journal is unchanged up to the gate's head and the next entry is the `old-intake-gate` record naming this gate receipt (a later gate supersedes it);
   - since then there are only `old-reopen` entries, `reconcile` records and one `old-path-proof` record, last, whose `detail.rowsSha256` is the `canonical_sha` of the `oldPathProof` rows (no window mutation, no Studio restore);
   - every reopen since the gate finished `ok`, and no attempt anywhere is unresolved;
   - **already restored (R5-02, D100 Q2):** after a fresh gate the old route may already be fully restored (for example, after a reopen that failed or was reconciled). The runner then sends no redundant write: it reads every old-route target fresh, and if each equals the snapshot it journals an `old-route-verified` record naming the digest of those reads (`detail.readSha256`). old-path-proven accepts a reopen `ok` **or** that record since the gate; either way this stage's own read-back must equal the snapshot and the proof rows must follow it;
   - the **latest** `old-path-proof` record is the last entry and names these rows (an earlier proof after a transient failure is superseded).

   **A partial reopen** (a reopen `failed` or `unknown`) is never resumed on the old gate: the runner reconciles it, **re-fences** the window writer (a new `writer-quiesce`), takes a **fresh gate** on the current journal head, journals it, and then completes only the reopen steps still missing (Scott, D87 Q2). `oldPathProof` rows are structured (`op`, `outcome`, `httpStatus`, `host`, `fixture`, `atUtc`), one each for `health`, `signedInJobRead` (Table) and `ownerBlobRead` (Blob), against the old host, timed after the gate **and after the last successful reopen**, and no later than the proof record. `n/a-route-off` is accepted only when the snapshot shows `ENABLE_VIDEO_DOWNLOADS` off and it is unchanged.

   During the proof Studio still points where the **journal** says (R3-01): no `studio-switch` entry means the old origin; a completed switch means the window API; an open or `unknown` switch allows either.

   **Only then** restore the Studio origin; `verify-restore` (stage `studio-restored`, which needs the `old-path-proven` PASS, a `studio-restore` journaled `ok` after the `old-path-proof` record, and a later `observedAtUtc`; R4-04). Its receipt records the journal head, which teardown binds to. **The rehearsal ends here, on the verified old path (Q1).** Switching back to the private path is a separate, later decision. There is no second shutdown in this window.
5. **Reconcile the window principals** inside `teardown-ready`: each one's full assignment inventory must **equal** its owned planned grants. Any other grant, or an owned grant missing from the inventory, is a HOLD.
6. **`teardown-ready PLAN PREFLIGHT_RECEIPT RESTORE_RECEIPT CAPTURE`** (the restore receipt must be `studio-restored`, and the current journal must be unchanged up to that receipt's head and contain its completed Studio restore; R4-03). Capture keys (no `observedAtUtc`):
   - `journal` (an open intent or an unreconciled unknown dispatch is unknown: HOLD);
   - `windowGroupReadback` and `platformGroupReadback`, each an exact-ID GET wrapped as `{httpStatus, errorCode, body}`, bodies bound by ID and type;
   - `identities`: exact-ID GETs of both window identities;
   - `groupResources`, `nics`, `children` (per parent, as in §5). Links must agree **both ways** between the group listing and each zone's listing (R3-03), and the VNet GET's own `subnets` must equal its subnet listing (R4-03);
   - `outsideReadback`: an exact-ID GET of all 11 outside targets, taken immediately before deletion;
   - `principalInventory`;
   - `rolesDeployment`: the ARM GET of `a18-roles-<run>`, terminal or `DeploymentNotFound`;
   - `windowDeployments` (required while the window group exists): its complete deployment listing, only pinned names, **every one terminal**. A deployment still running is a HOLD (R3-03);
   - optional `principalRecord`: this run's `verify-network`, `verify-roles`, `verify-full` or an earlier `teardown-ready` PASS;
   - optional `networkDeploymentOperations`: the pinned network deployment's complete operation list, read while the window group exists.

   Classification:
   - An identity read that says `ResourceGroupNotFound` counts as absent only when the window group itself reads back absent (M5).
   - An absent identity takes its principal from the persisted record. With no record, it is `never-created` only if the journal has no `group-create` **and the group reads back absent**, or the group has no deployment at all **and the journal has no `network-apply` or `apps-apply`**, or its only deployment is the pinned `a18-network-<run>` (journal without `apps-apply`) in a terminal state whose complete, typed operation rows (operation, target ID and type, no duplicates) never target that identity (R3-05). A lone `DeploymentNotFound`, an incomplete listing or any other deployment is not proof: unknown.
   - An owned grant needs the exact principal, role, scope, no condition and this run in its description (H2).
   - **The run's table is held for Scott (D73).** Azure can't tell a recreated table from the original, so the PASS lists it under `heldForOwner` and never in `deleteInOrder`.
   - **The container and queue are owned only with the full marker** in their metadata (`release`, `a18Run`, `windowEndUtc`, all this run's). One that reads back but lacks or contradicts any part of it is **held for Scott** too, never deleted (Scott, D87 Q3; R4-03); in window one everything proven is kept for A18.7 (D130).
   - The PASS records the journal head; the grant removals and `verify-gone` follow from it (R4-09).
   - **Every group member is reconciled (R5-03, D100 Q3; in window one the group is kept, D130):** each exact NIC read must be a planned NIC that is also in the group listing and references its planned endpoint; each present endpoint's NIC references must be exactly its planned NIC; anything unresolved is held. The PASS lists `groupMembersReconciled`.
   - The PASS persists the identity status, which a restart uses as its `principalRecord` and `verify-gone` uses for the final reconciliation (Q2).
   - Every target is classified as confirmed absent, owned, held or unknown. A partial apply is recoverable: an owned group with only some planned resources is fine.
   - **Any unknown refuses, and nothing is deleted.** Unknown includes an unowned, untagged or misfiled group, an untagged resource at a planned ID, a same-name object without this run's ID, a disagreement between an exact read and the group listing, a 5xx or 403, an unplanned or missing grant, an unproven principal, a deployment still running, or a journaled mutation still in flight.
7. **Remove the temporary role grants** (D130) by exact ID, one at a time, each sent as the request `pre-dispatch` approved (with its fresh ownership read). Each must read back 404 under the one grant-absence rule. A removal that can't be confirmed is held and reported to Scott.
8. **Nothing else is deleted in window one (D130).** The container, queue and table, the five private endpoints, the window group with everything in it (identities, VNet, NAT, environment, apps, DNS zones) and the platform group are **kept** and listed in teardown-ready's `keptForLater`. ACR **stays Premium** while its endpoint exists. Removing them is the later A18.7 step, with its own approval and its own ownership review. `pre-dispatch` refuses `delete-scope`, `delete-endpoint`, `delete-group` and `acr-restore` outright.
9. **`verify-gone PLAN PREFLIGHT_RECEIPT TEARDOWN_RECEIPT CAPTURE`** (window one; capture keys: `observedAtUtc`, `journal`, `groups`, `identities`, `outsideReadback`, `principalInventory`, `connections`, `protectedInventory`, `watchers`):
    - every planned grant reads back absent under the grant rule; the journal is unchanged up to the teardown-ready head, and every delete since it removed a grant the receipt listed;
    - **empty** principal inventories for both window identities (no grant left on them);
    - the kept endpoints' connections are still exactly the planned ones on their targets;
    - every protected resource and old job present;
    - new Network Watchers reported; the PASS repeats `keptForLater`.

    Then evidence check 3, then **`complete PLAN RESTORE_RECEIPT GONE_RECEIPT EVIDENCE_RECEIPT`**, where the restore receipt is the `studio-restored` PASS (D130: no ACR restore in window one). The evidence receipt's `afterReceiptSha256` must equal this `verify-gone` receipt, and the times must be in order: restore, then verify-gone, then evidence (R3-10).

**Rollback proof (D35).** Steps 1–3 are the rollback proof. Retirement (A18.7) stays held until they pass.

## 9. Which checks need live Azure approval
| Check | Gate |
|---|---|
| Template compile, `bicep snapshot` ↔ plan and ↔ what-if checker equality, checker tests, NSG rules | Offline (this branch) |
| Snapshot, preflight, effective inventory, read-backs | Read-only live |
| Creating the empty window group | Azure change (first mutation) |
| Network and roles previews | Read-only live, each approved on its PASS digests |
| ACR SKU up / back | Azure change, one approval each |
| Network apply, apps apply | Azure apply |
| Roles apply, and their exact-ID removal | Role change |
| Smoke, probe and outside pairs | Live test |
| Studio origin switch and restore | Owner configuration (reversible) |
| Old ingress and triggers off / on | Azure change (reversible) |
| Public access off / on | Azure change (reversible) |
| Grant, data-scope and group deletion | Deletion |
| Evidence checks 1 and 3 | Read-only live |
| Retirement (A18.7) | Deletion, after the rollback proof |

## 10. Single-writer boundaries
- **In this branch (Lane 2):** the A18 templates, the check tool, this runbook, and since round 3 the **A25 app templates** (`backend-app.bicep` window profile, `synthetic-worker-job.bicep`), merged from `claude/r4-a25-delivery`. Both branches have one writer: Lane 2. **Dockerfile (L-26):** this branch's `backend/Dockerfile` still has only `COPY render_request.py`; the A23 line `COPY render_request.py duration_policy.py paid_admission.py` comes from the A21–A23 line (merged to `main` at `65200e0`) and is present on `claude/r4-integration`. Images for a window are built only from the integration line, after checking its Dockerfile carries that line; never from this branch alone.
- **The A18 window runner is the R4-08 hard start gate.** It belongs with the owner scripts on `claude/r4-b7-owner-scripts` (writer: Lane 1; see `claude/release-4-board.md`; D65). It must:
  - reuse the B7 window lock, so A18 and B7 windows never overlap;
  - write the plan before any mutation;
  - use try/finally with `CLEANUP-PENDING.txt` and a recovery mode. Recovery needs (L-26): `PLAN.json`, the snapshot bytes, the preflight receipt, the run journal, every PASS receipt saved so far (for the principal record), and the pinned deployment names (`a18-network|api|worker|probe-<run>` in the window group, `a18-roles-<run>` in `rg-textvideo-dev`);
  - enforce the deadline and keep the full-hash log headers;
  - keep the validated receipt chain and pass nested receipts with their `planSha256`;
  - host the probe job, the smoke script and the evidence-check script (whose receipt carries `planSha256`);
  - write the hash-chained run journal (intent before every mutation, done after its read-back) and follow the partial-state recovery in §8 (hold with old intake fenced until `gate-old-intake` passes);
  - stop forward work at `stopNewWorkUtc` (D74).
- **Integration** (`claude/r4-integration`, Lane 2): `backend/tests/test_r4_integrated_paid_off.py` asserted that `roles-private.bicep` contains `param videoContainerName string = 'videos'`. That parameter no longer exists. On the integration line the assertion becomes "no window grant on `videos`, `VideoJobs`, `oneclip-pilot` or `r3-evidence`".

## 11. Finding → fix (verdict edf79a4, round 3)
| Finding | Fix |
|---|---|
| **H1: the first post-network stage cannot pass** | `verify-post` is split into `verify-network` (zero grants expected: all 8 read back 404, both inventories empty), `verify-roles` (grants, read-back scopes, effective inventory; consumes the network PASS) and `verify-full` (apps). `check-whatif-roles` consumes the network PASS; its principals come from the exact identity GETs. One test walks the real sequence from zero grants, in functions and over the CLI (Q1) |
| **H2: teardown can authorize deletion with contradictory ownership** | An owned grant needs the exact principal (identity GET or persisted record), role, scope, no condition and the run marker. Each principal's inventory must **equal** its owned grants. Group bodies (window and platform) are bound by ID and type. Children are read per parent: a present parent without its complete listing is unknown. Exact identity reads and parents must agree with the group listing. The table needs an exact-ID create record |
| **H3: rollback failure can strand the old route** | A receipt chain: `public-restored` needs nothing (always safe); `old-path-proven` needs `verify-quiesce` + `public-restored` and proves the old route while Studio still points where it did; `studio-restored` needs that proof; `teardown-ready` needs `studio-restored`. `verify-smoke` proves the private Studio/API journey and off-IP denial before the old route closes. Q2 (a) and (b) are tested |
| **H4: full-app PASS does not enforce D11 or the runtime identity** | `verify-full` checks identity type, exact identity, `AZURE_CLIENT_ID` against the identity's client ID, registry pull identity, no secrets or `secretRef`, provisioning, the active revision, allow-only owner /32 app ingress, HTTPS only, CORS and the Entra settings. A25's window profile deploys only that app or nothing. The subnet NSG is treated as a subnet control |
| M1: material preview settings unchecked | Zone-group target, endpoint subnet, NIC name and connection mode, subnets, both NSGs' rules, environment placement; roles preview: `publicAccess: None`, `ServicePrincipal`, metadata. The apply bytes must equal the previewed bytes. The scopes are read back after the roles apply. The evaluated network template passes the what-if checker (IaC test). The endpoint and environment take their subnet by deterministic `resourceId`, so the real what-if shows the ID |
| M2: probe PASS overstates what was observed | Authenticated baselines must be 2xx; rows unique; outside pairs keyed by dependency, command, identity and fixture, timed on each side of the `verify-public-off` read-back; inside rows bound to one succeeded probe execution started after it; a measured connection to each ACR host |
| M3: restore accepts missing or unproven state | The old job set equals a complete inventory of `cae-textvideo-dev` (snapshot and preflight); triggers must be concrete; read-backs must have exactly the snapshotted keys; `n/a-route-off` only when the snapshotted route flag is off and unchanged |
| M4: receipt plan binding optional | Every consumed receipt, positional or nested, must carry the plan's exact `planSha256`; missing and mismatched digests are tested, including a nested `principalRecord` and the evidence receipt |
| M5: identity absence handling | `ResourceGroupNotFound` is absent only when the group reads back absent; principals are persisted by `verify-network` and `teardown-ready`; "never created" needs the network deployment's complete operation list, otherwise unknown |
| M6: exact-ID inputs don't bind bodies | Every ARM body is bound to its exact expected ID and type (identities, groups, endpoints, NICs, children, grants, scopes, apps, revisions, executions, connections, operations); duplicate list entries refuse before mapping |
| L1 (L-06, Fix): grant-absence contract disagrees | One grant-absence rule (`GRANT_GONE`) in preflight, teardown-ready, verify-gone and this runbook |

### Round 4 (verdict on edf7fd9, review 3)
| Finding | Fix |
|---|---|
| **R3-01: a failed first smoke strands Studio** | The Studio switch is journaled intent → done with `{from, to}`. Recovery derives where Studio may point from the journal, not from the newest forward receipt; an open or `unknown` switch allows either origin. Tested with the switch never made, intent only, and done with a failed smoke |
| **R3-02: the writer fence can give a false PASS** | Fenced means converged (`Succeeded`, `Stopped`, ingress absent; jobs `Succeeded` and manual). New `gate-old-intake` needs a fresh fence later than every journaled mutation with none in flight; `old-path-proven` is bound to the gate's journal head and refuses any window mutation after it |
| **R3-03: teardown on contradictory or historical evidence** | Links must agree both ways; every deployment (window listing and `a18-roles-<run>`) must be terminal; an open journal intent holds; the run's table is held for Scott (D73) |
| R3-04: preflight snapshot | `preflight PLAN SNAPSHOT CAPTURE` validates the snapshot bytes and concrete values, and requires the probe digest |
| R3-05: unstarted path and operation rows | "Never created" accepts a journal without `group-create`; operation rows must be typed and unique; a gone group's deployment history proves nothing |
| R3-06: preview pins and provenance | Region, Consumption-only profile, log destination, NAT IP and SKU, roles scope; the what-if and apply `request` (pinned deployment, Incremental, digests) |
| R3-07: app profile and template pins | Transport, CORS methods/headers/max age, scale 0–1, job timeout; the A25 template pins tenant, API client and the end-time shape |
| R3-08: ordered smoke before cutover | Create < complete < download for one project; the journaled smoke PASS comes before the first `old-close` intent |
| R3-09: probe binding | Execution ARM GET bounds the rows; each inside row names its principal and scope; outside pairs pinned per dependency |
| R3-10: restore source and final order | Raw ARM read-backs projected by the checker; per-stage `observedAtUtc`; `complete` checks `afterReceiptSha256` and time order |
| R3-11: cleanup allowance | D74: `stopNewWorkUtc` = end − 2 h, a 3-hour minimum window, forward stages refuse after the stop time |
| L-16 / R3-12 (Low, Fix by Scott 04:36 MT) | Every JSON input is parsed with duplicate keys refused (`strict_json`), including the snapshot |
| L-17 / R3-13 (Low, Fix) | The window profile no longer sets `AZURE_JOBS_QUEUE`; `verify-full` refuses it in any window workload |
| L-19 / R3-14 (Low, Fix) | Stages are named by receipt (`verify-public-off`), not step numbers; outside "before" rows must follow the `verify-full` read-back |
| L-26 / R3-14 (Low, Fix) | Pinned deployment names listed; recovery artifacts listed; the Dockerfile claim corrected (§10) |
| Fresh pre-review of `e778d38` (Highs/Mediums fixed) | The gate needs every pinned deployment terminal in ARM; the journal is serial (one mutation in flight) and only mutations have intents; the Studio switch is bound to the `verify-full` API FQDN with matching intent/done; "never created" must agree with the journal |
| Decision IDs | This runbook cites the Tracker's IDs: D73 (recovery contract first; held table) and D74 (2-hour reserve; $8.00 cap) |

### Round 5 (verdict on 440c166, review 4; owner answers D87)
| Finding | Fix |
|---|---|
| **R4-01: the gate passed without proving the writer fenced** | Journal intents name their exact target; `unknown` carries the read digest and stays unresolved until a `reconcile`; the gate refuses unknown group state, any unresolved or missing dispatched deployment, and reads out of order |
| **R4-02: old intake not reliably gated or restartable** | The gate is journaled (naming its receipt) right after its head, before any reopen; old-path-proven binds to that record and refuses a superseded gate; a partial reopen → re-fence and a fresh gate (D87 Q2) |
| **R4-03: teardown on incompatible evidence** | The studio-restored receipt must be in the current journal; the VNet GET and subnet listing must agree; container/queue need the full ownership marker, otherwise they are held for Scott (D87 Q3) |
| R4-04: stale restore evidence | The gate's public receipt follows the last shared-network change; old-path rows follow the last successful reopen; the proof and Studio restore are bound to their journal records |
| R4-05: unusable recovery baseline | Real cron grammar and ranges; integer port 1–65535 (not boolean); concrete storage/vault/registry rule sets and bypass |
| R4-06: contradictory journal → never-created | "No group-create" counts only with the group absent and no apply in the journal |
| R4-07: logging and placement | Preview and read-back bound to the exact `log-textvideo-dev` workspace (`customerId`); every workload in eastus on the Consumption profile |
| R4-08: failed or premature smoke record | Records are `ok` only; the smoke record must follow smoke's end and precede the first close intent |
| R4-09: cleanup lineage | Teardown-ready records its journal head; the ACR downgrade needs the group delete and ACR restore after it and no endpoint connections; keep decisions must follow it and match the read-back type |
| R4-10: stop time as a dispatch gate | The journal refuses forward intents at or after `stopNewWorkUtc`; read-backs exactly at it are refused too |
| R4-11 (Low) | Deferred by Scott (07:45 MT; queue L-35) |

### Round 6 (verdict on 66e1582, review 5; owner answers D100, D101)
| Finding | Fix |
|---|---|
| **R5-01: a later success hid an unresolved attempt** | Per-attempt journal: unique `attemptId` per dispatch (sent as the client request ID), optional `operationId`; unresolved tracking and `reconcile` bound to the attempt (terminal needs its `operationId`); the gate's public receipt must follow the last shared-network attempt's settlement |
| **R5-02: an already-restored old route stranded Studio** | First-class `old-route-verified` record after a fresh gate, from fresh read-only reads; old-path-proven accepts it instead of a redundant reopen |
| **R5-03: a NIC read contradicted the group listing** | Exact NIC reads, the group listing and endpoint NIC references reconciled both ways before any group delete; the receipt lists the reconciled members |
| L-44 / R5-09 (Low, Fix by D101) | The checker refuses at ingress the shapes the frozen schema refuses |
| R5-07 (Medium, partly) | verify-gone refuses while any attempt is unresolved |
| R5-04, R5-05, R5-06, R5-08 (Medium) | Not fixed this round: accepted as residuals under D93 if this round has no High |
| Pre-review H-1: a reopen before any gate | `_journal` refuses an `old-reopen` intent unless the newest `old-intake-gate` record has only old-reopen, reconcile and old-route-verified entries after it |
| Pre-review H-2: forward work after the rollback began | `_journal` refuses every forward mutation after the first `writer-quiesce` intent; studio-restored refuses any entry but studio-restore/reconcile after the old-path proof, anything in flight, or any unresolved attempt |
| Pre-review M-1 / M-2 | A terminal reconcile must carry the attempt's own `operationId` when its done named one; the gate holds when a deployment reconciled not-sent (and dispatched by no other attempt) exists in ARM |
| Pre-review L-1 / L-2 (Low) | Queued (D62): bind `old-route-verified.readSha256` to a captured read; require each endpoint-referenced NIC in the listing and NIC reads |

### Round 7 (verdict on beaf43e, review 6; Scott answered ChatGPT's Q1–Q3 yes in the Lane 2 chat after 11:53 MT)
| Finding | Fix |
|---|---|
| **R6-01: an accepted operation cleared as not-sent; a borrowed operation ID** | `not-sent` only for an unknown done marked `sendState: unsent` with no `operationId`; a terminal reconcile names the done's own `operationId` or a recovered one with `activityLogSha256`; an `operationId` belongs to one attempt |
| **R6-02: a gate without closing the forward phase** | One-way `rollback-start` record before any rollback mutation or gate; forward intents refused after it; the gate requires it (Q2) |
| **R6-03: an endpoint NIC the checker never saw** | Each endpoint-referenced NIC must be in the exact NIC reads and the group listing, else HOLD; the PASS lists the full `deletionSet` (Q3) |
| R6-04 (Medium): gate record before the gate's observation | old-path-proven refuses a gate record earlier than `gateAtUtc` |
| ChatGPT Q1 | New `pre-dispatch` stage the runner calls before every send |
| Pre-review H-1: an unknown Studio switch/restore or owner seed could never be reconciled (gate stranded) | New disposition `observed` for those kinds only: a fresh read after the attempt and its observed state |
| Pre-review M-1: tests assumed `unsent` | The test helper no longer defaults it; the crash transcript says `sent`; §5 requires a durable write-started marker before `unsent` is claimed |
| Pre-review L-1, L-2 (Low) | Queued: take the raw group listing body and refuse `nextLink`; note in the receipt that sub-resources go with their parents |
| R6-05 (Low) | Queued (D62) |
| R5-04..R5-08 (Medium) | Unchanged: accepted residuals under D93 if this round has no High |

**teardown-ready capture key `listingPages` (round 8):** `{"groupResources": [pages], "subnets": {parentId: [pages]}, "links": {...}, "recordSets": {...}, "zoneGroups": {...}}`, each page `{requestUrl, count, nextLink?}` in the order read.

### Round 8 (verdict on 38c1901, review 7; D107: Q1–Q3 yes; D109: R6-05 and R7-06 deferred to Release 5)
| Finding | Fix |
|---|---|
| **R7-01: pre-dispatch passed a delete of a held table and of the shared group** | Delete intents consume the current teardown-ready receipt (target in `deleteInOrder`, not held, journal unchanged since); protected targets refused |
| **R7-02: pre-dispatch passed a reopen before the gate observation or on a stale gate** | Reopen intents consume the current gate receipt (record after head and observation, only reopen work since, intent after `gateAtUtc`) |
| **R7-03: a truncated group listing** | teardown-ready requires `listingPages`: a complete page chain (each `nextLink` is the next page's `requestUrl`, none on the last) for the group listing and every child listing, else HOLD; the PASS lists `deletionSet` (members plus verified children) and `cascadingMembers` |
| **R7-04: `observed` could settle a probe launch** | New forward attempt kind `job-start`, settled only by its exact terminal execution |
| R7-05 (Medium): recovered-operation evidence was a bare digest | The reconcile carries the matching terminal activity-log event; the digest must be its canonical digest |
| R5-04..R5-08 (Medium) | Unchanged: accepted residuals under D93 if this round has no High (R5-08's launch lockout is now covered by `job-start`) |
| Pre-review H-1: the page chain wasn't tied to its listing | Page 1 must be the exact unfiltered ARM list URL (`{group}/resources`; children: `{parent}/subnets`, `/virtualNetworkLinks`, `/ALL`, `/privateDnsZoneGroups`; no `$filter`/`$top`), and the pages' `count`s must add up to the items captured. A group that reads 404 has no pages to record (its listing must be empty) |
| Pre-review M-1 / M-2 / M-4 | verify-gone refuses a journaled delete the teardown receipt didn't authorize (or that is held or protected); an `executionId` belongs to one launch; pre-dispatch refuses a delete while any attempt is unresolved, or a second delete of a target already deleted |
| Pre-review M-3 (Medium, not fixed) | `verify-probe` doesn't yet bind its execution to a journaled `job-start`; residual under D93 (overlaps R5-08) |
| Second pre-review: a rejected launch could never settle (gate stranded) | An unknown `job-start` also settles `terminal` on ARM's own rejection of that attempt: the matching activity-log event (`clientRequestId` = attemptId, status Failed or Canceled) and no `executionId`. A Succeeded event still needs the exact terminal execution. Page 1 of a chain may not carry `$skiptoken` |
| Pre-review L-1..L-3 (Low) | Queued: delete kind vs target and order; a reopen retry under the same gate refused at pre-dispatch; `listingPages` in §8's capture list (done below) |

### Round 9 (verdict on 2cc5c55, review 8; Scott answered ChatGPT's round-8 Q1–Q3 yes in the Lane 2 chat, 13:28–13:30 MT)
| Finding | Fix |
|---|---|
| **R8-01: a stale receipt authorized deleting a replacement; a repeat delete after a reconciled success** | A delete's pre-dispatch also needs `targetRead {observedAtUtc, readback}`: a read of that exact target after the journal head and not after the intent, classified **owned** by teardown-ready's own rules (grants by principal, container/queue by the full run marker, the group by its tags). A second delete of a target is refused unless every earlier attempt on it provably failed (Q1) |
| **R8-02: a valid gate authorized reopening the window API** | A reopen may target only the old API or an old job from the plan's snapshot (pre-dispatch, the journal's later proof, old-path-proven); after a failed or unresolved reopen under a gate, another needs a re-fence and a new gate |
| **R8-03: percent-encoded `$filter`/`$skiptoken`** | Page 1's URL is parsed and decoded; the only query parameter allowed is `api-version`; each page lists the exact `ids` it returned, and the captured inventory must equal their union, no duplicates |
| **R8-04: a known execution discarded** | Once a launch's done records an `executionId`, only a terminal reconcile naming that exact execution settles it; the rejection route applies only when no execution was ever recorded (Q2) |
| ChatGPT's answer to our question | Reopen and delete intents carry `authorizationSha256` (the digest of the receipt that authorized them), checked at pre-dispatch; old-path-proven checks every reopen since the gate carries the gate's digest |
| Q3 | `test_transcript_round8_reproductions_are_refused_end_to_end` replays all four reproductions through pre-dispatch and the final stages |
| Pre-review H-1: a failed delete with a known operation could never be retried | A terminal reconcile records `operationStatus` (Succeeded, Failed or Canceled); a retry is allowed only when every earlier attempt provably failed |
| Pre-review M-1: the group delete's fresh read checked tags only | `targetRead` for `delete-group` also carries `listingPages`: a fresh, complete, URL-bound page chain of the group whose every member is in the receipt's `deletionSet` |
| Pre-review M-2 / M-3 | An activity-log event on a reconcile must be this attempt's, for the named operation, with the recorded status; no further reopen under a gate once a reopen there didn't end `ok` |

### Round 10 (D126 scope cut; verdict on e4c72b2)
**Window one never deletes the window group, automated or manual.** Cleanup is per resource: the owned grants, the owned container and queue, and the five private endpoints (needed before the ACR SKU restore). Each is re-proven at dispatch. The window group, its identities, the platform group and everything else in them are kept and listed in teardown-ready's `keptForLater`, for a later reviewed step. Rollback and cleanup are **operator-assisted** (owner clicks from the checklist), with this checker as the gate before and the proof after.

| Finding | Fix |
|---|---|
| R9-01 (per-resource ownership) | Grants: the exact description marker `R4 A18 run <runId> <key>`, and the **current** principal read fresh (`targetRead.principalRead`). Endpoints: an exact read referencing only the planned NIC, plus a fresh, complete, URL-bound page chain of its zone-group children, which must be exactly its planned zone group. `delete-group` is refused outright |
| R9-04 drain gate | Launch and execution tracked separately. An unknown `job-start` settles only as `execution-terminal` (the exact execution GET `{id, status, endTime}`, digested into `readSha256`; end after the launch; one execution per launch), `rejected` (ARM's Failed event for this attempt's client request ID on the probe job's `start/action`, no execution recorded) or `not-sent`. A `failed` launch done needs that rejection proof or `sendState: unsent`, and no execution. The gate reads **every** launched execution by exact ID (`executionReads`): terminal, with an end time. `Degraded` is not terminal. `verify-probe` requires its execution to come from a journaled launch |
| R9-03 completeness (executions, deployments) | `writer.executionPages`: each window job's execution listing as a complete, URL-bound page chain matching the captured items. `windowDeploymentsRequestUrl`: the exact unfiltered deployments list URL (only `api-version`); the response has no `nextLink` |
| R9-02 exact restore | Studio restore pre-dispatch needs the current old-path-proven receipt (only Studio-restore attempts and reconciles since, none unresolved) and the snapshot's origin as payload. A partial restore recovers by retrying under that proof, or by an `observed: applied` reconcile. An `old-reopen` intent carries `payloadSha256` of the snapshot's exact old-route configuration, checked against the plan's snapshot |
| Mediums | Activity-log events name the target `resourceId` (a failed-delete retry needs attempt- and target-bound evidence plus the fresh read). `deleteInOrder` has no prerequisites among per-resource deletes; the ACR restore needs the registry endpoint read gone |
| Round-9 Low | Release 5 list (D122) |
| Pre-review (fresh agent on 8d3d676) | H1: the old-path-proven receipt now carries its journal head, so a Studio restore can be authorized. H2/M1: an `execution-terminal` read must have started at or after the launch intent and ended (not "ended after the done"), so a crash-late done still settles. M3: an endpoint's zone-group listing must be exactly its planned zone group (an empty listing is not owned). The gate's execution reads must be 200. **Residual Medium:** `verify-probe`'s launch journal is not bound to the run journal's head |

### Round 11 (D130: zero-delete window one; drain gate and exact restore; verdict on f9e782d)
| Finding (round 10) | Fix |
|---|---|
| Ownership Highs (2) | Out of scope: window one deletes no resource (D130). Only the temporary grants are removed (exact ID, fresh ownership and current principal, 404 read-back); `delete-scope`, `delete-endpoint`, `delete-group` and `acr-restore` are refused |
| Drain: contradictory launch evidence | Gate execution reads need intent ≤ start ≤ end ≤ gate observation; an `execution-terminal` reconcile needs intent ≤ start ≤ end ≤ the reconcile; a `failed` launch marked unsent with an operation ID is refused; a rejection needs the exact `Microsoft.App/jobs/start/action` operation name and the done's own operation ID. **Correlation:** every probe execution in the complete listing that started at or after the run's first launch must be claimed by a journaled launch |
| Drain: inventory can miss a writer | Page chains refuse a repeated page or a continuation from another collection; execution page chains must cover exactly the jobs that exist; each dispatched deployment's terminal row must be timestamped after its latest dispatch |
| Drain: strand on an unlistable record | An execution already proven terminal by an `execution-terminal` reconcile may read 404 once it's no longer listed; a deployment apply rejected before creation (`failed` with `sendState: unsent`, or a 4xx `rejection {httpStatus, errorCode}`) doesn't count as dispatched |
| Restore: request not bound | `rollback-request PLAN SNAPSHOT {kind, target}` builds the exact request; `pre-dispatch` requires the intent's `request` to equal it (reopen and Studio). The Studio restore targets `studio-origin` only |
| Restore: stopped old API | Read-back projections carry `oldRuntime`; old-path-proven and studio-restored need the old API `Running` and `Succeeded` and the old jobs `Succeeded`; the Studio pre-dispatch needs a fresh `oldApiRead` between the proof and the switch showing it running |
| Restore: same-tick and BOM | The Studio dispatch must be strictly later than the old-path proof (the same rule studio-restored applies); pre-dispatch loads the snapshot with the same byte-level loader as preflight (UTF-8 with or without a BOM, the digest over the exact bytes) |
| Runbook Medium | §8 is one checklist with no resource-delete step: remove grants, keep everything else (`keptForLater`), verify-gone, complete with the `studio-restored` receipt. §4/§5/§7 rewritten to match (no group delete, no ACR downgrade in window one) |
| Pre-review (fresh agent on 8e54d24) | H1: an unsent or pre-send-rejected retry no longer counts as a deployment's latest dispatch (it stranded the gate). H2: verify-gone expects exactly the endpoints teardown-ready kept (none when the group was never created). M1: the probe job's execution listing is looked up case-insensitively and must exist while the job does. M2: the runbook delete wording above |
| Medium: checklist | §8 is one checklist with no resource-delete step |
| Q3 | `test_transcript_round11_strand_cases` |

## 12. Open items
- **Q-C / D61.** Upload the 68 evidence files to `r3-evidence` (Lane 1's one-command window; Scott's click). `preflight` requires the container to exist.
- **A18.3 preview.** Confirm prices against the D32 cap.
- **R4-08 runner (Lane 1, D65).** Must write the run journal (§5) and follow the recovery contract in `claude/release-4-lane-network.md` (D73).
- **D73.** Scott decides keep or delete for the run's table after `teardown-ready`.

Sources: [Storage 403 troubleshooting](https://learn.microsoft.com/troubleshoot/azure/azure-storage/blobs/authentication/storage-troubleshoot-403-errors), [Key Vault private link diagnostics](https://learn.microsoft.com/azure/key-vault/general/private-link-diagnostics), [ACR "client with IP is not allowed access"](https://learn.microsoft.com/troubleshoot/azure/azure-container-registry/client-ip-address-not-allowed-access), [Container Apps networking](https://learn.microsoft.com/azure/container-apps/networking), [Container Apps IP restrictions](https://learn.microsoft.com/azure/container-apps/ip-restrictions).
