"""Release 5.0.1 hosted composition for the long-video path. Off by default.

This module is configuration and wiring only. It holds no credentials, sends
nothing at import, and adds no HTTP route by itself. Each hosted role runs as
its own process and identity:

* api         -- quote, approval, cancel and the owner-only export route
* worker      -- one original shot in flight per approved job (render key only)
* settlement  -- verified per-shot accounting (billing/request-history keys only)
* assembly    -- FFmpeg assembly and the guarded private publication (no keys)

Every role refuses to start unless its own flag is exactly "true", every other
role flag is off, and the job is bound to one exact approved quote. The
synthetic provider additionally installs a process-wide egress fence so that a
misconfigured synthetic process cannot resolve any Fal host.
"""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import os
import re
import socket
from urllib.parse import urlparse
from uuid import UUID

from azure.core import MatchConditions
from azure.core.exceptions import AzureError, ResourceExistsError, ResourceNotFoundError

from intake_scope import RENDER_SCOPE, intake_scope_allows
from long_video_reservations import AdmissionRejected, exact_reserved_snapshot, valid_digest
from long_video_storage_names import LEDGER_TABLE_ENV, StorageNamesInvalid, storage_binding, table_names


class HostedHeld(RuntimeError):
    """Fixed reason code only; never a prompt, key, URL, path or SDK message."""


ROLES = ("worker", "settlement", "assembly")
ROLE_FLAGS = {"worker": "ENABLE_V50_LONG_VIDEO_WORKER",
              "settlement": "ENABLE_V50_LONG_VIDEO_SETTLEMENT",
              "assembly": "ENABLE_V50_LONG_VIDEO_ASSEMBLY"}
API_FLAGS = ("ENABLE_V50_LONG_VIDEO_QUOTES", "ENABLE_V50_LONG_VIDEO_RESERVATIONS")
EXPORT_FLAG = "ENABLE_V50_LONG_VIDEO_EXPORT"
# Legacy one-clip and hosted single-clip lanes. Every hosted role and the 5.2.2
# ledger setup role refuse to start with any of them on (ChatGPT ed6f317 Low).
LEGACY_LANE_FLAGS = ("ENABLE_LOCAL_STUDIO_ONE_CLIP", "ENABLE_ONE_CLIP_INTAKE",
                     "STUDIO_HOSTED_FAL_ENABLED", "STUDIO_HOSTED_FAL_WORKER",
                     "STUDIO_HOSTED_FAL_SETTLEMENT", "ENABLE_FAL_ONE_CLIP", "ENABLE_PAID_FAL_WORKER")
PAID_FLAG = "ENABLE_V50_LONG_VIDEO_PAID_SUBMIT"
PROVIDERS = ("synthetic", "fal")
SOURCE_PARTITION = "long-video-sources-v1"
SYNTHETIC_PARTITION = "long-video-synthetic-provider-v1"
_SOURCE_KIND = "long-video-source-attestation-v1"
_UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", re.ASCII)
_ACCOUNT = re.compile(r"[a-z0-9]{3,24}")
_TABLE = re.compile(r"[A-Za-z][A-Za-z0-9]{2,62}")
_CONTAINER = re.compile(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]")
_STRONG_ETAG = re.compile(r'"[!#-~]{1,100}"', re.ASCII)
_MAX_RUN = timedelta(hours=8)
# Any credential-bearing provider variable. None may be visible to a role that
# does not own it; the synthetic configuration may see none at all.
_PROVIDER_KEY_ENV = ("FAL_KEY", "FAL_API_KEY", "FAL_BILLING_KEY", "FAL_REQUESTS_KEY")
_RENDER_VAULT_ENV = ("STUDIO_FAL_RENDER_SECRET_VERSION",)
_SETTLEMENT_VAULT_ENV = ("STUDIO_FAL_BILLING_SECRET_VERSION", "STUDIO_FAL_REQUESTS_SECRET_VERSION")
_VAULT_ENV = ("STUDIO_FAL_VAULT_NAME", *_RENDER_VAULT_ENV, *_SETTLEMENT_VAULT_ENV)
# The only provider hosts the paid path uses. The synthetic fence refuses them,
# and any other non-Azure host, before DNS resolution.
FAL_HOST_SUFFIXES = ("fal.run", "fal.ai", "fal.media")


def _need(ok, code):
    if not ok:
        raise HostedHeld(code)


def _off(value):
    return value in (None, "", "false")


