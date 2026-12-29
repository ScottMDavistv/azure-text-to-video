"""R184 P11 (12-22): the owner's ledger setup steps, as the Studio "Ledger setup" page calls them.

Each owner setup command (contract v3 §5.3) is run in two calls, like approve:

1. ``preview(client, command, args)``: the writer's ``owner_preview`` read builds exactly what the
   command will ask the owner to confirm (the same code the command uses). Commits nothing.
2. ``run(client, command, args, confirm, owner_token)``: the command, with the owner's delegated
   Ledger.Owner token and the preview's confirm hash, under a stable operation ID. An unknown
   outcome is decided only by ``read op`` whose requestDigest equals this request's own digest
   (contract §7); otherwise it is reported as pending, never as refused and never retried with a
   new token.

``stop`` (safety-increasing, no owner token) and ``status`` (reads only) complete the page.
Only fixed result fields leave: an activation challenge's nonce never does.
"""

import json
import re
from hashlib import sha256

from ledger_client import COMMITTED, REFUSED
from ledger_studio import StudioHeld


def request_digest(command, args):
    """The writer's §7 request digest (fal_capacity_ledger.request_digest), kept here so the API image does
    not carry the ledger engine; test_r184_owner_preview checks the two agree."""
    return sha256(json.dumps({"command": command, "args": args}, sort_keys=True, separators=(",", ":"),
                             default=str).encode()).hexdigest()


TEAM = re.compile(r"[A-Za-z0-9._:-]{1,64}")   # the writer requires it to equal its own account fingerprint
SHA = re.compile(r"[0-9a-f]{64}")
ID = re.compile(r"[0-9a-f]{32}")                  # writer-issued freeze, challenge and activation IDs (uuid4 hex)


def _str(v, n=200):
    return type(v) is str and 0 < len(v) <= n


def _nat(v):
    return type(v) is int and 0 <= v < 10 ** 18


def _strs(v):
    return type(v) is list and 0 < len(v) <= 16 and all(_str(x, 256) for x in v) and v == sorted(set(v))


# URL name -> (ledger command, {arg: validator}, required args). Writer validation still applies.
COMMANDS = {
    "record-cutover": ("record_cutover", {"legacy_exposure_nano": _nat, "inventory_digest": lambda v: _str(v, 128),
                                          "inventory_complete": lambda v: v is True},
                       {"legacy_exposure_nano", "inventory_digest", "inventory_complete"}),
    "record-pilot-scope": ("record_pilot_scope", {"scope": lambda v: type(v) is dict}, {"scope"}),
    "freeze-for-baseline": ("freeze_for_baseline", {}, set()),
    "cancel-freeze": ("cancel_freeze", {"freeze_id": lambda v: type(v) is str and bool(ID.fullmatch(v))},
                      {"freeze_id"}),
    "quiet-period-start": ("quiet_period_start", {"freeze_id": lambda v: type(v) is str and bool(ID.fullmatch(v))},
                           {"freeze_id"}),
    "activation-challenge": ("activation_challenge",
                             {"purpose": lambda v: v in ("activate", "reverify", "replace")}, {"purpose"}),
    "record-activation": ("record_activation",
                          {"challenge_id": lambda v: type(v) is str and bool(ID.fullmatch(v)),
                           "dashboard_endpoints": _strs, "dashboard_ips": _strs,
                           "dashboard_evidence_sha256": lambda v: type(v) is str and bool(SHA.fullmatch(v)),
                           "dashboard_team_fp": lambda v: type(v) is str and bool(TEAM.fullmatch(v)),
                           "dashboard_key_id_fp": lambda v: type(v) is str and bool(SHA.fullmatch(v)),
                           "replaces": lambda v: type(v) is str and bool(re.fullmatch(r"activation:[0-9a-f]{32}", v))},
                          {"challenge_id", "dashboard_endpoints", "dashboard_ips", "dashboard_evidence_sha256",
                           "dashboard_team_fp", "dashboard_key_id_fp"}),
    "revoke-activation": ("revoke_activation", {"activation_id": lambda v: type(v) is str and bool(ID.fullmatch(v))},
                          {"activation_id"}),
    "record-render-policy": ("record_render_policy", {"approved_render": lambda v: type(v) is dict}, {"approved_render"}),
    # 5.3.1: money added at Fal, confirmed once. ``obs_gen``: the balance reading the preview showed.
    "record-deposit": ("record_deposit", {"deposit_nano": _nat, "obs_gen": _nat}, {"deposit_nano"}),
    "resume": ("resume", {"challenge_id": lambda v: type(v) is str and bool(ID.fullmatch(v))}, {"challenge_id"}),
}
# Only these result fields reach Studio (an activation challenge's nonce is for the attesters only).
RESULT_FIELDS = {"scopeKey", "freezeId", "challengeId", "expiresAt", "activationId", "policyDigest"}


def checked(name, args):
    """(ledger command, args) for a URL name and a JSON body, or StudioHeld("invalid_request")."""
    spec = COMMANDS.get(name)
    if spec is None or type(args) is not dict:
        raise StudioHeld("invalid_request")
    command, validators, required = spec
    if not (required <= set(args) <= set(validators)) or not all(validators[k](v) for k, v in args.items()):
        raise StudioHeld("invalid_request")
    return command, args


def _held(outcome):
    if outcome.kind == REFUSED:
        raise StudioHeld(outcome.code or "refused")
    raise StudioHeld("ledger_unavailable")


