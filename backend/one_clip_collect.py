"""R4 A20.2: collect-only recovery of the Release 3 pilot clip.

This module stores the clip that Fal already produced for the one paid request
(01a2348b-600e-7841-8444-4b142760b780), so the reviewed settlement can run. It
can never send a new Fal request:
- it never constructs FalQueueClient or calls submit_once (both guarded by tests);
- the deployed collect job carries no Fal key and no paid switches;
- it reads the existing `submitted` intent and refuses anything else;
- the only network call is one GET of an allowlisted *.fal.media file URL
  (no Authorization header, not a Fal API call), or no network at all when the
  owner-collected copy is supplied (D6-b).

Every byte stored must equal the A10 evidence: sha256 A9AB75E4...D88F, 979,963 B.
If the clip can't be obtained or doesn't match, the run HOLDs with an operator
action. It never falls back to anything that could re-render.
"""
import hashlib
import os
from pathlib import Path

# The one Release 3 paid request. These are evidence, not configuration.
PILOT = {
    "job_id": "bedab896-f256-52ca-a017-7231c9c48009",
    "project_id": "05b384c7-aa3f-5954-80fb-0398e3bc0aa8",
    "owner_id": "ab8fe50e-915b-523f-b883-e409d87c0ce6",
    "request_id": "01a2348b-600e-7841-8444-4b142760b780",
    "sha256": "a9ab75e4b8f2df079b2f1f05bb3f32da8f66e9454ef45027b305b721d3a9d88f",
    "bytes": 979963,
}
SOURCES = ("fal-cdn", "owner-collected")
# The approved owner's Entra object ID (Scott confirmed 2026-12-02; the
# principal on his R3 VideoJobs table-role assignment, r3-g10-assignment.json).
# The owner-collected run must be signed in as exactly this principal.
APPROVED_OWNER_OID = "d707e5a8-c225-40f3-a3c2-978ab90114b7"
# B7 / re-review 3 R4-06: the approved Entra tenant (same as the Studio API).
APPROVED_TENANT_ID = "773e9051-c546-4b75-9432-90f4f8242660"

OPERATOR_GAP = ("The original clip could not be collected or did not match the A10 "
                "evidence. Nothing was stored and no Fal request was sent. Record the "
                "gap in the A11 report and decide with the owner; never rerender.")
OPERATOR_UNCERTAIN = ("The clip matched the A10 evidence, but the storage outcome is "
                      "uncertain (a write may have completed). No Fal request was sent. "
                      "Reconcile with the read-only preflight (0023 -Mode preflight): it reports "
                      "the stored row and the target blob (absent, matching or conflict). Do not "
                      "collect again unless the owner approves after that. Never rerender.")


class CollectSourceGap(RuntimeError):
    """Source missing or bytes not the A10 clip: nothing stored. Record the gap."""


def preflight(environ=None):
    """Checks that need no credential: opt-in on, no render key, paid switches off.

    The CLI calls this before building any Azure credential (ChatGPT A20.2-M3).
    """
    env = os.environ if environ is None else environ
    if not collect_enabled(env):
        raise CollectHeld("Collect disabled")
    from worker_readiness import paid_off_violations
    if paid_off_violations(env):  # R4-13: the one shared paid-off predicate
        raise CollectHeld("Collect refuses to run with a render key or paid switch set, or a render provider")


class CollectHeld(RuntimeError):
    """A fixed-text hold. `target` (B7-05) carries a structured target state when known."""
    def __init__(self, message, target=None):
        super().__init__(message)
        self.target = target


def collect_enabled(environ=None):
    env = os.environ if environ is None else environ
    return env.get("ENABLE_ONE_CLIP_COLLECT") == "true"


def _pinned(data, pilot):
    if type(data) is not bytes or len(data) != pilot["bytes"]:
        raise CollectSourceGap("Collected size does not match the A10 evidence")
    if hashlib.sha256(data).hexdigest() != pilot["sha256"]:
        raise CollectSourceGap("Collected bytes do not match the A10 evidence")
    return data


