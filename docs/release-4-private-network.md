# Release 4 · A18: private Blob + VNet for the Studio/API/worker path (rebuild, round 2)

Status: **OFFLINE DESIGN, TEMPLATES AND CHECK TOOL ONLY.** Nothing here has been deployed. Every live step is its own approval, and no window opens until the A18 window runner (§10) is written and reviewed.

- **Decisions it rests on:**
  - D10: ACR Premium with a private endpoint, only in test windows.
  - D11: IP-restricted API ingress with Entra sign-in.
  - D29: test windows.
  - D35: rollback proven in the first window, before any retirement.
  - D44: every window resource in its own resource group.
  - D-speed-1: one runner per window.
  - **Scott, 2026-12-03 evening** (`release-4-decisions-2026-12-03-a18-rebuild.md`):
    - Q1: the rollback rehearsal **ends on the verified old path**;
    - Q2: Queue and Key Vault prove **reachability only**;
    - Q3: **disposable window data scopes**.
- **Round 2 answers** ChatGPT verdict `78da5c6` (2 Highs, 11 others). §11 maps each finding to its fix.

## 1. Facts that shape the design
- **The current environment can't be converted.** A Container Apps environment's network type is fixed at creation, and NAT egress needs a workload-profiles environment. So the private path is a **new** environment, `cae-textvideo-priv`, in a new VNet. `cae-textvideo-dev` changes only through the reversible ingress and trigger steps in §5.
- **One run, one receipt.** `plan` generates a **run ID** (12 hex characters) before anything changes. It goes on:
  - the window group;
  - every created resource, as the `a18Run` tag;
  - every grant's description;
  - the names (and, where supported, the metadata) of the disposable data scopes.

  Teardown deletes only what carries this run's ID. It classifies every target as **confirmed absent**, **owned**, or **unknown**. Any unknown is a HOLD that deletes nothing.
- **The window has its own resource group (D44).** Everything the window creates is in `rg-textvideo-r4-window`, which must not exist when the window opens. Nothing in `rg-textvideo-dev` is created, re-tagged or deleted by the network template.
- **Window identities, not the live ones.** The window API and worker run as two new identities in the window group: `id-textvideo-api-win` and `id-textvideo-synthetic-worker`. The old API identity `id-textvideo-api-dev` (used by the rollback target) gets nothing new.
- **Disposable data scopes (Q3).** The window never writes to `videos` or `VideoJobs`. It gets its own container `r4w-<run>`, table `R4w<run>` and queue `r4w-<run>` inside the existing account. All three are absent at preflight, granted to only the two window identities, and deleted by exact ID at teardown with everything written into them.
- **New apps, new IDs.** `ca-textvideo-api-priv` and `caj-textvideo-synthetic-priv` are new resources in the window group. Nothing is moved by a same-name redeploy.
- **ACR private endpoints need Premium (D10).** An owner step switches the registry to Premium before the apply. After the endpoint is gone, the registry returns to **the SKU in the step-0 snapshot**.
- **Public network access** on storage, vault and registry is switched by separate reversible owner commands. The templates never re-PUT an existing resource.

## 2. Dependency map
| # | Dependency | Caller (identity) | DNS name and route | Data operation | Role (exact scope) |
|---|---|---|---|---|---|
| 1 | Blob: window container `r4w-<run>` | API `id-textvideo-api-win` (stream); worker `id-textvideo-synthetic-worker` (write) | `sttextvideo1794671698.blob.core.windows.net` → `privatelink.blob.core.windows.net` → `pe-textvideo-blob` NIC | API: read and stream. Worker: create and write | API: Blob Data Reader. Worker: Blob Data Contributor. Both on the window container only |
| 2 | Table: window table `R4w<run>` | API; worker | `…table.core.windows.net` → `privatelink.table…` → `pe-textvideo-table` NIC | Read, create, conditional update | Table Data Contributor (window table), each |
| 3 | Queue: window queue `r4w-<run>` | API (send); worker (receive, renew visibility, delete) | `…queue.core.windows.net` → `privatelink.queue…` → `pe-textvideo-queue` NIC | API: send. Worker: receive, update, delete | API: Queue Message Sender. Worker: Queue Data Contributor (window queue) |
| 4 | Key Vault | **No caller on the R4 path.** Settlement keys are owner-entered and never read from Key Vault | `kv-textvideo-1794671698.vault.azure.net` → `privatelink.vaultcore.azure.net` → `pe-textvideo-vault` NIC | None | **None** |
| 5 | ACR | Image pulls by the API and worker identities | `acrtextvideo1794671698.azurecr.io` and `acrtextvideo1794671698.eastus.data.azurecr.io` → `privatelink.azurecr.io` → `pe-textvideo-registry` NIC | Pull by digest | AcrPull (registry), each |
| 6 | Entra ID | API (JWKS); Studio | Public, via the NAT egress IP | Read signing keys | None |
| 7 | Azure Monitor / Log Analytics | Environment platform | Public platform ingestion (no AMPLS in R4) | Write logs | Platform |
| 8 | Fal | **Nothing in R4** | — | None | None |
| 9 | Studio SPA → API ingress | Scott's browser | D11: external ingress, NSG and app IP restriction to Scott's /32, Entra bearer | HTTPS 443 | Owner membership, seeded in the window table by the probe |

