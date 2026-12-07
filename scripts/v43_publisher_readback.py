"""Bind the publisher result to one trusted, exact Azure execution capture.

This is a read-only reducer. It cannot establish the truth of operator-supplied
JSON, dispatch a job, or prove runtime private pulls by the consuming workloads.
"""
from datetime import timedelta
import hashlib
import json
import re

from v43_image_chain import verify_workload_images
from v43_publisher_access import plan_publisher_access
from v43_publisher_rehearsal import publisher_startup_expectations
from v43_restore_gate import RestoreHeld, _object, _time

_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,119}", re.ASCII)


def expected_execution_args(target_raw, access_raw, release_raw, cutoff):
    startup = publisher_startup_expectations(target_raw, access_raw, release_raw)
    release, access = _object(release_raw), _object(access_raw)
    source = startup["sourceCredential"]
    return [
        "--run-id", access["runId"],
        "--release-sha256", startup["releaseSha256"],
        "--stop-forward-at-utc", cutoff,
        "--source-server", source["server"],
        "--destination-server", startup["destinationCredential"]["server"],
        "--source-authfile", source["path"],
        "--api-digest", release["workloadDigests"]["api"],
        "--worker-digest", release["workloadDigests"]["worker"],
    ]


def verify_publisher_readback(*, target_raw, access_raw, release_raw, capture_raw,
                              stop_forward_at_utc, publisher_client_id, now):
    """Require normalized ARM/receipt evidence of one successful manual execution."""
    startup = publisher_startup_expectations(target_raw, access_raw, release_raw)
    capture = _object(capture_raw)
    cutoff = _time(stop_forward_at_utc)
    if (now.utcoffset() != timedelta(0) or not isinstance(publisher_client_id, str) or
            not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", publisher_client_id, re.ASCII) or
            publisher_client_id == "00000000-0000-0000-0000-000000000000" or
            set(capture) != {"releaseSha256", "dispatch", "executions", "inventoryComplete", "receiptRows", "observedAtUtc"} or
            capture["releaseSha256"] != startup["releaseSha256"] or capture["inventoryComplete"] is not True):
        raise RestoreHeld("publisher capture, identity or complete inventory is not pinned")
    observed = _time(capture["observedAtUtc"])
    dispatch, executions = capture["dispatch"], capture["executions"]
    if (type(dispatch) is not dict or set(dispatch) != {"jobId", "executionId", "sentAtUtc", "startCount", "overrides"} or
            dispatch["jobId"] != startup["jobId"] or type(dispatch["startCount"]) is not int or
            dispatch["startCount"] != 1 or dispatch["overrides"] != [] or
            type(executions) is not list or len(executions) != 1):
        raise RestoreHeld("publisher needs one override-free dispatch and one execution")
    row = executions[0]
    if (type(row) is not dict or set(row) != {"id", "name", "status", "startTime", "endTime", "containers"} or
            type(row["name"]) is not str or not _NAME.fullmatch(row["name"]) or
            row["id"] != startup["jobId"] + "/executions/" + row["name"] or
            dispatch["executionId"] != row["id"] or row["status"] != "Succeeded"):
        raise RestoreHeld("exact publisher execution did not report success")
    sent, started, ended = map(_time, (dispatch["sentAtUtc"], row["startTime"], row["endTime"]))
    # ARM can report execution starts at whole-second precision. Only an
    # undisplayed fractional part in that exact second may overlap dispatch.
    # The terminal evidence still has to follow the actual dispatch.
    same_arm_second = (len(row["startTime"]) == 20 and
                       started == sent.replace(microsecond=0))
    if ((started < sent and not same_arm_second) or
            not max(sent, started) <= ended <= observed <= now < cutoff or
            ended - started > timedelta(seconds=900) or now - observed > timedelta(minutes=2)):
        raise RestoreHeld("publisher execution or read-back timing is outside the approved window")
    expected = [{"name": "publisher", "image": startup["bootstrapImage"], "command": [],
                 "args": expected_execution_args(target_raw, access_raw, release_raw, stop_forward_at_utc),
                 "env": [{"name": "AZURE_CLIENT_ID", "value": publisher_client_id}]}]
    if row["containers"] != expected:
        raise RestoreHeld("publisher execution did not run the expected image, arguments and identity")
    logs = capture["receiptRows"]
    if type(logs) is not list or len(logs) != 1 or type(logs[0]) is not dict:
        raise RestoreHeld("need exactly one terminal publisher receipt")
    log = logs[0]
    if (set(log) != {"executionId", "atUtc", "container", "replica", "record"} or
            log["executionId"] != row["id"] or log["container"] != "publisher" or
            type(log["replica"]) is not str or not _NAME.fullmatch(log["replica"]) or
            not max(sent, started) <= _time(log["atUtc"]) <= ended):
        raise RestoreHeld("publisher receipt is not attributable to the exact execution")
    record = log["record"]
    pinned = _object(release_raw)["workloadDigests"]
    want = {
        "releaseSha256": startup["releaseSha256"], "terminal": "completed",
        "retryAuthorized": False, "intakeAuthorized": False,
        "attempts": [{"role": name, "sourceManifestDigest": pinned[name], "destinationManifestDigest": pinned[name],
                      "outcome": "verified", "copyAttempted": True} for name in ("api", "worker")],
    }
    # Compare canonical bytes so bools cannot be substituted with integers.
    canonical = lambda value: json.dumps(value, sort_keys=True, separators=(",", ":"))
    if canonical(record) != canonical(want):
        raise RestoreHeld("publisher receipt does not prove two exact digest copies")
    return {"status": "publisher_execution_and_digest_receipt_verified_offline",
            "evidenceSha256": hashlib.sha256(capture_raw).hexdigest(), "executionId": row["id"],
            "privatePullProven": False, "retryAuthorized": False, "intakeAuthorized": False}


