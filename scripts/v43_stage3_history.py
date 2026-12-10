"""Offline split of Stage 3 evidence: historical execution proof vs. fresh cutover readiness.

No Azure calls, process control, credentials or network access. Nothing here can
start a job, switch a route, reopen intake, or authorize cutover.

* ``verify_historical_batch`` re-checks one completed named batch from its
  immutable saved files, using the original timestamps. It never evaluates the
  120-second freshness rule and never emits a fresh data-plane result. Its
  output is a *historical* record: what the approved plan, schedule, images,
  identities, fixtures and endpoints did during the approved window.
* ``verify_cutover_readiness`` is the only path toward a current decision. It
  requires a verified historical record plus an independently captured,
  read-only control-plane snapshot whose oldest contributing read is no more
  than 120 seconds old at decision time, bound to that same history and to
  the owner-approved intended state.
  A consistent snapshot shows the security-relevant state has not drifted; it
  is never represented as new proof of any data-plane result.

Historical age / reuse policy (explicit, not an extension of the 120 s rule):
  - History is bound to the approved run: every observation must fall inside
    the plan window and inside its own runner's start/finish bounds. There is
    no separate span threshold; the 146.726878 s span is reported, not judged.
  - History may only be reused for a readiness decision when the owner records
    an explicit ``historyReuseUntilUtc`` in the intended-state record. There is
    no default. Past that instant the history cannot be reused.
  - Any change to a plan, schedule, image digest, package hash, identity,
    endpoint, fixture or permission invalidates reuse (drift => HOLD).
"""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re

import v43_private_paths as _paths_module

# Supported invocation (from the repository root):
#   PYTHONPATH=backend/v43_private_probe:scripts python -B -m v43_stage3_history ...
# Running this file by path puts scripts/ first on sys.path, which loads the
# legacy scripts/v43_private_paths.py instead of the release reducer.
SUPPORTED_COMMAND = "PYTHONPATH=backend/v43_private_probe:scripts python -B -m v43_stage3_history"
if (not hasattr(_paths_module, "validate_table_error_evidence") or
        __import__("pathlib").Path(_paths_module.__file__).resolve().parent.name != "v43_private_probe"):
    raise ImportError("v43_stage3_history must load backend/v43_private_probe/v43_private_paths.py; "
                      "run from the repository root as: " + SUPPORTED_COMMAND)

from v43_private_collect import _at, _dict_bytes, _index, _key, _stamp  # noqa: E402
from v43_private_named import (  # noqa: E402
    _PHASES, JobPin, NamedRun, _record, _run_ids, _sanitize, _schedule,
)
from v43_private_paths import REQUIRED, verify_private_paths  # noqa: E402
from v43_restore_gate import RestoreHeld, _object, _unique  # noqa: E402
import v43_stage3_sources as src  # noqa: E402

HISTORY_SCHEMA = "v43.stage3.history/1"
INTENDED_SCHEMA = "v43.stage3.intended/1"
SNAPSHOT_SCHEMA = "v43.stage3.readiness-snapshot/2"
VERIFIED = "HISTORICAL_EXECUTION_PROOF_VERIFIED"
HOLD = "HOLD"
# The current-readiness bound. Deliberately the same value as the original
# matrix rule; it applies to the read-only snapshot, never to the history.
READINESS_MAX_AGE = timedelta(seconds=120)
STALE_REASON = "named matrix is stale or past cutoff"
_SHA = re.compile(r"[0-9a-f]{64}", re.ASCII)
_ARM_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,7})?(?:Z|\+00:00)")
_RECEIPT_NAME = re.compile(r"receipt-([a-z0-9-]{1,128})\.json")
_SECTIONS = ("workloads", "endpoints", "fixtures", "registry", "permissions", "network", "route")
_OWNER_SECTIONS = ("permissions", "network", "route")


def _strict_json(raw, limit=128 * 1024):
    if type(raw) is not bytes or len(raw) > limit:
        raise RestoreHeld("invalid saved record size")
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise RestoreHeld("invalid saved record") from None


