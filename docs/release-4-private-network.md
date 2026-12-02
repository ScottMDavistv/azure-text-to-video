# Release 4 · A18: private Blob + VNet for the Studio/API/worker path

Status: OFFLINE DESIGN AND TEMPLATES ONLY. Nothing here has been deployed. Every live step below is its own approval.
- **Decisions this rests on (provisional):** D10 (ACR stays Basic as a recorded exception) and D11 (IP-restricted API ingress with Entra sign-in).
- **New decision:** D29 (cost window, see §6).

## 1. Facts that shape the design
- **The current environment can't be converted.** A Container Apps environment's network type is fixed when it's created, and NAT-gateway egress needs a workload-profiles environment. So the private path uses a **new** environment, `cae-textvideo-priv`, in a new VNet. `cae-textvideo-dev` stays unchanged until cutover is verified.
- **ACR private endpoints need Premium.** The registry stays Basic. Pulls use a managed identity with AcrPull scoped to the registry, and anonymous pull stays off. The registry isn't on the data path: it serves only digest-pinned images.
- **Templates never re-PUT existing resources.** Public network access on storage and Key Vault is switched by a separate owner command with PATCH semantics (§4). It is reversible with one command, so the templates never rewrite the existing storage account or vault.

## 2. Dependency map (every dependency the real Studio path uses)
| # | Dependency | Used by | Path after A18 | Live check (each separately) |
|---|---|---|---|---|
| 1 | Blob: container `videos` (private MP4s) | API (stream), synthetic worker (write) | Private endpoint `pe-textvideo-blob` + `privatelink.blob.core.windows.net` | (a) From the environment, the blob FQDN resolves to 10.40.4.x. (b) The owner's download through Studio works. (c) From outside the VNet, a blob GET with valid credentials is denied (public access off). |
| 2 | Table: `VideoJobs` (jobs, drafts, membership, finance ledger) | API, worker, settlement | `pe-textvideo-table` + `privatelink.table…` | Same three checks, **run separately for Table**. |
| 3 | Queue: `textvideo-synthetic` (synthetic only) | API (send), worker (process) | `pe-textvideo-queue` + `privatelink.queue…` | Same three checks for Queue. The legacy `textvideo-jobs` queue gets no new role. |
| 4 | Key Vault | Collect job (optional media URL secret) and settlement keys. Not used by the synthetic Studio path. | `pe-textvideo-vault` + `privatelink.vaultcore.azure.net` | Resolves privately. A `get` with the right identity works; a different identity is denied; outside access is denied. |
| 5 | ACR | Environment image pulls | **Exception (D10):** public endpoint, managed identity AcrPull, digest-pinned | A pull by managed identity works; an anonymous pull is denied. |
| 6 | Entra ID (token validation keys, sign-in) | API, Studio | Public, through the NAT egress IP | Sign-in works. A token from another tenant or audience is refused (existing tests). |
| 7 | Azure Monitor / Log Analytics | Environment logs | Public ingestion through the platform (no AMPLS in R4; recorded) | Console logs appear for one job. |
| 8 | Fal (`queue.fal.run`, `*.fal.media`) | **Not used in R4** (paid off). The collect job only does one GET of `*.fal.media`. | Public, through the NAT IP, behind the app allowlist | No Fal request is sent by Studio (Fal dashboard check in A17). |
| 9 | Studio SPA → API ingress | Scott's browser | **D11:** external ingress on `cae-textvideo-priv`, IP-restricted to Scott's IP, Entra bearer required | From Scott's IP with sign-in: OK. From another IP: refused at ingress. Without a token: 401. |

## 3. Templates (this branch)
- `infra/private-network.bicep`:
  - VNet `vnet-textvideo-dev` (10.40.0.0/16);
  - `snet-cae` (/23, delegated to `Microsoft.App/environments`, NAT, NSG);
  - `snet-pe` (/24, NSG allowing only VNet:443);
  - NAT gateway with a static IP;
  - four private endpoints, each with its own `privatelink` zone and VNet link;
  - the new environment.
  - It creates only new resources.
