"""R184 diagnostic events: bounded, non-blocking, never an authority or receipt.

Only selected scalar fields are emitted. No payloads, headers, tokens, URLs, raw
provider results or exception text. A failed telemetry write cannot change a
ledger decision or cause a retry. The existing JSON wire contract is unchanged.
"""
from contextvars import ContextVar
from datetime import datetime, timezone
import json
import os
import re
import stat
import time
from uuid import uuid4

HEADER = b'x-video-trace-id'
TRACE = ContextVar('r184_trace', default=None)
CHALLENGE = ContextVar('r184_challenge', default=None)
REPLAYED = ContextVar('r184_replayed', default=False)      # R249: this command answered from its receipt; nothing was written
_UUID = r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
_ID = re.compile(_UUID)
_CH = re.compile(r'[0-9a-f]{32}')
_ROW = re.compile(r'(?:approval:)?' + _UUID + r'|(?:attempt|item):(?:approval:)?' + _UUID + r'(?::[0-9]{1,6}){1,2}')
_ROUTE = re.compile(r'/projects/' + _UUID + r'/(?:(?P<setup>ledger/setup(?:/[a-z-]{1,40}(?:/preview)?)?)|long-video/quotes(?:/' + _UUID + r'(?:/[a-z-]{1,30})?)?)')
_EVENTS = {'activation_evidence', 'activation_check', 'collector_tick', 'writer_command', 'api_request', 'ledger_exchange', 'worker_shot', 'settlement_tick', 'startup'}
_NUMBERS = {'epoch','generation','latest_generation','claim','age_ms','window_age_ms','limit_ms','remaining_ms','recorded','rows','requests','bills','unmatched_requests','unmatched_bills','conflicts','anomalies','status','elapsed_ms','max_charge_nano','hold_nano','finalization_entries','release_entries','expiry_entries','connection_ms'}
_BOOLS = {'retryable','tick_committed','tags_read','observation_ok','recorded_ok','bound','authorization_issued','receipt_valid'}
# These values are fixed implementation enums; arbitrary server-provided strings are
# deliberately not passed through the emitter. Additional fields require review.
_WORDS = {'service','route','command','predicate','outcome','read_status','stage','method','category','reason','binding','settlement','record_status'}
# Allow only identifiers of known shape; schema fields never include user-prompt text.
_WORD = re.compile(r'[a-z][a-z0-9_-]{0,70}')
# R249: every refusal the list below missed, why a send was not authorized, and how a send ended. Fixed words of ours, never Fal's.
_SEND_REASONS = ['absence_not_proven', 'approval_inactive', 'approval_not_complete', 'approval_stored_late', 'approval_time_unknown', 'billing_mismatch', 'build_not_prepared', 'build_unconfirmed', 'dispatch_stopped', 'fal_refused', 'fence_not_owned',
                 'final_exists', 'final_path_invalid', 'not_due', 'not_recoverable', 'not_stalled', 'quote_not_expired',
                 'payload_field_type', 'payload_malformed', 'payload_mismatch', 'payload_unknown_field', 'price_changed', 'price_stale',
                 'send_unconfirmed', 'spec_changed']
