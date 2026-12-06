# Owner-only Studio 4.1

> Historical 4.1 runbook. Do not use its render-credential or manual Studio
> settlement commands on 4.2.2. See the [4.2.2 Vault and settlement guide](release-4.2.2-fal-credentials.md).

The local preview uses the existing Entra-backed Studio and one fixed Wan 2.6
profile (selectable duration, 720p, content safety on). Do not expose the app on a public
listener or behind a public proxy. Keep the Vite server and API bound to
`127.0.0.1`; run the API with proxy headers disabled. Open Studio at
`http://localhost:5173`. Use the existing delegated sign-in, project membership,
and same-origin development proxy; do not enable unauthenticated development.

## Setup and approvals

- In the API and operator processes, explicitly configure
  `ENABLE_LOCAL_STUDIO_ONE_CLIP=true`, the canonical
  `STUDIO_ONE_CLIP_OWNER_ID` and `STUDIO_ONE_CLIP_PROJECT_ID`. Pin the exact
  account, jobs table and dedicated private container with
  `STUDIO_ONE_CLIP_STORAGE_ACCOUNT`, `STUDIO_ONE_CLIP_TABLE`,
  `STUDIO_ONE_CLIP_CONTAINER`, matching `AZURE_STORAGE_ACCOUNT`,
  `AZURE_JOBS_TABLE`, `AZURE_BLOB_CONTAINER`. This does not create Azure
  resources. Do not use `videos` or `oneclip-pilot` for these clips.
- In Vite set `VITE_ENABLE_AUTHENTICATED_JOURNEY=true` and
  `VITE_ENABLE_LOCAL_STUDIO_ONE_CLIP=true`, with no video API origin override.
  Keep provider credentials out of the browser and API.
- Verify the sign-in and storage scope first, plus the existing USD global and
  project limits and project duration allowance. Use a dedicated owner project
  for this window. See the configurable-limits instructions below.
- Confirm the exact prompt, duration, and estimate in Studio. The endpoint
  records a matching reservation and makes the job ready. No endpoint submits
  or starts a worker. Reconfirm current provider pricing before requesting the
  separate paid-run approval. If it differs from the fixed profile, HOLD.
- After approval, put the exact job ID in
  `STUDIO_ONE_CLIP_APPROVED_JOB_ID` in the separate worker process, and set
  `STUDIO_ONE_CLIP_APPROVED_CENTS` to the confirmed estimate in cents. Use the existing `one_clip_pilot_cli`
  explicit `--run --enable-paid-run` path with the exact job, project and
  owner IDs. Nothing starts automatically. Keep generic queue consumption and
  live rendering off; use the existing one-clip readiness gates only. An
  uncertain submission is reconciled using existing intent evidence, not
  replaced with another provider POST.
- Stop the render process. When Studio shows the clip pending verified
  charge, use its exact request ID, artifact SHA-256 and byte length for the
  separately approved `one_clip_settle_cli --studio --enable-settlement`.
  Supply `--request-id`, `--artifact-sha256`, `--artifact-bytes`,
  `--not-after` (UTC), and the same job, project and owner IDs. Keep the
  render flags off and render key absent from this process. Supply the two
  distinct read-only keys at hidden input. A HOLD or uncertain write is never
  permission to repeat settlement or render.
- The owner sees playback and download only after the job and verified charge
  complete and the private bytes match the job. Record one request and the
  actual charge. A new render, test window, deployment or release needs its own
  decision. The original Release 3 collection and settlement paths are separate.

Keep the job ID. If you refresh or restart Studio, sign in and select the same
project, then paste the ID under **Existing job ID** and select **Reopen job**.
This reads the existing job and resumes watching it. It never creates,
confirms, queues, or submits a job.

Private delivery here means the Studio API and its stored Blob copy. The
provider CDN copy is outside that boundary. The existing worker retrieves it
server-side and does not return its URL to Studio, but the request does not
assert a denying Fal CDN ACL. Use a deliberately non-sensitive synthetic
prompt for the first approved window. Do not use confidential prompts, logos
or assets until provider-copy access and retention are separately verified.

### Configurable Studio duration and spending (local owner preview)

The project duration allowance is cumulative, not the requested clip length.
Studio offers the durations supported by the pinned Wan 2.6 720p model (5, 10,
and 15 seconds). The API calculates the estimate from the model’s priced
profile (10 USD cents per second); a lower budget never changes the estimate
or silently shortens the clip. The stored global USD, project USD, and
project seconds ceilings determine whether the confirmed clip can be queued.
Existing reservations, including unresolved submissions, continue to count.

Use the finance-policy CLI with --studio-limits to read current limits.
Supply --studio-project-cents and/or --studio-project-seconds to preview
changes. The CLI reports the global ceiling but does not change it; the
existing finance approval workflow handles global changes. Add
--execute-writes --studio-expect GLOBAL:PROJECT:SECONDS only for an approved
change. The CLI requires the preview project owner to be a verified finance
administrator with the private Studio storage scope set. It rejects values
below committed or reserved capacity. The transaction uses the current row
ETags and records an audit event. Check the ledger before doing anything
else if the result is HOLD. Legacy pilot provisioning and the general
production paid switches are unchanged.

Separate worker approval still names the exact job and estimate in cents
(STUDIO_ONE_CLIP_APPROVED_JOB_ID and STUDIO_ONE_CLIP_APPROVED_CENTS). The worker
submits at most one request for that job. Media and settlement use the same
confirmed duration; they do not use the settings for the next job.
