"""R4 A20.2: manual, collect-only entry point for the Release 3 pilot clip.

Default (and `--check`) makes no network call. `--preflight` (B7) runs every
read-only check of `--collect-only` and stops before any write. `--collect-only` stores the one
A10 clip once and exits. It can never send a Fal request: no Fal client is
built, no Fal key is read, and it refuses to start if a render key or paid
switch is present in its environment.

Sources (decision D6):
- `--source fal-cdn`: the media URL comes only from ONE_CLIP_COLLECT_MEDIA_URL
  (a Key Vault secret reference on the collect job), never from arguments, and
  is never printed;
- `--source owner-collected --owner-file PATH --principal-oid OID`: Scott's
  hash-verified copy (D6, decided 2026-12-02). Reading the file needs no
  network; persisting it writes only to sttextvideo1794671698 / VideoJobs /
  oneclip-pilot, with the owner's own Azure CLI sign-in, which must be OID.

Output is one fixed JSON line. Exit 0 stored or already stored, 78 held, 64 usage.
"""
import argparse
import json
import os
import sys

EXIT_OK, EXIT_HELD, EXIT_USAGE = 0, 78, 64


def check():
    from one_clip_collect import PILOT, collect_enabled
    from worker_readiness import (SETTLEMENT_PROHIBITED_CREDENTIALS, SETTLEMENT_PROHIBITED_SWITCHES,
                                  SETTLEMENT_PROVIDER_SETTINGS, paid_off_violations)
    env = os.environ
    bad = set(paid_off_violations(env))  # R4-13: same predicate as preflight
    return {"service": "one-clip-collect", "collect_enabled": collect_enabled(),
            "pilot_job": PILOT["job_id"], "pilot_request": PILOT["request_id"],
            "render_key_present": bool(bad & set(SETTLEMENT_PROHIBITED_CREDENTIALS)),
            "paid_switches_on": bool(bad & set(SETTLEMENT_PROHIBITED_SWITCHES)),
            "render_provider_set": bool(bad & set(SETTLEMENT_PROVIDER_SETTINGS)),
            "paid_off": not bad,
            "media_url_configured": bool(env.get("ONE_CLIP_COLLECT_MEDIA_URL"))}


def production_deps():
    """Managed-identity storage only. Deliberately no provider credential."""
    from one_clip_pilot_cli import membership_authorizer
    from storage import PrivateOneClipWriter, get_blob_container_client, get_jobs_table_client
    jobs = get_jobs_table_client()
    return {"jobs_table": jobs, "finance_table": jobs, "submission_table": jobs,
            "authorize_job": membership_authorizer(jobs),
            "artifact_writer": PrivateOneClipWriter(get_blob_container_client())}


# Re-review R4-06 (D6 = owner-collected copy): the owner-file run is bound to
# exactly these storage targets and to the approved owner's signed-in Azure CLI
# principal. Environment overrides that point anywhere else are refused.
OWNER_COLLECT_TARGET = {"account": "sttextvideo1794671698", "table": "VideoJobs",
                        "container": "oneclip-pilot"}
_TARGET_ENV = {"AZURE_STORAGE_ACCOUNT": "account", "AZURE_JOBS_TABLE": "table",
               "AZURE_BLOB_CONTAINER": "container"}


def _token_claims(token):
    """Claims of our own access token (identity self-check, not auth)."""
    import base64
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
        return claims if isinstance(claims, dict) else {}
    except (IndexError, ValueError, AttributeError):
        return {}


def _token_oid(token):
    return str(_token_claims(token).get("oid", "")).lower()


def _token_tid(token):
    return str(_token_claims(token).get("tid", "")).lower()


class _OwnerBoundCredential:
    """Wraps the owner's credential; refuses any token not issued to the owner."""

    def __init__(self, inner, oid, tid=None):
        from one_clip_collect import APPROVED_TENANT_ID
        self._inner, self._oid, self._tid = inner, oid, (tid or APPROVED_TENANT_ID)

    def get_token(self, *scopes, **kwargs):
        from one_clip_collect import CollectHeld
        token = self._inner.get_token(*scopes, **kwargs)
        raw = getattr(token, "token", "")
        # B7 / re-review 3 R4-06: tenant AND owner, on every token handed out.
        if _token_tid(raw) != self._tid:
            raise CollectHeld("Signed-in tenant is not the approved tenant")
        if _token_oid(raw) != self._oid:
            raise CollectHeld("Signed-in principal is not the approved owner")
        return token


