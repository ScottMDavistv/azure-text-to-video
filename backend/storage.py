import os

from azure.identity import DefaultAzureCredential
from azure.storage.blob import BlobServiceClient
from azure.data.tables import TableServiceClient


STORAGE_ACCOUNT = os.getenv("AZURE_STORAGE_ACCOUNT", "sttextvideo1794671698")
BLOB_CONTAINER = os.getenv("AZURE_BLOB_CONTAINER", "videos")
JOBS_TABLE = os.getenv("AZURE_JOBS_TABLE", "VideoJobs")


def get_credential():
    client_id = os.getenv("AZURE_CLIENT_ID")
    return DefaultAzureCredential(
        managed_identity_client_id=client_id
    )


def get_blob_container_client():
    service = BlobServiceClient(
        account_url=f"https://{STORAGE_ACCOUNT}.blob.core.windows.net",
        credential=get_credential(),
    )
    return service.get_container_client(BLOB_CONTAINER)


def get_jobs_table_client():
    service = TableServiceClient(
        endpoint=f"https://{STORAGE_ACCOUNT}.table.core.windows.net",
        credential=get_credential(),
    )
    return service.get_table_client(JOBS_TABLE)


def upload_rendered_video(job_id, content):
    from uuid import UUID
    from azure.storage.blob import ContentSettings

    validated_id = str(UUID(str(job_id)))
    blob_name = f"renders/{validated_id}.mp4"

    blob = get_blob_container_client().get_blob_client(blob_name)

    blob.upload_blob(
        content,
        overwrite=False,
        content_settings=ContentSettings(
            content_type="video/mp4"
        ),
    )

    return blob_name


class PrivateOneClipWriter:
    """Explicit injected container only; never resolves a default Azure account.

    Conditional create and bounded readback tolerate a lost upload ACK without
    overwriting any bytes. Container privacy must be verified on every operation.
    """
    def __init__(self, container):
        self.container = container

    def _blob(self, job_id):
        from uuid import UUID
        from one_clip_media import ClipMediaRejected
        if str(UUID(job_id)) != job_id:
            raise ClipMediaRejected("Invalid artifact identity")
        properties = self.container.get_container_properties()
        if 'public_access' not in properties or properties['public_access'] is not None:
            raise ClipMediaRejected("Private container verification required")
        return self.container.get_blob_client(f"renders/{job_id}.mp4")

    def private_container_ok(self):
        """Read-only: True only if the container reports no public access."""
        properties = self.container.get_container_properties()
        return 'public_access' in properties and properties['public_access'] is None

    def target_state(self, job_id, metadata):
        """B7-05, read-only: 'absent', 'matching' (the exact verified bytes are already
        there), or 'conflict' (something else is there). Unreadable propagates."""
        from azure.core.exceptions import ResourceNotFoundError
        from one_clip_media import ClipMediaRejected
        try:
            self.verify(job_id, metadata)
            return 'matching'
        except ResourceNotFoundError as exc:
            # B7 round 2, B7-05: only a confirmed blob-not-found is absence. A missing
            # container (or any other not-found) propagates and holds.
            if getattr(exc, 'error_code', None) == 'BlobNotFound':
                return 'absent'
            raise
        except ClipMediaRejected:
            return 'conflict'

    def verify(self, job_id, metadata, *, duration_s=5):
        from one_clip_media import validate_one_clip, MAX_BYTES, ClipMediaRejected
        blob = self._blob(job_id)
        data = bytearray()
        for chunk in blob.download_blob().chunks():
            if len(data)+len(chunk)>MAX_BYTES:
                raise ClipMediaRejected("Stored artifact oversized")
            data.extend(chunk)
        actual = validate_one_clip(bytes(data), duration_s=duration_s)
        if actual['sha256'] != metadata['sha256'] or actual['bytes'] != metadata['bytes']:
            raise ClipMediaRejected("Stored artifact integrity mismatch")
        return f"renders/{job_id}.mp4"

    def __call__(self, job_id, data, metadata, *, duration_s=5):
        from azure.core.exceptions import ResourceExistsError
        from azure.storage.blob import ContentSettings
        from one_clip_media import validate_one_clip, ClipMediaRejected
        actual = validate_one_clip(data, duration_s=duration_s)
        if actual != metadata:
            raise ClipMediaRejected("Artifact metadata mismatch")
        blob = self._blob(job_id)
        try:
            blob.upload_blob(data, overwrite=False,
                content_settings=ContentSettings(content_type='video/mp4'),
                metadata={'sha256':actual['sha256']}, retry_total=0)
        except ResourceExistsError:
            pass  # Compare actual persisted bytes; never trust metadata alone.
        return self.verify(job_id, actual, duration_s=duration_s)
