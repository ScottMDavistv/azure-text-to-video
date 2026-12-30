"""Release 5.3: what Studio shows about a build, from the capacity ledger alone (read-only).

One owner approval ("Build Video") starts a plan; everything after it runs in the scheduled jobs. This
module turns the ledger's own rows into fixed status words, so a new browser session sees the same thing
as the one that approved. Nothing here is a receipt: playback still proves every record and byte
(``ledger_studio.verified_final``), and money is decided only by the ledger.
"""
import re
from datetime import datetime, timedelta, timezone

from ledger_client import COMMITTED, REFUSED
from ledger_studio import StudioHeld, legacy_receipt

PUBLISH_WINDOW = timedelta(days=14)              # how long the adopter keeps trying (FINAL_DISCOVERY)


def _read(client, kind, body=None):
    got = client.read(kind, body or {})
    if got.kind == COMMITTED:
        return got.result
    if got.kind == REFUSED and got.code == "not_found":
        return None
    raise StudioHeld("ledger_unavailable")


def _time(value):
    return datetime.fromisoformat(value) if value else None


def _phase(state, close_reason, final, closed_at, now):
    """(phase, reason) from the approval alone."""
    if final:
        return "ready", None
    if state == "active":
        return "rendering", None
    if state == "complete":
        if closed_at is not None and now - closed_at > PUBLISH_WINDOW:
            return "failed", "publish_failed"
        return "finishing", "joining_video"
    if state == "cancelled" and close_reason:
        return "failed", close_reason
    return "stopped", None


def _waiting(b):
    """Why an active plan's current shot is where it is, or None when nothing is open."""
    shot = next((s for s in b["shots"] if not (s["state"] == "final" and s["archived"])), None)
    if shot is None:
        return None, None
    at = shot["position"]
    if shot["conflict"]:
        return at, "needs_review"
    if shot["state"] == "paused_price":
        return at, "price_changed"
    if shot["state"] == "unresolved":
        return at, "shot_failed"
    if shot["state"] == "final":
        return at, "saving_clip"
    if shot["attempt"] == "submitted":
        if shot["terminal"] is None:
            return at, "provider_rendering"
        return at, "waiting_for_billing"
    if shot["attempt"] in ("unknown", "burned"):
        return at, "fal_refused" if shot["reason"] == "fal_refused" else "send_unconfirmed"
    if shot["attempt"] in ("created", "sending"):
        return at, "sending"
    if b["stopped"]:
        return at, "stopped_by_administrator"
    if not b["activationValid"]:
        return at, "activation_expired"
    if not b["evidenceFresh"]:
        return at, "waiting_for_ledger_data"
    return at, "waiting_to_send"


def build_status(client, quote, now, env):
    """One plan for its proven owner. "Not approved" is never a matter of time: only the ledger's own
    permanent record says it (``decline_build``). Once the quote has expired this read asks for that record;
    the settlement job does the same when nobody is looking."""
    b = _read(client, "build", {"approval_id": quote.quote_id})
    if b is None and now > quote.expires_at:
        o = client.command("decline_build", {"approval_id": quote.quote_id})
        if o.kind == COMMITTED:
            b = _read(client, "build", {"approval_id": quote.quote_id})
    base = {"quote_id": quote.quote_id, "project_id": quote.project_id, "as_of": now.isoformat(),
            "film": [{"duration_s": s.duration_s, "shot": s.shot} for s in quote.film_slots], "finished_at": None,
            # 5.4: what the owner chose; an older model has no such choice and always makes sound
            "sound": "silent" if quote.film is not None and quote.film.silent else quote.sound or "all"}
    if b is None or b["closeReason"] == "not_approved":
        if b is None:                                    # was Build sent, or only its price read?
            doc = _read(client, "builds", {"project": quote.project_id}) or {"opened": []}
            arrived = any(o["approvalId"] == quote.quote_id and o["sent"] for o in doc["opened"])
        return {**base, "phase": "not_approved" if b is not None else "unconfirmed" if arrived else "prepared", "reason": None, "shot": None,
                "shots": [], "shot_count": len(quote.shots), "max_charge_nano": None, "charged_nano": None,
                "held_nano": None, "approved_at": None, "closed_at": None, "cutoff": None, "settling": False,
                "stopped": False}
    if b["tombstone"]:                                   # a Stop that arrived before any approval
        phase, reason, at = "stopped", None, None
    else:
        if b["project"] != quote.project_id or b["quoteDigest"] != quote.quote_digest \
                or len(b["shots"]) != len(quote.shots):
            raise StudioHeld("build_record_mismatch")
        final = b["finalAt"] is not None or legacy_receipt(env, quote.project_id, quote.quote_id) is not None
        phase, reason = _phase(b["state"], b["closeReason"], final, _time(b["closedAt"]), now)
        at = None
        if phase == "rendering":
            at, reason = _waiting(b)
            if reason == "waiting_to_send":
                money = client.read("account", {})           # the same figure every send is decided by
                if money.kind == COMMITTED and int(money.result["capacityNano"]) < 0:
                    reason = "waiting_for_funds"
    shots = [{"position": s["position"], "duration_s": quote.shots[s["position"] - 1].duration_s,
              "state": _shot_word(s), "charged_nano": s["billedNano"], "held_nano": s["holdNano"]} for s in b["shots"]]
    return {**base, "finished_at": (b["finalAt"] or b["closedAt"]) if phase == "ready" else None, "phase": phase, "reason": reason, "shot": at, "shots": shots, "shot_count": len(quote.shots),
            "max_charge_nano": b["maxChargeNano"], "charged_nano": b["billedNano"], "held_nano": b["holdNano"],
            "approved_at": b["approvedAt"], "closed_at": b["closedAt"], "cutoff": b["cutoff"],
            "settling": b["fenced"] or b["holdNano"] != "0", "stopped": b["stopped"]}


