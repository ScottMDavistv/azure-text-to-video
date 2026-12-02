"""R4 cross-branch (ChatGPT verdict, cross-branch Medium): owner playback of the
recovered R3 pilot clip.

Decision (Scott, 2026-12-02, ChatGPT re-review Q2): this is an OWNER
VERIFICATION PROCEDURE, not an access boundary. Scott holds a direct read role
on oneclip-pilot for the A12 window; this check proves the bytes he plays are
the exact A10 clip, settled against its own verified receipt.

The pilot artifact lives in the private ``oneclip-pilot`` container written by
A20.2 collect. The Studio API keeps Blob Data Reader on ``videos`` only; this
path does NOT widen that. Instead the owner reads the clip with an owner-run,
receipt-bound check:

Order (each step refuses unless the previous one is durable):
1. collect -> persist_verified_bytes: job ``processing``,
   ``billingStatus=awaiting_verified_charge``, ``blobName=renders/<job>.mp4``;
2. settle_one_clip: the reservation is ``settled`` with the verified receipt key
   and the original provider request ID;
3. finalize_paid_job: job ``completed``, ``billingStatus=settled``;
4. this module: only after 3, the OWNER (authorize_job, owner-only) reads the
   exact blob from a private container and gets bytes whose sha256 and byte
   count match the job row. Anything else is refused; nothing is written.

No provider, no network beyond the injected container, no API route.
"""
import hashlib

from fal_one_clip import PROFILE, OneClipHeld, authorized_job
from finance_controls import load
from one_clip_media import MAX_BYTES


PLAYBACK_CONTAINER = "oneclip-pilot"


def read_pilot_for_owner(*, job_id, project_id, owner_id, jobs_table, finance_table,
                         authorize_job, container, pilot=None):
    # Re-review R4-09: bound to the exact A10 pilot (job, project, owner,
    # provider request, bytes and hash) and to the oneclip-pilot container.
    if pilot is None:
        from one_clip_collect import PILOT as pilot
    if (job_id, project_id, owner_id) != (pilot["job_id"], pilot["project_id"], pilot["owner_id"]):
        raise OneClipHeld('Not the A10 pilot')
    # Pre-review Low: fail closed when the container does not name itself.
    if getattr(container, "container_name", None) != PLAYBACK_CONTAINER:
        raise OneClipHeld('Playback reads only the oneclip-pilot container')
    try:
        job = authorized_job(jobs_table, job_id, project_id, owner_id, authorize_job)
    except Exception:
        raise OneClipHeld('Owner authorization required') from None
    expected_name = f"renders/{job_id}.mp4"
    sha = job.get('artifactSha256')
    size = job.get('artifactBytes')
    if (job.get('status') != 'completed' or job.get('billingStatus') != 'settled'
            or job.get('artifactProfile') != PROFILE or job.get('blobName') != expected_name
            or sha != pilot["sha256"] or size != pilot["bytes"]
            or not 0 < size <= MAX_BYTES):
        raise OneClipHeld('Playback requires a settled, finalized artifact')
    try:
        reservation = load(finance_table, 'reservation:' + job_id)
    except Exception:
        raise OneClipHeld('Settlement receipt required') from None
    if (reservation.get('state') != 'settled' or not reservation.get('receiptKey')
            or reservation.get('providerRequestId') != pilot['request_id']
            or reservation.get('projectId') != project_id):
        raise OneClipHeld('Settlement receipt required')
    properties = container.get_container_properties()
    if 'public_access' not in properties or properties['public_access'] is not None:
        raise OneClipHeld('Private container verification required')
    data = bytearray()
    for chunk in container.get_blob_client(expected_name).download_blob().chunks():
        if len(data) + len(chunk) > MAX_BYTES:
            raise OneClipHeld('Stored artifact oversized')
        data.extend(chunk)
    data = bytes(data)
    if len(data) != size or hashlib.sha256(data).hexdigest() != sha:
        raise OneClipHeld('Stored artifact integrity mismatch')
    return {'job_id': job_id, 'bytes': data, 'sha256': sha, 'size': size,
            'receipt_key': reservation['receiptKey'],
            'provider_request_id': reservation['providerRequestId']}