def _read_owner_file(path, pilot):
    """Re-review R4-14: one bounded read of a regular file at a canonical path.

    - The path must be absolute and canonical: no symlink anywhere in it
      (realpath must equal the normalized path), not just the last part.
    - Opened no-follow and non-blocking, so a FIFO or device cannot hang the
      open; the handle must be a regular file whose size is exactly the pinned
      clip size before anything is read.
    - At most pinned-size + 1 bytes are read; the hash check follows.
    """
    import stat
    raw = str(path)
    nofollow, nonblock = getattr(os, "O_NOFOLLOW", None), getattr(os, "O_NONBLOCK", None)
    if nofollow is None or nonblock is None:
        raise CollectSourceGap("Owner-collected file cannot be opened safely on this platform")
    if not os.path.isabs(raw) or os.path.realpath(raw) != os.path.normpath(raw):
        raise CollectSourceGap("Owner-collected file path must be absolute with no links")
    try:
        fd = os.open(raw, os.O_RDONLY | nofollow | nonblock)
    except OSError:
        raise CollectSourceGap("Owner-collected file unavailable") from None
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise CollectSourceGap("Owner-collected file is not a regular file")
        if info.st_size != pilot["bytes"]:
            raise CollectSourceGap("Collected size does not match the A10 evidence")
        data = handle.read(pilot["bytes"] + 1)
    return _pinned(data, pilot)


def _fetch_cdn(media_url, session, pilot):
    from video_download import download_mp4  # *.fal.media allowlist, no redirects
    try:
        # Byte limit is the pinned clip size; connect/read timeouts are bounded.
        data = download_mp4(media_url, session=session, max_bytes=pilot["bytes"],
                            strict_length=True, timeout=(10, 60))
    except Exception:
        raise CollectSourceGap("Original clip unavailable from the CDN source") from None
    finally:
        close = getattr(session, "close", None)
        if callable(close):
            close()
    return _pinned(bytes(data), pilot)


def collect_pilot_clip(*, enabled=False, source, jobs_table, finance_table, submission_table,
                       authorize_job, artifact_writer, media_url=None, media_session=None,
                       owner_file=None, environ=None, pilot=None, dry_run=False):
    """Store the A10 clip privately and record the verified artifact. GET-only or offline.

    dry_run=True (B7 preflight) runs every read-only check, reads and validates
    the clip, checks the container is private, and stops before any write.
    """
    pilot = PILOT if pilot is None else pilot  # read at call time, not definition time
    stored_attempted = []
    try:
        return _collect(stored_attempted=stored_attempted, enabled=enabled, source=source, jobs_table=jobs_table,
                        finance_table=finance_table, submission_table=submission_table,
                        authorize_job=authorize_job, artifact_writer=artifact_writer,
                        media_url=media_url, media_session=media_session,
                        owner_file=owner_file, environ=environ, pilot=pilot, dry_run=dry_run)
    except CollectHeld as held:
        # B7 round 3, B7-06: once a write may have happened, no hold is "ordinary":
        # it is uncertain and needs read-only reconciliation.
        if stored_attempted and OPERATOR_UNCERTAIN not in str(held):
            raise CollectHeld("Collect held; " + OPERATOR_UNCERTAIN, target=held.target) from None
        raise
    except CollectSourceGap as gap:
        raise CollectHeld(str(gap) + ". " + OPERATOR_GAP) from None
    except Exception:
        # Never echo URLs, storage errors or provider bodies. Once the verified
        # bytes went to storage, the outcome is uncertain, not "nothing stored".
        raise CollectHeld("Collect held; " + (OPERATOR_UNCERTAIN if stored_attempted
                                              else OPERATOR_GAP)) from None


