# Release 4 · A18: private Blob + VNet for the Studio/API/worker path

Status: OFFLINE DESIGN AND TEMPLATES ONLY. Nothing here has been deployed. Every live step below is its own approval.
- **Decisions this rests on (Scott, 2026-12-01 ~22:25 MT):** D10 (ACR Premium with a private endpoint, only during test windows), D11 (IP-restricted API ingress with Entra sign-in) and D29 (test windows).
- **Revised 2026-12-02** for the ChatGPT verdict on `r4-a18-network-85e0dc4f` (H1 ACR public access, H2 reversible cutover, H3 evidence that survives cleanup, M4 per-dependency map, M5 NSG/IP/window/cost).

## 1. Facts that shape the design
- **The current environment can't be converted.** A Container Apps environment's network type is fixed when it's created, and NAT-gateway egress needs a workload-profiles environment. So the private path uses a **new** environment, `cae-textvideo-priv`, in a new VNet. `cae-textvideo-dev` stays unchanged until cutover is verified.
- **New apps get new names (H2).** The API and the synthetic worker in the new environment are **new resources with distinct names and IDs**: `ca-textvideo-api-priv` and `caj-textvideo-synthetic-priv`. Nothing is moved by a same-name redeploy. The old `ca-textvideo-api-dev` (and its jobs) are the **rollback target** and are retained, unchanged, until A18.7.
- **ACR private endpoints need Premium (D10).** Before each window's apply, an owner command switches the registry to Premium (`az acr update -n acrtextvideo1794671698 --sku Premium`). After the window, once the registry endpoint is removed, it goes back to **the SKU recorded in the starting snapshot** (§5 step 0a; Basic today), never a hard-coded value. Each change is its own approval. Pulls stay managed-identity only, with digest-pinned images.
- **ACR public access is switched and restored like Storage and Key Vault (H1).** A private endpoint alone does not close the public registry endpoint. ACR public access, its network rule set and its trusted-services bypass are inventoried, disabled and restored by separate, gated owner commands (§5 step 6, §8).
- **Templates never re-PUT existing resources.** Public network access on storage, Key Vault and ACR is switched by separate owner commands with PATCH semantics. Each is reversible with one command, so the templates never rewrite the existing storage account, vault or registry.

## 2. Dependency map: caller, route and operation for each dependency (M4)
Each row is checked **separately**; Blob passing proves nothing for Table, Queue, Vault or ACR. "Effective roles" means `az role assignment list --assignee <principal> --all --include-inherited --include-groups`, plus any custom role definitions those assignments use, not only direct grants.