def _utc(raw):
    """Journal times are Python isoformat (+00:00); ARM may use 7 fractional digits."""
    if type(raw) is not str or not _ARM_TIME.fullmatch(raw):
        raise RestoreHeld("saved time is not exact UTC")
    text = raw.removesuffix("Z").removesuffix("+00:00")
    if "." in text:
        head, frac = text.split(".")
        text = head + "." + frac[:6]
    try:
        return datetime.fromisoformat(text + "+00:00")
    except ValueError:
        raise RestoreHeld("invalid saved time") from None


def _micro_seconds(delta):
    micros = delta // timedelta(microseconds=1)
    sign = "-" if micros < 0 else ""
    micros = abs(micros)
    return f"{sign}{micros // 1_000_000}.{micros % 1_000_000:06d}"


def load_schedule(raw):
    """The approved schedule file: a JSON list of exact JobPin fields."""
    doc = _strict_json(raw)
    fields = set(JobPin.__dataclass_fields__)
    if type(doc) is not list or not doc:
        raise RestoreHeld("approved schedule is not a list of runner pins")
    jobs = []
    for item in doc:
        if type(item) is not dict or set(item) != fields or type(item["keys"]) is not list:
            raise RestoreHeld("approved schedule entry has unexpected fields")
        keys = tuple(tuple(k) if type(k) is list else k for k in item["keys"])
        jobs.append(JobPin(**{**item, "keys": keys}))
    return jobs


def _registry_start(raw, *, plan_sha, schedule_sha, host, mode, opened, stop):
    row = _object(raw)
    if set(row) != {"registry_id", "host", "mode", "arm_audience", "plan_sha256", "schedule_sha256", "observed_at"}:
        raise RestoreHeld("opening registry readback has unexpected fields")
    rid = row["registry_id"]
    if (type(rid) is not str or not re.fullmatch(
            r"/subscriptions/[a-f0-9-]{36}/resourcegroups/[a-z0-9_.()-]+/providers/"
            r"microsoft\.containerregistry/registries/[a-z0-9]{5,50}", rid.lower()) or
            rid.rsplit("/", 1)[-1].lower() + ".azurecr.io" != host or
            (row["host"], row["mode"], row["arm_audience"]) != (host, mode, True) or
            (row["plan_sha256"], row["schedule_sha256"]) != (plan_sha, schedule_sha)):
        raise RestoreHeld("opening registry readback is not bound to this plan and registry")
    observed = _utc(row["observed_at"])
    if not opened < observed < stop:
        raise RestoreHeld("opening registry readback is outside the approved window")
    return rid, observed


def _journal(entries, jobs, *, plan_sha, schedule_sha):
    """Exactly one durable first-start intent and acknowledgment per pinned job."""
    expected = {}
    for job in jobs:
        key = hashlib.sha256(job.job_id.casefold().encode("ascii")).hexdigest()
        expected[key + ".intent"] = (job, "intent")
        expected[key + ".ack"] = (job, "ack")
    names = set(entries) - {"registry.start"}
    if names != set(expected):
        raise RestoreHeld("launch journal is incomplete, duplicated or has unexpected entries")
    anchors = {}
    for name in sorted(names):
        job, kind = expected[name]
        row = _object(entries[name])
        want = {"job_id", "plan_sha256", "schedule_sha256", "sent_at"}
        if kind == "ack":
            want |= {"execution_id", "acknowledged_at"}
        if set(row) != want or row["job_id"] != job.job_id or \
                (row["plan_sha256"], row["schedule_sha256"]) != (plan_sha, schedule_sha):
            raise RestoreHeld("launch journal entry is not bound to its job, plan and schedule")
        anchors.setdefault(job, {})[kind] = row
    out = {}
    for job, pair in anchors.items():
        intent, ack = pair["intent"], pair["ack"]
        sent = _utc(intent["sent_at"])
        if ack["sent_at"] != intent["sent_at"]:
            raise RestoreHeld("acknowledgment does not match the single recorded start")
        acked = _utc(ack["acknowledged_at"])
        prefix = job.job_id + "/executions/"
        execution = ack["execution_id"]
        if type(execution) is not str or not execution.startswith(prefix) or acked < sent:
            raise RestoreHeld("start acknowledgment is not bound to the exact job execution")
        out[job] = (execution[len(prefix):], sent, acked)
    return out


