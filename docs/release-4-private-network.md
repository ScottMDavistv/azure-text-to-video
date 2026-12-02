# Release 4 · A18: private Blob + VNet for the Studio/API/worker path

Status: OFFLINE DESIGN AND TEMPLATES ONLY. Nothing here has been deployed. Every live step below is its own approval.
- **Decisions this rests on (Scott, 2026-12-01 ~22:25 MT):** D10 (ACR Premium with a private endpoint, only during test windows), D11 (IP-restricted API ingress with Entra sign-in) and D29 (test windows).
- **D29 decided:** test windows only (see §7).

## 1. Facts that shape the design
- **The current environment can't be converted.** A Container Apps environment's network type is fixed when it's created, and NAT-gateway egress needs a workload-profiles environment. So the private path uses a **new** environment, `cae-textvideo-priv`, in a new VNet. `cae-textvideo-dev` stays unchanged until cutover is verified.
- **ACR private endpoints need Premium (D10).** Before each window's apply, an owner command switches the registry to Premium (`az acr update -n acrtextvideo1794671698 --sku Premium`). After the window, once the registry endpoint is removed, it goes back to Basic (`--sku Basic`). Each is its own approval. Pulls stay managed-identity only, with digest-pinned images.
- **Templates never re-PUT existing resources.** Public network access on storage and Key Vault is switched by a separate owner command with PATCH semantics (§5, step 6). It is reversible with one command, so the templates never rewrite the existing storage account or vault.

## 2. Dependency map (every dependency the real Studio path uses)
| # | Dependency | Used by | Path after A18 | Live check (each separately) |
|---|---|---|---|---|
| 1 | Blob: container `videos` (private MP4s) | API (stream), synthetic worker (write) | Private endpoint `pe-textvideo-blob` + `privatelink.blob.core.windows.net` | (a) From the environment, the blob FQDN resolves to 10.40.4.x. (b) The owner's download through Studio works. (c) From outside the VNet, a blob GET with valid credentials is denied (public access off). |
| 2 | Table: `VideoJobs` (jobs, drafts, membership, finance ledger) | API, worker, settlement | `pe-textvideo-table` + `privatelink.table…` | Same three checks, **run separately for Table**. |
| 3 | Queue: `textvideo-synthetic` (synthetic only) | API (send), worker (process) | `pe-textvideo-queue` + `privatelink.queue…` | Same three checks for Queue. The legacy `textvideo-jobs` queue gets no new role. |
| 4 | Key Vault | Collect job (optional media URL secret) and settlement keys. Not used by the synthetic Studio path. | `pe-textvideo-vault` + `privatelink.vaultcore.azure.net` | Resolves privately. A `get` with the right identity works; a different identity is denied; outside access is denied. |
| 5 | ACR | Environment image pulls | **D10:** private endpoint `pe-textvideo-registry` + `privatelink.azurecr.io` (Premium during the window); managed-identity AcrPull, digest-pinned | The registry and its data endpoint resolve to 10.40.4.x from the environment; a pull by managed identity works; an anonymous pull is denied; with registry public access off, a pull from outside is denied. |
| 6 | Entra ID (token validation keys, sign-in) | API, Studio | Public, through the NAT egress IP | Sign-in works. A token from another tenant or audience is refused (existing tests). |
| 7 | Azure Monitor / Log Analytics | Environment logs | Public ingestion through the platform (no AMPLS in R4; recorded) | Console logs appear for one job. |
| 8 | Fal (`queue.fal.run`, `*.fal.media`) | **Not used in R4** (paid off). The collect job only does one GET of `*.fal.media`. | Public, through the NAT IP, behind the app allowlist | No Fal request is sent by Studio (Fal dashboard check in A17). |
| 9 | Studio SPA → API ingress | Scott's browser | **D11:** external ingress on `cae-textvideo-priv`, IP-restricted to Scott's IP, Entra bearer required | From Scott's IP with sign-in: OK. From another IP: refused at ingress. Without a token: 401. |