`videos`, `VideoJobs`, `oneclip-pilot`, `r3-evidence` and the legacy `textvideo-jobs` queue get **no** window grant.

## 3. Checks per dependency: DNS, connectivity and least privilege
`verify-probe` checks these. Each dependency is checked **separately**.

**Endpoint binding (R4-07).** `verify-post` reads each endpoint and its NIC by exact ID and builds an FQDN → IP → NIC map from **the NIC itself** (`ipConfigurations[].properties.privateLinkConnectionProperties.fqdns` and `privateIPAddress`). It never uses the endpoint's `customDnsConfigs`, which can be empty once a zone group is attached. Where a record-set read-back carries `aRecords`, each planned A record must point at that same NIC address. That covers all six hosts, including **both ACR hosts**. The inside probe records, for every row, the address the name resolved to **and** the peer address the connection actually used. Both must equal that host's own NIC address. Any address in 10.40.4.x is not enough.

**Inside (probe job `caj-textvideo-r4-probe`, planned by exact ID, runs as each window identity).** These must succeed:
- worker writes and reads a blob in the window container; API reads it;
- API and worker write a row in the window table;
- API sends to the window queue; worker receives it, renews its visibility and deletes it;
- each identity's app pulls its image;
- an anonymous request reaches the vault (reachability only).

These must be **denied with `AuthorizationPermissionMismatch`** (RBAC, not network):
- API writes a blob;
- API receives from the queue;
- either identity reads `r3-evidence`;
- either identity reads `VideoJobs`.

