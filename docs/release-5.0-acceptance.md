# Release 5.0: back-end acceptance

Release 5.0 ships one integrated back-end change. The 4.6 browser bundle, its
configured hostname, Entra registration, API audience, and existing single-clip
contract stay unchanged. Release 5.1 owns the new Long Video Studio screens.
The new 5.0 flow is exercised through an authenticated API client inside the
approved boundary. No acceptance test is permission to deploy, change access,
delete resources, or spend money.

Baseline: `v4.6.0` (`2b838be6cbaa55d3598456338d7269c6ebec7f82`).
Capture the actual candidate commit and image digests with each run. Label
offline fixtures, live results, and unrun checks separately.

## First slice: quote preview only

`POST /projects/{project_id}/long-video/quote` is absent to callers unless
`ENABLE_V50_LONG_VIDEO_QUOTES=true` and still respects the existing API intake
pause. It uses the existing verified Entra identity and requires active project
OWNER membership. It accepts an ordered `shots` list (each item has `prompt` and
`duration_s`), optional `shared_brief`, and optional `concurrency` (default 1).
Release 5.0 processes one shot at a time **per job**; both quote endpoints
refuse any other concurrency before creating a quote or reserving capacity.
There is no client-supplied price, owner, or approval. It uses the existing Wan
2.6 Studio duration choices and planning rates, not a live Fal price lookup.

The operator must explicitly configure all four quote limits:
`V50_LONG_VIDEO_MAX_TOTAL_SECONDS`, `V50_LONG_VIDEO_MAX_SHOTS`,
`V50_LONG_VIDEO_MAX_CONCURRENCY`, and `V50_LONG_VIDEO_MAX_CENTS`.
No production values or enablement are introduced by this change. The app
bounds request size, shot count, and JSON depth independently of duration.
The preview returns a fixed ordered allocation, expiry, digest, duration,
estimate and ceiling. It does not echo prompts or briefs, store a quote,
reserve capacity, accept approval or dispatch. The digest is not a bearer
credential. The persisted quote endpoint below is the only source of approvals.
A future renderer must use the exact approved brief plus blank line plus shot
prompt. Anyone who changes material inputs must request a new quote.

## Second slice: immutable approval and reservation (dormant)

These routes require both flags, with
`ENABLE_V50_LONG_VIDEO_RESERVATIONS=true` absent by default, and the same
verified active project OWNER. The POST routes additionally require
`STUDIO_INTAKE_PAUSED=false`, exact lower-case. Approval rechecks owner and
intake immediately before attempting the ledger transaction. Membership is
not in the finance partition and is not an atomic precondition on the batch;
any eventual dispatcher must reauthorize itself before sending.

- `POST .../long-video/quotes`: same plan schema as preview. Returns 201 and
  an expiring digest for a server-stored immutable snapshot. No reservation yet.
- `POST .../long-video/quotes/{quote_id}/approve`: accepts only
  `{"quote_digest":"<server digest>"}`. Rebuilds and checks the stored plan,
  duration, identities and deadline. A new snapshot stores a pricing version
  and ordered per-shot cents. The version and amounts are covered by its quote
  digest; the first version remains readable at its original rate even if the
  current policy changes. One ETag-conditional Table batch
  reserves shared USD cents (project and global) and shared project seconds,
  then atomically records approval, parent hold and audit. No provider call.
- `GET .../long-video/quotes/{quote_id}`: authenticated exact read-back;
  available with intake paused. A timed-out approval is `reservation_unconfirmed`;
  use this read, never automatically retry POST. A quote still appearing
  `quoted` is not proof that an in-flight write failed. A confirmed existing
  hold returns its same receipt, including after quote expiry.
- `POST .../long-video/quotes/{quote_id}/cancel`: cancel the owner's approved
  plan and release only verified unattempted original slots. `GET` at the same
  path verifies the outcome read-only; use it after a lost acknowledgment.
  Reservation writes fail closed if the actual owner cancellation POST is
  missing from the app.
- Every response maintains `submission_authorized: false`. Render, hosted
  dispatch, settlement and replacement execution are not wired. Keep disabled
  outside local fixtures until remaining lifecycle gates are met.
  Snapshots contain private prompt text in the existing scoped Table, never
  in responses or operation receipts. Retention/cleanup is still to be built.

