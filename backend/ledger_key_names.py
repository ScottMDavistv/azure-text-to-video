"""R205, R206: the four Fal keys by purpose, and the only four vault entries the Fal keys page may touch.

Names and text forms only, without any import of ours, so that the key service does not carry the ledger's code."""
import json
import re

RESUME_HELD = "key_change_unfinished"
ROLE_KEYS = "Ledger.Keys"                         # the key service's own identity; nothing else has it
PURPOSES = ("render", "billing", "requests", "clip")
ENTRIES = {"render": "teams-fal-happy-render", "billing": "team-fal-billing-read",
           "requests": "team-fal-requests-read", "clip": "fal-adopter-read"}
VERSION_RE = re.compile(r"[0-9a-f]{32}")
PERMIT_RE = re.compile(r"[0-9a-f]{64}")

# What goes over the wire, in the words of ledger_wire_schema. The protocol file of 5.4.4 stays as it is: the client adds
# these to its own copy, and the writer answers them only while its switch is on.
_API, _COLLECT, _ADOPT, _LONG = "Ledger.Api", "Ledger.Collect", "Ledger.AdoptLong", "Ledger.DispatchLong"
_ASKED = {"purpose": "str", "entry": "str", "mark": "str", "vaultExpiresAt": "iso"}
KEY_COMMANDS = {   # name: (roles, needs ADMIN's token, required, optional, the answer)
    "key_start": ((_API,), True, {"operation_id": "str", "versions": "object"}, {}, {"started": "true"}),
    "key_check_open": ((_API,), False, {"purpose": "str"}, {"key_id_fp": "sha256", "ends_on": "str"}, {"checkId": "str"}),
    "key_permit_issue": ((_API,), True, {"check_id": "str"}, {}, {"permit": "sha256", "expiresAt": "iso"}),
    "key_discard": ((_API,), True, {"purpose": "str", "version": "str"}, {}, {"state": "enum:discarded"}),
    "key_close": ((_API,), True, {}, {}, {"state": "enum:closed"}),
    "key_use_begin": ((_COLLECT, _ADOPT, _LONG), False, {"purpose": "str", "version": "str", "key_id_fp": "sha256", "proof": "bool", "execution": "str"}, {"vault_end": "str", "claim": "int"},
                      {"state": "enum:right_key|wrong_key", "useId": "str?"}),
    "key_use_lane": ((_LONG,), False, {"use_id": "str"}, {}, {"bound": "true"}),
    "key_run_end": ((_API,), True, {"record": "object"}, {}, {"state": "enum:over"}),
    "key_handover": ((_API,), True, {"receipt": "sha256"}, {}, {"done": "true"}),
    "key_use_end": ((_COLLECT, _ADOPT, _LONG), False, {"use_ids": "fresh_render"}, {}, {"ended": "true"}),
    "key_record_archive": ((_ADOPT,), False, {"use_id": "str", "bind_id": "sha256", "blob_key": "str", "blob_etag": "str", "size_bytes": "int", "sha256": "sha256"}, {}, {"archived": "true"}),
    "record_key_notice": ((ROLE_KEYS, _COLLECT), False, {"notice": "str"}, {}, {"said": "true"}),
    "record_key_check": ((_COLLECT,), False, {"check_id": "str", "found": "bool", "key_list_digest": "sha256"},
                         {"team_fp": "str", "key_id_fp": "sha256", "effective": "object"}, {"state": "enum:passed|refused"}),
    "key_check_first": ((_COLLECT,), False, {}, {}, {"checkId": "str?"}),
    "key_switch_off_begin": ((ROLE_KEYS,), False, {"purpose": "str", "version": "str"}, {}, {"go": "true"}),
    "record_key_refused": ((_COLLECT,), False, {"version": "str", "use_id": "str"}, {}, {"noted": "bool"}),
    "record_key_self": ((_COLLECT,), False, {"use_id": "str", "found": "bool", "key_list_digest": "sha256"},
                        {"team_fp": "str", "key_id_fp": "sha256", "effective": "object"}, {"state": "enum:passed|refused"}),
    "use_key_permit": ((ROLE_KEYS,), False, {"permit": "sha256", "key_id_fp": "sha256"}, {},
                       {"state": "enum:write|refused", "reason": "str?", "entry": "str?", "mark": "str?", "vaultExpiresAt": "iso?"}),
    "record_key_saved": ((ROLE_KEYS,), False, {"permit": "sha256", "version": "str"}, {}, {"saved": "true"}),
    "record_key_unclear": ((ROLE_KEYS,), False, {"permit": "sha256"}, {"refused": "bool"}, {"state": "enum:unclear|refused"}),
    "record_key_switched": ((ROLE_KEYS,), False, {"purpose": "str", "version": "str"}, {}, {"off": "true"}),
    "settle_key_save": ((_COLLECT, _ADOPT, _LONG), False, {"mark": "str", "versions": "fresh_render"}, {}, {"state": "enum:saved|unclear"}),
    "record_key_proof": ((_COLLECT, _ADOPT), False, {"use_id": "str", "worked": "bool"}, {"item": "str"},
                         {"state": "enum:active|candidate|discarded|ended"}),
    "prove_render_key": ((_ADOPT,), False, {}, {}, {"state": "enum:active|waiting"}),
}
KEY_READS = {      # name: (roles, arguments, the answer, whether null means "none")
    "key_start_values": ((_API,), {"versions": "object"}, {"values": "object", "confirm": "sha256"}, False),
    "key_status": ((_API,), {}, {"started": "bool", "keys": "any", "idle": "bool?", "sendingStopped": "bool?", "endsFirst": "iso?", "unclear": "any", "handedOver": "bool?"}, False),
    "key_check": ((_API,), {"check_id": "str"}, {"purpose": "str", "state": "enum:open|unanswered|superseded|passed|refused|used", "reason": "str?",
                  "checkedAt": "iso?", "expiresAt": "str?", "permissions": "any", "recheck": "bool", "itself": "bool"}, False),
    "key_permit_values": ((_API,), {"check_id": "str"}, {"values": "object", "confirm": "sha256"}, False),
    "key_discard_values": ((_API,), {"purpose": "str", "version": "str"}, {"values": "object", "confirm": "sha256"}, False),
    "key_close_values": ((_API,), {}, {"values": "object", "confirm": "sha256"}, False),
    "key_run_end_values": ((_API,), {"record": "object"}, {"values": "object", "confirm": "sha256"}, False),
    "key_handover_values": ((_API,), {"receipt": "sha256"}, {"values": "object", "confirm": "sha256"}, False),
    "key_notices": ((ROLE_KEYS, _COLLECT), {}, {"notices": "any"}, False),
    "key_open_check": ((_COLLECT,), {}, {"checkId": "str", "keyIdFp": "sha256"}, True),
    "key_permit": ((ROLE_KEYS,), {"permit": "sha256"}, {"purpose": "str", "expiresAt": "iso"}, False),
    "key_switch_off": ((ROLE_KEYS, _COLLECT), {}, {"versions": "any"}, False),
    "key_unclear": ((_COLLECT, _ADOPT, _LONG), {}, _ASKED, True),
    "key_version": ((_COLLECT, _ADOPT, _LONG), {"purpose": "str", "use": "str"},
                    {"entry": "str", "version": "str", "keyIdFp": "sha256", "seen": "bool", "checksItself": "bool"}, False),
    "key_worked": ((_COLLECT, _ADOPT, _LONG), {"purpose": "str"}, {"version": "str", "keyIdFp": "sha256", "confirmed": "bool", "seenExecution": "str?", "workedAt": "iso?",
                   "evidence": "str?", "use": "str?", "execution": "str?", "job": "str?", "identity": "str?"}, False),
    "key_stop_state": ((_COLLECT,), {}, {"asOf": "iso", "admissionStopped": "bool", "dispatchStopped": "bool", "stopVersion": "int", "planOpen": "bool", "idle": "bool", "keyFence": "str"}, False),
}
NEEDS_NEW_SIGN_IN = ("key_permit_issue", "key_discard", "key_close", "key_run_end", "key_handover")      # the writer passes the claims of ADMIN's own token
WITH_LANE = ("key_use_lane",)                     # the caller names the lane that it holds, as for every send
KEY_REFUSALS = (
    "keys_started", "keys_not_started", "keys_not_adopted", "keys_not_handed_over", "keys_handed_over", "key_job_unknown", "key_run_record", "key_run_other", "key_run_not_over", "key_check_stale", "key_checks_itself", "key_permit_stale", "key_change_unfinished",
    "key_version_changed", "key_version_missing", "key_save_held", "key_save_open", "key_in_use", "sign_in_used", "sign_in_wrong_account",
    "sign_in_unreadable", "sign_in_start_expired", "sign_in_time_missing", "sign_in_time_unreadable", "sign_in_not_new",
    "sign_in_too_old", "second_factor_not_reported", "second_factor_unreadable", "second_factor_missing", "passkey_missing")