def _closeout(raw, reader_raw, *, batch, jobs):
    row = _object(raw)
    want = {"batch", "phase", "verifiedChecks", "freshCompleteEvidence", "startAcks", "startIntents",
            "readerDisabledPasswordless", "reason", "failureDetails", "studioSwitched"}
    if (set(row) != want or row["batch"] != batch or row["phase"] != "final" or
            row["verifiedChecks"] != len(REQUIRED) or row["startAcks"] != len(jobs) or
            row["startIntents"] != len(jobs) or row["failureDetails"] != [] or
            row["studioSwitched"] is not False or row["readerDisabledPasswordless"] is not True):
        raise RestoreHeld("live closeout does not show a complete, closed, unswitched batch")
    # History may only be built from a batch whose sole failure was freshness.
    if not ((row["freshCompleteEvidence"] is True and row["reason"] is None) or
            (row["freshCompleteEvidence"] is False and row["reason"] == STALE_REASON)):
        raise RestoreHeld("live batch held for a reason other than evidence freshness")
    reader = _object(reader_raw)
    if reader != {"run": batch, "privateReadersRestored": True, "liveWrapperExit": reader.get("liveWrapperExit")} \
            or type(reader["liveWrapperExit"]) is not int:
        raise RestoreHeld("private reader access closeout is missing")
    return row


