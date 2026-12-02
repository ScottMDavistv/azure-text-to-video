"""R4 A20.2: manual, collect-only entry point for the Release 3 pilot clip.

Default (and `--check`) makes no network call. `--collect-only` stores the one
A10 clip once and exits. It can never send a Fal request: no Fal client is
built, no Fal key is read, and it refuses to start if a render key or paid
switch is present in its environment.

Sources (decision D6):
- `--source fal-cdn`: the media URL comes only from ONE_CLIP_COLLECT_MEDIA_URL
  (a Key Vault secret reference on the collect job), never from arguments, and
  is never printed;
- `--source owner-collected --owner-file PATH`: Scott's hash-verified copy; no
  network. Intended for an owner-run Codespace session.

Output is one fixed JSON line. Exit 0 stored or already stored, 78 held, 64 usage.
"""
import argparse
import json
import os
import sys

EXIT_OK, EXIT_HELD, EXIT_USAGE = 0, 78, 64


def check():
    from one_clip_collect import PILOT, collect_enabled
    env = os.environ
    return {"service": "one-clip-collect", "collect_enabled": collect_enabled(),
            "pilot_job": PILOT["job_id"], "pilot_request": PILOT["request_id"],
            "render_key_present": "FAL_KEY" in env or "FAL_API_KEY" in env,
            "paid_switches_on": any(env.get(n) not in (None, "", "false") for n in (
                "ENABLE_PAID_FAL_WORKER", "ENABLE_FAL_ONE_CLIP", "ENABLE_LIVE_VIDEO_RENDERING",
                "ENABLE_PAID_STUDIO_REQUESTS")),
            "media_url_configured": bool(env.get("ONE_CLIP_COLLECT_MEDIA_URL"))}


def production_deps():
    """Managed-identity storage only. Deliberately no provider credential."""
    from one_clip_pilot_cli import membership_authorizer
    from storage import PrivateOneClipWriter, get_blob_container_client, get_jobs_table_client
    jobs = get_jobs_table_client()
    return {"jobs_table": jobs, "finance_table": jobs, "submission_table": jobs,
            "authorize_job": membership_authorizer(jobs),
            "artifact_writer": PrivateOneClipWriter(get_blob_container_client())}


def _session():
    import requests
    session = requests.Session()
    session.trust_env = False  # no proxy or netrc credentials from the environment
    return session


def collect(source, owner_file=None, deps=None, session_factory=_session):
    from one_clip_collect import CollectHeld, collect_pilot_clip, preflight
    try:
        preflight()  # opt-in, no render key, paid off: before any Azure credential exists
        deps = deps if deps is not None else production_deps()
        extra = {}
        if source == "fal-cdn":
            extra = {"media_url": os.environ.get("ONE_CLIP_COLLECT_MEDIA_URL"),
                     "media_session": session_factory()}
        else:
            extra = {"owner_file": owner_file}
        result = collect_pilot_clip(enabled=True, source=source, **deps, **extra)
        return {"status": result["status"], "event": result["event"]}
    except CollectHeld as exc:
        # CollectHeld messages are fixed strings written in one_clip_collect.
        return {"status": "held", "reason": str(exc)}
    except Exception:
        return {"status": "held", "reason": "unexpected failure; no Fal request was sent"}


class FixedParser(argparse.ArgumentParser):
    def error(self, message):
        print(json.dumps({"status": "held", "reason": "invalid arguments"}))
        raise SystemExit(EXIT_USAGE)


def main(argv=None):
    parser = FixedParser(description="One-clip collect-only (A20.2)", add_help=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--collect-only", action="store_true")
    parser.add_argument("--source", choices=("fal-cdn", "owner-collected"))
    parser.add_argument("--owner-file")
    args = parser.parse_args(argv)
    if not args.collect_only:
        print(json.dumps(check(), sort_keys=True))
        return EXIT_OK
    if args.source is None or (args.source == "owner-collected") != (args.owner_file is not None):
        print(json.dumps({"status": "held", "reason": "source (and owner file for owner-collected) required"}))
        return EXIT_USAGE
    result = collect(args.source, args.owner_file)
    print(json.dumps(result, sort_keys=True))
    return EXIT_OK if result["status"] != "held" else EXIT_HELD


if __name__ == "__main__":
    sys.exit(main())
