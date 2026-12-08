# v4.3 Azure window closeout — read-only plan, not a deletion list

## Window outcome

The isolated foundation, closed API revision and manual synthetic worker were
staged. The image transfer completed. The five private endpoint configurations
and six DNS records were checked. The test stopped before live data-plane
probes, synthetic prompt-to-download, or Studio cutover. Studio remained on
the working 4.1 route throughout; this is **not** a rollback or an intake reopen.
Fal was not invoked. The temporary staging writer and readers were disabled
and confirmed with zero passwords; do not claim that prior bearer tokens were
actively revoked. No live acceptance gate was satisfied by offline runs.

## Before asking for an exact cleanup approval

1. Re-read the approved tenant/subscription, job definitions and executions, the
   4.1 serving route and the two resource group inventories. Protect anything
   not proven to belong to this window. Compare exact resource IDs, dependency
   ownership and deployment history against the retained foundation, publisher,
   runtime and endpoint receipts; resource names alone are not proof. Confirm
   the manual publisher and staged API/worker aren't being used by another run.
   A new execution, controller, linked source or ambiguous receipt is HOLD.
2. Check content preservation. Inspect only the run-owned target Blob container
   and Table manifest necessary to establish whether a clip or required evidence
   exists. Verify any video Scott wants is recoverable from a private location
   outside the teardown scope, with its hash and an authorized read-back. Do not
   delete anything if preservation cannot be verified. The earlier 4.1 acceptance
   clip, 4.1 private Blob and working job table are not in scope. The original R3
   pilot is historical and must not be replayed.
3. Prepare a private evidence index containing the candidate PR head, image
   digests, Azure resource/endpoint/publisher receipts, zero-in-flight readback,
   preservation outcome, each proposed deletion and its dependency order.
   Record evidence hashes. Do not copy secret values, authorization headers,
   signed URLs, diagnostic raw bodies or production video into the package.
4. Present one exact, separately approved deletion proposal inside the
   verified isolated scope. No deletion based on this document. Prefer
   per-resource ownership proof to deleting resource groups. Recheck exact IDs,
   activity, baseline route and preservation immediately before any approved
   action. Then verify the expected objects are gone and 4.1 is still untouched.

## Candidate dispositions, pending independent readback

| Scope | Candidate disposition |
| --- | --- |
| Isolated manual publisher, API and worker | Candidate for removal after no running execution, evidence and exact ownership are verified. Do not start or replay. |
| Isolated ACR, Storage, Vault, endpoints, DNS and VNet/environment | Candidate for per-resource teardown only after provenance, dependencies and preservation. The registry and private networking are the known retained cost items, not a reason to widen scope. |
| Platform-managed resources | Read by metadata and prove ownership. No direct deletion of platform-managed resource groups or unknown child resources. |
| Working 4.1, original private footage/Blob/table, dev resource group and existing Basic registry | Protect. No changes to their network, permissions, keys, routes, videos, jobs or base registry. |
| Disabled temporary dev registry staging maps/tokens and run-named image revisions | Record separately. Do not delete from a shared dev scope without exact separate approval. Do not re-enable or issue credentials. |

## Starting the next two-hour session

Get the final offline review and standard CI on the exact candidate, pin the
actual executable images, and check the isolated dependency state afresh.
If teardown occurred, preview re-provisioning rather than assuming old targets
or evidence can be reused. Estimate the window plus retained-resource costs
and get the next exact approval. Reserve recovery time; if the private checks
don't pass before cutoff, never switch Studio.

### Re-provisioning after teardown

- Preserve the exact tested OCI archives and publisher receipts privately outside
  Azure before deleting the run-owned registry or relying on a replacement.
- The [pinned Bicep template](https://github.com/ScottMDavistv/azure-text-to-video/blob/7adb5497afca15c23e7e7ba1517e346f9be18ca1/infra/a18-window-data.bicep#L61-L74)
  enables soft delete and purge protection. A deleted Vault name stays reserved
  during retention (90 days by default); do not plan to purge it or reuse it.
  Before the next window, select a fresh run-specific Vault name, rebind the
  resource ID, endpoint/DNS, role and canary scope, and regenerate the preview
  and evidence pins. [Microsoft Key Vault soft-delete guidance](https://learn.microsoft.com/en-us/azure/key-vault/general/soft-delete-overview).
- After terminal deletion of the Container Apps environment, read back its
  platform-managed group. Report any unexpected remnants separately rather than
  deleting that group directly or changing the shared dev registry.
