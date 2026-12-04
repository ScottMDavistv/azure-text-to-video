# Release 4 · A18: private Blob + VNet for the Studio/API/worker path (rebuild)

Status: **OFFLINE DESIGN, TEMPLATES AND CHECK TOOL ONLY.** Nothing here has been deployed. Every live step is its own approval, and no window opens until the A18 window runner (§10) is written and reviewed.

- **Decisions it rests on:** D10 (ACR Premium with a private endpoint, only in test windows), D11 (IP-restricted API ingress with Entra sign-in), D29 (test windows), D35 (rollback proven in the first window before any retirement), D44 (every window resource in its own resource group), D-speed-1 (one runner per window).
- **Rebuild of** `7c7a5c1` (held under D38). Answers the open items of the 9ff6340 re-review: R4-01 (High), R4-07, R4-08 and R4-10, and Q3 (role lifecycle). §11 maps each finding to its fix.

## 1. Facts that shape the design
- **The current environment can't be converted.** A Container Apps environment's network type is fixed at creation, and NAT egress needs a workload-profiles environment. So the private path is a **new** environment, `cae-textvideo-priv`, in a new VNet. `cae-textvideo-dev` is not changed except for the reversible ingress and trigger steps in §5.
- **The window has its own resource group (D44).** Everything the window creates is in `rg-textvideo-r4-window`, which **must not exist** when the window opens. Teardown is: verify the group holds exactly the planned IDs, then delete that one group. Nothing in `rg-textvideo-dev` is created, re-tagged or deleted by the network template.
- **Window identities, not the live ones (Q3).** The window API and worker run as two **new** identities in the window group: `id-textvideo-api-win` and `id-textvideo-synthetic-worker`. A fresh identity has no inherited or legacy grants, so the effective role list must equal the planned list exactly. The old API identity `id-textvideo-api-dev` (used by the rollback target) gets **nothing new**.
- **New apps, new IDs.** `ca-textvideo-api-priv` and `caj-textvideo-synthetic-priv` are new resources in the window group. Nothing is moved by a same-name redeploy. The old `ca-textvideo-api-dev` and its jobs are the rollback target, retained unchanged until A18.7.
- **ACR private endpoints need Premium (D10).** An owner step switches the registry to Premium before apply. After the endpoint is gone, it returns to **the SKU in the starting snapshot** (§5 step 0), never a hard-coded value.
- **Public network access** on storage, vault and registry is switched by separate PATCH-style owner commands, each reversible. The templates never re-PUT an existing resource.
- **Four kinds of object outside the window group are still the window's**, and each is planned or checked by exact ID: eight role assignments, the synthetic queue, the environment's platform group `rg-textvideo-r4-window-infra`, and the private endpoint connections that appear on storage, vault and registry. §4 lists them. Azure may also create `NetworkWatcherRG/NetworkWatcher_eastus` for the first VNet in the region; that is recorded, not owned (Q-E).

## 2. Dependency map: caller, route and operation for each dependency
"Effective roles" means `az role assignment list --assignee <principal> --all --include-inherited --include-groups`, plus any custom role definitions those use.

| # | Dependency | Caller (identity) | DNS name and route | Data operation | Role (exact scope) |
|---|---|---|---|---|---|
| 1 | Blob, container `videos` | API `id-textvideo-api-win` (stream); worker `id-textvideo-synthetic-worker` (write) | `sttextvideo1794671698.blob.core.windows.net` → `privatelink.blob.core.windows.net` → `pe-textvideo-blob` (10.40.4.x) | API: read and stream. Worker: create and write | API: Blob Data Reader (`videos`). Worker: Blob Data Contributor (`videos`) |
| 2 | Table `VideoJobs` | API; worker | `…table.core.windows.net` → `privatelink.table…` → `pe-textvideo-table` | Read, create, conditional update | Table Data Contributor (`VideoJobs`), each |
| 3 | Queue `textvideo-synthetic` (window-only) | API (send); worker (receive, renew visibility, delete) | `…queue.core.windows.net` → `privatelink.queue…` → `pe-textvideo-queue` | API: send. Worker: receive, update, delete | API: Queue Message Sender. Worker: Queue Data Contributor (that queue) |
| 4 | Key Vault | **No caller on the R4 path.** Settlement keys are owner-entered at a hidden prompt and never read from Key Vault. | `kv-textvideo-1794671698.vault.azure.net` → `privatelink.vaultcore.azure.net` → `pe-textvideo-vault` | None | **None**, for either window identity |
| 5 | ACR | Image pulls by the API and worker identities | `acrtextvideo1794671698.azurecr.io` and `…eastus.data.azurecr.io` → `privatelink.azurecr.io` → `pe-textvideo-registry` | Pull by digest | AcrPull (registry), each |
| 6 | Entra ID | API (JWKS); Studio in Scott's browser | Public, via the NAT egress IP | Read signing keys | None |
| 7 | Azure Monitor / Log Analytics | Environment platform | Public platform ingestion (no AMPLS in R4; recorded) | Write logs | Platform |
| 8 | Fal | **Nothing in R4.** Collect (A20.4) is done and ran in the old environment. | — | None | None |
| 9 | Studio SPA → API ingress | Scott's browser | D11: external ingress on `cae-textvideo-priv`; NSG and app IP restriction to Scott's /32; Entra bearer required | HTTPS 443 | Owner membership (server-side) |