**Outside pairs (Scott's PC, identical command, identity and fixture before and after step 7):**

| Dependency | Pair | Before | After step 7 (service-specific network error) |
|---|---|---|---|
| Blob | Authenticated (Scott, Blob Data Reader on `r3-evidence`) | Download a manifest-listed blob: ok | 403 `AuthorizationFailure` |
| Table | Authenticated (Scott's existing G10 role on `VideoJobs`) | Read one known entity: ok | 403 `AuthorizationFailure` |
| ACR | Authenticated (Scott, Owner) | `az acr manifest list-metadata`: ok | `DENIED` with "client with IP … is not allowed access" |
| Queue | **Reachability only (Q2)**, anonymous | The service answers with an auth error that is not a network error | 403 `AuthorizationFailure` |
| Key Vault | **Reachability only (Q2)**, anonymous | 401 challenge | 403 with inner code `ForbiddenByFirewall` |

- **RBAC errors never count.** A generic 403, an RBAC code (`AuthorizationPermissionMismatch`), or an ACR denial without the client-IP text is never counted as a network denial.
- **Queue and Key Vault are reported as "reachability only", not as same-identity proof (Q2).**
- **Effective roles (least privilege).** `verify-effective` compares each window principal's full assignment list (`--assignee-object-id … --all`) with its four planned grant IDs. Any extra entry is a HOLD.

## 4. Delete / protect inventory
| Class | What | How it goes | Verified by |
|---|---|---|---|
| **A. Window-created, in the window group** | 2 identities, NAT IP, NAT gateway, 2 NSGs, VNet, environment, 5 endpoints, 5 NICs (fixed names), 5 private DNS zones, the two A25 apps and the probe job | Deleting the **owned** window group | `teardown-ready` (the group and every listed resource carry this run's tags; each NIC belongs to its planned endpoint); `verify-gone` (group absent) |
| **A′. Children (provider APIs, not the group list)** | 2 subnets, 5 VNet links (bound to this VNet, no auto-registration), 5 zone groups (each to its own zone), the SOA record and the A records the zone groups create (only the planned host names) | With their parents | `verify-post` and `teardown-ready`: anything unplanned refuses |
| **B. Window-created, outside the group** | 8 grants (planned GUIDs, run ID in the description); window container, table and queue (run-named; container and queue carry run metadata). The table carries no metadata, so its ownership rests on the run-unique name, its absence at preflight, and a read-back that names it | By exact ID, **before** the group: grants, then the data scopes | Data scopes must read back 404 with **the same code recorded at preflight**. Grants must read back 404 with a not-found code (`RoleAssignmentNotFound`, `ResourceNotFound` or `ParentResourceNotFound`), because the code can change once the parent scope is gone |
| **C. Platform-created** | The environment group `rg-textvideo-r4-window-infra`; endpoint connections on storage (3), vault (1) and registry (1) | Removed by Azure with the environment or endpoint | `verify-gone`: the group is absent, and no connection on any target references the window (a connection without its `privateEndpoint` field refuses) |
| **C′. Recorded, not owned** | Network Watcher in eastus, if Azure creates one | Never deleted by the window | Preflight records the exact watcher IDs; `verify-gone` reports any new one |
| **D. Changed, then restored** | Storage `publicNetworkAccess`; vault `publicNetworkAccess`; registry `publicNetworkAccess`, `networkRuleBypassOptions`, `anonymousPullEnabled`, `sku`; old API ingress; **every old job's trigger**; **the Studio origin** | From the step-0 snapshot (digest pinned in the plan) | `verify-restore`, field by field, per stage |
| **E. Left intact** | Storage `networkRuleSet`; vault `networkAcls`; registry `networkRuleSet` and `dataEndpointEnabled` | Not touched | `verify-restore` reads them back equal to the snapshot |
| **F. Protected** | `rg-textvideo-dev`; storage account; `videos`, `oneclip-pilot`, **`r3-evidence`**; `VideoJobs`; `textvideo-jobs`; vault; registry; Log Analytics; `cae-textvideo-dev`; `ca-textvideo-api-dev`; `id-textvideo-api-dev`; every old job (exact IDs in the plan) | Never | `preflight` (present before) and `verify-gone` (present after) |
| **G. Retirement (A18.7)** | Deferred R3 pilot items; the old API identity's vault-wide Secrets User | Separate approval each, after the rollback proof | Exact-ID read-back |

## 5. Window sequence
Under D-speed-1, one runner (§10) does each approved stage in order. It stops at the first refusal and always runs the bound recovery in a `finally` block. Every tool PASS carries `runId`, `planSha256` and the digests of its inputs, from bytes read once. The runner refuses a PASS whose `planSha256` differs from the one logged at step 0. The tool also refuses any receipt given to it that was produced against different plan bytes, and requires a pinned not-found code in the preflight receipt for every outside target.

0. **Snapshot and plan (read-only, then one empty group).**
   1. **Snapshot.** Write `r3-network-prechange.json`: class D/E fields, the old API ingress, every old job's trigger, the Studio origin. Record its sha256.
   2. **Plan.** `plan SUBSCRIPTION windowEndUtc INPUTS.json`, where `INPUTS.json` holds the snapshot digest, the rollback targets (old API, old environment, **every old job**, Studio origin) and the approved app digests. Refuses a window end that isn't a real UTC instant 30 minutes to 24 hours ahead. Write `PLAN.json` and `CLEANUP-PENDING.txt` first.
   3. **Preflight.** `preflight PLAN CAPTURE`. Capture keys: `groups`, `sharedInventory`, `absentReadback` (an exact-ID GET of each of the 11 outside creates), `watchers`. Checks:
      - the window group and platform group are absent;
      - every protected ID and old job is present;
      - each outside create reads back 404 with a not-found code. **Those codes are recorded and become the only codes `verify-gone` accepts.**
   4. **Create the empty window group** with tags `release`, `windowEndUtc` and `a18Run`. This is the first mutation.
1. **Network preview (read-only).**
   - `check-whatif-network PLAN WHATIF TEMPLATE PARAMS` passes only if:
     - every row is a `Create`, with no duplicates, of exactly the 28 planned IDs;
     - every created resource carries this run's tags;
     - each endpoint previews its pinned target and its own subresource;
     - each link previews this VNet without auto-registration.
   - The PASS records the template and parameter digests. Scott approves that output; the apply must use the same bytes.
2. **ACR to Premium.** Read back.
3. **Network apply, then `verify-post … network`.** Capture keys: `windowGroup`, `identities` (exact-ID GETs of both window identities; **principal IDs come only from these**, never from deployment outputs, and the outputs must name the same IDs), `groupResources`, `children` (`subnets`, `links`, `zoneGroups`, `recordSets`), `endpoints`, `nics`, `grants`, `connections`, `networkOutputs`. Grants are **exact-ID ARM GETs** (fields under `properties`); connections are listed **per target** (all three targets).
4. **Roles preview, only now that the identities exist.** `check-whatif-roles PLAN WHATIF TEMPLATE PARAMS NETWORK_OUTPUTS`:
   - every grant previews the recorded principal ID, its role, no condition, and this run in its description;
   - the container and queue carry this run's metadata.

   Scott approves it. Then the roles apply, `verify-post` again, and `verify-effective`.
5. **Apps** from the approved digests (A25 templates, §10), then `verify-post … full`. It checks each app's identity, environment, image digest, window data-scope settings, paid switches off, provider disabled, no Fal or API secrets, and the worker on a manual trigger.
6. **Inside checks** (probe), then **close and drain the old path**:
   - old API ingress off;
   - old job triggers manual;
   - no running execution.

   Read each back. Settlement (A20.5) and A12 must not be in a window: the runner refuses while any B7 receipt or lock exists. Evidence check 1 must pass before this step.
7. **Public access off** (each its own approval):
   ```
   az storage account update -g rg-textvideo-dev -n sttextvideo1794671698 --public-network-access Disabled
   az keyvault update -g rg-textvideo-dev -n kv-textvideo-1794671698 --public-network-access Disabled
   az acr update -g rg-textvideo-dev -n acrtextvideo1794671698 --public-network-enabled false --allow-trusted-services false --anonymous-pull-enabled false
   ```
   Then run the outside pairs and the inside checks again, and `verify-probe PLAN POST_RECEIPT PROBE OUTSIDE`.
8. **Rollback and teardown (§8).** The window ends on the verified old path.

## 6. Evidence stays recoverable
- **Location:** container `r3-evidence`. Class F; no window grant names it.
- **Manifest:** the R3 clip (sha256 `A9AB75E4…D88F`, 979,963 bytes) and the receipts, listed in `r3-evidence/SHA256SUMS.txt`. The manifest is pinned at sha256 `9143bb2da8911743cbf3aefec3bc6cc7c56317b7268f72555567badd18ff4e3e` (68 files).
- **Surviving reader:** the owner-run `evidence-check` on Scott's PC, signed in as Scott, with Blob Data Reader on `r3-evidence` only. It downloads **every** listed blob in full and compares byte count and sha256 with the manifest.
- **When it runs:**
  1. before step 6;
  2. never during the window;
  3. after teardown.
- **`complete`** clears `CLEANUP-PENDING.txt` only with three PASS receipts for this run:
  - restore at the final stage;
  - `verify-gone`;
  - evidence check 3 (`stage: after-teardown`, 68 of 68 files matching, the pinned manifest digest).
- **Open precondition (Q-C):** `preflight` refuses unless `r3-evidence` exists.

## 7. Cost and the window (D29, D32)
| Item | One day |
|---|---|
| NAT gateway (~$0.045/h) | $1.08 |
| Five private endpoints (~$0.01/h each) | $1.20 |
| Static public IP | $0.12 |
| Five private DNS zones (monthly charge, assume billed once) | $2.50 |
| ACR Premium uplift over Basic | $1.50 |
| Container Apps, Log Analytics, data processing | ≤ $0.10 |
| **Estimate** | **≤ $6.50** |

- **This is an estimate, not a limit.** These are eastus list prices, to be confirmed at the preview. Scott decides the cap at A18.3 (D32).
- **Hard end.** The runner refuses a window that ends more than 24 hours after it opens, and starts §8 at `windowEndUtc` at the latest.

## 8. Rollback and teardown sequence (exact order; the window ends on the old path)
`plan` records this order. Steps 1–3 **always run**, whatever happened before. Each is read back before the next. On any failure the runner stops on whichever verified path it has: the old path once step 3 passes, otherwise HOLD with public access already restored.
1. **Quiesce the departing writer first.**
   - close `ca-textvideo-api-priv` ingress;
   - set the window worker and probe jobs to manual;
   - drain (no running execution).

   Read back.
2. **Restore public access** on storage, vault and registry from the snapshot. Then `verify-restore` (stage `public-restored`): class D/E fields equal the snapshot, except the registry SKU, which waits for step 9.
3. **Restore and prove the old route, then switch Studio.**
   - re-open the old API's ingress from the snapshot;
   - restore every old job's trigger;
   - prove the old path's operations: `/health`, a signed-in `GET /projects/{id}/jobs/{job}` (Table), and an owner playback read through the old API (Blob), or record `n/a-route-off` if that route is off;
   - **only then** restore the Studio origin.

   `verify-restore` (stage `old-path-restored`). **The rehearsal ends here, on the verified old path (Q1).** Switching back to the private path is a separate, later decision. There is no second shutdown in this window.
4. **Reconcile the window principals.** Each one's full assignment inventory must equal its planned grants that still exist. Any other grant is a HOLD, surfaced for review.
5. **`teardown-ready PLAN PREFLIGHT_RECEIPT CAPTURE`.** Capture keys:
   - `windowGroupReadback` and `platformGroupReadback`, each an exact-ID GET wrapped as `{httpStatus, errorCode, body}`. The platform group must be absent, or managed by this run's environment.
   - `identities`: exact-ID GETs of both window identities.
   - `groupResources`, `nics`, `children`.
   - `outsideReadback`: an exact-ID GET of all 11 outside targets, taken immediately before deletion.
   - `principalInventory`.
   - Optionally `principalRecord`: this run's post-apply PASS.

   Deployment outputs are not needed, so a failed apply that never produced any is still recoverable. If an identity is already gone, its principal comes from the post-apply record. If neither exists while a grant still does, that is a HOLD. The PASS records the principals, which `verify-gone` uses.
   - Every target is classified as confirmed absent, owned or unknown. A partial apply is recoverable: an owned group with only some planned resources is fine.
   - **Any unknown refuses, and nothing is deleted.** Unknown includes an unowned or untagged group, an untagged resource at a planned ID, a same-name object without this run's ID, a 5xx or 403, or an unplanned grant.
6. **Delete the owned grants** by exact ID. Each must read back 404 with its preflight code.
7. **Delete the owned data scopes** (container, table, queue) by exact ID. Each must read back 404 with its preflight code.
8. **Delete the owned window group.** Confirm it and the platform group are absent.
9. **Return ACR to the snapshot SKU** (the endpoint is gone by now). `verify-restore` (stage `acr-sku-restored`).
10. **`verify-gone PLAN PREFLIGHT_RECEIPT TEARDOWN_RECEIPT CAPTURE`:**
    - both groups absent;
    - 11 outside targets at their preflight 404 codes;
    - **empty** principal inventories;
    - no window connection on any target;
    - every protected resource and old job present;
    - new Network Watchers reported.

    Then evidence check 3, then **`complete`**.

**Rollback proof (D35).** Steps 1–3 are the rollback proof. Retirement (A18.7) stays held until they pass.

## 9. Which checks need live Azure approval
| Check | Gate |
|---|---|
| Template compile, `bicep snapshot` ↔ plan equality, checker tests, NSG rules | Offline (this branch) |
| Snapshot, preflight, effective inventory, read-backs | Read-only live |
| Creating the empty window group | Azure change (first mutation) |
| Network and roles previews | Read-only live, each approved on its PASS digests |
| ACR SKU up / back | Azure change, one approval each |
| Network apply, apps apply | Azure apply |
| Roles apply, and their exact-ID removal | Role change |
| Probe and outside pairs | Live test |
| Old ingress and triggers off / on | Azure change (reversible) |
| Public access off / on | Azure change (reversible) |
| Grant, data-scope and group deletion | Deletion |
| Evidence checks 1 and 3 | Read-only live |
| Retirement (A18.7) | Deletion, after the rollback proof |

## 10. Not in this branch (single-writer boundaries)
- **The A18 window runner is the R4-08 hard start gate.** It belongs with the owner scripts on `claude/r4-b7-owner-scripts` (writer: the Release 4 lead chat; see `claude/release-4-board.md`). It must:
  - reuse the B7 window lock, so A18 and B7 windows never overlap;
  - write the plan before any mutation;
  - use try/finally with `CLEANUP-PENDING.txt` and a recovery mode that needs only the plan and preflight receipt;
  - enforce the deadline and keep the full-hash log headers;
  - host the probe job and the evidence-check script.
- **A25 app templates.** These are needed so the apps can deploy into the window. `synthetic-worker-job.bicep` already fits the identity and environment. Both templates still need:
  - `backend-app.bicep` to allow `id-textvideo-api-win`;
  - both templates to accept the run-named window data scopes in place of their `@allowed(['videos'])`, `(['VideoJobs'])` and `(['textvideo-synthetic'])` pins, for example by pattern-checking `r4w-<12 hex>` / `R4w<12 hex>` when deploying into the window group, while the legacy profile keeps its pins;
  - the `a18Run` tag on each app.

  One writer should make these changes (open: who). This branch does not edit those files.
- **Integration test overlap.** `backend/tests/test_r4_integrated_paid_off.py` (on the integration line) asserts that `roles-private.bicep` contains `param videoContainerName string = 'videos'`. This rebuild removes that parameter, because the window no longer touches `videos`. When integration takes this branch, that assertion must change to "no window grant on `videos`, `VideoJobs`, `oneclip-pilot` or `r3-evidence`".

## 11. Finding → fix (verdict 78da5c6)
| Finding | Fix |
|---|---|
| **High: deletion not bound to this run's ownership** | Run ID from `plan`, tagged on the group and every resource, in every grant description, and in data-scope names and metadata. `teardown-ready` classifies each target as absent, owned or unknown from fresh exact-ID read-backs; any unknown is a HOLD, delete nothing. Partial creation is recoverable; an empty or untagged inventory without group ownership is not |
| **High: rollback can strand traffic or overlap writers** | §8: quiesce the window writer → restore public access → restore and prove the old route → switch Studio. The rehearsal ends on the old path (Q1); no second shutdown in this window |
| Pre-review of 27dbf3f (1 High, 3 Medium, 5 Low) | Principals from exact-ID identity GETs (owned / absent / unknown), never from outputs; recovery without deployment outputs via the post-apply record; DNS bound from the NIC, with an A-record cross-check; grant not-found code set for missing parents; table read-back must name the table; probe needs the full-stage receipt and the vault 401; receipts bound to the plan bytes; pinned codes required; platform group classified. Each surviving mutation now fails a test |
| Read-back shape | ARM GET shapes pinned (fields under `properties`); a flat role row refuses; a connection without `privateEndpoint` refuses; connections are listed per target |
| Inventory can't see children | Subnets, links, zone groups and record sets via provider APIs; only planned host-name A records allowed; probe job planned by exact ID |
| What-if matches names only | Duplicate rows refuse; endpoint target and subresource, link VNet, tags, grant principal, role and run are checked in `after`; roles previewed after the identities exist; the PASS carries the template and parameter digests |
| Extra or late grants | Principal inventory reconciled before identity deletion (HOLD on extra), and must be empty afterwards |
| Shared data permissions and writes | Q3: disposable run-named container, table and queue; no grant on shared data; writes go away with the scopes |
| Apps and endpoint binding unverified | `verify-post full` checks the apps' identity, environment, digest, data scopes, paid switches, provider and secrets; endpoints are checked per subresource and NIC |
| Probe criteria | FQDN → IP → NIC binding for all six hosts, including both ACR hosts; network denials must be the service-specific error; Queue and Vault reported as reachability only (Q2) |
| Rollback inventory and completion | Typed rollback inputs (every old job; Studio origin) and a snapshot digest in the plan; `verify-restore` per stage; `complete` needs restore, gone and evidence |
| Hash describes other bytes | Each input is read once; its digest and parsed value come from the same bytes |
| Low: date, watcher, queue code | Real UTC instant, 30 minutes to 24 hours ahead; exact watcher IDs before and after; not-found codes pinned at preflight per target |
| Q-D | Withdrawn: everything the window creates is temporary |

## 12. Open decisions
- **Q-C.** Upload the 68 evidence files to `r3-evidence`. `preflight` requires the container to exist.
- **Who writes the A25 template changes in §10.**
- **D32.** The cost cap, decided at A18.3.

Sources: [Storage 403 troubleshooting](https://learn.microsoft.com/troubleshoot/azure/azure-storage/blobs/authentication/storage-troubleshoot-403-errors), [Key Vault private link diagnostics](https://learn.microsoft.com/azure/key-vault/general/private-link-diagnostics), [ACR "client with IP is not allowed access"](https://learn.microsoft.com/troubleshoot/azure/azure-container-registry/client-ip-address-not-allowed-access), [Container Apps networking](https://learn.microsoft.com/azure/container-apps/networking).
