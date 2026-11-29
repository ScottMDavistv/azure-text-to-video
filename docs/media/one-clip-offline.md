# Offline fal one-clip candidate — no paid run or production activation

## MEDIA-01–06 traceability

| Scope | Implementation | Offline evidence |
|---|---|---|
| MEDIA-01 fixed contract | Existing `fal_provider.FalQueueClient(one_clip=True)`, exact model exception in ID validator, fixed request body | `test_fal_one_clip.py`: actual fake wire path/body/headers, no retry, proxy disabled, bounded response |
| MEDIA-02 admission/reservation | `budgeted_worker_service.process_one_clip_job` → `fal_one_clip`; existing atomic ledger/claim primitives | Exact owner/project/job, dedicated lane/profile, explicit currency, readiness, both opt-ins, missing reservation/auth/ETag and concurrent workers |
| MEDIA-03 single submit/recovery | Existing `submit_once` and submission ledger with optional immutable binding; one status GET per invocation | Post-commit lost response, ambiguous claim, committed-ID lost ACK, known-ID restart, expired/error/cancel/mismatch/missing result, never repeat POST |
| MEDIA-04 private validated media | `one_clip_media`, strict extension of existing `download_mp4`, `storage.PrivateOneClipWriter` | `test_one_clip_media.py`: actual generated benign MP4, ffprobe/full decode, truncation/corruption/wrong profile, download/upload interruption, conditional non-clobber/readback, public/missing privacy/integrity refusal |
| MEDIA-05 receipt boundary | `one_clip_receipts`, existing receipt-aware settlement/finalization; optional explicit-denomination reservation | `test_one_clip_receipts.py`: simulated independent source, missing/delayed/forged/mismatch/over-budget/conflicting/duplicate evidence, post-settlement restart |
| MEDIA-06 local journey | Existing authorized playback route; fixed `one_clip_events` mapping | `test_one_clip_journey.py`: authorized owner/project, reserve, fake POST, restart GET, actual local media validation/private substitute, pending bill hold, simulated settlement/finalize, HTTP playback and membership/owner denials |

No paid Studio route, SDK, scheduler, default worker integration, queue consumer,
CLI activation, deployment/workflow change, cloud transport or billing source is
added. New route consumes one explicitly selected job directly, never a synthetic
queue message. Existing production `require_worker_readiness` remains hard false;
environment flags alone cannot enable this candidate. Tests patch that boundary
only in fixture scope. No fake receipt source exists in production code.

## Provider contract checked 2026-11-27 (public docs, no account access)

Sources:
- https://fal.ai/models/wan/v2.6/text-to-video/api
- https://fal.ai/docs/api-reference/inference-api/queue/submit-path
- https://fal.ai/docs/api-reference/inference-api/queue/result

Fixed model `wan/v2.6/text-to-video`; duration string `"5"`, `720p`, `16:9`,
text prompt max 1500 characters, safety true. Documented prompt expansion and
multi_shots booleans are both false. No audio input, upload, seed/size/duration or
other user overrides. Exact submit path includes text-to-video; status/result
paths use owner/app (`wan/v2.6`) without that endpoint suffix. URLs and canonical
request UUID must bind exactly; query/fragment/other-request substitutions fail.
No webhook. `X-Fal-No-Retry: 1` is independently asserted on the wire in addition
to the application's durable one-POST guard. `X-Fal-Store-IO: 0` requests history
off; `x-app-fal-disable-fallback: true` requests no fallback. Their actual model
application/entitlement remains unverified, not a guarantee inferred from mocks.

COMPLETED includes failed/cancelled requests, so the route fetches and checks the
model result. Documented history-off result retention is one hour, or six minutes
for results >=10 KB; CDN media lifetime is separate. Missing/expired results stay
held with the known ID, never POST again or settle/finalize. No assertion of
provider deletion, zero retention, private CDN media or exact billed charge.

## Admission, state and failure behavior

Caller is a trusted server component, not HTTP input. It must resolve a verified
actor and current project membership. Job RowKey/project/createdBy are exact,
lane `paid-fal-one-clip`, profile `wan26-single-5s-720p-v1`, currency USD. Only one
selected queued job is conditionally claimed; no wildcard/absent ETags. Both
ENABLE_FAL_ONE_CLIP and ENABLE_PAID_FAL_WORKER plus explicit enabled=True are
necessary but insufficient: unchanged production readiness blocks all real runs.
No keys are resolved by the adapter; it requires an explicitly supplied existing
REST client. Tests provide a noncredential fixture string and fake session.

