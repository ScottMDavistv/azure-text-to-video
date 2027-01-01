"""R220: may an API that does not know the bin come back? One run of the voice job with this text instead of its own work. It only reads.
``safe`` is true only if no clip is in the bin: that is all such an API would overlook, for it can put none in itself. Counts only."""
import json
import os
import sys

out = {"check": "bin", "run": os.environ.get("CONTAINER_APP_JOB_EXECUTION_NAME", ""), "client": os.environ.get("AZURE_CLIENT_ID", "")}
try:
    import finishing_job_main as job
    project = job.validate_settings(os.environ).project
    _, store, _ = job._production(os.environ)

    def look():
        clips, rows = ([json.loads(r["doc"]) for r in store.t.query_entities("PartitionKey eq @p and project eq @j and RowKey ge @a and RowKey lt @b", parameters={"p": "film-segments-v1", "j": project, "a": a, "b": b})]
                       for a, b in (("clip:", "clip;"), ("library", "library~")))
        return {"active": bool(rows), "binned": sum(d["state"] not in ("used", "back") for d in clips), "held": sum(bool(d.get("plans")) for d in clips)}
    first = look()
    if look() != first:
        raise RuntimeError("the marks move")
    out.update(first, safe=first["binned"] == 0)
    out["pass"] = True
except Exception as exc:
    out["pass"], out["error"] = False, type(exc).__name__[:40]
print("R55CHECK " + json.dumps(out, sort_keys=True))
sys.exit(0 if out["pass"] else 1)
