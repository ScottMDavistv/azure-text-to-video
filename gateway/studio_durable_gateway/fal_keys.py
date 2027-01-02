"""5.5 (R205 to R212, R244): the Fal keys page at the gateway. Off unless STUDIO_ENABLE_FAL_KEYS=true.

Only the shapes below pass, in both directions. A key in the clear has no shape here, so it cannot pass: what comes from the
browser is a fingerprint, and later one packet of fixed length that only the key service can open."""
import re
from datetime import datetime

from studio_owner_gateway import routes

ID, HEX32 = routes.UUID_RE, r"[0-9a-f]{32}"
_BASE = rf"/projects/(?P<project>{ID})/fal-keys"
PERMIT, START, DISCARD, CLOSE = "lv-keys-permit", "lv-keys-start", "lv-keys-discard", "lv-keys-close"
RUN_END, HANDOVER = "lv-keys-run-end", "lv-keys-handover"
WITH_OWNER_TOKEN = (PERMIT, START, DISCARD, CLOSE, RUN_END, HANDOVER)
MUTATIONS = (
    (re.compile(_BASE + r"/checks\Z"), "lv-keys-check", 200),
    (re.compile(_BASE + rf"/checks/(?P<job>{HEX32})/preview\Z"), "lv-keys-preview", 200),
    (re.compile(_BASE + rf"/checks/(?P<job>{HEX32})/permit\Z"), PERMIT, 200),
    (re.compile(_BASE + r"/save\Z"), "lv-keys-save", 200),
    (re.compile(_BASE + r"/discard/preview\Z"), "lv-keys-discard-preview", 200),
    (re.compile(_BASE + r"/discard\Z"), DISCARD, 200),
    (re.compile(_BASE + r"/unclear/preview\Z"), "lv-keys-close-preview", 200),
    (re.compile(_BASE + r"/unclear/close\Z"), CLOSE, 200),
    (re.compile(_BASE + r"/runs/preview\Z"), "lv-keys-run-end-preview", 200),
    (re.compile(_BASE + r"/runs/close\Z"), RUN_END, 200),
    (re.compile(_BASE + r"/handover/preview\Z"), "lv-keys-handover-preview", 200),
    (re.compile(_BASE + r"/handover\Z"), HANDOVER, 200),
    (re.compile(_BASE + r"/start/preview\Z"), "lv-keys-start-preview", 200),
    (re.compile(_BASE + r"/start\Z"), START, 200),
)
READS = (routes.Route("lv-keys", re.compile(_BASE + r"\Z"), True, "json", None),
         routes.Route("lv-keys-result", re.compile(_BASE + rf"/checks/{HEX32}\Z"), True, "json", None))
BODY_LIMITS = {name: 1024 for _, name, _ in MUTATIONS}
NAMES = frozenset(BODY_LIMITS) | {r.name for r in READS}
PURPOSES = ("render", "billing", "requests", "clip")
REFUSED_KEY = ("key_not_from_account", "key_wrong_rights", "key_without_end_date", "key_lasts_too_long", "key_ends_too_soon", "key_already_in_use",
               "key_rights_unknown", "key_other_end_date")
REASONS = frozenset({
    "keys_not_started", "keys_started", "keys_not_adopted", "keys_not_handed_over", "keys_handed_over", "key_job_unknown", "key_run_record", "key_run_other", "key_run_not_over", "key_check_stale", "key_checks_itself", "key_permit_stale", "key_change_unfinished", "key_version_changed", "key_version_missing", "key_in_use", "key_save_open",
    "key_unreadable", "key_not_the_checked_one", "vault_refused", "key_service_unavailable", "key_outcome_unknown",
    "sign_in_used", "sign_in_wrong_account", "sign_in_unreadable", "sign_in_start_expired", "sign_in_time_missing", "sign_in_time_unreadable",
    "sign_in_not_new", "sign_in_too_old", "second_factor_not_reported", "second_factor_unreadable", "second_factor_missing", "passkey_missing"})
STATES = ("in_use", "not_confirmed", "activated", "can_return", "recorded", "ended", "wrong_key", "proving", "waiting_for_activation", "waiting_for_first_run")
_KEY = {"purpose", "version", "program", "expiresAt", "usableUntil", "daysLeft", "warn", "state", "failedRuns", "oldStillOn", "heldBy", "candidateVersion", "endOldInFalSince",
        "replacedAt", "savedBy", "seenAt", "checkedAt", "checksItself", "refusedWhy"}


