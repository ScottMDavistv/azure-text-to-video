"""R220: may an API that does not know the bin come back? One run of the voice job with this text instead of its own work. It only reads.
Such an API overlooks every mark and holds no clip for a plan. So ``empty`` is true only if no clip is in the bin, and ``plans`` names
every plan that a clip was ever held for. What became of those only the ledger knows: ``holds.py`` asks it about exactly this list,
and both print the same ``plansSha256``. Only all of them together are a yes: ``tools/rollout/clips_way_back.py`` compares them.
Its one argument is the whole Azure name of the approved table; the job must work with exactly that one. Counts and plan numbers only."""
import hashlib
import json
import os
import re
import sys

out = {"check": "bin", "run": os.environ.get("CONTAINER_APP_JOB_EXECUTION_NAME", ""), "client": os.environ.get("AZURE_CLIENT_ID", "")}
try:
    import finishing_job_main as job
    named = re.fullmatch(r"/subscriptions/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}/resourceGroups/[A-Za-z0-9._()-]{1,90}/providers/Microsoft\.Storage/storageAccounts/([a-z0-9]{3,24})/tableServices/default/tables/([A-Za-z][A-Za-z0-9]{2,62})", sys.argv[1])
    project = job.validate_settings(os.environ).project
    _, store, _ = job._production(os.environ)
    if named is None or (store.t.account_name, store.t.table_name) != named.groups():
        raise RuntimeError("not the approved table")
    # the table of this project, not an empty or another one: every install writes this row, because it begins with a Stop
    json.loads(store.t.get_entity(partition_key="film-versions-v1", row_key="budget:" + project)["doc"])

    def look():
        clips, rows = ([json.loads(r["doc"]) for r in store.t.query_entities("PartitionKey eq @p and project eq @j and RowKey ge @a and RowKey lt @b", parameters={"p": "film-segments-v1", "j": project, "a": a, "b": b})]
                       for a, b in (("clip:", "clip;"), ("library", "library~")))
        plans = sorted({q for d in clips for q in d["plans"]})
        if any(d["state"] not in ("used", "back", "binned", "deleting", "deleted") for d in clips) or not all(re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", q) for q in plans):
            raise RuntimeError("a row is not readable")
        if clips and not rows:
            raise RuntimeError("marks without the lasting row")
        return {"active": bool(rows), "binned": sum(d["state"] not in ("used", "back") for d in clips), "plans": plans}
    first = look()
    if look() != first:
        raise RuntimeError("the marks move")
    if len(first["plans"]) > 200:
        raise RuntimeError("more plans than one check can name")
    out.update(first, empty=first["binned"] == 0, table=sys.argv[1], plansSha256=hashlib.sha256("\n".join(first["plans"]).encode()).hexdigest())
    out["pass"] = True
except Exception as exc:
    out["pass"], out["error"] = False, type(exc).__name__[:40]
print("R55CHECK " + json.dumps(out, sort_keys=True))
sys.exit(0 if out["pass"] else 1)