def owner_file_deps(principal_oid, environ=None, credential=None, clients=None):
    """Storage dependencies for the owner-collected source, bound to exact targets."""
    import uuid
    from one_clip_collect import CollectHeld
    env = os.environ if environ is None else environ
    from one_clip_collect import APPROVED_OWNER_OID
    try:
        expected = str(uuid.UUID(principal_oid)).lower()
    except (TypeError, ValueError, AttributeError):
        raise CollectHeld("Approved owner principal required") from None
    # Pre-review M-4: the supplied ID must BE the approved owner, not merely
    # match whoever is signed in.
    if expected != APPROVED_OWNER_OID:
        raise CollectHeld("Principal is not the approved owner")
    for name, field in _TARGET_ENV.items():
        if env.get(name) not in (None, "", OWNER_COLLECT_TARGET[field]):
            raise CollectHeld("Storage target differs from the approved collect target")
    if credential is None:
        from azure.identity import AzureCliCredential  # the owner's own sign-in only
        from one_clip_collect import APPROVED_TENANT_ID
        credential = AzureCliCredential(tenant_id=APPROVED_TENANT_ID)
    # Re-review 2, R4-06: the checked credential IS the one the clients use,
    # and every token it hands them is re-checked against the approved owner.
    credential = _OwnerBoundCredential(credential, expected)
    try:
        credential.get_token("https://storage.azure.com/.default")
    except CollectHeld:
        raise
    except Exception:
        raise CollectHeld("Owner sign-in unavailable") from None
    if clients is None:
        from azure.data.tables import TableServiceClient
        from azure.storage.blob import BlobServiceClient
        account = OWNER_COLLECT_TARGET["account"]
        from deadline_send import guard_policies  # A20.5: settlement writes are checked at every send
        clients = (
            TableServiceClient(endpoint=f"https://{account}.table.core.windows.net",
                               credential=credential, per_retry_policies=guard_policies()
                               ).get_table_client(OWNER_COLLECT_TARGET["table"]),
            BlobServiceClient(account_url=f"https://{account}.blob.core.windows.net",
                              credential=credential).get_container_client(OWNER_COLLECT_TARGET["container"]))
    from one_clip_pilot_cli import membership_authorizer
    from storage import PrivateOneClipWriter
    jobs, container = clients
    return {"jobs_table": jobs, "finance_table": jobs, "submission_table": jobs,
            "authorize_job": membership_authorizer(jobs),
            "artifact_writer": PrivateOneClipWriter(container)}


def _session():
    import requests
    session = requests.Session()
    session.trust_env = False  # no proxy or netrc credentials from the environment
    return session


def collect(source, owner_file=None, deps=None, session_factory=_session, principal_oid=None,
            dry_run=False):
    from one_clip_collect import CollectHeld, collect_pilot_clip, preflight
    try:
        preflight()  # opt-in, no render key, paid off: before any Azure credential exists
        if deps is None:
            deps = owner_file_deps(principal_oid) if source == "owner-collected" else production_deps()
        extra = {}
        if source == "fal-cdn":
            extra = {"media_url": os.environ.get("ONE_CLIP_COLLECT_MEDIA_URL"),
                     "media_session": session_factory()}
        else:
            extra = {"owner_file": owner_file}
        result = collect_pilot_clip(enabled=True, source=source, dry_run=dry_run, **deps, **extra)
        out = {"status": result["status"], "event": result["event"],
               "outcome": _OUTCOMES.get(result["event"], "held")}
        for key in ("target", "container_read"):  # B7-05/B7-04: structured evidence
            if key in result:
                out[key] = result[key]
        return out
    except CollectHeld as exc:
        # CollectHeld messages are fixed strings written in one_clip_collect.
        from one_clip_collect import OPERATOR_UNCERTAIN
        out = {"status": "held", "reason": str(exc),
               "outcome": "uncertain" if OPERATOR_UNCERTAIN in str(exc) else "held"}
        if getattr(exc, "target", None):
            out["target"] = exc.target
        return out
    except Exception:
        return {"status": "held", "reason": "unexpected failure; no Fal request was sent", "outcome": "held"}


# B7 round 2, Q3: operator evidence names the outcome plainly.
_OUTCOMES = {"one_clip_artifact_verified": "fresh",
             "one_clip_artifact_already_recorded": "already_recorded",
             "one_clip_collect_already_stored": "already_recorded",
             "one_clip_collect_preflight_ok": "preflight_ok"}


class FixedParser(argparse.ArgumentParser):
    def error(self, message):
        print(json.dumps({"status": "held", "reason": "invalid arguments"}))
        raise SystemExit(EXIT_USAGE)


def main(argv=None):
    parser = FixedParser(description="One-clip collect-only (A20.2)", add_help=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--collect-only", action="store_true")
    # B7: every read-only check of --collect-only (sign-in, pilot rows, owner
    # file, decode validation, private container); stops before any write.
    mode.add_argument("--preflight", action="store_true")
    parser.add_argument("--source", choices=("fal-cdn", "owner-collected"))
    parser.add_argument("--owner-file")
    parser.add_argument("--principal-oid")
    args = parser.parse_args(argv)
    if not (args.collect_only or args.preflight):
        print(json.dumps(check(), sort_keys=True))
        return EXIT_OK
    owner = args.source == "owner-collected"
    if (args.source is None or owner != (args.owner_file is not None)
            or owner != (args.principal_oid is not None)):
        print(json.dumps({"status": "held",
                          "reason": "source (and owner file and principal for owner-collected) required"}))
        return EXIT_USAGE
    result = collect(args.source, args.owner_file, principal_oid=args.principal_oid,
                     dry_run=args.preflight)
    print(json.dumps(result, sort_keys=True))
    return EXIT_OK if result["status"] != "held" else EXIT_HELD


if __name__ == "__main__":
    sys.exit(main())