## Third slice: restart rehearsal, synthetic only

`backend/long_video_replay.py` verifies the exact stored plan and parent
reservation, then uses its own `long-sim-*` rows for the rehearsal. It has
no HTTP entry point, hosting wiring, paid job, real submit adapter or
permission for actual rendering. This model is sequential only.

A worker must commit one ETag-conditional intent before the simulator can
submit. Only that caller can proceed and only in the successful current
call; an existing intent is never a second permit. Unknown outcomes
hold without retry, even when a restarted worker has no request ID.
After a simulated acceptance, the persistent execution stores a unique
request-to-attempt binding atomically and looks up only that exact request.
The next shot cannot start until the previous one completed. Cancellation
fences later intents; a previously admitted attempt may be unknown or
in flight and must be accounted for, not treated as stopped. Completed
shots are preserved. Confirmed failure holds; no replacement runs in this
slice. Snapshot, authorization, actual artifact, billing and runtime
evidence remain distinct in the later work.

## Local assembly adapter (LV-05, not deployed)

`backend/long_video_assembly.py` validates a complete, ordered set of
server-staged shot receipts against the frozen quote. It takes an independent
private copy, bounded by configured input size, and checks each source hash,
size and duration. It uses local FFmpeg only, normalizes frames and audio
(including silence when absent), and exposes an isolated temporary MP4 only
after checking the H.264/AAC streams, frame count, track durations against a
one-frame tolerance, full decode and SHA-256. It removes temporary files on
normal exit and handled failures. It does not publish a Blob, record durable
state, sign a URL, invoke Fal or modify the legacy Studio.

`backend/tests/test_long_video_assembly.py` exercises the real local binary
with three generated shots of differing dimensions, frame rates and audio
layouts. The optional `LV05_FIXTURES` lane takes six 10-second offline fixtures
(`fixture-01.mp4` through `fixture-06.mp4`). The worker image, runtime process
and storage quotas, authoritative source receipts, exactly-once private
publication and its independent read-back remain separate gates.

## Local publication input binding (LV-05 subset)

The offline proof binds an already-authorized quote to its exact ordered active
attempts, canonical private source keys, strong versions, sizes and hashes. It
requires the assembly's ordered byte records to match, then derives one
canonical final Blob key. Missing, foreign, reordered, stale-attempt, weak
version or changed-byte evidence is held; no URL or caller path is accepted
as a storage key. The result is a write candidate, not a publication receipt.

The future server still has to independently authorize the active owner and
read the current attempts and receipts, verify each private source version
while staging, acquire the one-winner durable create intent, and verify the
entire stored MP4 with same-version range reads before enabling delivery.
No upload, object overwrite, hosted integration or Azure result is implied.

## Local private publication and authenticated delivery (LV-05/LV-06A subsets)

The dormant publisher acquires a create-only Table staging claim for the exact
project and quote. It stages attempt-specific blocks of at most 2 MiB and
conditionally seals the exact Table claim before the first and only final
If-None-Match: * request. A separate, explicitly invoked recovery may replace
an unsealed claim using its exact ETag and a new staging ID. A displaced writer
cannot seal. A lost final acknowledgment, or a sealed claim with no Blob,
never permits a second final write; absence is not evidence of failure.
Version-pinned range reads verify the complete published bytes before a
conditional Table update records the delivery receipt. Reconciliation verifies
previously written bytes without committing or overwriting a Blob.

The unmounted export route factory uses the same signed-in project owner check
as the quote endpoints and independently rechecks it before reading the receipt.
Only an exact verified receipt opens the private destination. A failed or
disconnected stream closes its clients; partial bytes are not a complete export.
The real pinned Blob and Table SDKs are exercised against an in-memory transport
for request identity, conditional headers, retry and challenge behavior.
The large-file real-MP4 fixture runs with a local file-backed storage double.
No account, deployed identity, reachable private route, storage-network proof,
Azure cost or shipped browser change is certified. The composition root still
needs to supply authoritative durable inputs and clients, then mount the route
behind a reviewed release gate.

## Local large-file delivery proof (LV-06A, not deployed)

