"""Release 5.5 (R220): the job that empties the bin. It is the only program with a right to delete a clip, and only a clip.

One start looks at every clip that its owner put into the bin 30 days ago or earlier. It marks the clip first, so it cannot be
given back any more, then deletes exactly the file that the receipt named, under its ETag, and writes down that it is gone.
A start that was cut off goes on where it stopped; a file that is already gone counts as deleted only after that mark.

It reads no video and no prompt, has no Fal key, no ledger access and no vault. It never deletes a finished video, a
version, a record or a receipt. ``STUDIO_SEGMENT_BIN``: "delete" deletes; anything else, also nothing, only says how many it
would delete. Every report holds counts and IDs, never an address.

To delete it also needs the library's own setting, ``STUDIO_SEGMENT_LIBRARY``, on, here as in the API. Without the library
nothing keeps a clip in the bin out of a new plan, so the job then refuses. Switching the library off means: here first.

30 days are far longer than any plan can live that was approved before the clip went into the bin; while it is there, no
new plan can take it (``film_segments.without_binned``). So this job needs to ask nobody whether a clip is still in use.
"""
import json
import os
import sys
from datetime import datetime, timezone

import film_segments as seg
import film_versions as fv

SETTINGS = ("AZURE_CLIENT_ID", "STUDIO_VERSIONS_TABLE_ACCOUNT", "STUDIO_VERSIONS_TABLE", "STUDIO_FILMS_CONTAINER", "STUDIO_FINISHING_PROJECT")
FORBIDDEN = ("FAL_KEY", "FAL_API_KEY", "LEDGER_WRITER_URL", "STUDIO_FAL_VAULT_NAME", "STUDIO_SPEECH_URL")
AT_ONCE = 50


def validate(env):
    for name in FORBIDDEN:
        if env.get(name):
            raise ValueError("setting not allowed here: " + name)
    for name in SETTINGS:
        if not env.get(name):
            raise ValueError("missing setting " + name)
    if not fv.CONTAINER.fullmatch(env["STUDIO_FILMS_CONTAINER"]) or not fv._uuid(env["STUDIO_FINISHING_PROJECT"]):
        raise ValueError("a setting is not valid")
    if env.get("STUDIO_SEGMENT_BIN") == "delete" and not seg.on(env):
        raise ValueError("nothing is deleted while the library is off")


def over(doc, stamp, now):
    """The 30 days are over by the record and by the table's own time of its last change. No time proves nothing."""
    if doc["state"] == seg.DELETING:
        return True
    return (doc["state"] == seg.BINNED and now >= datetime.fromisoformat(doc["deleteAfter"]) and now - datetime.fromisoformat(doc["binnedAt"]) >= seg.KEPT_FOR
            and isinstance(stamp, datetime) and stamp.tzinfo is not None and now - stamp >= seg.KEPT_FOR)


def empty(binned, container, project, *, delete, now):
    """{due, deleted, held, failed}. ``held``: the file is not the one of the receipt, so a person must look."""
    from azure.core import MatchConditions
    from azure.core.exceptions import AzureError, ResourceModifiedError, ResourceNotFoundError
    due = []
    for d in binned.every(project):
        if d["state"] not in (seg.BINNED, seg.DELETING):
            continue
        doc, etag, stamp = binned.read(d["quote"], d["position"])
        if doc is not None and over(doc, stamp, now):
            due.append((doc, etag))
    out = {"due": len(due), "deleted": 0, "held": 0, "failed": 0}
    for doc, etag in due[:AT_ONCE] if delete else ():
        found = seg.CLIP.fullmatch(doc["key"])
        if doc["project"] != project or not found or (found["project"], found["quote"], int(found["position"]), found["bind"]) != (project, doc["quote"], doc["position"], doc["bindId"]):
            out["held"] += 1
            continue
        try:
            if doc["state"] == seg.BINNED:
                if not binned.write({**doc, "state": seg.DELETING}, etag, "deleting", "bin"):
                    continue                                         # given back a moment ago, or another start has it
                doc, etag, _ = binned.read(doc["quote"], doc["position"])
                if doc["state"] != seg.DELETING:
                    continue
            try:
                container.get_blob_client(doc["key"]).delete_blob(etag=doc["etag"], match_condition=MatchConditions.IfNotModified)
            except ResourceNotFoundError:
                pass                                                 # an earlier start deleted it and its answer was lost
            except ResourceModifiedError:
                out["held"] += 1
                continue
            if binned.write({**doc, "state": seg.DELETED, "deletedAt": binned.clock().isoformat()}, etag, "deleted", "bin"):
                out["deleted"] += 1
        except (AzureError, seg.SegmentUncertain):
            out["failed"] += 1                                       # the next start goes on with it
    return out


def _production(env):
    from azure.storage.blob import ContainerClient

    from ledger_identity import managed_identity_credential
    cred = managed_identity_credential(env["AZURE_CLIENT_ID"], env)
    return seg.Bin(fv.open_table(env, cred)), ContainerClient.from_container_url(env["STUDIO_FILMS_CONTAINER"], credential=cred, connection_timeout=5, read_timeout=30, retry_total=0)


def main(*, env=None, deps=None, out=sys.stdout):
    env = os.environ if env is None else env
    say = lambda doc: out.write(json.dumps({"job": "segment-bin", "at": datetime.now(timezone.utc).isoformat(), **doc}, sort_keys=True) + "\n")  # noqa: E731
    try:
        validate(env)
    except ValueError as exc:
        say({"refused": str(exc)})
        return 3
    try:
        binned, container = deps if deps is not None else _production(env)
        delete = env.get("STUDIO_SEGMENT_BIN") == "delete"
        report = empty(binned, container, env["STUDIO_FINISHING_PROJECT"], delete=delete, now=binned.clock())
        say({"deletes": delete, **report})
        return 2 if report["held"] or report["failed"] else 0
    except Exception as exc:                                         # its type only
        say({"held": type(exc).__name__})
        return 5


if __name__ == "__main__":
    sys.exit(main())