def verify_publisher_checkpoint(*, window_plan_raw, stage_evidence_raw, target_raw, access_raw,
                                release_raw, capture_raw, workload_capture_raw, events, now):
    """Derive the image checkpoint only from the same dark-stage execution.

    The stage and execution records must come from trusted collectors. This
    advances evidence validation, not the actual rollout or worker pulls.
    """
    from v43_window_order import next_checkpoint

    plan, stage = _object(window_plan_raw), _object(stage_evidence_raw)
    window_sha = hashlib.sha256(window_plan_raw).hexdigest()
    cutoff = plan.get("stopForwardAtUtc")
    args = dict(plan_sha=window_sha, stop_forward_at_utc=cutoff, now=now)
    if next_checkpoint(events=events, **args)["nextGate"] != "images_readback":
        raise RestoreHeld("publisher read-back is not the next checkpoint")
    staged = events[-1]
    pins = {
        "targetSha256": hashlib.sha256(target_raw).hexdigest(),
        "publisherAccessSha256": hashlib.sha256(access_raw).hexdigest(),
        "publisherReleaseSha256": hashlib.sha256(release_raw).hexdigest(),
    }
    if (any(plan.get(key) != value for key, value in pins.items()) or
            hashlib.sha256(stage_evidence_raw).hexdigest() != staged["receiptSha256"] or
            stage.get("windowPlanSha256") != window_sha or stage.get("status") != "staged_dark_verified" or
            _time(stage.get("observedAtUtc")) != _time(staged["atUtc"]) or
            any(stage.get(key) != value for key, value in pins.items())):
        raise RestoreHeld("image read-back is not bound to this window's exact stage and artifact pins")
    client_id = stage.get("publisherClientId")
    capture = _object(capture_raw)
    receipt = verify_publisher_readback(target_raw=target_raw, access_raw=access_raw, release_raw=release_raw,
                                        capture_raw=capture_raw, stop_forward_at_utc=cutoff,
                                        publisher_client_id=client_id, now=now)
    if _time(capture["dispatch"]["sentAtUtc"]) <= _time(staged["atUtc"]):
        raise RestoreHeld("publisher dispatch must follow verified dark staging")
    workload = verify_workload_images(access_plan=plan_publisher_access(target_raw, access_raw),
                                      release=_object(release_raw), capture=_object(workload_capture_raw),
                                      release_sha=pins["publisherReleaseSha256"], window_sha=window_sha,
                                      copy_execution_id=receipt["executionId"],
                                      copy_completed=_time(capture["observedAtUtc"]),
                                      now=now, cutoff=_time(cutoff))
    receipt = {"status": "publisher_copy_and_workload_pins_verified",
               "copyEvidenceSha256": receipt["evidenceSha256"],
               "workloadEvidenceSha256": hashlib.sha256(workload_capture_raw).hexdigest(),
               "stageSha256": staged["receiptSha256"], "windowPlanSha256": window_sha,
               "publisherReleaseSha256": pins["publisherReleaseSha256"],
               "executionId": receipt["executionId"], "retryAuthorized": False, "intakeAuthorized": False,
               **workload}
    receipt_raw = json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode()
    event = {"name": "images_readback", "planSha256": window_sha,
             "receiptSha256": hashlib.sha256(receipt_raw).hexdigest(), "atUtc": workload["observedAtUtc"]}
    return {"event": event, "receipt": receipt, "receiptRaw": receipt_raw, **next_checkpoint(events=[*events, event], **args)}