The unmounted delivery helper requires a separately verified publication
receipt and an already-authenticated owner. It reads only the canonical
private export path and matches the Blob version, content length, type
and SHA-256 metadata to the receipt. Each independent conditional Blob
request is capped at 2 MiB. The first range is read before success headers;
a later short read or version change aborts the stream.

The local fixture was 128,282,981 bytes (60.000 s H.264/AAC; independent
from the smaller assembly test). It passed single ranges, suffix range,
unsatisfiable-range handling, full-stream SHA-256, unauthorized identity
checks and interruption checks with a local file-backed Blob double.
Python traced peak memory for the full stream was under 8 MiB. This
does not prove Azure RSS or the authenticated staging route. The fixture
is an offline test input and not part of the Git candidate. To repeat,
supply the local synthetic MP4 path through `LV06A_FIXTURE` and run
`backend/tests/test_long_video_delivery.py`.

## Local billing evidence proof (LV-08 subset)

The pure evaluator dry-runs a complete ordered set of per-shot charges
using the existing exact Fal request/billing evaluator at each approved
shot's price and duration. Every receipt must bind the correct project,
owner, quote, shot, attempt and provider request. An explicit zero for a
verified failed request is different from missing evidence. Duplicate,
foreign, stale, nonterminal, pending and missing receipts hold. No HTTP
route, Key Vault read, provider call or ledger close is exposed by this
module. A separate settlement-only adapter still must prove capture and
durable-attempt provenance, safe atomic application and cancellation or
replacement accounting.

## Local original-shot settlement accounting (LV-08 subset)

The dormant accounting path reads the frozen quote, verified parent hold and
exact terminal original-attempt row. It rebuilds the per-shot charge from the
bound request and billing captures; empty or nonterminal evidence moves no
money. Recognized failure with an explicit zero charge is distinct from
missing evidence. A verified attempted shot consumes its approved seconds
under the legacy project duration policy; provider-billed seconds are tracked
separately. Only that shot's share of the parent hold is consumed.

One guarded conditional batch creates a unique settlement marker, updates the
three shared finance counters, parent aggregation and terminal attempt,
and creates the same provider-request and receipt uniqueness keys used by
the legacy path plus an audit record. The twelve base entities include
conditions on the original request, acceptance and terminal observation
versions. A cancelled plan adds conditions for the exact cancellation
evidence; a released position cannot be settled. A definite ETag rejection
retries once after rereading all proofs and counters. An ambiguous write
is not retried; only the exact durable marker, attempt, shared rows and
audit prove success. Approval continues to reflect the historical amount,
not the remaining unused capacity.

Local doubles cover ETag races, lost acknowledgments, exact read-back, stale
evidence, a 256-shot frozen plan, and the actual Table SDK's conditional
batch and one-send behavior. No real terminal-attempt ingestion, trusted Key Vault/provider capture
composition, or manual stale-claim recovery is wired. This module is not
mounted, deployed or enabled.

## Local failed-shot replacement reservation (LV-04 subset)

A dormant helper requires an exact verified, settled failure for the original
shot, current project owner authority, and parent eligibility. It freezes a
fresh one-shot offer from the existing prompt and duration, validates it
against current limits, and requires a separate acknowledgment of the new
digest. A proposal alone never holds funds. It never borrows approval or
money from the original attempt or changes completed shots.

On approval, one sixteen-entity conditional batch creates the unique
replacement position marker and reserves fresh USD cents and paid seconds.
It fences the original attempt, parent hold, and journal and settlement
proof versions, then records the offer approval, separate hold and audit.
A definite ETag rejection may retry once using current proofs and limits.
A missing acknowledgment stays unknown unless exact read-back proves the
committed hold. No response authorizes provider submission.

Tests cover competing proposals, current limits, version and cutoff races,
revocation before the transaction, unchanged historical entries, and lost acknowledgments.
Cancellation must fence on the same durable parent row in hosted composition.
Replacement dispatch, settlement and hold release are not wired or proven.

## Offline API-to-export rehearsal (LV-12)