ENDED = ("Succeeded", "Failed", "Stopped")
_RUN = r"[a-z][a-z0-9-]{1,59}"
_JOB = rf"/subscriptions/{ID}/resourceGroups/[A-Za-z0-9._()-]{{1,90}}/providers/Microsoft\.App/jobs/[a-z][a-z0-9-]{{0,31}}"
_RECORD = {"id": r"[A-Za-z0-9/._()-]{1,400}", "name": _RUN, "status": r"[A-Za-z]{1,20}", "startTime": r"[0-9T:.Z+-]{1,40}", "endTime": r"[0-9T:.Z+-]{1,40}"}


def _need(ok):
    if not ok:
        raise ValueError("unexpected Fal keys document")


def _is(pattern, v):
    return type(v) is str and re.fullmatch(pattern, v) is not None


def _time(v):
    try:
        return type(v) is str and len(v) <= 40 and datetime.fromisoformat(v).utcoffset() is not None
    except ValueError:
        return False


def _maybe(ok, v):
    return v is None or ok(v)


def payload_ok(route, d):
    if route == "lv-keys-check":
        return {"purpose"} <= set(d) <= {"purpose", "fingerprint", "endsOn"} and d["purpose"] in PURPOSES and _is(r"[0-9a-f]{64}", d.get("fingerprint", "0" * 64)) \
            and ("endsOn" not in d or (d["purpose"] == "billing" and "fingerprint" in d and _is(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}", d["endsOn"])))
    if route in ("lv-keys-preview", "lv-keys-start-preview", "lv-keys-close-preview"):
        return d == {}
    if route in (DISCARD, "lv-keys-discard-preview"):
        more = {"confirm"} if route == DISCARD else set()
        return set(d) == {"purpose", "version"} | more and d["purpose"] in PURPOSES and _is(HEX32, d["version"]) and _is(r"[0-9a-f]{64}", d.get("confirm", "0" * 64))
    if route in (RUN_END, "lv-keys-run-end-preview"):
        r, more = d.get("record"), {"confirm"} if route == RUN_END else set()
        return set(d) == {"record"} | more and type(r) is dict and set(r) == set(_RECORD) and all(_is(_RECORD[k], r[k]) for k in _RECORD) and _is(r"[0-9a-f]{64}", d.get("confirm", "0" * 64))
    if route in (HANDOVER, "lv-keys-handover-preview"):
        more = {"confirm"} if route == HANDOVER else set()
        return set(d) == {"receipt"} | more and _is(r"[0-9a-f]{64}", d["receipt"]) and _is(r"[0-9a-f]{64}", d.get("confirm", "0" * 64))
    if route in WITH_OWNER_TOKEN:
        return set(d) == {"confirm"} and _is(r"[0-9a-f]{64}", d["confirm"])
    return route == "lv-keys-save" and set(d) == {"permit", "packet"} and _is(r"[0-9a-f]{64}", d["permit"]) and _is(r"[A-Za-z0-9+/]{512}", d["packet"])


def _program(p):
    return (type(p) is dict and set(p) == {"image", "identity", "rulesInForce"} and _is(r"sha256:[0-9a-f]{64}", p["image"])
            and _is(ID, p["identity"]) and type(p["rulesInForce"]) is bool)


def _held(h):
    return type(h) is dict and set(h) == {"job", "execution", "since"} and _is(_JOB, h["job"]) and _is(_RUN, h["execution"]) and _time(h["since"])


def _key(k):
    _need(type(k) is dict and set(k) == _KEY and k["purpose"] in PURPOSES and _is(HEX32, k["version"]) and _maybe(_program, k["program"])
          and _time(k["expiresAt"]) and _time(k["usableUntil"]) and type(k["daysLeft"]) is int and 0 <= k["daysLeft"] <= 4000 and k["state"] in STATES
          and type(k["failedRuns"]) is int and 0 <= k["failedRuns"] <= 9 and all(type(k[x]) is bool for x in ("warn", "oldStillOn", "checksItself")) and _maybe(lambda v: v in REFUSED_KEY, k["refusedWhy"])
          and _maybe(lambda v: _is(r"(?:ADMIN|unknown) \([0-9a-f]{4}\)", v), k["savedBy"])
          and type(k["heldBy"]) is list and len(k["heldBy"]) <= 10 and all(map(_held, k["heldBy"]))
          and _maybe(lambda v: _is(HEX32, v), k["candidateVersion"]) and all(_maybe(_time, k[x]) for x in ("endOldInFalSince", "replacedAt", "seenAt", "checkedAt")))
    return k


def read(route, doc):
    if route == "lv-keys":
        _need(type(doc) is dict and set(doc) == {"started", "keys", "idle", "sendingStopped", "endsFirst", "unclear", "handedOver"} and type(doc["started"]) is bool
              and type(doc["keys"]) is list and len(doc["keys"]) == (4 if doc["started"] else 0) and _maybe(_time, doc["endsFirst"])
              and all(_maybe(lambda v: type(v) is bool, doc[x]) for x in ("idle", "sendingStopped", "handedOver")))
        u = doc["unclear"]
        _need(u is None or (type(u) is dict and set(u) == {"purpose", "since", "looks", "mayEnd"} and u["purpose"] in PURPOSES and _time(u["since"])
                            and type(u["looks"]) is int and 0 <= u["looks"] <= 100_000 and type(u["mayEnd"]) is bool))
        keys = [_key(k) for k in doc["keys"]]
        _need([k["purpose"] for k in keys] == list(PURPOSES)[:len(keys)])
        return doc
    p = doc.get("permissions") if type(doc) is dict else 0
    _need(type(doc) is dict and set(doc) == {"purpose", "state", "reason", "checkedAt", "expiresAt", "permissions", "recheck", "itself"} and type(doc["itself"]) is bool
          and doc["purpose"] in PURPOSES and doc["state"] in ("open", "unanswered", "superseded", "passed", "refused", "used")
          and _maybe(lambda v: v in REFUSED_KEY, doc["reason"]) and _maybe(_time, doc["checkedAt"]) and type(doc["recheck"]) is bool
          and (p is None or (type(p) is list and len(p) <= 60 and all(_is(r"[a-zA-Z0-9_.:/*-]{1,120}", x) for x in p))))
    return {**doc, "expiresAt": doc["expiresAt"] if _time(doc["expiresAt"]) else None}


def receipt(route, doc, sent):
    if route == "lv-keys-check":
        _need(set(doc) == {"checkId"} and _is(HEX32, doc["checkId"]))
    elif route == "lv-keys-preview":
        _need(set(doc) == {"purpose", "expiresAt", "confirm"} and doc["purpose"] in PURPOSES and _time(doc["expiresAt"]) and _is(r"[0-9a-f]{64}", doc["confirm"]))
    elif route == PERMIT:
        _need(set(doc) == {"permit", "expiresAt", "key"} and _is(r"[0-9a-f]{64}", doc["permit"]) and _time(doc["expiresAt"])
              and _is(r"[A-Za-z0-9+/]{500,700}={0,2}", doc["key"]))
    elif route == "lv-keys-start-preview":
        _need(set(doc) == {"keys", "confirm"} and _is(r"[0-9a-f]{64}", doc["confirm"]) and type(doc["keys"]) is list
              and all(type(k) is dict and set(k) == {"purpose", "expiresAt"} and _time(k["expiresAt"]) for k in doc["keys"])
              and [k["purpose"] for k in doc["keys"]] == list(PURPOSES))
    elif route == START:
        _need(doc == {"started": True} and doc["started"] is True)
    elif route == "lv-keys-discard-preview":
        _need(set(doc) == {"confirm"} and _is(r"[0-9a-f]{64}", doc["confirm"]))
    elif route == "lv-keys-close-preview":
        _need(set(doc) == {"purpose", "since", "confirm"} and doc["purpose"] in PURPOSES and _time(doc["since"]) and _is(r"[0-9a-f]{64}", doc["confirm"]))
    elif route == "lv-keys-run-end-preview":
        _need(set(doc) == {"execution", "status", "endedAt", "confirm"} and doc["execution"] == sent["record"]["name"] and doc["status"] in ENDED and _time(doc["endedAt"]) and _is(r"[0-9a-f]{64}", doc["confirm"]))
    elif route == RUN_END:
        _need(doc == {"state": "over"})
    elif route == "lv-keys-handover-preview":
        _need(set(doc) == {"confirm"} and _is(r"[0-9a-f]{64}", doc["confirm"]))
    elif route == HANDOVER:
        _need(set(doc) == {"done"} and doc["done"] is True)
    elif route == CLOSE:
        _need(doc == {"state": "closed"})
    elif route == "lv-keys-save":
        _need(set(doc) == {"state"} and doc["state"] in ("saved", "unclear"))
    else:
        _need(doc == {"state": "discarded"})
    return doc