# R249 for the key commands (R206 to R212): the same words as KEY_REFUSALS in ledger_key_names.py; a test compares them.
_KEY_REASONS = ['key_change_unfinished', 'key_check_stale', 'key_in_use', 'key_permit_stale', 'key_save_held', 'key_save_open', 'key_checks_itself', 'keys_not_adopted', 'keys_not_handed_over', 'keys_handed_over', 'key_job_unknown', 'key_run_record', 'key_run_other', 'key_run_not_over', 'key_version_changed', 'key_version_missing', 'keys_not_started', 'keys_started', 'second_factor_missing', 'second_factor_not_reported', 'second_factor_unreadable', 'sign_in_not_new', 'sign_in_start_expired', 'sign_in_time_missing', 'sign_in_time_unreadable', 'sign_in_too_old', 'sign_in_unreadable', 'sign_in_used', 'sign_in_wrong_account', 'passkey_missing']
_SAFE_REASON = frozenset([*_SEND_REASONS, *_KEY_REASONS, 'abandoned', 'account_missing', 'activation_exists', 'activation_expired', 'activation_invalid', 'activation_mismatch', 'activation_missing', 'activation_revoked', 'admission_stopped', 'anomaly_missing', 'anomaly_resolved', 'approval_exists', 'approval_missing', 'archive_exists', 'archive_path_invalid', 'attempt_missing', 'attempt_not_created', 'attempt_not_sending', 'attempt_open', 'attempt_owner_mismatch', 'attestation_exists', 'bad_request', 'balance_not_corroborated', 'baseline_already_set', 'batch_too_large', 'bill_anomaly_unresolved', 'billing_missing', 'bind_missing', 'bind_not_adoptable', 'challenge_stale', 'claim_changed', 'claim_superseded', 'command_not_issued', 'command_owner_mismatch', 'command_payload_mismatch', 'concurrent_update', 'confirm_mismatch', 'conflict_not_closable', 'conflict_unresolved', 'corroboration_missing', 'cutoff_passed', 'cutover_changed', 'cutover_missing', 'cutover_recorded', 'epoch_stale', 'evidence_batch_size', 'evidence_changed', 'evidence_conflict', 'evidence_incomplete', 'evidence_invalid', 'evidence_missing', 'fence_not_releasable', 'forbidden', 'format_not_enabled', 'freeze_active', 'freeze_broken', 'freeze_missing', 'freeze_stale', 'funding_mismatch', 'identity_unavailable', 'insufficient_capacity', 'invalid_amount', 'invalid_request', 'item_missing', 'item_not_admitted', 'job_still_running', 'keys_mismatch', 'keys_unverified', 'lane_busy', 'lane_disabled', 'lane_fenced', 'lane_inflight', 'lane_missing', 'lane_not_held', 'lane_still_held', 'legacy_exposure_unknown', 'malformed_success', 'not_finalizable', 'not_found', 'not_idle', 'not_quiet', 'not_ready', 'not_stopped', 'not_sweepable', 'observation_incomplete', 'operation_conflict', 'original_lease_current', 'outcome_unknown', 'own_attempt', 'owner_required', 'owner_token_stale', 'owner_token_used', 'payload_bytes_required', 'policy_already_accepted', 'policy_not_accepted', 'predecessor_failed', 'predecessor_open', 'price_invalid', 'price_unavailable', 'quote_expired', 'receipt_mismatch', 'role_denied', 'scope_changed', 'scope_exists', 'scope_missing', 'scope_record_invalid', 'shape_not_allowed', 'shot_already_sent', 'state_only', 'stopped', 'storage_unavailable', 'token_unavailable', 'too_large', 'unauthenticated', 'unknown_command', 'unknown_read', 'work_open', 'wrong_ledger'])
_TIME = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|\+00:00)')
_PLATFORM = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}')


def route_label(path):
    if type(path) is not str or len(path) > 512:
        return None
    m = _ROUTE.fullmatch(path)
    if not m:
        return None
    setup = m.group('setup')
    if setup is None:
        # Do not log arbitrary tail segments. Route templates, not actual URLs.
        return 'long_video_quotes'
    parts = setup.split('/')
    if len(parts) > 2 and parts[2] not in {
        'record-cutover','record-pilot-scope','freeze-for-baseline','cancel-freeze',
        'quiet-period-start','activation-challenge','record-activation','resume','stop',
        'revoke-activation','record-render-policy','accept-key-policy'
    }:
        return None
    return setup.replace('/', '_').replace('-', '_')