def _uuid(value):
    try:
        return type(value) is str and UUID(value).int != 0 and str(UUID(value)) == value
    except ValueError:
        return False


def _cutoff(value):
    if type(value) is not str or not _UTC.fullmatch(value):
        return None
    try:
        return datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class Binding:
    """The one approved job a hosted role may touch. Never taken from HTTP input."""
    project_id: str
    owner_id: str
    quote_id: str
    quote_digest: str


@dataclass(frozen=True, slots=True)
class RoleConfig:
    role: str
    provider: str | None
    binding: Binding
    account: str
    jobs_table: str
    source_table: str
    container: str
    client_id: str
    not_after: datetime | None
    approved_cents: int | None
    drain: bool = False
    # Release 5.2.2: the table read for owner checks. None means jobs_table
    # itself (5.2.1); otherwise jobs_table is the separate long-video ledger and
    # this is AZURE_JOBS_TABLE, which the role only reads.
    owner_table: str | None = None
    # Release 5.2.2 (ChatGPT ed2dfea M7): the pilot storage fingerprint every
    # approved quote must carry; None outside pilot mode.
    storage_binding: str | None = None

    @property
    def target(self):
        return f"https://{self.account}.blob.core.windows.net/{self.container}"


def _storage(env):
    """(account, ledger, sources, container, client_id, owner_table).

    Without V52_LONG_VIDEO_LEDGER_TABLE the ledger is AZURE_JOBS_TABLE and
    owner_table is None (5.2.1). With it, every long-video row goes to that
    table and AZURE_JOBS_TABLE is only read for owner checks. All three tables
    must differ (Azure table names are case-insensitive).
    """
    account = env.get("AZURE_STORAGE_ACCOUNT", "")
    container, client_id = env.get("V50_LONG_VIDEO_CONTAINER", ""), env.get("AZURE_CLIENT_ID", "")
    try:
        # Shared with the API and the setup role (ChatGPT ed6f317 Mediums 1-2):
        # with V52_LONG_VIDEO_REQUIRE_LEDGER_SPLIT=true a missing ledger refuses.
        jobs, ledger, sources = table_names(env, need_sources=True)
    except StorageNamesInvalid:
        raise HostedHeld("storage_configuration_invalid") from None
    _need(_ACCOUNT.fullmatch(account) and _CONTAINER.fullmatch(container) and "--" not in container
          and _uuid(client_id), "storage_configuration_invalid")
    split = ledger is not None
    return account, (ledger if split else jobs), sources, container, client_id, (jobs if split else None)


def _binding(env):
    values = tuple(env.get(k, "") for k in ("V50_LONG_VIDEO_PROJECT_ID", "V50_LONG_VIDEO_OWNER_ID",
                                            "V50_LONG_VIDEO_QUOTE_ID"))
    digest = env.get("V50_LONG_VIDEO_QUOTE_DIGEST", "")
    _need(all(_uuid(v) for v in values) and valid_digest(digest), "job_binding_invalid")
    return Binding(*values, digest)