def verify_historical_batch(*, plan_raw, approved_plan_sha256, schedule_raw, approved_schedule_sha256,
                            api_principal_id, batch, permit_raw, journal, receipts, closeout_raw,
                            reader_closeout_raw, execution_gets=None, execution_lists=None,
                            replica_lists=None, staged_verified_raw=None, runner_code=None,
                            wrapper_sha256=None, reviewed_reader_source=None, job_write_logs=None,
                            registry_close_raw=None, registry_activity_raw=None):
    """Re-verify a closed batch from immutable files plus sanitized source records. Never reads Azure.

    Every historical field is accepted only from its authoritative source (see
    v43_stage3_sources). Contradictions raise RestoreHeld. Absent sources yield
    a HOLD verdict naming each missing item, grouped by evidence category.
    """
    execution_gets = execution_gets or {}
    execution_lists = execution_lists or {}
    replica_lists = replica_lists or {}
    job_write_logs = job_write_logs or {}
    index, opened, stop = _index(plan_raw, approved_plan_sha256, api_principal_id)
    plan = _object(plan_raw)
    # The schedule pin is the canonical JobPin hash, not the file's byte hash.
    jobs =_schedule(load_schedule(schedule_raw), index, approved_schedule_sha256)
    if (type(batch) is not str or not re.fullmatch(r"[a-f0-9]{12}", batch) or
            plan.get("testRunId", batch) != batch):
        raise RestoreHeld("batch is not the plan's approved test run")

    permit = _object(permit_raw)
    if (set(permit) != {"planSha256", "scheduleSha256", "approvedCapUSD", "jobCount", "approval", "noNewStartsAfter"} or
            (permit["planSha256"], permit["scheduleSha256"], permit["jobCount"]) !=
            (approved_plan_sha256, approved_schedule_sha256, len(jobs))):
        raise RestoreHeld("batch permit is not bound to this plan and schedule")
    last_start = _utc(permit["noNewStartsAfter"])
    if not opened < last_start <= stop:
        raise RestoreHeld("batch permit start cutoff is outside the plan window")

    host = {r["host"] for k, r in index.items() if k[0] == "acr" and k[3] == "inside"}
    mode = {r["authorizationMode"] for k, r in index.items() if k[0] == "acr" and k[3] == "inside"}
    if len(host) != 1 or len(mode) != 1:
        raise RestoreHeld("plan registry host or authorization mode is ambiguous")
    host, mode = host.pop(), mode.pop()
    if "registry.start" not in journal:
        raise RestoreHeld("opening registry readback was not retained")
    registry_id, registry_at = _registry_start(journal["registry.start"], plan_sha=approved_plan_sha256,
                                               schedule_sha=approved_schedule_sha256, host=host, mode=mode,
                                               opened=opened, stop=stop)
    starts = _journal(journal, jobs, plan_sha=approved_plan_sha256, schedule_sha=approved_schedule_sha256)
    if any(not registry_at < sent <= last_start for _, sent, _ in starts.values()):
        raise RestoreHeld("a runner start preceded the registry readback or followed the start cutoff")

    by_name = {}
    for fname, raw in receipts.items():
        m = _RECEIPT_NAME.fullmatch(fname)
        if not m or m[1] in by_name:
            raise RestoreHeld("unexpected or duplicate receipt file")
        by_name[m[1]] = raw
    if set(by_name) != {j.job_id.rsplit("/", 1)[-1] for j in jobs}:
        raise RestoreHeld("receipt inventory does not match the pinned runners")

    rows, ranges, op_ranges, missing, runs = [], {p: [] for p in _PHASES}, {p: [] for p in _PHASES}, [], []
    categories = {"executionFacts": {"source": "ARM execution GET", "verified": [], "missing": []},
                  "oneStart": {"source": "ARM execution list + journal + pre-start empty history",
                               "verified": [], "missing": []},
                  "replica": {"source": "ARM replica list", "verified": [], "missing": []},
                  "jobDefinition": {"source": "retained hash-chained runner checks + no-write activity log",
                                    "noWriteLogs": [], "missing": []},
                  "registryCloseout": {"source": "original closing registry read only", "missing": []}}
    for job in jobs:
        name, sent, _acked = starts[job]
        record = _object(by_name[job.job_id.rsplit("/", 1)[-1]])
        run = NamedRun(job, name, None)
        _run_ids(run, require_replica=False)
        captured = record.get("operations")
        if (not isinstance(captured, list) or len(captured) != len(job.keys) or
                record != _record(run, approved_plan_sha256, approved_schedule_sha256, captured)):
            raise RestoreHeld("receipt is not bound to the exact runner, execution, scope and schedule")
        times = []
        for key, row in zip(job.keys, captured):
            if _key(row) != key:
                raise RestoreHeld("receipt returned the wrong case")
            row = _sanitize(copy.deepcopy(row), key, index[key])
            t = _at(row["atUtc"])
            if not sent <= t < stop:
                raise RestoreHeld("observation precedes its start request or follows the plan cutoff")
            times.append(t)
            rows.append(row)
        op_ranges[job.phase].append((sent, max(times)))
        short = job.job_id.rsplit("/", 1)[-1]
        entry = {"job": short, "execution": name, "phase": job.phase, "startRequestedAtUtc": _stamp(sent)}
        # Execution facts: ARM execution GET only.
        if name in execution_gets:
            started, ended = src.check_execution_get(execution_gets[name], job=job, name=name, utc=_utc)
            if (not sent <= started <= ended or
                    ended - started > timedelta(seconds=job.replica_timeout_seconds)):
                raise RestoreHeld("historical execution timing is outside its start request or bound")
            if not all(started <= t <= ended for t in times):
                raise RestoreHeld("observation outside its historical execution")
            ranges[job.phase].append((started, ended))
            entry.update(startTime=_stamp(started), endTime=_stamp(ended), status="Succeeded")
            categories["executionFacts"]["verified"].append(name)
        else:
            categories["executionFacts"]["missing"].append(name)
        # One start: complete job history holds exactly this execution.
        if short in execution_lists:
            src.check_execution_list(execution_lists[short], job=job, name=name)
            categories["oneStart"]["verified"].append(short)
        else:
            categories["oneStart"]["missing"].append(short)
        # Replica: ARM replica list for this execution.
        if name in replica_lists:
            entry["replica"] = src.check_replica_list(replica_lists[name], job=job, name=name)
            categories["replica"]["verified"].append(name)
        else:
            categories["replica"]["missing"].append(name)
        # Job definition (environment, identity, trigger): no execution source exists.
        if short in job_write_logs:
            src.check_activity_window(job_write_logs[short], resource_id=job.job_id, cover_from=registry_at,
                                      cover_to=stop, forbidden=src.JOB_WRITE_OPERATIONS, utc=_utc)
            categories["jobDefinition"]["noWriteLogs"].append(short)
        else:
            categories["jobDefinition"]["missing"].append(f"activity log (no job write/delete) for {short}")
        runs.append(entry)

    keys = [_key(r) for r in rows]
    if len(keys) != len(REQUIRED) or set(keys) != REQUIRED:
        raise RestoreHeld("historical inventory is incomplete or duplicated")

    # Wave order: each phase's earliest start request must follow the previous
    # phase's last observation (and, when retained, its last execution end).
    previous, previous_exec = opened, opened
    for phase in sorted(_PHASES, key=_PHASES.get):
        if not op_ranges[phase] or min(r[0] for r in op_ranges[phase]) < previous:
            raise RestoreHeld("historical runner waves overlapped or executed out of order")
        previous = max(r[1] for r in op_ranges[phase])
        if ranges[phase]:
            if min(r[0] for r in ranges[phase]) < previous_exec:
                raise RestoreHeld("historical executions overlapped the previous wave")
            previous_exec = max(r[1] for r in ranges[phase])
            previous = max(previous, previous_exec)

    closeout = _closeout(closeout_raw, reader_closeout_raw, batch=batch, jobs=jobs)
    # Job definition: the live runner checked it before start and again after
    # each execution, but retained only the outcome. Accept that outcome only
    # from retained, hash-chained code whose checks equal the reviewed reader.
    jd = categories["jobDefinition"]
    if staged_verified_raw is None:
        jd["missing"].append("pre-start staging verification record")
    else:
        src.check_staged_verified(staged_verified_raw, batch=batch, jobs=jobs)
        jd["preStartRecord"] = "present"
    if runner_code is None:
        jd["missing"].append("retained live reader v43_private_arm_readback.py and its hash chain")
    else:
        if type(wrapper_sha256) is not str or type(reviewed_reader_source) is not str:
            raise RestoreHeld("runner chain needs the approved wrapper hash and the reviewed reader")
        jd["readerSha256"] = src.check_runner_chain(runner_code, wrapper_sha256=wrapper_sha256,
                                                    reviewed_reader_source=reviewed_reader_source)
    jd["verified"] = [] if jd["missing"] else sorted(jd.pop("noWriteLogs"))
    jd.pop("noWriteLogs", None)

    rc = categories["registryCloseout"]
    if registry_close_raw is None:
        rc["missing"].append("closing registry authorization read (checked live, not retained)")
    else:
        close_id, close_at = _registry_start(registry_close_raw, plan_sha=approved_plan_sha256,
                                             schedule_sha=approved_schedule_sha256, host=host, mode=mode,
                                             opened=opened, stop=stop)
        if close_id != registry_id or close_at < max(_at(r["atUtc"]) for r in rows):
            raise RestoreHeld("closing registry readback is not after the batch on the same registry")
        rc["verified"] = True
    if registry_activity_raw is not None:
        # Supplementary only: shows whether ARM recorded a registry configuration
        # write. It is never a substitute for the closing read.
        events = src.check_activity_window(registry_activity_raw, resource_id=registry_id,
                                           cover_from=registry_at,
                                           cover_to=max(_at(r["atUtc"]) for r in rows),
                                           forbidden=src.REGISTRY_CONFIG_OPERATIONS, utc=_utc)
        rc["supplementary"] = {"registryConfigWrites": 0,
                               "otherOperations": sorted({e["operationName"] for e in events}),
                               "substitutesForClosingRead": False}

    for cat, body in categories.items():
        missing.extend(f"{cat}: {m}" for m in body["missing"])

    # Full service-result reducer, evaluated at the historical instant of the
    # last observation. This is not a freshness verdict.
    first = min(_at(r["atUtc"]) for r in rows)
    last = max(_at(r["atUtc"]) for r in rows)
    reducer_rows = []
    for r in rows:
        r = copy.deepcopy(r)
        if r["dependency"] == "acr" and r["path"] == "inside":
            r["authorizationMode"], r["armAudienceEnabled"] = mode, True
        reducer_rows.append(r)
    evidence = _dict_bytes({"planSha256": approved_plan_sha256, "observedAtUtc": _stamp(last),
                            "operations": sorted(reducer_rows, key=_key)})
    reduced = verify_private_paths(plan_raw, evidence, now=last, api_principal_id=api_principal_id)

    bound = bound_state(index, jobs, registry_id=registry_id, host=host, mode=mode)
    return {
        "schema": HISTORY_SCHEMA,
        "verdict": VERIFIED if not missing else HOLD,
        "kind": "historical-execution-proof",
        "batch": batch,
        "planSha256": approved_plan_sha256,
        "scheduleSha256": approved_schedule_sha256,
        "historicalEvidenceSha256": reduced["evidenceSha256"],
        "rowCount": len(rows),
        "jobCount": len(jobs),
        "firstObservationUtc": _stamp(first),
        "lastObservationUtc": _stamp(last),
        "spanSeconds": _micro_seconds(last - first),
        "liveHoldReason": closeout["reason"],
        "runs": runs,
        "missingEvidence": missing,
        "evidenceCategories": categories,
        "boundState": bound,
        "boundStateSha256": hashlib.sha256(_dict_bytes(bound)).hexdigest(),
        "policy": {"freshnessEvaluated": False,
                   "reducerEvaluatedAtUtc": _stamp(last),
                   "reuseRequires": "owner historyReuseUntilUtc and a <=120s read-only readiness snapshot",
                   "spanJudged": False},
        "dataPlaneProofFresh": False,
        "cutoverAuthorized": False,
    }