The legacy `textvideo-jobs` queue gets no role. The pilot container `oneclip-pilot` and the evidence container `r3-evidence` get no window grant.

## 3. Checks per dependency: DNS, connectivity and least privilege (R4-07)
Each row is run **separately**. Blob passing proves nothing for Table, Queue, Vault or ACR.

**What counts as a network denial.** A denial counts only if its error is the **network** error for that service, and only if the **same identity and the same command** succeeded from the **same place** before step 6. That way, the only thing that changed is the network setting. These are the documented network errors:
- Storage: HTTP 403 `AuthorizationFailure`. An RBAC gap is `AuthorizationPermissionMismatch` instead. That one is **not** a network denial, so it never counts as one.
- Key Vault: HTTP 403 whose inner code is `ForbiddenByFirewall`, with the message that public network access is disabled. The inner code is recorded verbatim.
- ACR: `denied: client with IP '<ip>' is not allowed access`.
- Storage can take seconds to apply a public-access change, so an outside check retries for up to 60 s before recording a result.

**Probes.**
- **Inside:** a one-shot probe job in `cae-textvideo-priv`, part of the A18 window runner (§10). It runs as each window identity in turn, does DNS lookups plus one call per row, and writes a JSON result. It has no secrets.
- **Outside:** Scott's PC, signed in as Scott (WSL, native az, as for B7).

| Dep | DNS (inside) | Inside positive | Least-privilege negatives (inside, expect `AuthorizationPermissionMismatch` / 403) | Outside pair: before step 6 → after step 6 |
|---|---|---|---|---|
| Blob | blob FQDN → 10.40.4.x | Worker writes and reads back one synthetic blob in `videos`; API streams it to Studio | API cannot write to `videos`; neither identity can read `oneclip-pilot` or `r3-evidence` | Scott, Blob Data Reader on `r3-evidence`: download one manifest-listed blob. Before: bytes and hash match. After: 403 `AuthorizationFailure` |
| Table | table FQDN → 10.40.4.x | API creates a Studio draft; worker updates its job row | Neither identity can read another table (expect 403) | Scott, existing G10 Table Data Contributor on `VideoJobs`: read one known entity. Before: 200. After: 403 `AuthorizationFailure` |
| Queue | queue FQDN → 10.40.4.x | API sends; worker receives, renews visibility and deletes the same message | API cannot receive; neither identity can peek `textvideo-jobs` | **Anonymous** `GET ?comp=list` on the queue endpoint (no role is needed). Before: the service answers with an authentication error. After: 403 `AuthorizationFailure`. *Scott has no queue role and none is added (decision Q-A).* |
| Key Vault | vault FQDN → 10.40.4.x | **No in-path operation exists** (no caller). Inside: an anonymous `GET /secrets?api-version=7.4` reaches the vault and returns 401 (challenge). That proves private reachability only | Neither identity has any vault role. A token-bearing `GET` returns 403 Forbidden (RBAC), recorded as least-privilege evidence | Anonymous `GET` from Scott's PC. Before: 401. After: 403 network error. **Limitation (R4-07):** this pair proves the network path is closed, not that an authorized caller is denied. It is reported as an anonymous pair, not as a same-identity proof |
| ACR | `*.azurecr.io` and the data endpoint → 10.40.4.x | Each app's image pull by digest succeeds (the app starts at the pinned digest; read back) | Anonymous pull denied (anonymous pull off); neither identity can push | Scott (subscription Owner): `az acr manifest list-metadata` on the API repository. Before: listed. After: `denied: client with IP … is not allowed access` |
| Ingress | — | Scott's IP with sign-in: 200 | Without a token: 401. Other IP: refused (NSG plus the app's IP restriction) | — |

