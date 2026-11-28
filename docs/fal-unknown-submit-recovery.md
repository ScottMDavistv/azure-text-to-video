# One-clip unknown submit outcome (Release 3, A2) — offline

Base: F4-A `74068da3cb513fde46b8e708297fc04e2762f253` plus the F2 test-only patch.
No Fal call, credential, account change, Azure action, CI or publication.

## Case

"Fal may have accepted the POST but we did not durably record its request ID": the
POST response was lost or timed out, or the process died after Fal accepted the
request but before `record_provider_request_id` committed. The intent stays
`submitting` with a blank request ID.

## Behaviour

- **Known request ID** (`submitted` with ID): restart polls with GET only, from the
  stored, binding-checked status and result URLs. Unchanged from F4-A.
- **Unknown outcome** (`submitting`, blank ID): every restart, redelivery or
  concurrent worker holds with the fixed message. No POST, no attach, no settle,
  no release. Unchanged from F4-A; now proven for the cases below.
- **New: operation tag on the POST.** The one-clip POST carries
  `X-Fal-Tags: vr-op=<job_id>` (the job ID is the durable operation ID). Status and
  result GETs carry no tag. Fal stores request tags and reports them in tagged
  billing events.
- **New: `one_clip_reconciliation.reconcile_unknown_submission`.** Offline decision
  over owner-captured Fal records: tagged billing events
  (`source=tagged-billed&tag=vr-op=<job_id>`) and the request record for any ID
  found. One request under the tag and a matching record gives
  `CANDIDATE_REQUEST_IDENTIFIED`; no evidence gives `HOLD_NO_PROVIDER_EVIDENCE`
  (absence is not refusal); two requests under one tag gives
  `HOLD_MULTIPLE_PROVIDER_REQUESTS`; wrong tag, endpoint, query scope, aggregate
  shape, partial pagination, stale or pre-intent evidence, record mismatch or
  binding drift hold. Every decision has resubmit, attach, settle and release
  authorized = false. Recording an identified ID and resuming GET-only polling is a
  separate, explicitly approved operator action that this change does not add.

## Proven offline (fixtures, kernel network namespace)

No second POST under: transport timeout on POST then 3 fresh-client restarts; a
process kill (`SystemExit`) after acceptance before ID persistence then restart;
5 redeliveries after an unknown outcome; 5 redeliveries after success (GET only);
2, 8 and 16 workers racing from `queued` (exactly one POST); 8 workers racing on an
unknown outcome (zero POSTs). With both the status gate and the intent-exists guard
removed, the ledger's atomic `prepared -> submitting` claim still allows only one
POST.

## Provider facts and gaps

- Fal queue submit documents no idempotency key; a resent POST is a new request.
  So no path ever resends.
- `X-Fal-No-Retry: 1` (already sent) stops Fal's own queue retries.
- Request tags are stored with the request and reported in tagged billing events,
  **but tag reporting must be enabled for the account by Fal**; until then tags are
  accepted and not reported. Without it, every unknown outcome stays
  `HOLD_NO_PROVIDER_EVIDENCE`.
- Billing events appear only for billed requests and may lag; request records are
  not filterable by tag; with `X-Fal-Store-IO: 0`, request payloads are not stored,
  so inputs cannot be matched instead.
- Not proven until a live run: that Fal accepts this tag on this endpoint, that the
  tagged event carries it exactly, and how long it takes to appear.