## 3. Templates (this branch)
- `infra/private-network.bicep` (new resources only; parameter `ownerIngressIp` required for ingress):
  - VNet `vnet-textvideo-dev` (10.40.0.0/16);
  - `snet-cae` (/23, delegated to `Microsoft.App/environments`, NAT, NSG);
  - `snet-pe` (/24, NSG allowing only VNet:443);
  - NAT gateway with a static IP;
  - five private endpoints (blob, table, queue, vault, registry), each with its own `privatelink` zone and VNet link;
  - the new environment.
  - It creates only new resources.
- `infra/roles-private.bicep`:
  - Every data role is scoped to **one** container, table or queue.
  - The API gets Table Data Contributor (VideoJobs), Queue Message Sender (synthetic queue) and **Blob Data Reader** (`videos`). The API only reads and streams video.
  - It also creates the synthetic-only queue inside the existing account. That is the one new item inside an existing resource; it is empty and changes nothing else.
  - A new `id-textvideo-synthetic-worker` gets Queue Data Contributor (on the synthetic queue only; it renews message visibility while rendering), Blob Data Contributor, Table Data Contributor, and AcrPull on the registry.
  - No role at storage-account, resource-group or whole-vault scope.
- **NSG on the environment subnet:** allows TCP 443 inbound from `ownerIngressIp`/32 only. An external workload-profiles environment takes ingress on nodes in this subnet, so without that rule the default DenyAllInBound would block the API. With an empty `ownerIngressIp`, no rule is created, so the API stays unreachable (fails closed).
- **Not in templates:**
  - Removing the older, broader assignments (the API's vault-wide Key Vault Secrets User; pilot roles after A14). Each is a separately approved `az role assignment delete`, verified afterwards.
  - Reviewing `sp-textvideo-github-dev` (Contributor + AcrPush). That is recorded here and decided separately.

## 4. Before rollout: role inventory and the API's new address
- **Role inventory (read-only):** `az role assignment list --assignee <api principal> --all` and the same for the worker identities. Every assignment broader than the scopes in §3 is listed for removal (role change, verified afterwards). If an account-wide storage role stays, the narrow scopes mean nothing.
- **Legacy queue path:** the API's legacy `/jobs` route (and `enqueue_job` to `textvideo-jobs`) stays closed because no `API_ACCESS_TOKEN` is deployed. A18.6 confirms it returns 503, and no role on `textvideo-jobs` is granted.
- **The API's address changes.** Moving the API to `cae-textvideo-priv` gives it a new FQDN. Studio runs on Scott's PC at `http://localhost:5173` (the Entra SPA redirect URI, unchanged). Only `VITE_VIDEO_API_ORIGIN` changes to the new API origin. Browser calls go cross-origin, so the API's CORS settings must allow exactly `http://localhost:5173` (checked at A18.5). The ingress IP restriction is re-applied with the same owner IP. Rollback restores the old `VITE_VIDEO_API_ORIGIN`.

## 5. Rollout order (each step is its own approval)
1. **A18.3 preview (read-only):** what-if of `private-network.bicep`, then of `roles-private.bicep`. Scott approves the exact output, with the cost delta (§7).
2. **A18.4 roles (role change):** apply `roles-private.bicep`. Verify that each assignment exists at exactly its scope, and that nothing broader was added.
3. **A18.5 apply (Azure apply):** apply `private-network.bicep`, then redeploy the API and synthetic worker into `cae-textvideo-priv` from pinned images, with the journey flags on and paid off. Studio is still served the same way.
4. **A18.6 checks (live, read-only plus one synthetic job):** run every check in §2, row by row.
5. **Clients that "public access off" would cut off.** Each one is moved or finished **before** step 6:

   | Client | Uses | Handling |
   |---|---|---|
   | `cae-textvideo-dev` API and worker jobs | Blob, Table, Queue, Key Vault | Replaced by the private environment in step 3; stopped (min replicas 0, no executions) before step 6 |
   | R3 pilot job and the A20.2 collect job (old environment) | Blob `oneclip-pilot`, Table | **W1 completes first:** collect, A12 storage checks and settlement all happen before step 6 |
   | Settlement CLI (owner, Codespace) and Scott's G10 table role from his PC | Table, Key Vault (read keys) | Settlement completes before step 6. Afterwards, owner table access is only through a job in the VNet |
   | Evidence upload to `r3-evidence` and any `az storage` evidence step | Blob | Done before step 6 |
   | CI / GitHub workflows | None today (deploy workflows are disabled) | Re-check at step 6 |

6. **Public access off (reversible).** First record the current state to `r3-network-prechange.json` (read-only): the storage `publicNetworkAccess` and `networkRuleSet`, and the vault `publicNetworkAccess` and `networkAcls`. Then:
   ```
   az storage account update -g rg-textvideo-dev -n sttextvideo1794671698 --public-network-access Disabled
   az keyvault update -g rg-textvideo-dev -n kv-textvideo-1794671698 --public-network-access Disabled
   ```
   Then run the "outside is denied" half of §2 again.
7. **A18.7 cleanup (deletion):** retire the old environment's apps and jobs only after step 6 passes. Delete the deferred R3 pilot items per A7.3 §4 row 8. **Before** any deletion, verify the evidence copy (§6).

## 6. Evidence stays recoverable
- **Location:** a private container `r3-evidence` in the same storage account, outside every teardown list. Uploading to it is its own approved write.
- **Contents:** the R3 clip (sha256 `A9AB75E4…D88F`) and the receipts.
- **Who runs the check:** a one-shot `evidence-check` job in `cae-textvideo-priv`. Its identity has Blob Data Reader on `r3-evidence` only. It prints the sha256 of each named blob and nothing else. This is added with the owner scripts (B7), and its role is its own approval.
- **Check before cleanup:** the `evidence-check` job, through the private endpoint, compares the hashes.
- **Check after cleanup:** repeat. If it fails, run the rollback in §8 first; the evidence is never deleted.

## 7. Cost: decision D29 (new)
**Estimate, not verified** (confirm with the Azure pricing calculator at the A18.3 preview), eastus list prices:
- NAT gateway: about $0.045/h, about $33/month, plus per-GB processing.
- 4 private endpoints: about $0.01/h each, about $29/month.
- Static public IP: about $3.65/month.
- 4 private DNS zones: about $2/month.

**Total:** about **$65–70/month** if left running, above the **$50/month** subscription budget. Azure bills a partial hour as a full hour for NAT.

**D10 adds** ACR Premium (about $1.67/day, unverified) and a fifth endpoint while the window is up. Together that's an estimated $115–120/month if left running, or about $4–5/day per window.

**D29 options (decided: (a)):**
- **(a)** Run the private network only in approved test windows. Deploy for the A18.6/A17 window, then tear the network down (about $2–3 per day while up).
- **(b)** Raise the budget.
- **(c)** Keep it up and accept the overrun.

**Recommendation: (a).** The templates are idempotent, so redeploying for each window is cheap.

**Order matters for (a):** always **re-enable public access first** (restoring the recorded pre-change state), then delete the endpoints and NAT. Otherwise nothing, including the evidence copy, can reach the data until an owner re-enables access.

## 8. Rollback (in this order)
- Re-enable public access exactly as recorded in `r3-network-prechange.json` (storage `publicNetworkAccess` and `networkRuleSet`, vault `publicNetworkAccess` and `networkAcls`).
- Point the API and worker back to `cae-textvideo-dev` by redeploying their templates with `environmentName=cae-textvideo-dev`, and restore the old `VITE_VIDEO_API_ORIGIN`.
- Leave the new network resources in place for diagnosis, or delete them (deletion is its own approval).
- No data moves in A18, so rollback loses nothing.

## 9. Which acceptance checks need live Azure approval
| Check | Gate |
|---|---|
| Template compile, validator, dependency map ↔ template consistency | Offline (done in this branch) |
| What-if output and cost delta | Read-only live (approval to run) |
| Role assignments exist at exact scope | Role change + read-only verify |
| Private DNS resolution, in-path access, outside denial, per dependency | Live test |
| Public access off / on | Azure change (reversible) |
| Evidence copy recoverable before and after cleanup | Read-only live, plus approved deletions in between |
| Owner journey through the private environment (A17) | Live test |