**Effective-role check (least privilege, A18.4).** After the roles apply, `scripts/a18_teardown_manifest.py verify-effective` compares each window identity's full effective list, including inherited and group-based assignments, with its four planned grants. **Any extra entry is a HOLD.**

## 4. Delete / protect inventory (R4-01, Q3)
`scripts/a18_teardown_manifest.py plan` writes `PLAN.json` **before any mutation**. It has fresh GUIDs for the eight grants and every class below, by exact ID. Every later check rebuilds the plan from its inputs and refuses if the file was edited.

| Class | What | How it goes | Verified by |
|---|---|---|---|
| **A. Window-created, in the window group** (23 after the network apply; 25 with the apps) | 2 identities, NAT IP, NAT gateway, 2 NSGs, VNet, environment, 5 private endpoints, 5 NICs (fixed names `nic-pe-textvideo-*`), 5 private DNS zones (all new; none shared), then `ca-textvideo-api-priv` and `caj-textvideo-synthetic-priv`. Child objects, listed by exact ID too: 5 VNet links and 5 zone groups | Deleting the window group | `teardown-ready` (the group holds nothing unplanned, or **delete nothing**); `verify-gone` (group absent) |
| **B. Window-created, outside the group** | 8 role assignments (planned GUIDs at `videos`, `VideoJobs`, `textvideo-synthetic` and the registry); the synthetic queue | By exact ID, **before** the group is deleted: grants first, then the queue after it reads back empty | Each reads back **HTTP 404** with the exact code (`RoleAssignmentNotFound` / `ResourceNotFound`). Any other answer is "not confirmed", as in B7-03 |
| **C. Platform-created** | The environment's group `rg-textvideo-r4-window-infra` (named in the template); private endpoint connections on storage (3), vault (1) and registry (1) | Removed by Azure when the environment or endpoint goes | `verify-gone`: the group is absent; no connection on any target references the window group |
| **D. Changed, then restored (never deleted)** | Storage `publicNetworkAccess`; vault `publicNetworkAccess`; registry `publicNetworkAccess`, `networkRuleBypassOptions`, `anonymousPullEnabled` and `sku`; old API ingress; old job triggers | Restored from the step-0 snapshot (hash checked first), field by field | Read back equal to the snapshot |
| **E. Left intact (read back unchanged)** | Storage `networkRuleSet`; vault `networkAcls`; registry `networkRuleSet` and `dataEndpointEnabled` | Not touched | Read back equal to the snapshot |
| **F. Protected (never deleted, checked present before and after)** | `rg-textvideo-dev`; storage account; containers `videos`, `oneclip-pilot` and **`r3-evidence`**; table `VideoJobs`; legacy queue `textvideo-jobs`; vault; registry; Log Analytics; `cae-textvideo-dev`; `ca-textvideo-api-dev`; `id-textvideo-api-dev`; the rollback targets named in `ROLLBACK.json` (old jobs, by exact ID) | Never | `preflight` (present before), `verify-gone` (present after); no plan entry may overlap them |
| **G. Retirement (A18.7, not the window)** | Deferred R3 pilot items (A7.3 §4 row 8); the old API identity's vault-wide Secrets User | Separate approval per deletion, only after the rollback proof (D35) | Exact-ID read back |

Not A18's to decide: the B7 custom role `R4 B7 pilot blob writer` (D50) and any A12 read grant (D47).

## 5. Window sequence
Under D-speed-1, one runner (§10) does each approved stage in order. It stops at the first refusal, and it always runs the bound teardown in a `finally` block.