Run `backend/tests/test_long_video_offline_acceptance.py` with `LV05_FIXTURES`
set to the directory of six independent 10-second fixture clips and local
FFmpeg available. The harness calls the real owner-gated quote and approval
HTTP handlers, reloads a synthetic replay journal between acceptance and
polling, binds the fixture hashes to those six exact attempts, assembles
and verifies one 60-second MP4, then reads it via the real export router
mounted **in the test app only**. It checks full SHA-256, a byte range,
signed-out and nonowner denial, and exactly one private publication.
A second case loses a synthetic submit acknowledgment; reloading the
journal cannot submit again or publish anything, and the hold remains.

The harness uses a fixture identity verifier, fixture media, fake persistence,
and a synthetic provider; it does not access any network service. This is
one repeatable integrated offline rehearsal, not hosted wiring, authentic
provider or identity proof, key-vault access, settlement, a rollout, or
a browser change. The existing independent component and live gates remain.

## Offline durable original-attempt journal (LV-13)

The new private journal records one original shot intent against the frozen
sequential plan and its unchanged parent hold. An atomic create-only intent
fences the shared project and global budget rows, project seconds, parent
and (when applicable) the prior verified successful shot. It does not spend,
release or reserve anything again. A journaled intent without a proved
acceptance remains unknown and never grants a submission right.

The hosting adapter must independently authenticate observations and
authorize recording. For an exact scope, intent, request and observed time,
the journal records each unique observation marker in the same conditional
transaction as its attempt transition. The acceptance transaction also records
the request binding, which may name at most one original long-video attempt.
Exact read-back verifies the markers and the binding.
Missing, foreign, expired and ambiguous evidence cannot authorize retry,
and a write with a lost acknowledgment is verified only from the exact
durable rows. Terminal success or failure is immutable once recorded.

Offline tests feed a journal-written original through the existing charge
verifier and exercise an independently approved replacement after a proven
failure. They have no live provider, worker queue, HTTP entry point or
settlement identity. The local settlement and replacement paths require
the whole journal before writing or accepting a read-back; their final
transactions also fence the proof versions. The production composition must
authenticate the adapter, bind the trusted terminal journal to publication,
and handle cancellation and in-flight work. Cross-legacy settlement
deduplication remains in the shared finance ledger.

## Offline cancellation and release of unattempted originals (LV-15)

The controller checks each original position, up to the 256-shot plan limit,
before recording cancellation and release together in one six-entity batch.
Only a verified absent original-attempt row contributes to the release.
Any existing intent, unknown result, accepted request or terminal attempt is
retained. All original claims and relevant replacement/payment writes use
the same parent ETag: a change during inventory rejects the entire batch,
and later claims cannot bypass a stored cancellation.

The unique cancellation marker, exact parent fence, three finance counters and
audit either all commit or none do. A verified ETag rejection retries once with
a fresh inventory and authorization, within the deadline. A lost acknowledgment
uses read-back only. The cancellation never changes original approval totals,
other jobs, settled charges, completed artifacts or separately held replacement
funds. Pre-correction legacy pending fences, if found, still hold without
claiming any refund. There is no migration or auto-clear for ambiguous records.

Offline cases cover full, partial and zero release; owner revocation;
incomplete evidence; a new attempt racing the fence; a prior settlement
racing the release; fees for a known prior attempt after cancellation;
malformed/read-back evidence; no retry; and the actual Table SDK against a
fake transport. This code is not mounted or enabled. Real worker/queue
cancellation, independent provider evidence and hosted authorization still
require integration; this controller never sends a cancellation to Fal.

## Offline verification of private original-shot sources (LV-16)

Staging reopens the reserved quote, the exact successful original attempt
and the durable settlement proof. An independent server-side source
attestation must bind that job, shot, attempt, provider request, target,
strong version, byte length and digest. Blob metadata is a cross-check,
not authority. The reader takes only the derived private path, checks
conditional metadata before and after, reads bounded explicit ranges at
that same version, and hashes every byte before releasing the local input.
The pinned SDK is tested not to resend an interrupted range, follow an
alternate URL, or retry transient responses in this path. Scope, authority,
and the attestation are rechecked before return. Private temporary files are
cleaned; no API route, output publication, provider call or mutation is made.

