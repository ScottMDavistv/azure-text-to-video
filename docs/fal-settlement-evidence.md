# Fal settlement evidence (Release 3, A5) — offline, HOLD for the live run

Base: main `6b972aac616b22f311d76f710445a779ac153b45`. No credential, Fal call, account change or
spend occurred. Module: `backend/fal_settlement_evidence.py`; tests:
`backend/tests/test_fal_settlement_evidence.py` (14 tests).

## Binding

One settlement binds, in order:

1. **Durable operation:** the submission intent for the job (job ID is the operation ID), state
   `submitted`, with the canonical Fal request ID recorded before any polling.
2. **Reservation:** the job's open reservation (84 cents for the pinned request).
3. **Endpoint:** `fal-ai/kling-video/v3/pro/text-to-video` on both provider records.
4. **Terminal result:** Fal's request record (`GET /v1/models/requests/by-endpoint?request_id=…`)
   with `ended_at` and an HTTP `status_code`. It decides "finished", never "charged".
5. **Authoritative usage:** exactly one Fal billing event (`GET /v1/models/billing-events?request_id=…`)
   for that request ID and endpoint: `unit=second`, `quantity=3`, `unit_price=0.112` (the pinned
   3-second audio-off request), with self-consistent subtotal, discount, total and nano-USD amount.

Settlement then goes through the existing `finance_recovery.settle_unique_receipt`, which already
binds the request ID to the durable intent and deduplicates by provider request and receipt in one
atomic batch. The verifier passed to it accepts only the exact receipt object produced by one
`SETTLE_READY` decision. Cents are rounded **up** from nano-USD: $0.336 settles as 34 cents.

Both records are captured by the owner as envelopes `{kind, request, retrieved_at, response}` with a
billing-scoped Fal key (Fal documents `billing:usage:read` for billing events and
`models:requests:read` for request records). That key never enters the worker, job or repository.

## Decisions

| Code | Meaning | Funds |
|---|---|---|
| `SETTLE_READY` | One request-level event matches the terms and fits the reservation | settle once |
| `ALREADY_SETTLED` | Reservation already settled for this request | no-op |
| `PENDING_REQUEST_RECORD` / `PENDING_NOT_TERMINAL` | Request not yet visible or not finished | stay reserved |
| `PENDING_USAGE` | Finished, no billing event yet, under 24 h | stay reserved |
| `HOLD_USAGE_MISSING_AFTER_WINDOW` | Still no event after 24 h | stay reserved; human reconciliation |
| `HOLD_UNKNOWN_SUBMIT_OUTCOME` | No durable request ID (POST may have been accepted) | stay reserved; never resend |
| `HOLD_DUPLICATE_USAGE` | More than one event, even identical ones | stay reserved |
| `HOLD_WRONG_REQUEST_USAGE` / `HOLD_WRONG_ENDPOINT` / `HOLD_WRONG_REQUEST_RECORD` | Evidence for anything else | stay reserved |
| `HOLD_AGGREGATE_EVIDENCE` | Dashboard or usage time series instead of request events | stay reserved |
| `HOLD_TERMS_MISMATCH` / `HOLD_INCONSISTENT_EVENT` / `HOLD_OVER_RESERVATION` | Rate, unit, quantity, arithmetic or amount wrong | stay reserved |
| `HOLD_INCOMPLETE_EVIDENCE` / `HOLD_STALE_EVIDENCE` / `HOLD_EVIDENCE` | Unfinished pagination, old or out-of-order capture, wrong envelope | stay reserved |

Every decision carries `resubmit_authorized: false` and `release_authorized: false`. A status code
never produces a charge; a missing event never produces zero. A failed or cancelled request settles
only on an explicit billing event (zero-quantity, zero-cost settles 0; a charged one settles its
amount).

## What the documentation and offline tests prove

- Fal's public docs define per-request billing events with request ID, endpoint, quantity, unit, unit
  price, subtotal, discount, total and a nano-USD amount, with cursor pagination; and request records
  with `ended_at` and `status_code` but no billable units.
- Offline tests (real reservation, intent and settlement code on an in-memory ETag table): delayed
  then exactly-once settlement; six concurrent settlement attempts commit once; the same evidence
  cannot settle another job; duplicate, wrong-request, wrong-endpoint and aggregate evidence hold;
  unknown submit outcome holds even with matching usage; failed and cancelled requests settle only on
  an explicit record; terms, arithmetic, over-reservation, incomplete, stale and misordered evidence
  hold. Removing any one of ten key checks fails a test.

## What the first live run must prove (and what stays pending until it does)

- Real billing-event shape for this endpoint: `unit` spelling, whether `quantity` is exactly 3 or a
  fractional duration, and the actual `unit_price` (the pricing page's normalized $0.14/s disagrees
  with the model page's $0.112). Any difference holds; it is not tolerated or rounded.
- How long default billing events take to appear (undocumented) — the 24-hour window is an assumption.
- Whether failed, safety-rejected or cancelled requests produce events (undocumented).
- That the request record is retained and returned by `request_id` after completion.
- That the billing-scoped key works without broader permissions.

Leave billing **pending** whenever any of these is unproven for the run, whenever the submit outcome is
unknown, and whenever usage has not appeared. Release of an unsettled reservation is never automatic;
the existing two-admin unsubmitted-release path applies only when submission provably never happened.