def _shot_word(s):
    if s["state"] == "final":
        return "saved" if s["archived"] else "rendered"
    if s["state"] == "unresolved":
        return "never_received" if s["reason"] == "never_arrived" else "failed"
    if s["state"] == "released":
        return "not_sent"
    if s["state"] == "paused_price":
        return "price_changed"
    return {"submitted": "rendering", "unknown": "unconfirmed", "burned": "unconfirmed", "created": "sending",
            "sending": "sending"}.get(s["attempt"], "waiting")


def builds(client, project_id, now, env, viewer=None):
    """The project's plans, newest first, plus whether a new build can start now. The caller has proved
    the project owner. ``viewer``: the verified signed-in person; see ``account``."""
    doc = _read(client, "builds", {"project": project_id}) or {"builds": [], "opened": [], "unconfirmed": False}
    out = []
    for b in doc["builds"]:
        final = b["final"] or legacy_receipt(env, project_id, b["approvalId"]) is not None
        phase, reason = _phase(b["state"], b["closeReason"], final, _time(b["closedAt"]), now)
        out.append({"quote_id": b["approvalId"], "phase": phase, "reason": reason, "approved_at": b["approvedAt"],
                    "closed_at": b["closedAt"], "opened_at": None, "max_charge_nano": b["maxChargeNano"]})
    for b in doc["opened"]:                          # registered, but with no approval on record (yet)
        out.append({"quote_id": b["approvalId"], "phase": "not_approved" if b["decided"] else "unconfirmed" if b["sent"] else "prepared",
                    "reason": None, "approved_at": None, "closed_at": None, "opened_at": b["openedAt"],
                    "max_charge_nano": None})
    out.sort(key=lambda b: b["approved_at"] or b["opened_at"] or "", reverse=True)
    money, ready = account(client, project_id, viewer), readiness(client, now, unconfirmed=doc["unconfirmed"])
    return {"project_id": project_id, "as_of": now.isoformat(),
            "readiness": {**ready, "available_nano": ready["available_nano"] if money else None}, "builds": out[:50],
            "account": money}


def readiness(client, now, *, unconfirmed=False):
    """Whether the ledger would take a new build. ``waiting`` clears by itself; ``blocked`` needs the
    administrator. The approval re-decides every one of these in its own transaction."""
    account = client.read("account", {})
    if account.kind == REFUSED and account.code == "account_missing":
        return {"state": "blocked", "reasons": ["ledger_not_set_up"], "available_nano": None}
    if account.kind != COMMITTED:
        raise StudioHeld("ledger_unavailable")
    a, waiting, blocked = account.result, [], []
    if a["baselineSet"] is not True:
        blocked.append("ledger_not_set_up")
    if a["admissionStopped"] is True or a["dispatchStopped"] is True:
        blocked.append("stopped_by_administrator")
    act = _read(client, "activation")
    if act is None or act.get("state") != "active":
        blocked.append("activation_missing")
    elif _time(act["expiresAt"]) - timedelta(hours=1) <= now:
        blocked.append("activation_expired")
    if a["ready"] is not True:
        waiting.append("waiting_for_ledger_data")
    if _read(client, "fence") is not None:
        waiting.append("another_build_open")
    if unconfirmed:
        waiting.append("build_unconfirmed")
    state = "blocked" if blocked else "waiting" if waiting else "ready"
    return {"state": state, "reasons": blocked + waiting, "available_nano": a["capacityNano"],
            "key_ends": _key_ends(client, act, now)}


KEY_WARNING = timedelta(days=14)


def _key_ends(client, act, now):
    """5.4: the Fal key that ends first, once that is near: {"key": "render"|"read", "at"}. Only a warning: a read
    key's end is what Fal said at the last key check, and nothing is refused because of it."""
    got = client.read("key_policy", {})
    ends = [("read", got.result.get("readKeysEndAt") if got.kind == COMMITTED and isinstance(got.result, dict) else None),
            ("render", act.get("expiresAt") if act and act.get("state") == "active" else None)]
    near = [(_time(at), key) for key, at in ends if at and _time(at) - KEY_WARNING <= now]
    return {"key": min(near)[1], "at": min(near)[0].astimezone(timezone.utc).isoformat()} if near else None


def account(client, project_id, viewer):
    """The ledger's own summary of the money and state behind the next Build, for display (snake_case, nothing
    recalculated here). None if it cannot be read now, or if the signed-in ``viewer`` is not an owner of the
    ledger: the figures are the whole Fal team's, not one project's. It never blocks anything by itself."""
    if not viewer:
        return None
    got = client.read("account", {"view": "summary", "project": project_id, "viewer": viewer})
    if got.kind != COMMITTED:
        return None
    return {re.sub("([A-Z])", lambda m: "_" + m.group(1).lower(), k): v for k, v in got.result.items()}


__all__ = ["build_status", "builds", "readiness"]