A different valid MP4 of the same duration and byte length fails on the
version condition or the full digest. Short reads, changed journal versions,
cancellation, revocation and invalid or missing receipts yield no assembly
input. The authenticated hosted attestation producer and the final
whole-plan/cutover checks are separate acceptance gates.

## Integrated original journal to private export (LV-17)

The local acceptance harness calls the real owner quote and approval API,
then drives the actual original-attempt journal and settlement routines.
Only the identity, storage and provider evidence are test doubles. Six
original requests progress through intent, acceptance, terminal success
and verified settlement. Each is reloaded from persisted fixture-table
snapshots at the state transitions. Each 10-second shot moves one dollar
and ten seconds from reserved to spent/used in the shared fixture ledger.
Re-reading an already settled attempt changes nothing.

The test stages only clips independently attested by the dummy source
registry, assembles them with the actual FFmpeg path, and makes one private
publication through the test app. The owner can fetch the exact 60-second
MP4 and a byte range; a signed-out or non-owner caller receives no media.
The test decodes all 1,440 video frames of the owner download to verify
the six shots and cut order. A separate synthetic reply-loss check holds
all reserved capacity, makes no second claim, and publishes nothing. A
cancellation after two successful shots preserves their clips/charges,
retains the third unknown hold, releases three unused holds, and prevents
publication. A missing fifth clip or a same-duration, same-size fifth-clip
substitution also produces no publication. No cloud service is contacted.

This proves the offline composition, not a hosted scheduler, trusted
live evidence production, whole-plan atomic cutover or live identity.

## Release 5.0.1 hosted composition (offline candidate)

5.0.1 connects the pieces above into shipped entry points. It is off by
default. Staging, rollback and recovery are in `docs/release-5.0.1-hosted-runbook.md`.

* `main.py` mounts the owner-only export route. It answers 404 unless
  `ENABLE_V50_LONG_VIDEO_EXPORT=true`, and startup fails closed on incomplete
  export configuration. The publication candidate is rebuilt only from the
  server's publication row and the stored approved quote.
* `long_video_worker.py` is one launch command per role (worker, settlement,
  assembly). `long_video_hosted.py` holds the role gates, the job binding,
  owner/intake/hold/cancel rechecks, the managed-identity storage factories,
  private shot archive, source attestations and the synthetic DNS fence.
  `long_video_providers.py` holds the synthetic provider and the Fal provider:
  render key only for the worker, billing and request-history keys only for
  settlement.
* Worker: approved frozen quote and confirmed parent hold. One shot in flight;
  owner, intake, hold, cancellation and permit are rechecked before and after
  the journal intent. One send per intent. An unknown outcome holds forever. A
  known acceptance resumes by request ID. No replacement is dispatched.
* Settlement: exact request/billing evidence per terminal attempt through the
  existing guarded `settle_original`, so shared spend and seconds change once.
* Assembly: attested private shots → FFmpeg → `publish_once` → verified receipt.
  It runs only when every shot is settled and the plan is not cancelled.
* `infra/v501-long-video-hosted.bicep`: dark, digest-pinned, private test stack
  for one clean resource group. It has per-role identities and table-scoped,
  path-conditioned storage grants. Vault grants are per secret and applied
  separately.

Review fixes: roles run inside the 4.6 console containment, and their timeline events are
tested on a real stderr pipe for all three roles. A durable publication fence coordinates
cancel with the final commit. The paid cutoff is enforced at dispatch. Provider mode is
bound per stack (table names) and per quote (binding row). A private test client job and
exact resource-group/tenant binding are added.

Offline evidence: `backend/tests/test_long_video_hosted.py` (real `main.app`,
real role loop, local Table/Blob stand-ins, synthetic provider, zero sockets),
`test_long_video_hosted_images.py` (Dockerfile COPY layouts and launch commands)
and `test_v501_iac_static.py`. Live staging (LV-07, LV-09, LV-10, LV-11) is
not run.

## Acceptance matrix