def preview(client, name, args, viewer=None):
    """``viewer``: the signed-in person the API verified; only an owner of the ledger is shown a deposit's terms."""
    command, args = checked(name, args)
    got = client.read("owner_preview", {"command": command, "args": args,
                                        **({"viewer": viewer} if command == "record_deposit" and viewer else {})})
    if got.kind != COMMITTED:
        _held(got)
    r = got.result
    keys = {"command", "objects", "values", "confirm"} | ({"attested"} if command == "record_activation" else set())
    if (not isinstance(r, dict) or set(r) != keys or r["command"] != command
            or type(r["confirm"]) is not str or not SHA.fullmatch(r["confirm"])):
        raise StudioHeld("ledger_unavailable")
    if command == "record_activation":
        a = r["attested"]   # ChatGPT P11 H1: which team and key the jobs attested, for the owner to compare
        if not (isinstance(a, dict) and set(a) == {"teamFp", "keyIdFp"}
                and all(v is None or (type(v) is str and len(v) <= 64) for v in a.values())):
            raise StudioHeld("ledger_unavailable")
    return r


def operation_id(command, attempt):
    """ChatGPT P11 kit H2: one operation per owner ATTEMPT, not per confirmation. Studio draws a fresh
    32-hex attempt ID with every Preview and reuses it only to retry that same confirmed step, so a new
    freeze after a cancelled one (same cutover and scope, so the same confirmation) is a new operation and
    never replays the old receipt. A retry of an unknown outcome keeps its ID and reads back the same op."""
    if type(attempt) is not str or not ID.fullmatch(attempt):
        raise StudioHeld("ledger_confirmation_invalid")
    return "setup:" + command + ":" + attempt


def _ledger_args(command, args):
    """The ledger's own argument shape for the §7 request digest (only record_activation differs)."""
    if command == "record_activation":
        return {"challenge_id": args["challenge_id"], "replaces": args.get("replaces"),
                "dashboard": {"endpoints": args["dashboard_endpoints"], "ipAllowlist": args["dashboard_ips"],
                              "evidenceSha256": args["dashboard_evidence_sha256"],
                              "teamFp": args["dashboard_team_fp"], "keyIdFp": args["dashboard_key_id_fp"]}}
    if command == "resume":
        return {"challenge_id": args.get("challenge_id")}
    return dict(args)


def _safe(result):
    if result is None:
        return None
    if not isinstance(result, dict):
        raise StudioHeld("ledger_unavailable")
    return {k: v for k, v in result.items() if k in RESULT_FIELDS and type(v) is str and len(v) <= 64}


def run(client, name, args, *, confirm, attempt, owner_token):
    command, args = checked(name, args)
    if type(confirm) is not str or not SHA.fullmatch(confirm) or not _str(owner_token, 8192):
        raise StudioHeld("ledger_confirmation_invalid")
    op = operation_id(command, attempt)
    o = client.command(command, {**args, "operation_id": op},
                       owner_headers={"X-Ledger-Owner-Token": owner_token, "X-Ledger-Confirm": confirm})
    if o.kind == COMMITTED:
        return {"state": "committed", "command": command, "result": _safe(o.result)}
    if o.kind == REFUSED:
        raise StudioHeld(o.code or "refused")
    return read_back(client, command, args, attempt)


def read_back(client, command, args, attempt):
    """§7: a receipt only when the stored request digest equals this request's own digest."""
    got = client.read("op", {"operation_id": operation_id(command, attempt)})
    if (got.kind == COMMITTED and isinstance(got.result, dict)
            and got.result.get("requestDigest") == request_digest(command, _ledger_args(command, args))):
        return {"state": "committed", "command": command, "result": _safe(got.result.get("result"))}
    return {"state": "pending_confirmation", "command": command, "result": None}


def stop(client, attempts=5):
    """The ledger's global Stop (latches admission and dispatch). Safety-increasing: no owner token.
    Retried until ``account`` shows both stops latched."""
    for _ in range(attempts):
        client.command("stop", {})
        got = client.read("account", {})
        if got.kind == COMMITTED and got.result.get("admissionStopped") is True \
                and got.result.get("dispatchStopped") is True:
            return {"state": "stopped"}
    return {"state": "stop_pending_confirmation"}


ACCOUNT_FIELDS = ("baselineSet", "ready", "admissionStopped", "dispatchStopped", "stopVersion", "collectorEpoch",
                  "capacityNano", "reserveNano", "exposureNano", "postedNano", "unmatchedNano",
                  "openBillAnomalies", "openConflicts")


def status(client):
    """What the setup page shows: the account summary, the cutover, the freeze, the activation."""
    acct = client.read("account", {})
    if acct.kind == REFUSED and acct.code == "account_missing":
        return {"account": None, "cutover": None, "freeze": None, "activation": None, "check": None}
    if acct.kind != COMMITTED or not isinstance(acct.result, dict):
        _held(acct)
    out = {"account": {k: acct.result.get(k) for k in ACCOUNT_FIELDS}, "cutover": acct.result.get("cutover")}
    fr = client.read("freeze", {})
    act = client.read("activation", {})
    if fr.kind != COMMITTED or act.kind != COMMITTED:
        _held(fr if fr.kind != COMMITTED else act)
    out["freeze"] = ({k: fr.result.get(k) for k in ("freezeId", "freezeAt", "teamCreatedAt", "baselineAt")}
                     if isinstance(fr.result, dict) else None)
    out["activation"] = ({k: act.result.get(k) for k in ("activationId", "state", "expiresAt")}
                         if isinstance(act.result, dict) else None)
    # 5.3: the open activation check and which halves are done, so nobody copies its ID anywhere
    chk = client.read("open_challenge", {})
    if chk.kind != COMMITTED:
        _held(chk)
    out["check"] = ({k: chk.result[k] for k in ("challengeId", "purpose", "expiresAt", "renderAttested", "policyAttested")}
                    if isinstance(chk.result, dict) else None)
    return out


__all__ = ["COMMANDS", "checked", "preview", "run", "read_back", "stop", "status", "operation_id"]