0. **Starting snapshot and plan (read-only plus one empty group).**
   1. Write `r3-network-prechange.json` **before the ACR SKU change or anything else**. It holds every class D and E field and the registry `sku`. Record its sha256 in the window log. Restores use only this file, and its hash is checked first.
   2. `plan SUBSCRIPTION windowEndUtc ROLLBACK.json` → `PLAN.json` (written to the evidence folder first, like B7's `b7-role-planned.txt`). `CLEANUP-PENDING.txt` is written at the same time.
   3. `preflight PLAN GROUPS PRE_SHARED PRE_ROLES`:
      - the window group and the platform group are absent;
      - every protected ID and rollback target is present (the evidence container included);
      - the synthetic queue and the eight planned grants do not yet exist.
   4. Create the empty window group with tags `release=r4-a18` and `windowEndUtc`. **This is the first mutation.**
1. **A18.3 preview (read-only).** Run what-if for `private-network.bicep` in the window group and for `roles-private.bicep` in `rg-textvideo-dev`. Then `check-whatif` checks:
   - the network what-if is **only** `Create`, of exactly the 28 planned IDs, children included;
   - the roles what-if is `Create` of exactly the 8 grants plus the queue;
   - anything else is refused (`Modify`, `Delete`, `NoChange`, `Unsupported`, any unplanned `Create`, or `Ignore` inside the window group).

   Scott approves the exact output and the cost (§7).
2. **ACR to Premium** (snapshot SKU recorded in step 0), then read back.
3. **A18.5 network apply**, then **A18.4 roles apply**.
   - `verify-post … network` checks the window group's exact IDs and ownership tags (the listing may include the zone links as their own entries; both shapes are accepted, nothing else); each link's exact ID, VNet binding and `registrationEnabled=false`; each zone group pointing at its own zone; each grant's exact ID, scope, role, principal and no condition; each endpoint connection `Approved` to its pinned target (R4-10).
   - The grant read-back is **one GET per planned assignment ID**, not a scope listing (a scope listing also returns unrelated grants such as Scott's G10 table role). Endpoint connections are read per target, and all three targets must be present.
   - Then `verify-effective` runs. It compares assignment **IDs** as well as scope and role, so a duplicate grant under another ID (which teardown would leave behind) is a HOLD.
4. **Apps** from pinned digests (A25 templates, §10), with journey flags on and paid off. Then `verify-post … full`.
5. **Inside checks** (§3, inside column), for each dependency.
6. **Close and drain the old path (H2).** Clients that "public access off" would cut off are moved or finished first:

   | Client | Handling |
   |---|---|
   | Old API `ca-textvideo-api-dev` | `az containerapp ingress disable`; record its settings so rollback can re-enable it; read back. Scaling to zero does not close ingress |
   | Old worker and dispatch jobs | Triggers set to manual; `az containerapp job execution list` shows nothing running; read back |
   | Collect, settlement, A12 | Collect is done (2026-12-03). Settlement (A20.5) and A12 must be **done or not in a window** before this step; the runner refuses while a B7 window lock or receipt exists (§10) |
   | Evidence check 1 | Done and passed (§6) |

7. **Public access off (each its own approval):**
   ```
   az storage account update -g rg-textvideo-dev -n sttextvideo1794671698 --public-network-access Disabled
   az keyvault update -g rg-textvideo-dev -n kv-textvideo-1794671698 --public-network-access Disabled
   az acr update -g rg-textvideo-dev -n acrtextvideo1794671698 --public-network-enabled false --allow-trusted-services false --anonymous-pull-enabled false
   ```
   - Read each back: class D fields changed, class E fields unchanged.
   - Then the **outside pairs** (§3 last column) and the **inside checks again**, so both halves are proven after cutover.
8. **Rollback proof (D35)**, the full §8 sequence, before anything is retired.
9. **Teardown** at the end, or at `windowEndUtc` at the latest, whatever state the checks are in:
   - §8 steps 1–2 (restore public access, re-open the old path) **always run first**. `teardown-ready` then gates only the deletions; if it refuses, nothing is deleted and the window is a HOLD with public access already restored.
   - `verify-gone` runs.
   - Then evidence check 3.
   - `CLEANUP-PENDING.txt` is deleted only after `verify-gone` passes.

## 6. Evidence stays recoverable (H3, R4-08)
- **Location:** container `r3-evidence` in `sttextvideo1794671698`. Class F; no window grant names it.
- **Manifest:** the R3 clip (sha256 `A9AB75E4…D88F`, 979,963 bytes) and the receipts, listed in `r3-evidence/SHA256SUMS.txt`. The manifest itself is pinned independently at sha256 `9143bb2da8911743cbf3aefec3bc6cc7c56317b7268f72555567badd18ff4e3e` (67 lines, 68 files; all matched on Scott's PC on 2026-12-02). The check verifies this hash before trusting any line.
- **Surviving reader:** an owner-run `evidence-check` on Scott's PC, signed in as Scott, with Storage Blob Data Reader on `r3-evidence` only (verified in the effective inventory). It downloads **every** listed blob in full and compares byte count and sha256 with the manifest.
- **When it runs:**
  1. before step 6;
  2. **no evidence read during the window**, and no window identity holds any role on `r3-evidence`;
  3. after `verify-gone`, with public access restored.
- **Open precondition:** `preflight` refuses if `r3-evidence` does not exist. Uploading the 68 files there is not yet recorded as done (decision Q-C).
- **Restoring an ACL is not proof.** If check 3 fails, run the rollback first. Nothing is ever deleted from `r3-evidence`, and no further deletion proceeds.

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

- **This is an estimate, not a limit.** These are eastus list prices, unverified until the A18.3 what-if and the pricing calculator.
- **Scott decides the cap at A18.3 (D32).** The estimate is above the R3 $5 Azure limit.
- **Hard end.** `windowEndUtc` is required and tagged on every created resource. The runner refuses a value more than 24 h ahead and starts teardown at that time.
- **Shutdown is verified, not assumed:** `verify-gone` passes, ACR reads back at the snapshot SKU, and the next day's cost view shows no network line items.

## 8. Rollback and teardown sequence (exact order)
`teardown-ready` prints this order with the exact IDs from `PLAN.json`. Steps 1–2 **always run**, whatever happened before. `teardown-ready` gates steps 3–7: if the window group holds anything unplanned, nothing is deleted and the window is a HOLD (public access is already restored, so the old path works). Every tool PASS carries `planSha256`; the runner refuses one that differs from the value logged at step 0.
1. **Restore public access** on storage, vault and registry from the snapshot (hash checked); read back class D and E.
2. **Re-open the old path:**
   - the old API's ingress, from its recorded settings;
   - the old job triggers;
   - the old `VITE_VIDEO_API_ORIGIN` in Studio;
   - **close** `ca-textvideo-api-priv` ingress and set the window worker to manual; drain.
3. **Delete the eight grants by exact ID**; each must read back 404 `RoleAssignmentNotFound`.
4. **Delete the synthetic queue** by exact ID once it reads back empty; it must read back 404 with an exact not-found code (`ResourceNotFound` or `QueueNotFound`; the real code is pinned at A18.3 from one read-only GET).
5. **Delete `rg-textvideo-r4-window`**; it must read back absent.
6. **Confirm** `rg-textvideo-r4-window-infra` is absent and no endpoint connection on storage, vault or registry references the window.
7. **Return ACR to the snapshot SKU** (the endpoint is gone by now); read back.
8. **`verify-gone`**, then **evidence check 3**.

**Rollback proof inside the window (D35, R4-08).** Before any retirement, steps 1–2 are exercised for real, and the old path's required operations are each checked:
- the old API's `/health`;
- a signed-in `GET /projects/{id}/jobs/{job}` (Table);
- an owner playback stream of an existing private blob through the old API (Blob), or recorded N/A if that route is off in the old app's flags;
- Scott's outside reads of Table, Blob and ACR (the §3 "before" commands) returning to success.

Then public access goes off again (step 7 commands) and the outside denials are repeated. **Retirement stays held until this passes.** A resource read-back alone is not rollback proof.

## 9. Which checks need live Azure approval
| Check | Gate |
|---|---|
| Template compile, `bicep snapshot` ↔ plan equality, plan and checker tests, evaluated NSG rules | Offline (this branch) |
| Snapshot, preflight inventory, effective-role inventory | Read-only live |
| Creating the empty window group | Azure change (first mutation) |
| What-if and cost | Read-only live |
| ACR SKU up / back | Azure change, one approval each |
| Network apply, apps apply | Azure apply |
| Roles apply / exact-ID removal | Role change |
| Inside checks, outside pairs | Live test |
| Old ingress and triggers off / on | Azure change (reversible) |
| Public access off / on, per resource | Azure change (reversible) |
| Queue and grant removal, window group deletion | Deletion |
| Evidence checks 1 and 3 | Read-only live |
| Retirement (A18.7) | Deletion, after the rollback proof |

## 10. Not in this branch (single-writer boundaries)
- **The A18 window runner (owner script) is not written yet. It is the R4-08 hard start gate.** It belongs with the owner scripts, which are on `claude/r4-b7-owner-scripts` (writer: the B7 / A20.5 slot). It should reuse the B7 machinery:
  - the shared window lock `~/.r4-b7-window.lock` (the A18 window must refuse while any B7 receipt is open, and the reverse);
  - the planned-ID-before-mutation pattern;
  - try/finally cleanup with `CLEANUP-PENDING.txt`;
  - `-RemoveOnly` style recovery;
  - full-hash log headers.

  It also hosts the inside probe job and the evidence-check script.
- **One A25 template needs a one-line change to deploy into the window group.** Both app templates (on the integration line) look up the environment and identity as `existing` in the group they deploy to.
  - `infra/synthetic-worker-job.bicep` **already fits unchanged**: it pins `cae-textvideo-priv` and `id-textvideo-synthetic-worker`, both of which live in `rg-textvideo-r4-window`, and it tags the job `release=r4-a18` and `windowEndUtc`.
  - `infra/backend-app.bicep` pins `backendIdentityName` with `@allowed(['id-textvideo-api-dev'])`. For the window it must also allow `id-textvideo-api-win`, deployed with `backendAppName=ca-textvideo-api-priv` and `containerAppsEnvironmentName=cae-textvideo-priv`. Its existing tags and `createdResourceIds` already match `PLAN.postApplyWindow.full`.

  One writer should make that change (decision Q-B). This branch does not edit those files.

## 11. Finding → fix (re-review 9ff6340)
| Finding | Fix in this rebuild |
|---|---|
| Pre-review of cec7221 (H1 + 11) | Zone links in `az resource list` accepted; restore always before the deletion gate; exact-ID grant read-back; effective check compares IDs; rollback targets checked after; per-target connection lists; plan sha256; Network Watcher recorded (Q-E); exact queue not-found codes |
| R4-01 High: preflight checked only zone names; existing fixed-name resources could be updated; DNS links accepted by suffix without existence; teardown from raw outputs | The window group must be absent before the window opens, so nothing pre-existing can be adopted (D44). `PLAN.json` lists all 28 creates (children included), the 9 outside creates and the platform objects **before mutation**. What-if must equal the plan exactly. Post-apply reads back each link by exact ID with its VNet binding and tags. Teardown is driven by `PLAN.json` only, in the §8 order. The evidence container is explicitly protected (class F) |
| R4-07: `dataEndpointEnabled` both untouched and restored; no Key Vault positive | One matrix (§4 classes D/E): `dataEndpointEnabled` is class E only. Per-dependency pairs (§3), with network error codes distinguished from RBAC. Key Vault has no in-path operation; its anonymous reachability pair is reported with that limitation and not counted as a same-identity proof |
| R4-08: no reviewed reader, deadline or interruption recovery; the rollback proof is one read | Rollback proof covers the old path's operations (§8). Evidence reads are full before and after. The runner (deadline, lock, finally, recovery) is the named remaining start gate (§10). $6.50 is an estimate |
| R4-10: the network template could take a different storage target | All names `@allowed`-pinned. Endpoint targets are output as full IDs, and `verify-post` requires them to equal the pinned protected IDs. Grant scopes are exact IDs in the plan |
| Q3 / role lifecycle | Everything is temporary. Window-only identities. Grants have planned exact IDs and are removed with a 404 confirmation before the group is deleted. The queue is removed. Nothing A18 creates persists |

## 12. Open decisions for Scott
- **Q-A.** Queue and Key Vault outside pairs: use the anonymous pair (recommended; no new grants) or add temporary owner data roles?
- **Q-B.** Who edits the A25 app templates for the window group (§10)?
- **Q-C.** Upload the 68 evidence files to `r3-evidence`, which `preflight` requires, as its own approved step before the first window.
- **Q-D.** The synthetic queue: removed at teardown (recommended, so A18 leaves nothing behind), or kept as an empty permanent queue?
- **Q-E.** If Azure creates `NetworkWatcherRG` during the window (preflight and verify-gone both record it): leave it (recommended; free, shared by future windows) or delete it as its own approval?
- **D32** (cost cap) is unchanged, and decided at A18.3.

Sources: [Storage 403 troubleshooting](https://learn.microsoft.com/troubleshoot/azure/azure-storage/blobs/authentication/storage-troubleshoot-403-errors), [Key Vault private link diagnostics](https://learn.microsoft.com/azure/key-vault/general/private-link-diagnostics), [ACR "client with IP is not allowed access"](https://learn.microsoft.com/troubleshoot/azure/azure-container-registry/client-ip-address-not-allowed-access), [Container Apps networking](https://learn.microsoft.com/azure/container-apps/networking).
