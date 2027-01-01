"""R157, R194 to R200: would the content check work with these settings? One run of the voice job with this text instead of its own work,
with the settings that the plan is about to bring, before the job itself gets them. It writes nothing. It asks Azure's service once about
one harmless sentence, which proves the address, the identity's right and the form of the answer (less than a tenth of a cent)."""
import json
import os
import sys
from datetime import datetime, timezone

out = {"check": "safety", "run": os.environ.get("CONTAINER_APP_JOB_EXECUTION_NAME", ""), "client": os.environ.get("AZURE_CLIENT_ID", "")}
try:
    import content_safety as cs
    import finishing_job_main as job
    import finishing_services as fs
    from ledger_identity import managed_identity_credential
    conf = cs.settings(os.environ)
    if conf is None:
        raise ValueError("off")
    _, store, _ = job._production(os.environ)
    since, kept = cs.since(os.environ), cs.Store(store.t).kept_date()
    out.update(since=since.isoformat(), sinceOk=since <= datetime.now(timezone.utc), kept="not yet" if kept is None else kept.isoformat(), keptOk=kept is None or kept == since,
               daily=conf["daily"], text=conf["text"], image=conf["image"], sound=conf["sound"], host=conf["host"], policy=cs.POLICY)
    cred = managed_identity_credential(os.environ["AZURE_CLIENT_ID"], os.environ)
    found = cs.Client(conf, lambda: cred.get_token(fs.SCOPE).token, fs.post_once).text("A boat sails across a calm lake in the morning.")
    out["harmless"] = cs.judged(found)[0]
    out["pass"] = out["sinceOk"] and out["keptOk"] and out["harmless"] == cs.PASSED
except Exception as exc:                                              # its kind only
    out["pass"], out["error"] = False, type(exc).__name__[:40]
print("R55CHECK " + json.dumps(out, sort_keys=True))
sys.exit(0 if out["pass"] else 1)
