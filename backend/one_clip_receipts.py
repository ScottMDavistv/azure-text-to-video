"""Trusted receipt interface, not a fal billing transport or entitlement proof.

No implementation of fetch_verified is shipped. Test sources exist only in tests.
A UI receipt or self-consistent model output cannot authenticate a charge.
"""
import re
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
                    artifact_writer, source=None, read_keys=None, pin=None, not_after=None,
                    clock=None):
    progress={'ledger':'not_written','finalize':'not_sent'}
    try:
        return _settle(enabled=enabled,job_id=job_id,project_id=project_id,owner_id=owner_id,
            jobs_table=jobs_table,finance_table=finance_table,submission_table=submission_table,
            authorize_job=authorize_job,artifact_writer=artifact_writer,source=source,read_keys=read_keys,
            pin=pin,not_after=not_after,clock=clock,progress=progress)
    except BaseException as exc:
        # A20.5 (settle reviews 2-3): the write phase is reported, never guessed -- also on Ctrl-C or
        # any other interruption (BaseException). ledger: not_written (no batch sent, or refused whole),
        # committed (settled; a later step held), uncertain (a batch may have been sent: reconcile
        # read-only, never re-run settlement). finalize: not_sent / uncertain (completion sent, ack lost).
        held=OneClipHeld('One-clip billing held; verified evidence required')
        # L-40: the write phases are attached FIRST, so nothing below can lose them.
        ledger=progress['ledger']
        held.ledger='uncertain' if ledger=='sending' else ledger
        finalize=progress.get('finalize','not_sent')
        held.finalize='uncertain' if finalize in ('sending','uncertain') else finalize
        held.interrupted=not isinstance(exc,Exception)
        try:
            held.detail=hold_detail(exc,source,progress)
        except Exception:
            held.detail='detail unavailable'
        raise held from None


# L-40: the hold detail is rendered only from an allow-list: a fixed message from this code base (an
# OneClipHeld / CaptureFailed text, optionally with an evaluator code and an HTTP status), or an
# exception TYPE name. Anything else -- longer text, other characters, a key-shaped token -- is withheld.
_DETAIL_OK=re.compile(r'[A-Za-z][A-Za-z0-9 _:;,.()/-]{0,159}')
# a long token mixing lowercase letters and digits (a key, secret or ID); evaluator codes are upper-case words
_KEY_SHAPED=re.compile(r'(?=[A-Za-z0-9_-]*[0-9])(?=[A-Za-z0-9_-]*[a-z])[A-Za-z0-9_-]{20,}')


def safe_detail(text):
    if (isinstance(text,str) and _DETAIL_OK.fullmatch(text) and not _KEY_SHAPED.search(text)
            and 'Key ' not in text):
        return text
    return 'detail withheld'


def hold_detail(exc,source,progress):
    # L-41: a hold raised by the verifier's re-fetch at the ledger boundary is reported by its own reason
    # (the reconciliation layer wraps it as BillingReviewRequired / FinanceDenied).
    verify=progress.get('verify_hold')
    if isinstance(verify,str):
        return safe_detail('at the ledger boundary: '+verify)
    if isinstance(exc,OneClipHeld):
        text=str(exc)
        if text=='Missing verified charge':
            code=getattr(source,'last_code',None)
            if isinstance(code,str) and re.fullmatch(r'[A-Z_]{1,64}',code):
                text+=': '+code
        return safe_detail(text)
    return safe_detail(type(exc).__name__)


# A20.5 (ChatGPT settle review 1, High): when the owner settles the pinned A10 pilot, the pins
# hold on EVERY read the settlement acts on, not just one snapshot: before any Fal read, at the
# ledger boundary (the verifier runs immediately before the reservation is mutated) and before
# finalization. Job and reservation writes are ETag-conditional in finance_controls and
# paid_job_finalization.
WINDOW_MARGIN_SECONDS = 300


def require_pin(job, intent, pin, job_id):
    if pin is None:
        return
    if (job.get('artifactSha256') != pin['sha256'] or job.get('artifactBytes') != pin['bytes']
            or job.get('blobName') != 'renders/%s.mp4' % job_id
            or intent.get('providerRequestId') != pin['request_id'] or intent.get('state') != 'submitted'):
        raise OneClipHeld('Pinned pilot drifted')