def role_config(role, env=None, *, now=None):
    """Validate a hosted role's whole configuration before it touches anything.

    Default configuration (no flags) always refuses. A role cannot borrow another
    role's flags or credentials. Paid submission additionally needs an exact,
    time-bounded permit for the one approved quote.
    """
    env = os.environ if env is None else env
    _need(role in ROLES, "role_unknown")
    _need(all(env.get(flag) == "true" for flag in API_FLAGS), "long_video_disabled")
    _need(env.get(ROLE_FLAGS[role]) == "true", "role_disabled")
    _need(all(_off(env.get(flag)) for other, flag in ROLE_FLAGS.items() if other != role)
          and _off(env.get(EXPORT_FLAG)), "role_flags_conflict")
    _need(env.get("V50_LONG_VIDEO_ROLE") == role, "role_mismatch")
    # Legacy one-clip and hosted single-clip lanes must stay off in these processes.
    _need(all(_off(env.get(k)) for k in LEGACY_LANE_FLAGS), "legacy_lane_enabled")
    _need(not any(k in env for k in _PROVIDER_KEY_ENV), "pasted_provider_key_refused")
    binding = _binding(env)
    account, jobs, sources, container, client_id, owner_table = _storage(env)
    provider = env.get("V50_LONG_VIDEO_PROVIDER")
    not_after = approved = None
    if role == "assembly":
        # Assembly never holds provider credentials, in either mode.
        _need(provider is None and not any(k in env for k in _VAULT_ENV) and _off(env.get(PAID_FLAG)),
              "assembly_provider_access_refused")
    else:
        _need(provider in PROVIDERS, "provider_unconfigured")
        if provider == "synthetic":
            _need(_off(env.get(PAID_FLAG)) and not any(k in env for k in _VAULT_ENV),
                  "synthetic_provider_access_refused")
        elif role == "worker" and env.get("V50_LONG_VIDEO_DRAIN") == "true":
            # Drain: poll known accepted requests to completion; never admit. Needs no
            # paid flag or permit (and refuses one), so it works after the window ends.
            _need(_off(env.get(PAID_FLAG)), "drain_cannot_submit")
            _need(not any(k in env for k in _SETTLEMENT_VAULT_ENV), "render_role_settlement_key_refused")
        elif role == "worker":
            _need(env.get(PAID_FLAG) == "true", "paid_submit_disabled")
            _need(not any(k in env for k in _SETTLEMENT_VAULT_ENV), "render_role_settlement_key_refused")
            now = datetime.now(timezone.utc) if now is None else now
            not_after = _cutoff(env.get("V50_LONG_VIDEO_NOT_AFTER"))
            _need(not_after is not None and now < not_after <= now + _MAX_RUN, "paid_window_closed")
            cents = env.get("V50_LONG_VIDEO_APPROVED_CENTS", "")
            _need(re.fullmatch(r"[1-9][0-9]{0,6}", cents) is not None, "paid_permit_invalid")
            approved = int(cents)
        else:
            _need(_off(env.get(PAID_FLAG)), "settlement_cannot_submit")
            _need(not any(k in env for k in _RENDER_VAULT_ENV), "settlement_role_render_key_refused")
    drain = role == "worker" and env.get("V50_LONG_VIDEO_DRAIN") == "true"
    _need(drain or _off(env.get("V50_LONG_VIDEO_DRAIN")), "drain_flag_invalid")
    try:
        fingerprint = storage_binding(env)
    except StorageNamesInvalid:
        raise HostedHeld("storage_configuration_invalid") from None
    return RoleConfig(role, provider, binding, account, jobs, sources, container, client_id,
                      not_after, approved, drain, owner_table, fingerprint)


def export_settings(env=None):
    """API-side export configuration. None when the route is off (it then answers 404)."""
    env = os.environ if env is None else env
    if env.get(EXPORT_FLAG) != "true":
        return None
    _need(all(env.get(flag) == "true" for flag in API_FLAGS), "long_video_disabled")
    _need(all(_off(env.get(flag)) for flag in ROLE_FLAGS.values()), "role_flags_conflict")
    _need(env.get("V50_LONG_VIDEO_PROVIDER") is None and not any(k in env for k in _VAULT_ENV)
          and not any(k in env for k in _PROVIDER_KEY_ENV), "api_provider_access_refused")
    account, container = env.get("AZURE_STORAGE_ACCOUNT", ""), env.get("V50_LONG_VIDEO_CONTAINER", "")
    cap = env.get("V50_LONG_VIDEO_EXPORT_MAX_BYTES", "")
    _need(_ACCOUNT.fullmatch(account) and _CONTAINER.fullmatch(container) and "--" not in container
          and re.fullmatch(r"[1-9][0-9]{0,11}", cap) is not None, "export_configuration_invalid")
    return f"https://{account}.blob.core.windows.net/{container}", int(cap)


# --------------------------------------------------------------------------
# Synthetic egress fence
# --------------------------------------------------------------------------

_FENCE = {"installed": False, "allowed": frozenset(), "refused": 0}
_REAL_GETADDRINFO = socket.getaddrinfo


def _host_allowed(host, allowed):
    if type(host) is bytes:
        host = host.decode("ascii", "replace")
    if type(host) is not str:
        return False
    name = host.rstrip(".").lower()
    if any(name == s or name.endswith("." + s) for s in FAL_HOST_SUFFIXES):
        return False
    return name in allowed


def _fenced_getaddrinfo(host, *args, **kwargs):
    if not _host_allowed(host, _FENCE["allowed"]):
        _FENCE["refused"] += 1
        raise OSError("egress_refused_by_synthetic_fence")
    return _REAL_GETADDRINFO(host, *args, **kwargs)


