"""R184 protocol v3: the adopter job (Container Apps job, identity id-vr-prod-lv-adopter,
ledger role Ledger.AdoptLong). It never sends: it has no render key and no submit method.

Each scheduled run:
  1. reads the ledger fence to find the one active long-video approval (none -> idle, exit 0);
  2. loads that approval's stored 5.2.2 quote (digest-checked; read-only table access) and requires
     its quote digest and project to equal the approval's;
  3. advances each shot in order with ledger_adopter.adopt_shot (bind -> Fal status/result with the
     adopter's read-only key -> media check -> write-once archive with stored-byte re-hash ->
     record_archive), stopping at the first shot that is not archived yet;
  4. 5.3: for every complete approval without a final receipt - whether or not it still holds the
     fence - assembles final.mp4 from the archive receipts (ETag-pinned, hashed), stores it write-once
     and records its verified receipt in the ledger (record_final), where the API reads it.
`assemble <approval_id>` runs step 4 for one approval (an owner-started manual execution). Output: one JSON line. Exit 0 = the run finished (whatever it advanced); 2 = held
or halted (nothing unsafe happened); 3/4/5 = settings or writer refused before any work.
"""
import json
import os
import sys
import time

import ledger_adopter as la

ADOPTER_SETTINGS = ("LV_QUOTE_STORAGE_ACCOUNT", "LV_QUOTE_TABLE", "LV_ARCHIVE_STORAGE_ACCOUNT",
                    "LV_ARCHIVE_CONTAINER", "AZURE_CLIENT_ID", "STUDIO_FAL_VAULT_NAME",
                    "STUDIO_FAL_ADOPTER_CLIENT_ID", "STUDIO_FAL_ADOPTER_SECRET_VERSION",
                    "STUDIO_FAL_COLLECTOR_CLIENT_ID")          # 5.4: without it, "not the collector" was never checked


def load_quote(table, quote_id, limits=None):
    """The stored quote exactly as 5.2.2 persisted it, rebuilt and digest-checked (_frozen_snapshot). 5.5 (R247): by its
    own frozen terms. ``limits`` no longer matters: a paid clip is saved also after a limit was lowered."""
    from long_video_reservations import PARTITION, _frozen_snapshot, _quote_key
    row = table.get_entity(partition_key=PARTITION, row_key=_quote_key(quote_id))
    return _frozen_snapshot(row, quote_id=quote_id, project=row["projectId"], owner=row["ownerId"])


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
                                                                    plan_shot.duration_s,
                                                                    quote.shot_endpoint(plan_shot)),
                                   validate=la.media_check(getattr(quote, "model_id", None), validate))
        shots.append({"position": position, "state": state, "detail": why})
        if state != la.ARCHIVED:
            break                                     # strictly in order, like the sender
    done = len(shots) == len(quote.shots) and all(s["state"] == la.ARCHIVED for s in shots)
    return {"approval": quote.quote_id, "approvalState": a.result.get("state"), "shots": shots, "allArchived": done}


PUBLISH_BUDGET_SECONDS = 600       # no further video is started after this; one join may take up to 15 minutes


def publish_pending(client, container, load, *, assemble, clock=time.monotonic):
    """5.3: the complete plans without a final receipt that are due, untried and newest first. Each try is
    recorded in the ledger before it starts, so one that fails, or that ends the whole run, waits its turn and
    never keeps the others from being published. Returns (finals by approval, holds by approval)."""
    started = clock()
    from ledger_client import COMMITTED, REFUSED
    work = client.read("pending_finals")
    if work.kind != COMMITTED:
        return {}, {"*": "pending_finals_unread"}
    finals, held = {}, {}
    for approval_id in work.result["approvals"]:
        if clock() - started > PUBLISH_BUDGET_SECONDS:
            break                                             # still due: the next run starts with them
        turn = la._receipt(client, "start_final_try", {"approval_id": approval_id})
        if turn.kind == REFUSED:
            continue                                          # another run has it, or it is already published
        if turn.kind != COMMITTED:
            held[approval_id] = "try_not_recorded"
            continue
        try:
            quote = load(approval_id)
            finals[approval_id] = la.publish_final(client, container, quote, quote.project_id, assemble=assemble)
        except la.AdopterHeld as exc:
            held[approval_id] = str(exc)
        except Exception as exc:                              # its fixed reason only, never content
            reason = str(exc) if type(exc).__name__ == "AssemblyHeld" else type(exc).__name__
            held[approval_id] = "assembly_failed: " + reason[:80]
    return finals, held


