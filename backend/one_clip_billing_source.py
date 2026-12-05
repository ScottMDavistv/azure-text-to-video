"""Trusted receipt source for one one-clip job, from owner-captured Fal records.

Implements F4-A's TrustedReceiptSource with the A5 evaluator. fetch_verified
returns a VerifiedCharge only for a SETTLE_READY decision, None while evidence is
pending (missing or delayed usage), and raises OneClipHeld for anything that must
hold. Deterministic for the same captures, so settle_one_clip's ledger-boundary
re-fetch compares equal. It never settles; settle_one_clip does, once.

`captures` returns (request_capture, billing_capture) envelopes captured by the
owner with a billing-scoped Fal key that never enters the worker.
"""
from fal_one_clip import OneClipHeld
from fal_provider import ONE_CLIP_MODEL
from fal_settlement_evidence import SETTLE_READY, PILOT_TERMS, evaluate
from finance_controls import check_id, load
from one_clip_receipts import TrustedReceiptSource, VerifiedCharge
from provider_submission_ledger import read_intent


class CapturedBillingSource(TrustedReceiptSource):
    def __init__(self, *, job_id, project_id, submission_table, finance_table, captures, clock,
                 pinned_event, require_success=False):
        # L-48: the evidence policy is required, never defaulted: True (the pinned A10 event, the live
        # path) or False (the general evaluator, tests and offline tools).
        if type(pinned_event) is not bool:
            raise OneClipHeld('Evidence policy required')
        self.job_id, self.project_id = check_id(job_id), check_id(project_id)
        self.submission_table, self.finance_table = submission_table, finance_table
        if not callable(captures) or not callable(clock):
            raise OneClipHeld('Captured evidence source required')
        self.captures, self.clock = captures, clock
        self.pinned_event = pinned_event
        if type(require_success) is not bool:
            raise OneClipHeld('Evidence policy required')
        self.require_success = require_success

    def fetch_verified(self, request_id):
        intent = read_intent(self.submission_table, self.job_id)
        if intent.get('providerRequestId') != request_id:
            raise OneClipHeld('Receipt request mismatch')
        reservation = load(self.finance_table, 'reservation:' + self.job_id)
        if reservation.get('projectId') != self.project_id:
            raise OneClipHeld('Receipt scope mismatch')
        try:
            request_capture, billing_capture = self.captures()
        except OneClipHeld:
            raise
        except Exception as exc:
            # Round 10: a failed Fal read holds with a fixed reason (CaptureFailed messages are fixed
            # strings plus an HTTP status; anything else is named by its type only).
            from fal_billing_capture import CaptureFailed
            detail = str(exc) if isinstance(exc, CaptureFailed) else type(exc).__name__
            raise OneClipHeld('Fal read failed: ' + detail) from None
        # settle_one_clip enforces reservation state; the amount bound stays here.
        terms = PILOT_TERMS
        if self.require_success:
            from decimal import Decimal
            from duration_policy import WAN26_PROFILE, get_profile, plan_request
            seconds = reservation.get("reservedSeconds")
            plan = plan_request(WAN26_PROFILE, seconds, studio=True)
            if (intent.get("durationSeconds", 5) != seconds
                    or reservation.get("reservedCents") != plan.estimated_cents):
                raise OneClipHeld("Studio billing terms do not match reservation")
            terms = {"unit": "seconds", "quantity": Decimal(seconds),
                     "unit_price": Decimal(get_profile(WAN26_PROFILE).cents_per_second) / 100}
        result = evaluate(intent, reservation, request_capture, billing_capture, terms=terms,
                          now=self.clock(), ledger_state_checked=False, pinned_event=self.pinned_event)
        self.last_code = result['code']      # round 10: the evaluator's decision code, for the hold reason
        if result['code'].startswith('PENDING'):
            return None
        if result['code'] != SETTLE_READY:
            raise OneClipHeld('Billing evidence held: ' + result['code'])
        r = result['receipt']
        if self.require_success and r.get('outcome') != 'success':
            raise OneClipHeld('Studio requires a successful request record')
        return VerifiedCharge(job_id=self.job_id, project_id=self.project_id,
                              reservation_id='reservation:' + self.job_id, request_id=request_id,
                              model_id=ONE_CLIP_MODEL, receipt_id=r['receipt_id'],
                              amount_cents=r['amount_cents'], currency='USD')