def bound_state(index, jobs, *, registry_id, host, mode):
    """Security-relevant state the history depends on; the readiness snapshot must match it."""
    workloads = {}
    for j in jobs:
        workloads[j.job_id.rsplit("/", 1)[-1]] = {
            "environmentId": j.environment_id.lower(), "subnetId": j.subnet_id.lower(),
            "identityResourceId": j.identity_resource_id.lower(), "clientId": j.client_id,
            "principalId": j.principal_id, "image": j.image, "packageSha256": j.package_sha256}
    endpoints, fixtures = {}, {}
    for (dep, who, op, path), row in sorted(index.items()):
        name = "/".join((dep, who, op, path))
        fixtures[name] = {k: row[k] for k in ("host", "fixtureId", "principalId", "sourceId",
                                                 "imageDigest", "versionId") if k in row}
        if path == "inside":
            endpoints[row["host"]] = row["endpointIp"]
            for data_host, ip in row.get("dataEndpoints", {}).items():
                endpoints[data_host] = ip
    return {"workloads": workloads, "endpoints": endpoints, "fixtures": fixtures,
            "registry": {"id": registry_id.lower(), "host": host, "mode": mode, "armAudience": True}}


def verify_cutover_readiness(history_raw, intended_raw, snapshot_raw, *, now):
    """Current-readiness gate. Raises RestoreHeld (HOLD) unless no drift can be shown."""
    if not isinstance(now, datetime) or now.utcoffset() != timedelta(0):
        raise RestoreHeld("decision clock must be UTC")
    history = _object(history_raw)
    if history.get("schema") != HISTORY_SCHEMA or history.get("verdict") != VERIFIED:
        raise RestoreHeld("historical execution proof is not verified; readiness cannot be evaluated")
    history_sha = hashlib.sha256(history_raw).hexdigest()
    bound = history.get("boundState")
    if type(bound) is not dict or hashlib.sha256(_dict_bytes(bound)).hexdigest() != history.get("boundStateSha256"):
        raise RestoreHeld("historical bound state was altered")

    intended = _object(intended_raw)
    absent = [s for s in _OWNER_SECTIONS if type(intended.get(s)) is not dict or not intended.get(s)]
    if absent:
        raise RestoreHeld("owner intended state is missing: " + ", ".join(absent))
    if (intended.get("schema") != INTENDED_SCHEMA or intended.get("historySha256") != history_sha or
            set(intended) != {"schema", "historySha256", "historyReuseUntilUtc", *_OWNER_SECTIONS}):
        raise RestoreHeld("intended state is not bound to this historical proof")
    if now >= _at(intended["historyReuseUntilUtc"]):
        raise RestoreHeld("owner-approved historical reuse period has ended")

    snap = _object(snapshot_raw)
    if set(snap) != {"schema", "source", "dataPlaneObserved", "capturedAtUtc", "sectionObservedAtUtc",
                     "historySha256", "intendedSha256", "planSha256", "scheduleSha256", "batch", "state"}:
        raise RestoreHeld("readiness snapshot has unexpected or missing fields")
    if (snap["schema"] != SNAPSHOT_SCHEMA or snap["source"] != "arm-readonly" or
            snap["dataPlaneObserved"] is not False):
        raise RestoreHeld("readiness snapshot is not an independent read-only control-plane capture")
    if ((snap["historySha256"], snap["intendedSha256"], snap["planSha256"], snap["scheduleSha256"], snap["batch"]) !=
            (history_sha, hashlib.sha256(intended_raw).hexdigest(), history["planSha256"],
             history["scheduleSha256"], history["batch"])):
        raise RestoreHeld("readiness snapshot is bound to a different proof, plan, schedule or batch")
    captured = _at(snap["capturedAtUtc"])
    if captured > now:
        raise RestoreHeld("readiness snapshot is from the future")
    section_times = snap["sectionObservedAtUtc"]
    if type(section_times) is not dict or set(section_times) != set(_SECTIONS):
        raise RestoreHeld("readiness snapshot is missing a section observation timestamp")
    observations = [_at(section_times[section]) for section in _SECTIONS]
    oldest = min(observations)
    if max(observations) > captured:
        raise RestoreHeld("readiness observation is after snapshot completion")
    if oldest <= _at(history.get("lastObservationUtc")):
        raise RestoreHeld("readiness observation is not newer than the historical batch")
    if now - oldest > READINESS_MAX_AGE:
        raise RestoreHeld("oldest readiness observation is older than 120 seconds at decision")

    state = snap["state"]
    if type(state) is not dict or set(state) != set(_SECTIONS):
        raise RestoreHeld("readiness snapshot is missing a security-relevant section")
    expected = {**bound, **{s: intended[s] for s in _OWNER_SECTIONS}}
    drift = sorted(s for s in _SECTIONS if state[s] != expected[s])
    if drift:
        raise RestoreHeld("drift could not be ruled out in: " + ", ".join(drift))
    return {"status": "cutover_readiness_snapshot_consistent", "historySha256": history_sha,
            "snapshotSha256": hashlib.sha256(snapshot_raw).hexdigest(),
            "oldestReadAtUtc": _stamp(oldest), "snapshotCapturedAtUtc": _stamp(captured),
            "snapshotAgeSeconds": _micro_seconds(now - oldest),
            "freshnessAppliesTo": "oldest-current-control-plane-read",
            "dataPlaneProofRenewed": False, "cutoverAuthorized": False}