def require_window(not_after, clock):
    """The approved read window must have at least WINDOW_MARGIN_SECONDS left."""
    if not_after is None:
        return
    from datetime import datetime, timezone, timedelta
    now = (clock or (lambda: datetime.now(timezone.utc)))()
    if now + timedelta(seconds=WINDOW_MARGIN_SECONDS) > not_after:
        raise OneClipHeld('Approved window ending')


def _settle(*,enabled,job_id,project_id,owner_id,jobs_table,finance_table,
            submission_table,authorize_job,artifact_writer,source,read_keys=None,
            pin=None,not_after=None,clock=None,progress=None):
    from finance_controls import AmbiguousCommit, FinanceConflict, FinanceDenied, scope_key
    progress=progress if progress is not None else {}
    import os
    from worker_readiness import require_one_clip_readiness
    from paid_job_finalization import finalize_paid_job
    from fal_billing_reconciliation import reconcile_verified_fal_charge
    from hosted_studio_one_clip import settlement_cutoff_matches, subprocess_row_allowed
    # Settlement has its own switch; render/paid switches must be off (see readiness).
    if enabled is not True or os.getenv('ENABLE_ONE_CLIP_SETTLEMENT')!='true':
        raise OneClipHeld('One-clip settlement disabled')
    require_one_clip_readiness('settlement', read_keys)  # the two read keys, in memory; never the render key
    if not isinstance(source,TrustedReceiptSource) or type(artifact_writer) is not PrivateOneClipWriter:
        raise OneClipHeld('Trusted receipt and artifact adapters required')
    job=authorized_job(jobs_table,job_id,project_id,owner_id,authorize_job)
    if job.get('status') not in {'processing','completed'} or job.get('artifactProfile')!=PROFILE:
        raise OneClipHeld('Validated artifact required')
    if not settlement_cutoff_matches(not_after) or not subprocess_row_allowed(job, 'settlement'):
        raise OneClipHeld('Hosted settlement scope not approved')
    studio_job = 'studioLane' in job
    if studio_job:
        from studio_one_clip import approved_job, matches_job, require_storage, studio_reservation
        if (pin is None or not_after is None or not matches_job(job)
                or not approved_job(job_id, project_id, owner_id)
                or getattr(artifact_writer.container, 'container_name', None) != require_storage()):
            raise OneClipHeld('Bound Studio settlement required')
    intent=read_intent(submission_table,job_id);require_binding(intent,binding(job))
    require_pin(job,intent,pin,job_id);require_window(not_after,clock)
    rid=intent['providerRequestId'] if pin is None else pin['request_id']
    if artifact_writer.verify(job_id,{'sha256':job.get('artifactSha256'),'bytes':job.get('artifactBytes')},
                              **({'duration_s': job['durationSeconds']} if studio_job and 'durationSeconds' in intent else {}))!=job.get('blobName'):
        raise OneClipHeld('Artifact mismatch')
    reservation=load(finance_table,'reservation:'+job_id)
    if studio_job and not studio_reservation(reservation, job):
        raise OneClipHeld('Studio reservation mismatch')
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
        # L-41 (pre-review M1): EVERY way this verifier refuses records a fixed reason for the hold detail,
        # because the reconciliation and finance layers re-wrap it (BillingReviewRequired / FinanceDenied).
        try:
            if pin is not None or not_after is not None:
                # A20.5: pins and the approved window re-checked on fresh reads right before mutation.
                now_job=authorized_job(jobs_table,job_id,project_id,owner_id,authorize_job)
                if (not subprocess_row_allowed(now_job, 'settlement')
                        or (studio_job and (not matches_job(now_job) or binding(now_job) != binding(job)))):
                    raise OneClipHeld('Studio job changed')
                require_pin(now_job,read_intent(submission_table,job_id),pin,job_id)
                require_window(not_after,clock)
            again=source.fetch_verified(rid)
        except OneClipHeld as exc:
            progress['verify_hold']=str(exc)
            raise
        except Exception as exc:
            progress['verify_hold']=type(exc).__name__
            raise
        if again is None:
            progress['verify_hold']='Missing verified charge: '+str(getattr(source,'last_code',''))
            return False
        if again!=evidence:
            progress['verify_hold']='Billing evidence changed between reads'
            return False
        ok=(jid==job_id and request==rid and amount==evidence.amount_cents and claimed==receipt)
        if not ok:
            progress['verify_hold']='Ledger request does not match the verified charge'
        return ok
    def binding_check(ledger_reservation,ledger_project):
        # A20.5 (settle review 2, High): the EXACT rows the atomic batch is built from (it writes
        # against their ETags) must belong to this job and project; the window is re-checked
        # immediately before the batch is sent.
        if (ledger_reservation.get('RowKey')!='reservation:'+job_id
                or ledger_reservation.get('projectId')!=project_id
                or ledger_reservation.get('state')!='reserved' or ledger_reservation.get('currency')!='USD'
                or evidence.amount_cents>ledger_reservation.get('reservedCents',-1)
                or ledger_project.get('RowKey')!=scope_key(project_id)):
            return False
        if studio_job and not studio_reservation(ledger_reservation, job):
            return False
        require_window(not_after,clock)
        return True
    if reservation.get('state')=='reserved':
        # A20.5 (settle review 6, Medium): the batch goes through the same deadline mechanism as the
        # completion -- sent at most once, never at or after the cutoff, and the wait ends at the cutoff.
        # 'sending' is recorded only at the real dispatch.
        from datetime import timedelta
        from deadline_send import DeadlineSend
        cutoff=None if not_after is None else not_after-timedelta(seconds=WINDOW_MARGIN_SECONDS)
        guard=DeadlineSend(cutoff,clock=clock,on_phase=lambda phase: progress.__setitem__('ledger','sending'))
        try:
            reconcile_verified_fal_charge(finance_table,submission_table,job_id,
                actual_cents=evidence.amount_cents,provider_receipt=receipt,
                verify_provider_receipt=verifier,binding_check=binding_check,send_guard=guard)
        except AmbiguousCommit:
            progress['ledger']='uncertain'; raise
        except FinanceConflict:
            progress['ledger']='not_written'; raise          # ETag precondition failed: batch rejected whole
        except FinanceDenied:
            if progress.get('ledger')=='sending':
                progress['ledger']='not_written'             # the ledger refused the atomic batch
            raise
        except Exception:
            if progress.get('ledger')=='sending':
                progress['ledger']='uncertain'
            raise
        progress['ledger']='committed'
    elif (reservation.get('state')!='settled' or reservation.get('receiptKey')!=key
            or reservation.get('actualCents')!=evidence.amount_cents
            or reservation.get('providerRequestId')!=rid):
        raise OneClipHeld('Conflicting settled evidence')
    else:
        progress['ledger']='committed'                   # settled earlier (replay)
    # Reauthorization and scope before finalization, never settle a pending bill.
    latest=authorized_job(jobs_table,job_id,project_id,owner_id,authorize_job)
    if (not subprocess_row_allowed(latest, 'settlement') or binding(latest)!=binding(job)
            or latest.get('artifactSha256')!=job.get('artifactSha256')):
        raise OneClipHeld('Job changed during settlement')
    require_pin(latest,read_intent(submission_table,job_id),pin,job_id);require_window(not_after,clock)
    def expect(final_job,final_intent,final_reservation):
        # A20.5 (settle review 2, High): the EXACT row finalization completes (or replays) carries
        # the pinned artifact and request, this scope, and the settled receipt just verified.
        require_pin(final_job,final_intent,pin,job_id)
        if (not subprocess_row_allowed(final_job, 'settlement')
                or (studio_job and (not matches_job(final_job) or not studio_reservation(final_reservation, final_job)))):
            return False
        if (final_job.get('projectId')!=project_id or final_job.get('createdBy')!=owner_id
                or final_job.get('blobName')!=job.get('blobName')
                or final_job.get('artifactSha256')!=job.get('artifactSha256')
                or final_intent.get('providerRequestId')!=rid
                or final_reservation.get('state')!='settled' or final_reservation.get('receiptKey')!=key
                or final_reservation.get('providerRequestId')!=rid
                or final_reservation.get('actualCents')!=evidence.amount_cents
                or final_reservation.get('projectId')!=project_id):
            return False
        require_window(not_after,clock)
        return True
    from datetime import timedelta
    send_deadline=None if not_after is None else not_after-timedelta(seconds=WINDOW_MARGIN_SECONDS)
    result=finalize_paid_job(job_id=job_id,jobs_table=jobs_table,finance_table=finance_table,
        submission_table=submission_table,expect=expect,send_deadline=send_deadline,clock=clock,
        send_phase=lambda phase: progress.__setitem__('finalize',phase))
    return {'status':result['status'],'replayed':result['replayed'],'event':'one_clip_completed'}
