# v4.3 one-start coordinator: offline candidate, no live transport

Run with `PYTHONPATH=backend python -m pytest -q backend/tests/test_v43_private_collector_harness.py`.
The launcher is coordinator-only. The tested API and worker OCI payloads and
their hashes are unchanged. This delta modifies only the control-side readback
helper and adds the local launch gate plus its tests. No Azure, GitHub, or Fal
client or launching CLI is supplied.

## Invariants

- An exact approval binds the job, tenant, plan, wave schedule, deadline and the
  identity of the pre-existing private journal directory. Parent directory
  selection must be trusted by the launcher owner. The job ID is the claim key
  even if someone changes the plan hash.
- Immediately before the start, read tenant/subscription, the exact job and
  container settings, attached managed identity, environment subnet, independent
  topology evidence and the complete exact job execution listing. Reject drift,
  pagination, any active or completed execution anywhere in the fresh job's history, and an unfinished
  preceding wave. The runtime independently rechecks the original execution. Final acceptance
  must use the coordinator's batch wrapper, which rechecks every job's entire
  history after the final log and rechecks freshness before returning evidence.
- Before the first seed job, capture the independently read policy for the exact
  Azure registry. Bind the first registry observation to the plan and schedule
  and never replace it on subsequent waves. Re-read it after all jobs finish;
  compare authorization mode and ARM audience before returning any evidence.
- Persist an exclusive first intent and sync its directory before invoking a
  single injected start. A timeout, malformed/ambiguous response, deadline or
  missing journal receipt holds permanently for that slot; never replay a start
  to get a better response. If disk fails after dispatch, keep the original
  intent and reconcile the exact execution independently without another start.
- The exact JSON 200 response with matching execution name and full resource ID
  can become a durable acknowledgment consumed by the existing readback tool.
  A documented-shaped delayed response persists its original operation URL before
  any bounded GET. Only an exact result for the original job can become an ACK.
  Before any start verify zero records; after it verify exactly one in complete job history.
  Older runs are never filtered out, and the newest execution cannot stand in for the original response.

## Before live use

Bind real, reviewed CLI/REST transports, an approved budget and dates, the
exact reviewed topology, and a single operator for the whole window. Confirm
the body/execution and original headers from the Azure start transport while
logging no token. The [Azure 2025-01-01 API](https://learn.microsoft.com/en-us/rest/api/resource-manager/containerapps/jobs/start?view=rest-resource-manager-containerapps-2025-01-01)
documents a 202 with a Location header but does not promise an execution ID in
that response. The local adapter accepts only pinned, same-subscription East US
Container Apps Job operation routes with the exact API version. At most six
GETs are made on the original result/status URLs; conflicting headers, redirects
and opaque success without a matching execution ID all hold. The transport must
honor the deadline and use no automatic POST retry. Confirm actual operation URL
and response shapes in a separately approved job; this is not a live transport.
Never guess an execution ID from a listing.
Independently prove the outside cohort and its registry bootstrap, and preview
physical changes/cost before the owner approves any launch.
