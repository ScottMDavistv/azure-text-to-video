# Hosted 4.4 rollback: Azure evidence contract

**HOLD on live automated rollout/restore.** The offline manifest is not an
Azure write adapter. Microsoft's [Container Apps Get, 2025-07-01](https://learn.microsoft.com/en-us/rest/api/resource-manager/containerapps/container-apps/get?view=rest-resource-manager-containerapps-2025-07-01)
and [Update, 2025-07-01](https://learn.microsoft.com/en-us/rest/api/resource-manager/containerapps/container-apps/update?view=rest-resource-manager-containerapps-2025-07-01)
do not establish the necessary ETag/If-Match contract. This does not prove
Azure ignores If-Match. Do not substitute an unconditional PATCH, ARM what-if,
a resource lock, or a Blob lease other writers can ignore. Per-resource
conditional PATCH would not make a two-app transition atomic.

## Collect only after approval for the exact scope

1. Independently confirm the prior 4.3 and intended 4.4 route, tenant,
   subscription, owner/project and every launch authority. Anchor the plan
   digest. The observed closed state must carry the approved images,
   app/revision names and configuration projections.
2. The discovery module produces exact ARM GET targets from the plan: group
   app/job listings, app configuration and revisions, and scoped jobs and
   executions. Disable redirects, pin subscription and tenant, bind status
   and request IDs to requests, and cap body sizes/pages. The continuation
   gate allows only the same HTTPS host, exact path and API version with one
   opaque skip token. A different live shape is an explicit HOLD. Record
   IDs, timestamps, counts and redacted projections, not tokens, pagination
   links or raw specs. Validate every row's exact scope, type and uniqueness.
   Group listings cannot prove writer completeness; inventory other
   schedulers, environments, workflows, identities, operators and legacy
   entries independently.
3. Inspect active revisions, traffic weights, labels, startup overrides and
   internal-only API ingress. Verify gateway STUDIO_DURABLE_MODE=owner-reads
   and API STUDIO_INTAKE_PAUSED=true plus STUDIO_HOSTED_FAL_ENABLED=false.
   Verify a separate worker-start fence: manual trigger type alone is no
   fence. Enumerate all executions that could still be active and every
   approved project-job row via private paginated reads. Do not dequeue,
   delete stale jobs, terminate workers, or re-dispatch unknown outcomes.
   Only durable proof a job cannot dispatch permits reconciliation-only.
4. Sign in and read the bound project via the exact restored route. Gateway
   405 is distinct from the private API's 503 studio_intake_paused. A GET
   does not prove the API refuses writes. Do not post a valid job as a gate
   check: if the fence failed that would write. Use a reviewed probe that
   exercises the same guard and cannot write in either fence state, or a
   separately approved disposable zero-spend test with an independent
   downstream write block. This module does neither.
5. Separately demonstrate stale-validator rejection without mutation using
   the exact API operation/version in a disposable window. Record the
   authorized success, stale-request negative and verified unchanged state.
   Demonstrate exclusive fencing of every writer throughout read-back and
   mutation and that each intermediate two-app state keeps both effective
   fences. Any uncertain write holds without replay. Until those proofs,
   there is no live adapter, deployment, or reopening.