def _collect(*, stored_attempted, enabled, source, jobs_table, finance_table, submission_table, authorize_job,
             artifact_writer, media_url, media_session, owner_file, environ, pilot, dry_run=False):
    if enabled is not True:
        raise CollectHeld("Collect disabled")
    preflight(environ)
    if source not in SOURCES:
        raise CollectHeld("Unknown collect source")

    from fal_one_clip import PROFILE, OneClipHeld, authorized_job, binding, require_binding
    from provider_submission_ledger import read_intent
    from finance_controls import load
    from one_clip_media import persist_verified_bytes

    job_id, project_id, owner_id = pilot["job_id"], pilot["project_id"], pilot["owner_id"]
    try:
        job = authorized_job(jobs_table, job_id, project_id, owner_id, authorize_job)
    except OneClipHeld:
        raise CollectHeld("Pilot job scope check failed") from None
    if job.get("status") != "processing":
        raise CollectHeld("Pilot job is not in the expected processing state")
    expected = binding(job)
    intent = read_intent(submission_table, job_id)
    try:
        require_binding(intent, expected)  # state must be 'submitted'; never POSTs
    except OneClipHeld:
        raise CollectHeld("Submission intent does not match the pilot") from None
    if intent.get("providerRequestId") != pilot["request_id"]:
        raise CollectHeld("Provider request is not the A10 request")
    reservation = load(finance_table, "reservation:" + job_id)
    if (reservation.get("state") != "reserved" or reservation.get("submissionFence") != job_id
            or reservation.get("projectId") != project_id or reservation.get("currency") != "USD"
            or type(reservation.get("reservedCents")) is not int or reservation["reservedCents"] < 50):
        raise CollectHeld("Pilot reservation is not the fenced A10 reservation")
    if job.get("blobName"):
        # Already collected: verify the stored bytes, never store twice.
        if (job.get("artifactSha256") != pilot["sha256"] or job.get("artifactBytes") != pilot["bytes"]
                or job.get("artifactProfile") != PROFILE
                or job.get("billingStatus") != "awaiting_verified_charge"
                or artifact_writer.verify(job_id, {"sha256": pilot["sha256"], "bytes": pilot["bytes"]})
                != job["blobName"]):
            raise CollectHeld("Stored artifact does not match the A10 evidence")
        return {"status": "awaiting_verified_charge", "event": "one_clip_collect_already_stored"}

    if source == "fal-cdn":
        if not isinstance(media_url, str) or media_session is None:
            raise CollectHeld("Media URL and session required for the CDN source")
        data = _fetch_cdn(media_url, media_session, pilot)
    else:
        if owner_file is None:
            raise CollectHeld("Owner-collected file required")
        data = _read_owner_file(owner_file, pilot)

    if dry_run:
        # B7 preflight: decode-validate the exact bytes and prove the container
        # is private, then stop. Nothing is written.
        from one_clip_media import validate_one_clip
        validate_one_clip(data)
        if artifact_writer.private_container_ok() is not True:
            raise CollectHeld("Pilot container is not verifiably private")
        # B7-05: read the exact target. A different blob already there is a conflict.
        target = artifact_writer.target_state(job_id, {"sha256": pilot["sha256"], "bytes": pilot["bytes"]})
        if target == "conflict":
            raise CollectHeld("A different blob already exists at the pilot target", target="conflict")
        # B7-04: the private-container check above is a Get Container Properties call; it
        # succeeding proves the owner's existing access supplies containers/read.
        return {"status": "preflight_ok", "event": "one_clip_collect_preflight_ok", "target": target,
                "container_read": "ok"}
    stored_attempted.append(True)
    return persist_verified_bytes(
        job_id=job_id, project_id=project_id, owner_id=owner_id, expected=expected,
        jobs_table=jobs_table, authorize_job=authorize_job, data=data,
        writer=artifact_writer, provider_file_size=pilot["bytes"], artifact_source=source)
