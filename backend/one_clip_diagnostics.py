"""Allowlisted diagnostics for the dedicated render CLI. No I/O or raw errors."""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from uuid import UUID


_PHASES = {
    'worker_entry': ('WORKER_ENTRY_FAILED', 'The render worker could not finish its entry point.'),
    'output_containment': ('OUTPUT_CONTAINMENT_FAILED', 'The worker could not establish private output.'),
    'run_approval': ('RUN_APPROVAL_REJECTED', 'The run is not enabled for this exact job.'),
    'startup_config': ('STARTUP_CONFIG_REJECTED', 'The worker configuration is incomplete or inconsistent.'),
    'bootstrap': ('BOOTSTRAP_FAILED', 'Worker dependencies could not be initialized.'),
    'readiness': ('READINESS_REJECTED', 'The dedicated render worker readiness checks did not pass.'),
    'vault_config': ('VAULT_CONFIG_REJECTED', 'The Vault or its exact render credential binding is invalid.'),
    'vault_connect': ('VAULT_CONNECTION_FAILED', 'The render worker could not initialize its Vault client.'),
    'vault_read': ('VAULT_READ_FAILED', 'The render worker could not read the pinned credential version.'),
    'vault_version': ('VAULT_VERSION_REJECTED', 'The pinned credential version is not active or does not match.'),
    'vault_key_format': ('VAULT_KEY_FORMAT_REJECTED', 'The stored render credential format is not accepted.'),
    'vault_cleanup': ('VAULT_CLIENT_CLEANUP_FAILED', 'The render worker could not close its Vault client.'),
    'storage_clients': ('STORAGE_CLIENT_SETUP_FAILED', 'The private storage clients could not be initialized.'),
    'provider_client': ('FAL_CLIENT_SETUP_FAILED', 'The Fal client could not be initialized; no request was made here.'),
    'job_processing': ('JOB_PROCESSING_HELD', 'The render worker could not start or continue processing the job.'),
    'job_read': ('JOB_READ_HELD', 'The worker could not verify or authorize the saved job.'),
    'job_guard': ('JOB_GUARD_HELD', 'The job scope, storage or reservation checks did not pass.'),
    'job_claim': ('JOB_CLAIM_HELD', 'The worker could not claim or recheck the job.'),
    'fal_dispatch': ('FAL_DISPATCH_UNCERTAIN', 'Fal submission could not be confirmed. Reconcile without repeating it.'),
    'submission_readback': ('FAL_SUBMISSION_UNVERIFIED', 'The worker could not verify a bound Fal request record.'),
    'fal_status': ('FAL_STATUS_HELD', 'The confirmed Fal request status could not be verified.'),
    'fal_result': ('FAL_RESULT_HELD', 'The confirmed Fal request result could not be verified.'),
    'private_artifact': ('PRIVATE_ARTIFACT_HELD', 'The private artifact could not be written or verified.'),
    'poll_wait': ('POLL_WAIT_FAILED', 'The worker could not continue within the polling window.'),
    'worker_cleanup': ('WORKER_CLEANUP_FAILED', 'The worker could not close its clients cleanly.'),
}
_ACTIVE = ContextVar('one_clip_held_diagnostic', default=None)


class Diagnostic:
    def __init__(self, job_id, *, phase='startup_config', submission='not_attempted_in_execution'):
        self.phase = phase
        self.submission = submission
        self.http_status = None
        try:
            self.job_id = job_id if type(job_id) is str and str(UUID(job_id)) == job_id else None
        except ValueError:
            self.job_id = None

    def held(self):
        code, reason = _PHASES[self.phase]
        result = {'status': 'held', 'phase': self.phase, 'reason_code': code, 'reason': reason,
                  'fal_submission': self.submission,
                  'reported_at_utc': datetime.now(timezone.utc).isoformat(timespec='seconds')}
        if self.http_status is not None:
            result['dependency_http_status'] = self.http_status
        if self.job_id is not None:
            result['job_id'] = self.job_id
        return result


@contextmanager
def capture(diagnostic):
    token = _ACTIVE.set(diagnostic)
    try:
        yield
    finally:
        _ACTIVE.reset(token)


def checkpoint(phase, *, submission=None):
    """Record only known step names; never try to infer a remote outcome from an error."""
    active = _ACTIVE.get()
    if active is None:
        return
    if phase in _PHASES:
        active.phase = phase
    if submission in ('outcome_unknown', 'request_confirmed'):
        # Known request evidence remains known for this job during later polls.
        if active.submission != 'request_confirmed':
            active.submission = submission


def vault_http_status(value):
    """Only a status integer from a Vault read, never exception data or headers."""
    active = _ACTIVE.get()
    if (active is not None and active.phase == 'vault_read' and type(value) is int
            and value in (400, 401, 403, 404, 408, 409, 429, 500, 502, 503, 504)):
        active.http_status = value