def tick(client, fal, container, load, *, validate, assemble=la.assemble_complete):
    """Advance the fenced plan's clips, then publish whatever is complete. A problem with one plan's clips
    never keeps another plan's finished video from being published."""
    code, report = _tick_clips(client, fal, container, load, validate=validate)
    finals, held = publish_pending(client, container, load, assemble=assemble)
    if finals:
        report.pop("idle", None)
        report["finals"] = finals
        if report.get("approval") in finals:
            report["final"] = finals[report["approval"]]
    if held:
        report.pop("idle", None)
        report["finalHeld"] = held
        code = code or 2
    return code, report


def _tick_clips(client, fal, container, load, *, validate):
    from ledger_client import COMMITTED
    f = client.read("fence")
    if f.kind != COMMITTED:
        return 2, {"halted": "fence_unread"}
    if f.result is None:
        return 0, {"idle": True}
    quote = load(f.result["approvalId"])
    report = adopt_approval(client, fal, container, quote, validate=validate)
    return (2 if "held" in report else 0), report


def assemble_only(client, container, load, approval_id, *, assemble=la.assemble_complete):
    quote = load(approval_id)
    try:
        return 0, {"approval": approval_id, "final": la.publish_final(client, container, quote, quote.project_id,
                                                                    assemble=assemble)}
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
    versions = env.get("LEDGER_KEY_VERSIONS", "0") != "0"       # 5.5 (R210); off: as before
    if versions:
        import fal_key_jobs
        try:
            fal_key_jobs.switched_on(env)
            env, proof = fal_key_jobs.clip_env(client, env)
        except fal_key_jobs.KeyVersionUnknown:
            out.write(json.dumps({"job": "adopter", "refused": "key version unknown"}) + "\n")
            return 5
    try:
        d = deps if deps is not None else _production(env)
    except Exception:
        out.write(json.dumps({"job": "adopter", "refused": "adopter dependencies unavailable"}) + "\n")
        return 5
    if versions:
        try:
            use_id = fal_key_jobs.clip_seen(client, env, proof, d["fal"])
        except fal_key_jobs.KeyVersionUnknown as no:
            out.write(json.dumps({"job": "adopter", "refused": "key not confirmed" if isinstance(no, fal_key_jobs.KeyNotTold) else "not the recorded key"}) + "\n")
            return 5
        plain, client = client, fal_key_jobs.clip_client(client, use_id)
    try:
        return _work(client, d, args, out, None if not versions else lambda report: fal_key_jobs.clip_after(client, env, use_id, report, d["fal"], proof))
    finally:
        if versions:
            fal_key_jobs.end_uses(plain, [use_id])


def _work(client, d, args, out, after):
    if args[:1] == ["assemble"] and len(args) == 2:
        code, report = assemble_only(client, d["container"], d["load"], args[1])
    elif not args:
        code, report = tick(client, d["fal"], d["container"], d["load"], validate=d["validate"])
        if after is not None:
            report["falKeys"] = after(report)
    else:
        out.write(json.dumps({"job": "adopter", "refused": "usage: ledger_adopter_main.py [assemble <approval_id>]"}) + "\n")
        return 64
    out.write(json.dumps({"job": "adopter", **report}, sort_keys=True, default=str) + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