def install_synthetic_fence(cfg, env=None):
    """Refuse DNS for everything except this account's storage and local identity.

    Process-wide and one-way: there is no uninstall. Container Apps' managed
    identity endpoint is loopback; Azure Storage is reached by its exact hosts.
    """
    env = os.environ if env is None else env
    _need(isinstance(cfg, RoleConfig) and cfg.provider == "synthetic", "synthetic_fence_requires_synthetic")
    allowed = {"localhost", "127.0.0.1", "::1",
               f"{cfg.account}.table.core.windows.net", f"{cfg.account}.blob.core.windows.net"}
    identity = env.get("IDENTITY_ENDPOINT") or env.get("MSI_ENDPOINT")
    if identity:
        host = (urlparse(identity).hostname or "").lower()
        if host and not any(host == s or host.endswith("." + s) for s in FAL_HOST_SUFFIXES):
            allowed.add(host)
    _FENCE["allowed"] = frozenset(allowed)
    if not _FENCE["installed"]:
        socket.getaddrinfo = _fenced_getaddrinfo
        _FENCE["installed"] = True
    return _FENCE


def fence_refusals():
    return _FENCE["refused"]


# --------------------------------------------------------------------------
# Admission rechecks (owner, intake, parent hold, cancellation, permit)
# --------------------------------------------------------------------------

def owner_active(table, project_id, owner_id):
    """Server-side membership check by stored IDs; no bearer token in workers."""
    from project_models import ProjectRole, ProjectStatus
    from project_store import get_membership_role, get_project
    try:
        project = get_project(table, project_id)
        return (project is not None and project.project_id == project_id
                and project.status is ProjectStatus.ACTIVE
                and get_membership_role(table, project_id, owner_id) is ProjectRole.OWNER)
    except Exception:
        return False


def intake_open(env=None):
    """Worker admission: intake fully open ("false"), or paused (not the "all"
    hard stop) with the long-video-render scope named (Release 5.2.1). Unset,
    "all", a malformed scope list or Dev quote mode keep admission closed."""
    return intake_scope_allows(RENDER_SCOPE, "admit", os.environ if env is None else env)


def approved_quote(table, cfg):
    """The exact stored quote whose parent hold is still reserved for this binding."""
    b = cfg.binding
    try:
        q = exact_reserved_snapshot(table, project=b.project_id, owner=b.owner_id, quote_id=b.quote_id,
                                    storage_binding=cfg.storage_binding)
    except AdmissionRejected as error:
        # ChatGPT ed2dfea M7: a quote stamped for other storage holds with its own reason.
        if str(error) == "storage_binding_mismatch":
            raise HostedHeld("storage_binding_mismatch") from None
        raise HostedHeld("parent_hold_unverified") from None
    except (AzureError, Exception):
        raise HostedHeld("parent_hold_unverified") from None
    _need(q.quote_digest == b.quote_digest and q.concurrency == 1, "parent_hold_unverified")
    # Fixture-only catalog entries cannot reach the real adapter or its keys.
    if cfg.provider == "fal":
        from fal_provider import ONE_CLIP_MODEL
        _need(q.model_id in (None, "wan26-720p") and q.model_endpoint == ONE_CLIP_MODEL,
              "model_not_enabled_for_fal")
    if cfg.approved_cents is not None:
        _need(q.estimated_cents == cfg.approved_cents, "paid_permit_mismatch")
    return q


def admission_check(table, cfg, *, clock, env=None):
    """Return a callable for journal callbacks: owner, intake, window. Never raises."""
    b = cfg.binding

    def check(project, owner, quote_id, *_position):
        try:
            if (project, owner, quote_id) != (b.project_id, b.owner_id, b.quote_id):
                return False
            if cfg.role == "worker" and not intake_open(env):
                return False
            if cfg.not_after is not None and not clock() < cfg.not_after:
                return False
            return owner_active(table, project, owner)
        except Exception:
            return False
    return check


# --------------------------------------------------------------------------
# Provider mode, bound once per approved quote before its first attempt
# --------------------------------------------------------------------------

_BINDING_KIND = "long-video-provider-binding-v1"


def _provider_row(cfg):
    from finance_controls import PARTITION
    b = cfg.binding
    return {"PartitionKey": PARTITION, "RowKey": "long-provider-binding:" + b.quote_id,
            "schemaVersion": 1, "kind": _BINDING_KIND, "projectId": b.project_id, "ownerId": b.owner_id,
            "quoteId": b.quote_id, "quoteDigest": b.quote_digest, "provider": cfg.provider}


