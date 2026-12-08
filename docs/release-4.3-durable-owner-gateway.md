# Release 4.3 durable owner-only Studio entry

Offline candidate for `ScottMDavistv/azure-text-to-video`, based on
`05c6c7458a52b9214b718f59bcecd9147e6a3474`.
Not a deployment, work dispatch, or live test authorization.

## What changes

The new app factory and Dockerfile are separate from the temporary read-only
gateway. The expected HTTPS origin is unchanged, but the sign-in shell no longer
relies on an owner IP allowlist or a temporary window expiry. The app accepts
project traffic only from the pinned Entra tenant, API audience, Studio client,
and exact owner object ID for the bound project. The private API keeps its
independent project and ownership checks. The gateway and API must be in the
same East US Container Apps environment; the API does not get external ingress.

- Stage in `owner-reads`. Unbound or unrecognized configuration refuses
  project access. There is no default that enables submissions.
- `owner-synthetic` adds four exact actions: create a draft, revise it,
  confirm its synthetic 300-second plan, and queue the confirmed job. It does
  not allow paid profiles, duplicate overrides, admin endpoints, or arbitrary
  forwarding. The queue action sends an empty request.
- The private API's independent intake setting remains closed by default.
  `privateOwnerGateway=true` with the temporary route off and no IP override
  lets the operator open intake while keeping API ingress internal. Mixed
  modes are invalid. An invalid deployment plan is not an instruction to
  close or otherwise change an app already running.
- The gateway does not start the worker. The existing synthetic worker
  remains manual. Keep both provider flags disabled and Fal off. This does
  not enable paid cloud renders.
- A connection failure or ambiguous result after a write is not proof that
  nothing happened. Inspect the original operation/job, never submit or start
  a second job to find out. Persist redacted receipts, not tokens or prompts.

## Offline verification

Keep the existing 325 temporary-gateway cases and run the new durable cases
separately. Inspect the fixed upstream, exact write payloads, recovery and
conflict handling, closed defaults, ARM expressions, and actual frontend
request/response contract. Use a disposable checkout and network-disabled
tests with fixture identities. Compile both Bicep files. The provided image
context is not an OCI image and has no manifest digest.

## Before any live change

1. Independently review the exact candidate; build, smoke-test, and pin its
   new gateway digest. The earlier read-only gateway digest does not contain
   this app. Use a separately approved exact-digest private publish. Preserve
   existing registry access restrictions and use a repository-scoped pull
   identity that the container cannot use for tokens.
2. Read back the subscription, resource group, environment default domain,
   signed owner/project binding, current redirect list, API and worker pins,
   and current writer/queue state. Compare the compiled templates and the
   read-only Azure previews to that approval record. Scope writes to the
   authorized app and settings. Do not reuse the temporary app's expiry/IP
   lifecycle approval or its deletion receipt. The durable deployment needs
   its own exact preflight and readback.
3. After deployment and redirect approvals, stage only the gateway with
   `owner-reads` and the API with intake closed. Keep a named sole redirect
   editor from fresh read through verification; preserve all other entries
   and halt on drift. Verify the exact deployed image, ingress, identity,
   project and origin, then make one owner signed-in project read.
4. Only in the separately approved cutover, verify that 4.1 is not a writer
   before enabling the two independent 4.3 submission switches. Verify API
   ingress is still internal. Run one new synthetic job through Studio and
   check playback and the exact downloaded bytes with no paid provider calls.
   Record the route, job and worker execution IDs. Prior private-path and
   synthetic evidence stays closed; this is proof of the durable route.
5. On a failed or uncertain cutover, close writes on 4.3 and verify the
   single-writer state before restoring the exact 4.1 path with intake closed.
   Do the signed-in read and verify direct and proxied writes are still
   blocked. Do not replay a job. Reopening intake or deleting 4.1 is a separate
   decision after acceptance and stability.