def _dir(path, key=lambda p: p.stem):
    from pathlib import Path
    if path is None:
        return None
    return {key(p): p.read_bytes() for p in sorted(Path(path).glob("*.json"))}


def load_saved_batch(directory, *, journal_dir, staged_verified=None, execution_gets_dir=None,
                     execution_lists_dir=None, replica_lists_dir=None, job_write_logs_dir=None,
                     runner_code_dir=None, registry_close=None, registry_activity=None):
    """Read saved files exactly as written. Never rewrites or redates them."""
    from pathlib import Path
    d, j = Path(directory), Path(journal_dir)
    out = {
        "plan_raw": (d / "stage3-34.DRAFT-plan.json").read_bytes(),
        "schedule_raw": (d / "stage3-34.DRAFT-schedule.json").read_bytes(),
        "permit_raw": (d / "stage3-34-batch-permit.json").read_bytes(),
        "closeout_raw": (d / "stage3-34-live-closeout.json").read_bytes(),
        "reader_closeout_raw": (d / "stage3-34-private-reader-closeout.json").read_bytes(),
        "receipts": {p.name: p.read_bytes() for p in sorted(d.glob("receipt-*.json"))},
        "journal": {p.name: p.read_bytes() for p in sorted(j.iterdir()) if p.is_file()},
        "execution_gets": _dir(execution_gets_dir), "execution_lists": _dir(execution_lists_dir),
        "replica_lists": _dir(replica_lists_dir), "job_write_logs": _dir(job_write_logs_dir),
    }
    if staged_verified is not None:
        out["staged_verified_raw"] = Path(staged_verified).read_bytes()
    if runner_code_dir is not None:
        out["runner_code"] = {p.name: p.read_bytes() for p in sorted(Path(runner_code_dir).iterdir())
                              if p.is_file()}
        out["reviewed_reader_source"] = (Path(__file__).resolve().parent /
                                         "v43_private_arm_readback.py").read_text()
    if registry_close is not None:
        out["registry_close_raw"] = Path(registry_close).read_bytes()
    if registry_activity is not None:
        out["registry_activity_raw"] = Path(registry_activity).read_bytes()
    return out