def provider_binding_exists(jobs, cfg):
    row = _provider_row(cfg)
    try:
        jobs.get_entity(partition_key=row["PartitionKey"], row_key=row["RowKey"])
        return True
    except ResourceNotFoundError:
        return False


def provider_binding(jobs, cfg, *, create):
    """Synthetic and Fal never share a quote. The worker binds the mode create-only
    before the first claim; every later worker, drain and settlement must match it."""
    expected = _provider_row(cfg)
    _need(cfg.provider in PROVIDERS, "provider_mode_unbound")

    def read():
        try:
            return jobs.get_entity(partition_key=expected["PartitionKey"], row_key=expected["RowKey"])
        except ResourceNotFoundError:
            return None

    row = read()
    if row is None and create:
        try:
            jobs.create_entity(expected, retry_total=0)
        except ResourceExistsError:
            pass
        row = read()
    _need(row is not None, "provider_mode_unbound")
    _need({k: row.get(k) for k in expected} == expected, "provider_mode_mismatch")
    return cfg.provider


# --------------------------------------------------------------------------
# Storage factories (managed identity only; no implicit account or dev credential)
# --------------------------------------------------------------------------

@contextmanager
def open_tables(cfg):
    """(ledger, sources, credential, owners). owners is the ledger itself unless
    a separate ledger is configured; then it is the jobs table, read only."""
    from azure.identity import ManagedIdentityCredential
    from deadline_send import guarded_table_client
    endpoint = f"https://{cfg.account}.table.core.windows.net"
    with ManagedIdentityCredential(client_id=cfg.client_id) as credential:
        with guarded_table_client(endpoint=endpoint, table_name=cfg.jobs_table,
                                  credential=credential) as jobs:
            with guarded_table_client(endpoint=endpoint, table_name=cfg.source_table,
                                      credential=credential) as sources:
                if cfg.owner_table is None:
                    yield jobs, sources, credential, jobs
                    return
                with guarded_table_client(endpoint=endpoint, table_name=cfg.owner_table,
                                          credential=credential) as owners:
                    yield jobs, sources, credential, owners


@contextmanager
def open_container(cfg, credential):
    from azure.storage.blob import ContainerClient
    with ContainerClient(account_url=f"https://{cfg.account}.blob.core.windows.net",
                         container_name=cfg.container, credential=credential, retry_total=0,
                         retry_connect=0, retry_read=0, retry_status=0) as container:
        _need(container.url == cfg.target, "storage_target_unverified")
        yield container


@contextmanager
def open_export_container(target, env=None):
    """API read-only access to the private export container, as the API identity."""
    from azure.identity import ManagedIdentityCredential
    from azure.storage.blob import ContainerClient
    env = os.environ if env is None else env
    _need(type(target) is str and target.startswith("https://") and _uuid(env.get("AZURE_CLIENT_ID", "")),
          "export_configuration_invalid")
    account_url, _, container = target.rpartition("/")
    with ManagedIdentityCredential(client_id=env["AZURE_CLIENT_ID"]) as credential:
        with ContainerClient(account_url=account_url, container_name=container, credential=credential,
                             retry_total=0, retry_connect=0, retry_read=0, retry_status=0) as client:
            yield client


# --------------------------------------------------------------------------
# Trusted private source attestations (worker writes, assembly reads)
# --------------------------------------------------------------------------

def shot_key(project_id, quote_id, position, attempt_id):
    return f"long-videos/{project_id}/{quote_id}/shots/{position:03d}/{attempt_id}.mp4"


def attestation_row(b, position, attempt_id, request_id, target, etag, size, digest):
    return {"PartitionKey": SOURCE_PARTITION, "RowKey": f"{b.quote_id}:{position:03d}",
            "kind": _SOURCE_KIND, "schemaVersion": 1, "projectId": b.project_id,
            "ownerId": b.owner_id, "quoteId": b.quote_id, "quoteDigest": b.quote_digest,
            "position": position, "attemptId": attempt_id, "providerRequestId": request_id,
            "target": target, "privateKey": shot_key(b.project_id, b.quote_id, position, attempt_id),
            "etag": etag, "sizeBytes": size, "sha256": digest}


