# Release 4.4 hosted Studio rollback

The rollback target is the previous **approved working hosted route**, restored with both paid and synthetic intake closed. Use the 4.3 route only if the separately approved packet proves it is that baseline. Do not assume 4.1 and do not delete an app, revoke a grant, terminate a job, replay a provider request, or reopen intake in this flow.

## Prepare one owner-approved rollback packet

- Pin the exact current (forward), closed-current (quiesced), and closed-prior (restored) gateway and private API resource IDs, revisions, image digests, Studio HTTPS origin, and SHA-256 of each complete non-secret route/configuration projection. The closed revisions must be staged or deterministic and approved; do not accept an unpinned revision after applying. The projection must cover the upstream and route bindings, traffic weights, owner/project, ingress, intake mode, and any paid worker enablement, not just image digests.
- Pin the project ID and all jobs capable of writing in the original and restored routes. Include any other reachable writer in the inventory; a bare list of Azure app names, manual-trigger labels or empty first page is not clearance.
- Approve the exact SHA-256 of the UTF-8 plan, separate from the plan file itself, and an explicit UTC restore window. Leave room for rollback after the forward-test cutoff. Use only the approved versioned fields in `read_plan`; never add credentials, tokens, signed URLs, prompts, or raw service logs to the plan or status output.
- Prove that the approved operator has exclusive coordination with every other editor and job starter. A read-back is not an atomic lock. The adapter must establish that coordination, recheck the exact target and conditional version immediately before each write, and hold if that guarantee is unavailable.

## One coordinated restore

The entry point is `coordinate_restore(plan_bytes, approved_sha256, reviewed_operator, clock=utc_clock)`. The coordinator runs this sequence on one invocation:

1. Validate the approval and time, then read the current route under the same attempt and prove it matches the pin. A healthy route already verifiably restored and closed takes no write.
2. Quiesce paid and synthetic intake in a guarded operation. Re-read using the same attempt; require the pinned quiesced state, private API and a healthy route that returns the exact no-write `503 studio_intake_paused`. A generic timeout or 503 does not prove the fence.
3. Verify complete job and execution inventories against the plan. Manual workers must also be unable to start during restore. Permit terminal jobs, drafts not eligible to dispatch, or unresolved jobs with durable proof that only reconciliation is possible. Hold if any active execution, queued write, duplicate, unknown job, or incomplete inventory is present. Do not cancel or replay work.
4. Restore just the pinned prior configuration, with both intake fences still closed, using the fresh scoped version check. Re-read the exact route, definite refusal, writer fences and identical job/execution inventory. If verification fails, do not reopen or repeat the restore; investigate the final state from fresh evidence.
5. A report of `restored_closed` is not permission to reopen. A `hold` with `closed_verified=false` requires inspecting the observed live state; a failed response alone cannot prove intake is closed. Retain the exact job, reservation, and provider records.

## Adapter boundary and verification

`v44_hosted_restore.py` implements the coordinator and strict plan/evidence checks. It intentionally does **not** include a live Azure adapter, obtain a lease, issue real probes or mutate Azure. The tested adapter is a deterministic offline fixture. A production adapter must show how it will obtain the complete, fresh observations in the same attempt and enforce its guarded writes; review that adapter, exact plan, and read-backs before letting the operator run it live. In particular, its safe refusal probe must be independently proven unable to create or queue a job even if the fence is missing. Do not point a real mutating job request at a route to see if it is fenced.

Run the offline tests without network access:

```sh
env -i PATH="$PATH" HOME=/tmp PYTHONPATH=scripts unshare -rn python3 -B -m unittest -v test_v44_hosted_restore
```
