"""R4 cross-branch (ChatGPT verdict, cross-branch Medium): owner playback of the
recovered R3 pilot clip.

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


def read_pilot_for_owner(*, job_id, project_id, owner_id, jobs_table, finance_table,
                         authorize_job, container):
    try:
        job = authorized_job(jobs_table, job_id, project_id, owner_id, authorize_job)
    except Exception:
        raise OneClipHeld('Owner authorization required') from None
    expected_name = f"renders/{job_id}.mp4"
    sha = job.get('artifactSha256')
    size = job.get('artifactBytes')
    if (job.get('status') != 'completed' or job.get('billingStatus') != 'settled'
            or job.get('artifactProfile') != PROFILE or job.get('blobName') != expected_name
            or type(sha) is not str or len(sha) != 64 or type(size) is not int
            or not 0 < size <= MAX_BYTES):
        raise OneClipHeld('Playback requires a settled, finalized artifact')
    try:
        reservation = load(finance_table, 'reservation:' + job_id)
    except Exception:
        raise OneClipHeld('Settlement receipt required') from None
    if (reservation.get('state') != 'settled' or not reservation.get('receiptKey')
            or not reservation.get('providerRequestId')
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