def notice_line(notice):
    """The one line in the log that the email alert looks for. The number makes each saved version an alert of its own."""
    return json.dumps({"event": notice["event"], "purpose": notice["purpose"], "notice": notice["notice"]})


def with_keys(contract):
    """A loaded protocol file plus the above. Nothing that is already in it changes."""
    new = {name: {"roles": sorted(roles), "owner": owner, "required": need, "optional": may, "executionId": name in WITH_LANE}
           for name, (roles, owner, need, may, _) in KEY_COMMANDS.items()}
    if set(new) & set(contract["commands"]) or set(KEY_READS) & set(contract["reads"]):
        raise ValueError("a key command is already in the protocol")
    return {**contract, "commands": {**contract["commands"], **new},
            "resultTypes": {**contract["resultTypes"], **{n: row[4] for n, row in KEY_COMMANDS.items()}},
            "reads": {**contract["reads"], **{n: {"roles": sorted(row[0]), "fields": sorted(row[2])} for n, row in KEY_READS.items()}},
            "readTypes": {**contract["readTypes"], **{n: row[2] for n, row in KEY_READS.items()}},
            "nullableReads": [*contract["nullableReads"], *(n for n, row in KEY_READS.items() if row[3])],
            "refusals": {**contract["refusals"], "422": sorted({*contract["refusals"]["422"], *KEY_REFUSALS})}}