- `infra/roles-private.bicep`:
  - Every data role is scoped to **one** container, table or queue.
  - The API gets Table Data Contributor (VideoJobs), Queue Message Sender (synthetic queue) and Blob Data Contributor (`videos`).
  - A new `id-textvideo-synthetic-worker` gets Queue Message Processor, Blob Data Contributor, Table Data Contributor, and AcrPull on the registry.
  - No role at storage-account, resource-group or whole-vault scope.
- **Not in templates:**
  - Removing the older, broader assignments (the API's vault-wide Key Vault Secrets User; pilot roles after A14). Each is a separately approved `az role assignment delete`, verified afterwards.
  - Reviewing `sp-textvideo-github-dev` (Contributor + AcrPush). That is recorded here and decided separately.

## 4. Rollout order (each step is its own approval)
1. **A18.3 preview (read-only):** what-if of `private-network.bicep`, then of `roles-private.bicep`. Scott approves the exact output, with the cost delta (§6).
2. **A18.4 roles (role change):** apply `roles-private.bicep`. Verify that each assignment exists at exactly its scope, and that nothing broader was added.
3. **A18.5 apply (Azure apply):** apply `private-network.bicep`, then redeploy the API and synthetic worker into `cae-textvideo-priv` from pinned images, with the journey flags on and paid off. Studio is still served the same way.
4. **A18.6 checks (live, read-only plus one synthetic job):** run every check in §2, row by row.
5. **Public access off (reversible):**
   ```
   az storage account update -g rg-textvideo-dev -n sttextvideo1794671698 --public-network-access Disabled
   az keyvault update -g rg-textvideo-dev -n kv-textvideo-1794671698 --public-network-access Disabled
   ```
   Then run the "outside is denied" half of §2 again.
6. **A18.7 cleanup (deletion):** retire the old environment's apps and jobs only after step 5 passes. Delete the deferred R3 pilot items per A7.3 §4 row 8. **Before** any deletion, verify the evidence copy (§5).

## 5. Evidence stays recoverable
- **Location:** a private container `r3-evidence` in the same storage account, outside every teardown list. Uploading to it is its own approved write.
- **Contents:** the R3 clip (sha256 `A9AB75E4…D88F`) and the receipts.
- **Check before cleanup:** download through the private endpoint and compare the hash.
- **Check after cleanup:** repeat. If it fails, run the rollback in §7 first; the evidence is never deleted.

## 6. Cost: decision D29 (new)
**Estimate, not verified** (confirm with the Azure pricing calculator at the A18.3 preview), eastus list prices:
- NAT gateway: about $0.045/h, about $33/month, plus per-GB processing.
- 4 private endpoints: about $0.01/h each, about $29/month.
- Static public IP: about $3.65/month.
- 4 private DNS zones: about $2/month.

**Total:** about **$65–70/month** if left running, above the **$50/month** subscription budget. Azure bills a partial hour as a full hour for NAT.

**D29 options:**
- **(a)** Run the private network only in approved test windows. Deploy for the A18.6/A17 window, then tear the network down (about $2–3 per day while up).
- **(b)** Raise the budget.
- **(c)** Keep it up and accept the overrun.

**Recommendation: (a).** The templates are idempotent, so redeploying for each window is cheap.

## 7. Rollback
- Re-enable public access (§4 step 5 with `Enabled`).
- Point the API and worker back to `cae-textvideo-dev` by redeploying their templates with `environmentName=cae-textvideo-dev`.
- Leave the new network resources in place for diagnosis, or delete them (deletion is its own approval).
- No data moves in A18, so rollback loses nothing.

## 8. Which acceptance checks need live Azure approval
| Check | Gate |
|---|---|
| Template compile, validator, dependency map ↔ template consistency | Offline (done in this branch) |
| What-if output and cost delta | Read-only live (approval to run) |
| Role assignments exist at exact scope | Role change + read-only verify |
| Private DNS resolution, in-path access, outside denial, per dependency | Live test |
| Public access off / on | Azure change (reversible) |
| Evidence copy recoverable before and after cleanup | Read-only live, plus approved deletions in between |
| Owner journey through the private environment (A17) | Live test |
