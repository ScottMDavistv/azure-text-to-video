"""R213 to R218: are the voice services stopped and empty? One run of the voice job with this text instead of its own work.
It only reads: it takes no turn, no message and no version, and never presses Stop or Start. Counts only."""
import json
import os
import sys

out = {"check": "services", "run": os.environ.get("CONTAINER_APP_JOB_EXECUTION_NAME", ""), "client": os.environ.get("AZURE_CLIENT_ID", "")}
try:
    import finishing_job_main as job
    limits = job.validate_settings(os.environ)                        # the settings are whole for the installed program
    queue, store, _ = job._production(os.environ)
    def look():
        return store.state(limits.project), store.open_work(limits.project), queue.get_queue_properties().approximate_message_count
    (budget, (held, waiting), messages), again = look(), look()        # one state: nothing moved between the two looks
    if repr(again) != repr((budget, (held, waiting), messages)):
        raise RuntimeError("the services move")
    out.update(stopped=budget["stoppedAt"] is not None, stops=budget["stops"], reserved=budget["reserved"] + budget["previewReserved"], running=len(held), waiting=len(waiting),
               uncertain=sum(d["lostRuns"] for d in held + waiting), messages=messages)
    out["pass"] = True
except Exception as exc:
    out["pass"], out["error"] = False, type(exc).__name__[:40]
print("R55CHECK " + json.dumps(out, sort_keys=True))
sys.exit(0 if out["pass"] else 1)