Reservation is existing atomic project/global capacity, not customer billing.
The new optional `reserve(..., currency='USD')` requires explicitly matching USD
on both trusted budget rows and records it on the reservation; omitted currency
preserves legacy callers. No existing row is migrated or implicitly denominated.
Pilot admission/settlement refuse missing currency. USD cents here are a narrow
profile constraint, not evidence of provider account denomination or price.

Durable intent binds job, project, owner, model, profile and normalized prompt
hash before POST. Crash before/after ambiguous submission remains held. Known-ID
restart requires stored binding and exact queue URLs. Each explicit invocation
performs at most one status/result retrieval, no auto-loop, retries or fallback.
A queued job already bearing an intent cannot submit twice. No claim of provider
idempotency, cross-job deduplication or exact provider internal execution count.
Bounded JSON retrieval caps response bytes at 1 MiB; no provider logs requested.
The outer boundary returns fixed statuses/errors without exception chains, raw
prompts, request URLs, bodies or keys.

## Media profile and persistence

Actual MP4 <=25 MiB, exactly one H.264 1280×720 stream; optional one AAC audio
stream, no other streams; duration 4.8–5.2 seconds. This tolerance/codec/size profile
is deliberately conservative, not a promise of what the model emits. Unsupported
valid outputs are held for separate review rather than widening automatically.
Top-level MP4 boxes must be complete; fragmented/unbounded-size containers fail.
ffprobe plus complete ffmpeg decode use local file/pipe protocols, fixed executable
paths, credential-free environment, 20s process timeout, CPU/address-space/output
caps. No new binary/dependency is installed. Missing tools fail closed.

The existing approved-host download rejects redirects and checks actual bytes,
Content-Length when supplied and provider file_size when supplied; this does not
trust content-type/header alone. Only reviewed fal.media hosts may be fetched.
Read/connect timeouts and maximum bytes apply; there is no claim of a separate
OS-enforced network sandbox for a future live download. Tests deny external
transport and inject local bytes.

Private writer takes an explicitly injected container, never resolves default
Azure resources. It requires explicit public_access=None on every read/write,
conditionally creates renders/<job-id>.mp4, never overwrites, then boundedly reads
and validates actual stored bytes/hash. A lost upload ACK can be retried against
the same object; conflicting bytes hold. Job scope/authorization is rechecked
before/after storage and ETag persists artifact hash/size/profile only. A known
verified artifact resumes locally even if the provider result later expires.
Privacy/network/identity/control drift in a real container remains a live gate.

## Billing and finalization

Queue/model completion is never cost evidence. `TrustedReceiptSource.fetch_verified`
has no implementation and denies by default. A future reviewed server-only source
must authenticate immutable request-level charges; a dict from UI/model output
is not such a source. Test-only subclasses simulate that boundary, not provider
entitlement. Production readiness stays blocked, no fake source selector exists.

Source evidence must bind exact job/project/reservation/request/model, canonical
receipt identity, amount and USD. It is re-fetched at the existing ledger verifier
boundary. Missing/delayed/changed/over-budget/foreign evidence keeps reservation
open. Existing atomic request/receipt uniqueness is preserved. Already-settled
restart must match receipt key, amount and request, verify private artifact and
current authorization, then use existing conditional finalization. No pending
bill is called settled. Separate live billing-source feasibility is still unknown.

## Monitoring and later gates

`one_clip_events.monitoring_event` maps only fixed categories to the reviewed
video_operational_v1 schema. Held maps to recovery attention, not verified privacy
failure; artifact validation is not financial completion. No exporter or monitoring
checkout changes. Later integration needs its own exact-head review.

Before any real pilot: owner separately approves model/account entitlement,
retry/header behavior, source retention/CDN policy, exact selected job/project,
private destination/IAM/network, actual currency/price/cap and trusted receipt
attribution, independent review, deployment/readiness changes, run receipt and
cleanup. This package grants none of those approvals and performs no live work.
The queued backend lifecycle assignment is not included.