def request_id(headers):
    values = [v for k, v in headers if k.lower() == HEADER]
    if len(values) == 1:
        try:
            v = values[0].decode('ascii')
            if _ID.fullmatch(v):
                return v
        except (UnicodeError, AttributeError):
            pass
    return str(uuid4())


def _write(data):
    # Same nonblocking pipe discipline as the existing worker timeline sink.
    # In a local test shell or redirected regular file simply omit telemetry.
    fd = None
    try:
        old = os.fstat(2)
        if not stat.S_ISFIFO(old.st_mode):
            return
        fd = os.open('/proc/self/fd/2', os.O_WRONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        cur = os.fstat(fd)
        if (cur.st_dev, cur.st_ino) == (old.st_dev, old.st_ino):
            os.write(fd, data)
    except OSError:
        pass
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def emit(event, **fields):
    try:
        if event not in _EVENTS:
            return
        record = {'event': 'r184.' + event, 'utc': datetime.now(timezone.utc).isoformat()}
        trace, challenge = TRACE.get(), CHALLENGE.get()
        if type(trace) is str and _ID.fullmatch(trace):
            record['correlation_id'] = trace
        if type(challenge) is str and _CH.fullmatch(challenge):
            record['challenge_id'] = challenge
        for k, v in fields.items():
            if k in _NUMBERS and type(v) is int and -(2**63) < v < 2**63:
                record[k] = v
            elif k in _BOOLS and type(v) is bool:
                record[k] = v
            elif k in _WORDS and type(v) is str and _WORD.fullmatch(v) and (k != 'reason' or v in _SAFE_REASON):
                record[k] = v
            elif k in {'approval_id','attempt_id','item_id'} and type(v) is str and _ROW.fullmatch(v):
                record[k] = v
            elif k == 'challenge_id' and type(v) is str and _CH.fullmatch(v):
                record[k] = v
            elif k in {'observation_at','started_at','ready_at'} and type(v) is str and _TIME.fullmatch(v):
                record[k] = v
            elif k == 'account_fp' and type(v) is str and re.fullmatch(r'fal-[0-9a-f]{24}', v):
                record[k] = v
            elif k == 'environment' and v in ('prod','dev','test','rehearsal'):
                record[k] = v
            elif k in {'revision','replica'} and type(v) is str and _PLATFORM.fullmatch(v):
                record[k] = v
        data = (json.dumps(record, separators=(',', ':'), ensure_ascii=True) + '\n').encode('ascii')
        if len(data) <= 4096:
            _write(data)
    except Exception:
        pass  # diagnostics must not affect the operation


def startup(service, started, started_at, *, stage="ready"):
    emit('startup', service=service, stage=stage, started_at=started_at,
         ready_at=datetime.now(timezone.utc).isoformat(), elapsed_ms=int((time.monotonic()-started)*1000),
         revision=os.getenv('CONTAINER_APP_REVISION'), replica=os.getenv('CONTAINER_APP_REPLICA_NAME'))


class ApiTraceMiddleware:
    """Observe R184 API response; no IO or parsing of the response body."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        label = route_label(scope.get('path')) if scope.get('type') == 'http' else None
        if label is None:
            return await self.app(scope, receive, send)
        trace = request_id(scope.get('headers', []))
        token = TRACE.set(trace)
        start = time.monotonic()
        status = 500
        async def observe(message):
            nonlocal status
            if message['type'] == 'http.response.start':
                status = message['status']
                headers = [(k,v) for k,v in message.get('headers', []) if k.lower() != HEADER]
                message = {**message, 'headers': headers + [(HEADER, trace.encode('ascii'))]}
            await send(message)
        try:
            await self.app(scope, receive, observe)
        finally:
            emit('api_request', service='api', route=label, method={'GET':'get','POST':'post'}.get(scope.get('method'),'other'),
                 status=status, elapsed_ms=int((time.monotonic()-start)*1000),
                 outcome='response' if status < 500 else 'unavailable')
            TRACE.reset(token)