| # | Dependency | Caller (identity) | DNS name and route | Data operation | Role needed (scope) | Live check (each separately) |
|---|---|---|---|---|---|---|
| 1 | Blob: container `videos` (private MP4s) | API `id-textvideo-api-dev` (stream); synthetic worker `id-textvideo-synthetic-worker` (write) | `sttextvideo1794671698.blob.core.windows.net` → `privatelink.blob.core.windows.net` → `pe-textvideo-blob` (10.40.4.x) | API: read/stream. Worker: create/write | API: Blob Data Reader (`videos`). Worker: Blob Data Contributor (`videos`) | (a) From the environment, the blob FQDN resolves to 10.40.4.x. (b) The owner's download through Studio works. (c) After step 6, from outside the VNet, a blob GET with valid credentials is denied. |
| 2 | Table: `VideoJobs` (jobs, drafts, membership, finance ledger) | API; synthetic worker | `…table.core.windows.net` → `privatelink.table…` → `pe-textvideo-table` | Read, create, conditional update | Table Data Contributor (`VideoJobs`), API and worker | Same three checks, **run separately for Table**. |
| 3 | Queue: `textvideo-synthetic` (synthetic only) | API (send); worker (receive, renew visibility, delete) | `…queue.core.windows.net` → `privatelink.queue…` → `pe-textvideo-queue` | API: send. Worker: receive, update, delete | API: Queue Message Sender. Worker: Queue Data Contributor (one queue) | Same three checks for Queue. The legacy `textvideo-jobs` queue gets no new role. |
| 4 | Key Vault | **No caller on the Studio path.** Settlement keys are **owner-entered** at a hidden prompt in the settlement CLI and are never read from Key Vault in R4. The collect job's optional media-URL secret is read in the **old** environment (public route) and finishes before step 6. | `kv-textvideo-1794671698.vault.azure.net` → `privatelink.vaultcore.azure.net` → `pe-textvideo-vault` | None on the R4 path | None new. The API's existing vault-wide Secrets User is listed for removal (§4). | Resolves privately; outside access is denied after step 6. No in-path `get` is needed because nothing on the path reads the vault. |
| 5 | ACR | Image pulls by the **API identity** and the **synthetic worker identity** (each app's `registries[].identity`) | `acrtextvideo1794671698.azurecr.io` and its data endpoint `acrtextvideo1794671698.eastus.data.azurecr.io` → `privatelink.azurecr.io` → `pe-textvideo-registry` | Pull by digest | AcrPull at registry scope, **API and worker** (both in `roles-private.bicep`) | Both FQDNs resolve to 10.40.4.x from the environment; a pull by each managed identity works; an anonymous pull is denied; after step 6, a pull from outside is denied. |
| 6 | Entra ID (token validation keys, sign-in) | API (JWKS fetch); Studio in Scott's browser | Public, through the NAT egress IP | Read signing keys | None | Sign-in works. A token from another tenant or audience is refused (existing tests). |
| 7 | Azure Monitor / Log Analytics | Environment platform | Public ingestion through the platform (no AMPLS in R4; recorded) | Write logs | Platform | Console logs appear for one job. |
| 8 | Fal (`queue.fal.run`, `*.fal.media`) | **Nothing in R4.** The collect job's one `*.fal.media` GET runs in the **old** environment, before step 6. | Public, NAT IP | None in the new environment | None | No Fal request is sent by Studio (Fal dashboard check in A17). |
| 9 | Studio SPA → API ingress | Scott's browser | **D11:** external ingress on `cae-textvideo-priv`, NSG and app IP restriction to Scott's /32, Entra bearer required | HTTPS 443 | Owner membership (server-side) | From Scott's IP with sign-in: OK. From another IP: refused. Without a token: 401. |

**Collect job route (M4).** The A20.2 collect job runs in the **old** environment, on the public route, with its own identity and roles (`infra/one-clip-collect-job.bicep`). It must finish, and its result must be verified, **before** step 6. It is never moved into `cae-textvideo-priv`.

## 3. Templates (this branch)
- `infra/private-network.bicep` (new resources only):
  - VNet `vnet-textvideo-dev` (10.40.0.0/16);
  - `snet-cae` (/23, delegated to `Microsoft.App/environments`, NAT, NSG);
  - `snet-pe` (/24, NSG allowing only VNet:443);
  - NAT gateway with a static IP;
  - five private endpoints (blob, table, queue, vault, registry), each with its own `privatelink` zone and VNet link;
  - the new environment.
  - **Required `windowEndUtc`** (D29, M5): tagged on every new resource.
  - **Outputs the exact IDs** it created (`createdResourceIds`, `createdPrivateEndpointIds`, `createdPrivateDnsZoneIds`) and the IDs it must never delete (`protectedResourceIds`). Window teardown deletes only the created IDs (§7).
- **Owner IP (M5).** `ownerIngressIp` uses the **same canonical IPv4 check as `backend-app.bicep`**: four dot-separated parts, no `:`, and `parseCidr` must round-trip to exactly the same text as a /32. A malformed address fails the deployment; a non-canonical one deploys no owner rule (fails closed). Output `ownerIngressRuleDeployed` says which.
- **NSG on the environment subnet (M5), evaluated rules:**

  | Priority | Rule | Source → destination | Why |
  |---|---|---|---|
  | 100 | allow-owner-https-ingress (only if the IP is valid) | owner /32 → `snet-cae`, TCP 443 | D11 |
  | 200 | allow-azure-load-balancer | `AzureLoadBalancer` → `snet-cae` | Platform exception: health probes |
  | 300 | allow-environment-internal | `snet-cae` → `snet-cae` | Platform exception: node-to-node |
  | 4000 | deny-other-vnet-inbound | `VirtualNetwork` → any | Overrides the default `AllowVnetInBound` |
  | 4090 | deny-all-other-inbound | any → any | Explicit |

  The two platform exceptions are checked against current Container Apps workload-profiles NSG guidance at the A18.3 preview; if Azure requires more, the preview stops and the change comes back for review.
- `infra/roles-private.bicep`:
  - Every data role is scoped to **one** container, table or queue.
  - The API gets Table Data Contributor (VideoJobs), Queue Message Sender (synthetic queue), **Blob Data Reader** (`videos`) and **AcrPull** (registry).
  - It also creates the synthetic-only queue inside the existing account. That is the one new item inside an existing resource; it is empty and changes nothing else.
  - A new `id-textvideo-synthetic-worker` gets Queue Data Contributor (synthetic queue only; it renews message visibility while rendering), Blob Data Contributor, Table Data Contributor, and AcrPull on the registry.
  - No role at storage-account, resource-group or whole-vault scope.
- **Not in templates:**
  - Removing the older, broader assignments (the API's vault-wide Key Vault Secrets User; pilot roles after A14). Each is a separately approved `az role assignment delete`, verified afterwards.
  - Reviewing `sp-textvideo-github-dev` (Contributor + AcrPush). That is recorded here and decided separately.

## 4. Before rollout: role inventory and the API's new address
- **Effective role inventory (read-only, M4):** for the API identity, the synthetic worker identity, the collect identity and Scott's user, run `az role assignment list --assignee <id> --all --include-inherited --include-groups -o json` and resolve every `roleDefinitionId` (built-in or custom) with `az role definition list --name <id>`. Every effective permission broader than §2 is listed for removal (role change, verified afterwards). If an account-wide storage role stays, the narrow scopes mean nothing.
- **Legacy queue path:** the API's legacy `/jobs` route (and `enqueue_job` to `textvideo-jobs`) stays closed because no `API_ACCESS_TOKEN` is deployed. A18.6 confirms it returns 503, and no role on `textvideo-jobs` is granted.
- **The API's address changes.** `ca-textvideo-api-priv` gets a new FQDN. Studio runs on Scott's PC at `http://localhost:5173` (the Entra SPA redirect URI, unchanged). Only `VITE_VIDEO_API_ORIGIN` changes to the new API origin. Browser calls go cross-origin, so the API's CORS settings must allow exactly `http://localhost:5173` (checked at A18.5). Rollback restores the old `VITE_VIDEO_API_ORIGIN`.

## 5. Rollout order (each step is its own approval)
0. **Starting snapshot and pre-apply inventory (read-only), before the first change of the window (re-review R4-01, R4-07).**
   a. Write `r3-network-prechange.json` **before the ACR SKU upgrade or any other change**. It records, for storage, vault and registry, every field this runbook might touch (listed in step 6), the registry's `sku`, and the private DNS zones already in the resource group. Hash it (sha256) and record the hash in the window log. Restores use this file only, and the hash is checked first.
   b. Run `az resource list -g rg-textvideo-dev -o json` to produce `PRE_APPLY.json`. Every private DNS zone already listed there is passed to the template as `preexistingDnsZones`, so it is referenced, never created, re-tagged or deleted.
   c. List the rollback targets: the old API app, its jobs and the old environment, by full resource ID.
0b. **Teardown manifest (offline), right after apply.**
   - **Before the what-if,** `scripts/a18_teardown_manifest.py preflight PRE_APPLY.json PREEXISTING.json` refuses if any private DNS zone the template would create already exists but is missing from `preexistingDnsZones`. That way a shared zone can never be PUT and re-tagged.
   - **After apply,** run `az resource list` again to produce `POST_APPLY.json`. The tool then builds `r4-a18-resource-ids.json` from the pre-apply inventory, the outputs of **every window deployment** (private network, `ca-textvideo-api-priv` and `caj-textvideo-synthetic-priv`, pre-review M-3), the post-apply inventory, the rollback targets and the proposed retirement list. It has three disjoint allowlists:
   - **protected**: the template's protected IDs plus the rollback targets;
   - **windowCreated**: only IDs that did not exist before apply and carry this window's `release` and `windowEndUtc` tags;
   - **retirement**.

   The tool refuses on any overlap, on reuse of anything that already existed, and on a rollback target proposed for retirement. Teardown deletes only `windowCreated`, and retirement deletes only `retirement`, each by exact ID.
1. **A18.3 preview (read-only):** what-if of `private-network.bicep` (with `windowEndUtc`), then of `roles-private.bicep`. Scott approves the exact output, with the capped cost (§7).
2. **A18.4 roles (role change):** apply `roles-private.bicep`. Verify that each assignment exists at exactly its scope, and that nothing broader was added (effective inventory, §4).
3. **A18.5 apply (Azure apply):** apply `private-network.bicep`, then deploy the **new** `ca-textvideo-api-priv` and `caj-textvideo-synthetic-priv` into `cae-textvideo-priv` from pinned digests, journey flags on and paid off. The old API is not touched.
4. **A18.6 inside checks (live, read-only plus one synthetic job):** for each dependency in §2, DNS resolves privately and the in-path operation works.
5. **Close and drain the old path (H2). Clients that "public access off" would cut off.** Each one is moved or finished **before** step 6:

   | Client | Uses | Handling |
   |---|---|---|
   | Old API `ca-textvideo-api-dev` | Blob, Table, Queue | **Close its ingress explicitly** (`az containerapp ingress disable`, recorded so rollback can re-enable it). Scaling to zero does not close ingress. Read back that ingress is disabled. |
   | Old worker and dispatch jobs in `cae-textvideo-dev` | Blob, Table, Queue | **Disable schedules and event triggers** (manual trigger only) and **drain**: `az containerapp job execution list` shows no running execution. Read back. |
   | R3 pilot job and the A20.2 collect job (old environment) | Blob `oneclip-pilot`, Table | **W1 completes first:** collect, A12 storage checks and settlement all happen before step 6 |
   | Settlement CLI (owner, Codespace) and Scott's G10 table role from his PC | Table (settlement keys are owner-entered) | Settlement completes before step 6. Afterwards, owner table access is only through a job in the VNet |
   | Evidence upload to `r3-evidence` and any `az storage` evidence step | Blob | Done and verified (§6) before step 6 |
   | CI / GitHub workflows | None today (deploy workflows are disabled) | Re-check at step 6 |

6. **Public access off (reversible), including ACR (H1).** The state to restore is the starting snapshot `r3-network-prechange.json` from step 0a (its hash is checked first). It is not re-recorded here. It holds:
   - storage: `publicNetworkAccess`, `networkRuleSet` (default action, bypass, IP and VNet rules);
   - vault: `publicNetworkAccess`, `networkAcls`;
   - **registry:** `publicNetworkAccess`, `networkRuleSet`, `networkRuleBypassOptions` (trusted services), `anonymousPullEnabled`, `dataEndpointEnabled`, `sku`.

   This is the starting snapshot from step 0a, not a fresh read. **Changed** by step 6, then restored from the snapshot and read back field by field:
   - storage `publicNetworkAccess`;
   - vault `publicNetworkAccess`;
   - registry `publicNetworkAccess`, `networkRuleBypassOptions` and `anonymousPullEnabled`;
   - registry `sku`, via the separate SKU steps.

   **Left intact**, and read back to confirm they are unchanged: storage `networkRuleSet`, vault `networkAcls`, registry `networkRuleSet` and `dataEndpointEnabled`.

   Then, **each its own approval**:
   ```
   az storage account update -g rg-textvideo-dev -n sttextvideo1794671698 --public-network-access Disabled
   az keyvault update -g rg-textvideo-dev -n kv-textvideo-1794671698 --public-network-access Disabled
   az acr update -g rg-textvideo-dev -n acrtextvideo1794671698 --public-network-enabled false --allow-trusted-services false --anonymous-pull-enabled false
   ```
   `anonymousPullEnabled` is set to false (read back) in the same step. `dataEndpointEnabled` is left as recorded: the private endpoint serves the data endpoint through `privatelink.azurecr.io`, and §8 restores the recorded value either way.
   Read each back. **Only now** run the "outside is denied" half of §2, **authenticated**, for every dependency (Blob, Table, Queue, Vault, ACR), and repeat the inside checks for every dependency, so both halves are proven after cutover. Each outside check uses **the same identity and the same operation** that just succeeded inside, so a denial proves the network path, not a missing permission.
7. **Rollback proof inside the window, before anything is retired (Scott, 2026-12-02, ChatGPT Q3).** The old API runs in `cae-textvideo-dev`, which has no VNet, so it can reach storage only over the public endpoint (pre-review M-2). The proof is therefore the real §8 sequence, by exact ID from `r4-a18-resource-ids.json`, each step read back:
   1. restore public access on storage, vault and registry from the step 0a snapshot;
   2. re-open the old API's ingress with its recorded settings;
   3. check it serves a signed-in, read-only request (`GET /projects/{id}/jobs/{job}` for an existing job);
   4. close its ingress again;
   5. turn public access off again with the step 6 commands, and repeat the step 6 outside-denial checks.

   The result is recorded in the window log. **Retirement stays held until this passes.** A read-back of resources alone is not rollback proof.
8. **A18.7 retirement (deletion).** Only after steps 6 and 7 pass, and only for exact IDs listed in `r4-a18-resource-ids.json`. Delete the deferred R3 pilot items per A7.3 §4 row 8. **Before** any deletion, verify the evidence copy (§6). **Hold every deletion** if any proof is missing.

## 6. Evidence stays recoverable (H3)
- **Location:** a private container `r3-evidence` in the existing storage account `sttextvideo1794671698`. The account and the container are in `protectedResourceIds` and outside every teardown list; window teardown deletes only the IDs the network template created.
- **Contents:** the R3 clip (sha256 `A9AB75E4…D88F`, 979,963 bytes) and the receipts, listed with their byte counts and sha256 in an `r3-evidence/SHA256SUMS.txt` manifest.
- **Manifest pinned independently (re-review R4-08).** The manifest itself has sha256 `9143bb2da8911743cbf3aefec3bc6cc7c56317b7268f72555567badd18ff4e3e` (67 lines, 68 files). All 68 matched on Scott's PC on 2026-12-02. The evidence check verifies this hash before trusting any line of the manifest.
- **Surviving reader.** The check never depends on anything the window creates or removes. It is an **owner-run `evidence-check` script on Scott's PC**, signed in as Scott, whose effective role is **Storage Blob Data Reader on `r3-evidence` only** (verified in the §4 inventory). It downloads each named blob in full (`az storage blob download --auth-mode login`), and prints the byte count and sha256 of each, compared against the manifest.
- **When it runs:**
  1. **Before step 6** (public route): full download, byte count and hash match.
  2. **During the window:** no evidence read (re-review R4-08). No identity in the new environment is granted any role on `r3-evidence`. The private Blob route is proven by the §2 Blob checks on `videos`, using the API and worker identities. Evidence survival is proven only by checks 1 and 3, with the owner's own reader.
  3. **After window teardown** (public access restored per §7 order): the owner script again, full download, byte count and hash match.
- **Restoring an ACL is not proof.** Only a full authenticated read with matching bytes and hashes counts. If check 3 fails, run the rollback in §8 first; the evidence is never deleted, and no further deletion proceeds.

## 7. Cost and the window (D29, M5)
**One capped, all-in estimate per window day** (eastus list prices, unverified until the A18.3 what-if and the pricing calculator):

| Item | Day 1 | Each later day |
|---|---|---|
| NAT gateway (~$0.045/h; a partial hour bills as a full hour) | $1.08 | $1.08 |
| Five private endpoints (~$0.01/h each) | $1.20 | $1.20 |
| Static public IP | $0.12 | $0.12 |
| Five private DNS zones (monthly charge; assume one full month each, billed once) | $2.50 | $0.00 |
| ACR Premium uplift over Basic (D10) | $1.50 | $1.50 |
| Container Apps consumption, Log Analytics, data processing | ≤ $0.10 | ≤ $0.10 |
| **Total** | **≤ $6.50** | **≤ $4.00** |

**Cap (pre-review M-B, one all-in figure):** $6.50 for a one-day window, all in, including the DNS zones' monthly charge. That is above the separate $5 Azure limit used for the R3 pilot (A9), so **the window needs Scott's approval of the $6.50 cap at the A18.3 preview**, or a cheaper plan. The A18.3 what-if and pricing calculator confirm it before any apply. Windows are one day by default.

- **Hard window end.** `windowEndUtc` is required by the template (exactly a `YYYY-MM-DDTHH:MM:SSZ` string; the template checks its length only) and tagged on every created resource. A window is at most 24 hours. The end is enforced by the owner window script (B7), which refuses to start a window whose `windowEndUtc` is not a valid UTC time within 24 hours of now, and starts teardown at that time. Until that script exists and is reviewed, the hard end is procedural. At `windowEndUtc`, teardown starts whatever state the checks are in.
- **Teardown order (always the same):**
  1. **re-enable public access first** on storage, vault and registry, restoring exactly the values in `r3-network-prechange.json`, and read each back;
  2. switch Studio back to the old API (§8) if the window ends early;
  3. delete only the IDs in the template's created outputs (endpoints, zones, VNet links, NAT, IP, NSGs, VNet, new environment and the new apps), each read back as gone;
  4. return ACR to the SKU in the starting snapshot (`--sku <snapshot sku>`), after its private endpoint is gone, and read back;
  5. run evidence check 3 (§6).
- **Estimate, not a limit:** $6.50 is a list-price estimate until the A18.3 what-if and the pricing calculator confirm it, and Scott decides the cap at A18.3. The template cannot enforce cost or the deadline. The B7 window script does that: it refuses to open a window without a valid `windowEndUtc` within 24 h, and starts teardown at that time. Until that script exists and is reviewed, no window opens.
- **Shutdown is verified**, not assumed: every created ID reads back as not found, ACR reads back with the snapshot SKU and public access restored, and the next day's cost view shows no network line items.
- **D29 decided: (a)**, run the private network only in approved test windows. **Recommendation unchanged: (a).** The templates are idempotent, so redeploying for each window is cheap.

## 8. Rollback (in this order)
- **Re-enable public access first** on storage, vault and registry, exactly as recorded in `r3-network-prechange.json`, and read back.
- **Re-open the old API's ingress** (`ca-textvideo-api-dev`, by exact ID) with the recorded settings, restore its old job triggers if they were changed, and restore the old `VITE_VIDEO_API_ORIGIN`. The old app was never redeployed or moved, so nothing needs rebuilding.
- **Close the new API's ingress** (`ca-textvideo-api-priv`) and stop the new worker job's triggers; drain executions.
- Leave the new network resources in place for diagnosis, or delete them by exact ID (deletion is its own approval).
- No data moves in A18, so rollback loses nothing.

## 9. Which acceptance checks need live Azure approval
| Check | Gate |
|---|---|
| Template compile, validator, dependency map ↔ template consistency, evaluated NSG rules | Offline (done in this branch) |
| What-if output and capped cost | Read-only live (approval to run) |
| Effective role inventory | Read-only live |
| Role assignments exist at exact scope | Role change + read-only verify |
| Private DNS resolution, in-path access, per dependency | Live test |
| Old ingress closed, schedules off, executions drained | Azure change (reversible) + read-back |
| Public access off / on, per resource, including ACR | Azure change (reversible), one approval each |
| Outside denial, authenticated, per dependency, after cutover | Live test |
| Evidence copy recoverable before, during and after the window | Read-only live, plus approved deletions in between |
| Retirement by exact ID | Deletion |
| Owner journey through the private environment (A17) | Live test |