| Check | What it proves | Pass/fail criterion | Stage |
|---|---|---|---|
| **LV-01A: Plan and quote boundaries** (R168.01/.03) | Strict ordered plan and explicit limits, plus owner-only preview and unchanged intake fence | At-limit quote succeeds; any excess seconds, shots, concurrency or cents, unsupported duration or malformed input fails before a ledger write or dispatch. Preview, errors and logs do not echo prompts or briefs; missing flags/policy deny; signed-out, nonowner, wrong project and paused requests are denied. Material edits, owner/scope changes and expiry invalidate the old acknowledgment. | Executable offline slice: `backend/tests/test_long_video_quote.py`. Persistent approval lifecycle remains LV-01B. |
| **LV-01B: Persist and approve exactly once** (R168.03) | The server stores a frozen quote and records explicit owner approval | An expired or changed quote cannot be approved. Repeated identical acknowledgment returns the same receipt; conflicting acknowledgment is denied. Restart preserves the approval record. Preview alone does not authorize dispatch. | Offline API and stored snapshot tested; no hosted restart or deployment. |
| **LV-02 / LV-02A: Shared reservation and race** (R168.04) | One bounded parent reservation shares project/global cents and project paid seconds with single clips | Race legacy and long-video requests against the same limit. No cap is exceeded; the loser makes zero provider calls. After a lost acknowledgment, dispatch remains held until exact read-back. Per-shot allocation never authorizes spend without the parent hold. Azure Table transaction stays under 100 entities and 4 MiB in one partition. | Offline six-entity transaction and ETag races tested; per-shot allocation and live service proof remain open. |
| **LV-03: Restart, replay and uncertain submission** (R168.05/.06/.16) | Persistent ordered state, no repeated provider POST | Record three synthetic shots; restart after intent and after a known acceptance; reuse completed shots and poll exact known requests. An ambiguous POST holds without automatic retry, including after restart. Counter proves zero network calls to Fal in the synthetic path. | Offline journal reload, crash seams, and concurrent claim exercised; hosted runtime and real provider still open. |
| **LV-04: Cancel and replace** (R168.07) | No new work after cancellation and no silent paid replacement | No later shot dispatches; preserve accepted requests, completed artifacts and charges. Replacement is possible only for a confirmed failure with a new quote and approval; successful shots are reused. | Offline release of unattempted original holds and separate replacement quote/hold tested. Hosted scheduler fences, replacement dispatch and settlement remain open. |
| **LV-05: Assemble and publish** (R168.09/.10) | Isolated, deterministic, private export | Assemble a 60-second synthetic fixture in approved order with hard cuts and correct audio/silence. Verify duration, sync and playable MP4 against agreed tolerances; repeated assembly publishes at most one complete artifact. Failure publishes none. Assembly has no Fal key or provider calls. | Local adapter and fixtures exercised; worker sandbox and authenticated publication remain open. |
| **LV-06A: Private byte-range API** (R168.11) | Private large-media delivery without full buffering | On the actual staging client path, a known export above 100 MiB returns exact start and suffix bytes with `206` and matching `Content-Range`; unsatisfiable returns `416` and total length. Wrong owner/signed-out receives zero media bytes. Full download matches SHA-256. Peak service memory stays within an agreed fixed ceiling as file size increases. >100 MiB is a test fixture, not a minimum export size. | Offline streaming primitive passed; publisher binding, authenticated Azure staging route and runtime memory still open. Browser seeking and controls (LV-06B) are 5.1. |
| **LV-07: Unchanged 4.6 Studio** (R60–61/R74–75/R77/R81/R168.12) | Clean back-end deployment keeps the pinned browser bundle and identity intact | Same artifact hash, configured hostname, registration and API audience. Signed-in owner can create, queue, check, play and download a single synthetic clip; signed-out and wrong-owner denied. Old API routes keep their previous request/response contracts. A new browser build or sign-in settings do not satisfy this gate. | Planned, 5.0 integration. |
| **LV-08: Verified settlement and isolation** (R71/R121/R124/R168.13) | Per-shot verified accounting, replay protection, settlement-only Vault access | One verified charge/request per shot changes aggregate totals once; missing or ambiguous evidence holds the reservation. Verify pinned versions and positive reads; render, API and Studio cannot read those keys, and settlement cannot read the render key. | Offline verification and guarded accounting tested; hosted worker, capture trust and Key Vault isolation remain open. |
| **LV-09: Azure Monitor lifecycle** (R78/R147/R165/R168.14) | Operator can trace ingress, parent, shot, worker, provider and export from redacted events | Prove live ingestion for one separately scoped synthetic run. No prompt, key, signed URL, or raw provider body is captured. Waiting cannot be reported as provider acceptance. | Planned. |
| **LV-10 / LV-10A: Clean repeat, rollback and recovery** (R55–86/R168.15/.16) | Fresh app infrastructure, exact artifacts and recovery while work is in flight | Document the retained Studio/Entra prerequisites. Bootstrap, preview and repeat without overwriting protected data. Restore old routing while newer work is fenced or drained by a compatible worker; no duplicate dispatch, lost job, spend, or export. Prove private recovery before any separately approved cleanup. Validate R55–R86 individually, including approved-target checks and least privilege, not just the happy path. | Planned. |
| **LV-11: One paid multi-shot job** (R83/R168.16) | Real private export and per-shot Fal billing proof | Obtain separate prior approval for the exact plan and total cap. One allowed submission per approved shot, matched requests and settled charges within cap. Deliver the verified private MP4 for Scott to review without using the test client. | Planned. No standing spend authority. |
| **LV-12: Offline API-to-export rehearsal** (R168.03–.06/.09–.11) | One real local HTTP-to-media chain and one ambiguous restart | Owner approves six 10-second fixtures; replay admits exactly six synthetic requests despite journal reloads. Exactly one 60-second MP4 is published and owner export matches the SHA-256 and range; nonowner gets no media. Without durable acceptance, reload makes no second submit, publishes nothing, and retains the hold. | Offline test app, local FFmpeg and fake services only; no hosted acceptance implied. |
| **LV-13: Durable original worker-attempt journal** (R168.04–.07/.13) | One approved original in order and exact durable acceptance/terminal records | One winner in concurrent claims or observations, no additional reservation, correct request pairing, no changes past cutoff, and unknown result stays held through restart; existing accounting consumes a proven completed or failed terminal record once. | Offline controller and simulated storage; authenticated worker adapter and hosted cancellation remain open. |
| **LV-14: Journal-backed accounting and replacement** (R168.07/.13) | Finance accepts only a fully bound, durable original attempt | A matched terminal chain and fresh billing evidence adjust the shared counters once. Missing, uncommitted, foreign or changed request and observation rows leave funds untouched and invalidate read-back. A separate approved replacement can reserve only while the original journal and settlement proof remain exact. | Offline conditional-write tests and actual Table SDK against a fake transport. No live identity, provider or Azure evidence. |
| **LV-15: Release unattempted original holds** (R168.07) | Cancellation fences new work and releases only proved unused capacity | With one unknown attempt in a three-by-ten-second plan, return 20 seconds and the two matching original allocations only. Keep the first hold and allow its exact later settlement. No release after inventory uncertainty, lost acknowledgment or version races; verify committed evidence read-only. | Offline finance and queue-input guards only. Actual provider cancellation and deployed adapters are not tested. |
| **LV-16: Verify the exact completed original private clip** (R168.06/.09–.11) | Only the attested private bytes for that original attempt reach assembly | A settled original with the exact receipt assembles locally. An equally long, equally sized replacement clip, HTTP 412, an interrupted range, wrong scope, cancelled plan or a revoked receipt yields no clip or publication candidate; there is no fallback. | Offline local FFmpeg and real Blob SDK fake transport; trusted hosted receipt producer, runtime network and publication remain open. |
| **LV-17: Integrated journal, finance, verified source and private export** (R168.03–.07/.09–.13) | Real 5.0 API and core state code work together using isolated synthetic services | Six ordered 10-second originals settle exactly once against shared mock limits after storage restarts, and one SHA-matched 60-second MP4 serves exact owner byte ranges with every frame in order. An unknown reply, cancellation, missing clip or equal-size clip swap yields zero exports. | Offline integration only. Hosted dispatch/identity, evidence sources, rollback and stage remain open. |

Record each actual run with the test ID and name, exact source and image pins,
UTC and local timestamp, setup, expected and actual result, pass/fail, and
redacted evidence reference. Thresholds such as launch limits, memory ceiling,
and export timing tolerance must be recorded before the applicable run. Keep
CI, staging and paid runs distinct. Claude independently reviews the exact
candidate and acceptance evidence before any release decision.