def _sanitize_main(a):
    """Read raw Azure JSON on stdin; write only the sanitized record. Raw input is never stored."""
    import sys
    raw = json.loads(sys.stdin.buffer.read(4 * 1024 * 1024).decode("utf-8"))
    if a.kind == "execution-get":
        out = src.sanitize_execution_get(raw)
    elif a.kind == "execution-list":
        out = src.sanitize_execution_list(raw, job_id=a.resource_id)
    elif a.kind == "replica-list":
        out = src.sanitize_replica_list(raw, execution_id=a.resource_id)
    else:
        out = src.sanitize_activity_log(raw, resource_id=a.resource_id, from_utc=a.from_utc, to_utc=a.to_utc)
    print(json.dumps(out, sort_keys=True, indent=1))
    return 0


def main(argv=None):
    import argparse
    from pathlib import Path
    p = argparse.ArgumentParser(prog="python -B -m v43_stage3_history",
                                description="Offline historical Stage 3 verification (no Azure calls). "
                                            "Supported: " + SUPPORTED_COMMAND)
    sub = p.add_subparsers(dest="command", required=True)
    v = sub.add_parser("verify")
    v.add_argument("evidence_dir")
    for flag in ("--journal-dir", "--plan-sha256", "--schedule-sha256", "--api-principal-id", "--batch"):
        v.add_argument(flag, required=True)
    for flag in ("--staged-verified", "--execution-gets-dir", "--execution-lists-dir", "--replica-lists-dir",
                 "--job-write-logs-dir", "--runner-code-dir", "--wrapper-sha256", "--registry-close",
                 "--registry-activity"):
        v.add_argument(flag)
    s = sub.add_parser("sanitize")
    s.add_argument("kind", choices=("execution-get", "execution-list", "replica-list", "activity-log"))
    s.add_argument("--resource-id", default="")
    s.add_argument("--from-utc")
    s.add_argument("--to-utc")
    r = sub.add_parser("readiness", help="compare saved read-only state at the current UTC decision time")
    for name in ("history", "intended", "snapshot"):
        r.add_argument(name, type=Path)
    a = p.parse_args(argv)
    if a.command == "sanitize":
        return _sanitize_main(a)
    if a.command == "readiness":
        try:
            raw = []
            for path in (a.history, a.intended, a.snapshot):
                with path.open("rb") as stream:
                    raw.append(stream.read(512 * 1024 + 1))
            if any(len(item) > 512 * 1024 for item in raw):
                raise RestoreHeld("readiness input exceeds the size limit")
            result = verify_cutover_readiness(*raw, now=datetime.now(timezone.utc))
        except (OSError, RestoreHeld) as exc:
            reason = str(exc) if isinstance(exc, RestoreHeld) else "could not read readiness input"
            print(json.dumps({"verdict": HOLD, "reason": reason, "cutoverAuthorized": False}))
            return 2
        print(json.dumps(result, indent=1, sort_keys=True))
        return 0
    saved = load_saved_batch(a.evidence_dir, journal_dir=a.journal_dir, staged_verified=a.staged_verified,
                             execution_gets_dir=a.execution_gets_dir, execution_lists_dir=a.execution_lists_dir,
                             replica_lists_dir=a.replica_lists_dir, job_write_logs_dir=a.job_write_logs_dir,
                             runner_code_dir=a.runner_code_dir, registry_close=a.registry_close,
                             registry_activity=a.registry_activity)
    try:
        result = verify_historical_batch(approved_plan_sha256=a.plan_sha256,
                                         approved_schedule_sha256=a.schedule_sha256,
                                         api_principal_id=a.api_principal_id, batch=a.batch,
                                         wrapper_sha256=a.wrapper_sha256, **saved)
    except RestoreHeld as exc:
        print(json.dumps({"verdict": "HOLD", "integrityFailure": str(exc), "cutoverAuthorized": False}))
        return 2
    print(json.dumps(result, indent=1, sort_keys=True))
    return 0 if result["verdict"] == VERIFIED else 2


if __name__ == "__main__":
    raise SystemExit(main())