def write_attestation(sources, cfg, position, attempt_id, request_id, etag, size, digest):
    """Create once. An identical existing row is accepted; anything else holds."""
    _need(_STRONG_ETAG.fullmatch(etag or "") and type(size) is int and size > 0 and valid_digest(digest),
          "source_attestation_invalid")
    row = attestation_row(cfg.binding, position, attempt_id, request_id, cfg.target, etag, size, digest)
    try:
        sources.create_entity(row, retry_total=0)
    except ResourceExistsError:
        pass
    seen = read_attestation_row(sources, cfg.binding.quote_id, position)
    _need(seen is not None and {k: seen.get(k) for k in row} == row, "source_attestation_conflict")
    return row


def read_attestation_row(sources, quote_id, position):
    try:
        return sources.get_entity(partition_key=SOURCE_PARTITION, row_key=f"{quote_id}:{position:03d}")
    except ResourceNotFoundError:
        return None


# --------------------------------------------------------------------------
# Durable publication candidate (API export route) -- only from server rows
# --------------------------------------------------------------------------

def load_candidate(table, project_id, owner_id, quote_id, *, storage_binding=None):
    """Rebuild the publication candidate from the server's own publication row.

    The quote digest must still match the stored approved quote. No request
    field, Blob metadata or caller path contributes. Missing means 404.
    """
    from long_video_publication_proof import PublicationCandidate
    try:
        row = table.get_entity(partition_key=f"long-exports:{project_id}", row_key=quote_id)
        q = exact_reserved_snapshot(table, project=project_id, owner=owner_id, quote_id=quote_id,
                                    storage_binding=storage_binding)
    except ResourceNotFoundError:
        return None
    except (AdmissionRejected, AzureError, Exception):
        return None
    size = row.get("bytes")
    if (row.get("owner") != owner_id or row.get("quote_hash") != q.quote_digest
            or row.get("blob_key") != f"long-videos/{project_id}/{quote_id}/final.mp4"
            or type(size) is not str or not re.fullmatch(r"[1-9][0-9]{0,18}", size)
            or not valid_digest(row.get("sha256")) or not valid_digest(row.get("snapshot_hash"))):
        return None
    return PublicationCandidate(quote_id, q.quote_digest, project_id, owner_id, row["blob_key"],
                                row["snapshot_hash"], int(size), row["sha256"])


# --------------------------------------------------------------------------
# Archive one verified shot privately (worker)
# --------------------------------------------------------------------------

_CHUNK = 2 * 1024 * 1024


def _read_back(blob, size, etag):
    digest, offset = sha256(), 0
    while offset < size:
        take = min(_CHUNK, size - offset)
        data = blob.download_blob(offset=offset, length=take, etag=etag, max_concurrency=1,
                                  match_condition=MatchConditions.IfNotModified,
                                  retry_total=0).readall()
        _need(type(data) is bytes and len(data) == take, "shot_readback_truncated")
        digest.update(data)
        offset += take
    return digest.hexdigest()


def archive_shot(container, cfg, position, attempt_id, data):
    """Create the canonical private shot once and verify every stored byte.

    Returns (etag, size, sha256). An existing object at the attempt-specific key
    is accepted only when its bytes match exactly; it is never overwritten.
    """
    from azure.storage.blob import ContentSettings
    _need(type(data) is bytes and data, "shot_media_missing")
    props = container.get_container_properties()
    _need("public_access" in props and props["public_access"] is None, "shot_target_not_private")
    digest, size = sha256(data).hexdigest(), len(data)
    key = shot_key(cfg.binding.project_id, cfg.binding.quote_id, position, attempt_id)
    blob = container.get_blob_client(key)
    _need(blob.url == f"{cfg.target}/{key}", "shot_target_unverified")
    try:
        blob.upload_blob(data, overwrite=False, length=size, max_concurrency=1,
                         content_settings=ContentSettings(content_type="video/mp4"),
                         metadata={"sha256": digest, "attempt_id": attempt_id})
    except ResourceExistsError:
        pass  # A prior run of this exact attempt; verify below, never overwrite.
    stored = blob.get_blob_properties()
    etag = stored.get("etag")
    settings = stored.get("content_settings")
    _need(_STRONG_ETAG.fullmatch(etag or "") and stored.get("size") == size
          and settings is not None and settings.get("content_type") == "video/mp4"
          and (stored.get("metadata") or {}).get("sha256") == digest
          and (stored.get("metadata") or {}).get("attempt_id") == attempt_id, "shot_archive_mismatch")
    _need(_read_back(blob, size, etag) == digest, "shot_archive_mismatch")
    return etag, size, digest
