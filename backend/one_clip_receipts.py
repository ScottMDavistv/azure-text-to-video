"""Trusted receipt interface, not a fal billing transport or entitlement proof.

No implementation of fetch_verified is shipped. Test sources exist only in tests.
A UI receipt or self-consistent model output cannot authenticate a charge.
"""
from dataclasses import dataclass
from finance_controls import load, check_money
from finance_recovery import receipt_key
from fal_one_clip import authorized_job,binding,require_binding,PROFILE,OneClipHeld
from provider_submission_ledger import read_intent
from storage import PrivateOneClipWriter


@dataclass(frozen=True, repr=False)
class VerifiedCharge:
    job_id: str
    project_id: str
    reservation_id: str
    request_id: str
    model_id: str
    receipt_id: str
    amount_cents: int
    currency: str


class TrustedReceiptSource:
    def fetch_verified(self, request_id):
        """Must independently authenticate immutable request-level billing.

        Not an argument parser. None means missing/delayed. Default denies.
        No production source is available or selected in this candidate.
        """
        raise OneClipHeld('Authenticated receipt source unavailable')


def settle_one_clip(*, enabled=False, job_id, project_id, owner_id, jobs_table,
                    finance_table, submission_table, authorize_job,
                    artifact_writer, source=None, read_keys=None):
    try:
        return _settle(enabled=enabled,job_id=job_id,project_id=project_id,owner_id=owner_id,
            jobs_table=jobs_table,finance_table=finance_table,submission_table=submission_table,
            authorize_job=authorize_job,artifact_writer=artifact_writer,source=source,read_keys=read_keys)
    except Exception:
        raise OneClipHeld('One-clip billing held; verified evidence required') from None


def _settle(*,enabled,job_id,project_id,owner_id,jobs_table,finance_table,
            submission_table,authorize_job,artifact_writer,source,read_keys=None):
    import os
    from worker_readiness import require_one_clip_readiness
    from paid_job_finalization import finalize_paid_job
    from fal_billing_reconciliation import reconcile_verified_fal_charge
    # Settlement has its own switch; render/paid switches must be off (see readiness).
    if enabled is not True or os.getenv('ENABLE_ONE_CLIP_SETTLEMENT')!='true':
        raise OneClipHeld('One-clip settlement disabled')
    require_one_clip_readiness('settlement', read_keys)  # the two read keys, in memory; never the render key
    if not isinstance(source,TrustedReceiptSource) or type(artifact_writer) is not PrivateOneClipWriter:
        raise OneClipHeld('Trusted receipt and artifact adapters required')
    job=authorized_job(jobs_table,job_id,project_id,owner_id,authorize_job)
    if job.get('status') not in {'processing','completed'} or job.get('artifactProfile')!=PROFILE:
        raise OneClipHeld('Validated artifact required')
    intent=read_intent(submission_table,job_id);require_binding(intent,binding(job))
    rid=intent['providerRequestId']
    if artifact_writer.verify(job_id,{'sha256':job.get('artifactSha256'),'bytes':job.get('artifactBytes')})!=job.get('blobName'):
        raise OneClipHeld('Artifact mismatch')
    reservation=load(finance_table,'reservation:'+job_id)
    # Existing ledger is integer cents. Explicit USD denomination must be
    # supplied by trusted configuration, never inferred from a provider result.
    if reservation.get('currency')!='USD' or job.get('oneClipCurrency')!='USD':
        raise OneClipHeld('Reservation denomination not established')
    evidence=source.fetch_verified(rid)
    if type(evidence) is not VerifiedCharge:
        raise OneClipHeld('Missing verified charge')
    check_money(evidence.amount_cents,allow_zero=True)
    if (evidence.job_id!=job_id or evidence.project_id!=project_id
            or evidence.reservation_id!='reservation:'+job_id or evidence.request_id!=rid
            or evidence.model_id!=intent['modelId'] or evidence.currency!='USD'
            or evidence.amount_cents>reservation['reservedCents']
            or reservation.get('projectId')!=project_id):
        raise OneClipHeld('Charge binding rejected')
    key=receipt_key('fal',evidence.receipt_id)
    receipt={'receipt_id':evidence.receipt_id} # no caller-provided billing payload
    def verifier(jid,request,amount,claimed):
        # Re-fetch at the ledger boundary; changed/delayed/conflicting evidence
        # cannot be replaced by an equality-only verifier.
        again=source.fetch_verified(rid)
        return (again==evidence and jid==job_id and request==rid
                and amount==evidence.amount_cents and claimed==receipt)
    if reservation.get('state')=='reserved':
        reconcile_verified_fal_charge(finance_table,submission_table,job_id,
            actual_cents=evidence.amount_cents,provider_receipt=receipt,
            verify_provider_receipt=verifier)
    elif (reservation.get('state')!='settled' or reservation.get('receiptKey')!=key
            or reservation.get('actualCents')!=evidence.amount_cents
            or reservation.get('providerRequestId')!=rid):
        raise OneClipHeld('Conflicting settled evidence')
    # Reauthorization and scope before finalization, never settle a pending bill.
    latest=authorized_job(jobs_table,job_id,project_id,owner_id,authorize_job)
    if binding(latest)!=binding(job) or latest.get('artifactSha256')!=job.get('artifactSha256'):
        raise OneClipHeld('Job changed during settlement')
    result=finalize_paid_job(job_id=job_id,jobs_table=jobs_table,finance_table=finance_table,
        submission_table=submission_table)
    return {'status':result['status'],'replayed':result['replayed'],'event':'one_clip_completed'}
