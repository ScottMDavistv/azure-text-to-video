"""R184 protocol v3: the adopter job (Container Apps job, identity id-vr-prod-lv-adopter,
ledger role Ledger.AdoptLong). It never sends: it has no render key and no submit method.

Each scheduled run:
  1. reads the ledger fence to find the one active long-video approval (none -> idle, exit 0);
  2. loads that approval's stored 5.2.2 quote (digest-checked; read-only table access) and requires
     its quote digest and project to equal the approval's;
  3. advances each shot in order with ledger_adopter.adopt_shot (bind -> Fal status/result with the
     adopter's read-only key -> media check -> write-once archive with stored-byte re-hash ->
     record_archive), stopping at the first shot that is not archived yet;
  4. when every shot is archived and the approval is complete, assembles final.mp4 from the archive
     receipts (ETag-pinned, hashed) and stores it write-once with its verified ETag.
`assemble <approval_id>` runs step 4 alone (an owner-started manual execution, after the fence has
been released). Output: one JSON line. Exit 0 = the run finished (whatever it advanced); 2 = held
or halted (nothing unsafe happened); 3/4/5 = settings or writer refused before any work.
"""
import json
import os
import sys

import ledger_adopter as la

ADOPTER_SETTINGS = ("LV_QUOTE_STORAGE_ACCOUNT", "LV_QUOTE_TABLE", "LV_ARCHIVE_STORAGE_ACCOUNT",
                    "LV_ARCHIVE_CONTAINER", "AZURE_CLIENT_ID", "STUDIO_FAL_VAULT_NAME",
                    "STUDIO_FAL_ADOPTER_CLIENT_ID", "STUDIO_FAL_ADOPTER_SECRET_VERSION")


def load_quote(table, quote_id, limits):
    """The stored quote exactly as 5.2.2 persisted it, rebuilt and digest-checked (_frozen_snapshot)."""
    from long_video_reservations import PARTITION, _frozen_snapshot, _quote_key
    row = table.get_entity(partition_key=PARTITION, row_key=_quote_key(quote_id))
    return _frozen_snapshot(row, quote_id=quote_id, project=row["projectId"], owner=row["ownerId"], limits=limits)


def adopt_approval(client, fal, container, quote, *, validate):
    from ledger_client import COMMITTED
    a = client.read("approval", {"key": "approval:" + quote.quote_id})
    if a.kind != COMMITTED:
        return {"approval": quote.quote_id, "held": "approval_unread", "shots": [], "allArchived": False}
    if a.result.get("quoteDigest") != quote.quote_digest or a.result.get("project") != quote.project_id:
        return {"approval": quote.quote_id, "held": "quote_mismatch", "shots": [], "allArchived": False}
    shots = []
    for position, plan_shot in enumerate(quote.shots, 1):
        state, why = la.adopt_shot(client, fal, container, la.Shot(quote.quote_id, quote.project_id, position,
                                                                    plan_shot.duration_s),
                                   validate=la.media_check(getattr(quote, "model_id", None), validate))
        shots.append({"position": position, "state": state, "detail": why})
        if state != la.ARCHIVED:
            break                                     # strictly in order, like the sender
    done = len(shots) == len(quote.shots) and all(s["state"] == la.ARCHIVED for s in shots)
    return {"approval": quote.quote_id, "approvalState": a.result.get("state"), "shots": shots, "allArchived": done}


def tick(client, fal, container, load, *, validate, assemble=la.assemble_complete):
    from ledger_client import COMMITTED
    f = client.read("fence")
    if f.kind != COMMITTED:
        return 2, {"halted": "fence_unread"}
    if f.result is None:
        return 0, {"idle": True}
    quote = load(f.result["approvalId"])
    report = adopt_approval(client, fal, container, quote, validate=validate)
    if "held" in report:
        return 2, report
    if report["allArchived"]:
        a = client.read("approval", {"key": "approval:" + quote.quote_id})
        if a.kind == COMMITTED and a.result.get("state") == "complete":
            try:
                report["final"] = assemble(client, container, quote, quote.project_id)
            except la.AdopterHeld as exc:
                report["finalHeld"] = str(exc)
                return 2, report
    return 0, report


def assemble_only(client, container, load, approval_id, *, assemble=la.assemble_complete):
    quote = load(approval_id)
    try:
        return 0, {"approval": approval_id, "final": assemble(client, container, quote, quote.project_id)}
    except la.AdopterHeld as exc:
        return 2, {"approval": approval_id, "finalHeld": str(exc)}


def validate_settings(env):
    """Every setting, checked with no I/O, before any writer, vault, storage or Fal access."""
    for name in ADOPTER_SETTINGS:
        if not env.get(name):
            raise ValueError("missing setting " + name)
    if env["AZURE_CLIENT_ID"] != env["STUDIO_FAL_ADOPTER_CLIENT_ID"]:
        raise ValueError("this job must run as the adopter identity")
    from long_video_plan import QuoteLimits
    from studio_vault_credentials import _config
    QuoteLimits.from_env(env)                         # the same quote policy the API uses
    _config(env, "adopter")                           # vault lane: pinned version, own distinct identity


def _production(env):
    import requests
    from azure.data.tables import TableServiceClient
    from azure.storage.blob import BlobServiceClient
    from ledger_identity import managed_identity_credential
    from long_video_plan import QuoteLimits
    from one_clip_media import validate_one_clip
    from studio_vault_credentials import read_adopter_key
    cred = managed_identity_credential(env["AZURE_CLIENT_ID"], env)
    table = TableServiceClient(endpoint=f"https://{env['LV_QUOTE_STORAGE_ACCOUNT']}.table.core.windows.net",
                               credential=cred, connection_timeout=5, read_timeout=10, retry_total=0
                               ).get_table_client(env["LV_QUOTE_TABLE"])
    container = BlobServiceClient(account_url=f"https://{env['LV_ARCHIVE_STORAGE_ACCOUNT']}.blob.core.windows.net",
                                  credential=cred, connection_timeout=5, read_timeout=60, retry_total=0
                                  ).get_container_client(env["LV_ARCHIVE_CONTAINER"])
    limits = QuoteLimits.from_env(env)
    fal = la.FalReadPort(api_key=read_adopter_key(env=env), session=requests.Session())
    return {"fal": fal, "container": container, "load": lambda qid: load_quote(table, qid, limits),
            "validate": validate_one_clip}


def main(argv=None, *, env=None, connect=None, deps=None, out=sys.stdout):
    from ledger_identity import LedgerConfigError
    env = os.environ if env is None else env
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        validate_settings(env)
    except Exception as exc:
        out.write(json.dumps({"job": "adopter", "refused": str(exc)}) + "\n")
        return 3
    try:
        if connect is None:
            from ledger_identity import connect
        client = connect(env)
    except LedgerConfigError as exc:
        out.write(json.dumps({"job": "adopter", "refused": str(exc)}) + "\n")
        return 4 if "writer" in str(exc) else 3
    try:
        d = deps if deps is not None else _production(env)
    except Exception:
        out.write(json.dumps({"job": "adopter", "refused": "adopter dependencies unavailable"}) + "\n")
        return 5
    if args[:1] == ["assemble"] and len(args) == 2:
        code, report = assemble_only(client, d["container"], d["load"], args[1])
    elif not args:
        code, report = tick(client, d["fal"], d["container"], d["load"], validate=d["validate"])
    else:
        out.write(json.dumps({"job": "adopter", "refused": "usage: ledger_adopter_main.py [assemble <approval_id>]"}) + "\n")
        return 64
    out.write(json.dumps({"job": "adopter", **report}, sort_keys=True, default=str) + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
