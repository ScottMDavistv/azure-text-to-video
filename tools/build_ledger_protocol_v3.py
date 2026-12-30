"""Build backend/ledger_writer_protocol.json for R184 protocol v3 (unified contract rev 4).

Run once per contract change from backend/:  python ../tools/build_ledger_protocol_v3.py
The output is committed. Tests (test_contract_fixture_matches_the_code and friends) then fail if the
code drifts from it, and the wire validator (ledger_wire_schema.py) enforces its typed shapes.
"""
import ast
import inspect
import json
import os
import sys

sys.path.insert(0, os.getcwd())
import fal_capacity_ledger as L          # noqa: E402
import ledger_writer_service as svc      # noqa: E402

base = json.load(open("ledger_writer_protocol.json"))
names = {svc._str: "str", svc._nano: "nano", svc._bool: "bool", svc._lane: "lane", svc._shots: "shots",
         svc._fresh: "fresh_render", svc._amounts: "amounts", svc._rows: "evidence_rows",
         svc._payload: "payload_b64", svc._sha: "sha256", svc._obj: "object", svc._int: "int"}
out = dict(base)
out["protocol"] = 3
out["contractRevision"] = "v3-rev11-2026-12-30"
out["commands"] = {n: {"roles": sorted(r), "owner": o, "required": {k: names[v] for k, v in q.items()},
                       "optional": {k: names[v] for k, v in p.items()}, "executionId": e}
                   for n, (r, o, q, p, e) in sorted(svc.COMMANDS.items())}
out["reads"] = {k: {"roles": sorted(svc.READ_ROLES[k]),
                    "fields": sorted(svc.SAFE_FIELDS.get(k, base["reads"].get(k, {}).get("fields", [])))}
                for k in sorted(svc.READ_ROLES)}
out["reads"]["attempt"]["fields"] = sorted(set(out["reads"]["attempt"]["fields"]) | {"bindStatus", "providerTerminal"})
V3_FIELDS = {
    "approve_preview": ["confirm", "objects", "values"],
    "owner_preview": ["command", "confirm", "objects", "values"],                      # 12-22
    "bind": ["acceptedAt", "approvalId", "attemptId", "bindId", "endpoint", "item", "payloadDigest", "requestId",
             "responseUrl", "statusUrl"],
    "archive": ["bindId", "blobEtag", "blobKey", "committedAt", "item", "sha256", "sizeBytes"],
    "op": ["committedAt", "requestDigest", "result"],
    "challenge": ["expiresAt", "keyIdFp", "nonce", "policyDigest", "purpose", "renderDigest", "snapshot", "state"],
    "fence": ["approvalId", "outstanding", "since"],
    "activation": ["activationId", "approvedPolicyDigest", "baselineId", "dashboard", "deployment", "effective", "expiresAt", "keyIdFp", "state",
                   "vaultVersion"],
    "freeze": ["baselineAt", "epoch", "freezeAt", "freezeId", "scopeKey", "teamCreatedAt"],
}
# 5.3 (rev 6): final receipt, automatic closing and recovery, build status, open activation check
R53_READ_TYPES = {
    "final": {"approvalId": "str", "project": "str", "blobKey": "str", "blobEtag": "str", "sizeBytes": "int",
              "sha256": "sha256", "committedAt": "iso"},
    "pending_finals": {"approvals": "list[str]"},
    "builds": {"builds": "any", "opened": "any", "unconfirmed": "bool"},
    "tag_floor": {"from": "iso"},
    "key_policy": {"approvedRender": "object?", "policyDigest": "sha256?", "acceptedAt": "iso?", "format54At": "iso?", "readKeysEndAt": "iso?"},   # 5.4
    "build": {"approvalId": "str", "project": "str?", "quoteDigest": "sha256?",
              "state": "enum:active|complete|cancelled|reconciled", "tombstone": "bool", "closeReason": "str?",
              "approvedAt": "iso?", "closedAt": "iso?", "cutoff": "iso?", "maxChargeNano": "str", "postedNano": "str",
              "holdNano": "str", "billedNano": "str", "shots": "any", "finalAt": "iso?", "fenced": "bool", "stopped": "bool",
              "evidenceFresh": "bool", "activationValid": "bool", "asOf": "iso"},
    "open_challenge": {"challengeId": "str", "purpose": "enum:activate|reverify|replace", "expiresAt": "iso",
                       "renderAttested": "bool", "policyAttested": "bool"},
}
V3_FIELDS.update({k: sorted(v) for k, v in R53_READ_TYPES.items()})
for k, f in V3_FIELDS.items():
    out["reads"][k]["fields"] = f
out["readRequired"] = dict(base["readRequired"], **{
    "approve_preview": ["confirm", "objects", "values"],
    "owner_preview": ["command", "confirm", "objects", "values"],
    "bind": ["acceptedAt", "approvalId", "attemptId", "bindId", "endpoint", "item", "payloadDigest", "requestId",
             "responseUrl", "statusUrl"],
    "archive": ["bindId", "blobEtag", "blobKey", "committedAt", "item", "sha256", "sizeBytes"],
    "op": ["committedAt", "requestDigest", "result"],
    "challenge": ["expiresAt", "purpose", "state"],
    "fence": ["approvalId", "outstanding", "since"],
    "activation": ["activationId", "approvedPolicyDigest", "baselineId", "dashboard", "deployment", "effective", "expiresAt", "keyIdFp", "state",
                   "vaultVersion"],
    "freeze": ["baselineAt", "epoch", "freezeAt", "freezeId", "scopeKey", "teamCreatedAt"],
})
out["readRequired"].update({k: sorted(v) for k, v in R53_READ_TYPES.items()})
out["readRequired"]["attempt"] = sorted(set(out["readRequired"]["attempt"]) | {"bindStatus", "providerTerminal"})
out["nullableReads"] = ["activation", "fence", "freeze", "open_challenge", "tag_floor"]           # a 200 with result null means "none"
out["results"] = dict(base["results"], **{
    "record_pilot_scope": ["scopeKey"], "record_render_policy": ["policyDigest"], "accept_key_policy": ["policyDigest"], "freeze_for_baseline": ["freezeId"],
    "activation_challenge": ["challengeId", "expiresAt", "nonce"], "record_activation": ["activationId"],
    "record_archive": ["archived"], "finalize_item": ["state"], "release_fence": ["released"],
    "pending_terminal_work": ["finalize", "terminal"],
    "record_final": ["recorded"], "pending_recovery_work": ["absent", "adopt", "close", "decline", "sweep"],
    "prepare_build": ["state"], "open_build": ["state"], "decline_build": ["state"], "start_final_try": ["tries"], "close_stalled": ["reason"],
    "adopt_proven_request": ["requestId"], "settle_never_arrived": ["releasedNano"],
})
out["nullResults"] = sorted(["stop", "pause_admission", "cancel", "resume", "record_cutover", "quiet_period_start",
                             "resolve_bill_anomaly", "resolve_conflict", "release_lane", "burn_authorization",
                             "record_send_result", "record_unknown", "abort_stale_unsent", "expire_sending",
                             "cancel_freeze", "revoke_activation", "attest_render", "attest_key_policy",
                             "record_provider_terminal"])
out["evidenceSchema"] = {k: {f: t.__name__ for f, t in v.items()} for k, v in L.EVIDENCE_SCHEMA.items()}
out["ownerConfirm"] = {c: {"values": spec["values"]} for c, spec in sorted(L.OWNER_CONFIRM.items())}
codes = {"not_found"}
for n in ast.walk(ast.parse(inspect.getsource(L))):
    if isinstance(n, ast.Call):
        if getattr(n.func, "id", None) == "LedgerRefused" and n.args and isinstance(n.args[0], ast.Constant):
            codes.add(n.args[0].value)
        if isinstance(n.func, ast.Attribute) and n.func.attr == "_must" and len(n.args) == 2:
            codes.add(n.args[1].value)
out["refusals"] = dict(base["refusals"], **{"422": sorted(codes)})
out["markSendingAbortReasons"] = sorted(["approval_inactive", "cutoff_passed", "dispatch_stopped", "fence_not_owned",
                                         "insufficient_capacity", "lane_inflight", "not_ready", "payload_mismatch",
                                         "price_changed", "price_stale", "shot_already_sent", "spec_changed",
                                         "payload_malformed", "payload_unknown_field", "payload_field_type",
                                         "billing_mismatch"])
out["bindStatus"] = ["adoptable", "bound_no_locator", "none", "rejected"]
out["locators"] = {"status": "https://queue.fal.run/<owner>/<app>/requests/<requestId>/status",
                   "response": "https://queue.fal.run/<owner>/<app>/requests/<requestId>",
                   "requestId": L.UUID_RE.pattern, "segment": L.SEGMENT_RE.pattern}
out["archivePath"] = "long-videos/<project>/<approvalId>/shots/<position:03d>/<bindId>.mp4"
out["finalPath"] = "long-videos/<project>/<approvalId>/final.mp4"
out["fenceRelease"] = ("settlement only (release_fence): the fencing approval is complete|cancelled|reconciled AND "
                       "no attempt in created|sending AND every sent attempt has providerTerminal; no override")
out["gates"] = {"G1": "stops", "G2": "freeze_active", "G3": "baseline + current unrevoked unexpired activation",
                "G4": "see fenceRelease: approve(long-video) refused lane_fenced while lvFence is held",
                "G5": "predecessor final and archived", "G6": "price, capacity, cutoff, single send",
                "G7": "fence ownership in create_intent (lane_fenced) and mark_sending (aborted_unsent: fence_not_owned)"}
out["limits"] = dict(base["limits"], challengeSeconds=900, activationExpiryMarginSeconds=3600,
                     activationMaxLifetimeDays=30, evidenceFreshSeconds=120,
                     maxEvidenceStrByField=L.MAX_EVIDENCE_STR_BY_FIELD)             # 5.4.1 (rev 11)
# B4: exact typed shapes for the v3 results and reads (validated by ledger_wire_schema / the client)
out["resultTypes"] = {
    "record_pilot_scope": {"scopeKey": "str"}, "record_render_policy": {"policyDigest": "sha256"}, "accept_key_policy": {"policyDigest": "sha256"}, "freeze_for_baseline": {"freezeId": "str"},
    "activation_challenge": {"challengeId": "str", "nonce": "str", "expiresAt": "iso"},
    "record_activation": {"activationId": "str"}, "record_archive": {"archived": "true"},
    "finalize_item": {"state": "enum:final|unresolved"}, "release_fence": {"released": "bool"},
    "pending_terminal_work": {"terminal": "any", "finalize": "list[str]"},
    "record_final": {"recorded": "true"},
    "pending_recovery_work": {"absent": "list[str]", "adopt": "list[str]", "close": "list[str]", "decline": "list[str]",
                              "sweep": "list[str]"},
    "prepare_build": {"state": "enum:prepared|unconfirmed"}, "open_build": {"state": "enum:unconfirmed"}, "decline_build": {"state": "enum:not_approved|approved|stopped"},
    "start_final_try": {"tries": "int"},
    "close_stalled": {"reason": "enum:shot_failed|price_changed|send_lost|clip_unavailable|cutoff_passed"},
    "adopt_proven_request": {"requestId": "str"}, "settle_never_arrived": {"releasedNano": "int"},
}
out["readTypes"] = {
    "approve_preview": {"confirm": "sha256", "objects": "list[str]", "values": "object"},
    "owner_preview": {"command": "enum:record_cutover|record_pilot_scope|freeze_for_baseline|cancel_freeze|"
                                 "quiet_period_start|activation_challenge|record_activation|resume|"
                                 "record_render_policy|revoke_activation|accept_key_policy",
                      "confirm": "sha256", "objects": "list[str]", "values": "object",
                      "attested": "object"},                       # optional, record_activation only (P11 H1)
    "bind": {"acceptedAt": "iso", "approvalId": "str", "attemptId": "str", "bindId": "sha256", "endpoint": "str",
             "item": "str", "payloadDigest": "sha256", "requestId": "str", "responseUrl": "str?", "statusUrl": "str?"},
    "archive": {"bindId": "sha256", "blobEtag": "str", "blobKey": "str", "committedAt": "iso", "item": "str",
                "sha256": "sha256", "sizeBytes": "int"},
    "op": {"committedAt": "iso", "requestDigest": "sha256", "result": "any"},
    "challenge": {"expiresAt": "iso", "keyIdFp": "sha256", "nonce": "str", "policyDigest": "sha256",
                  "purpose": "enum:activate|reverify|replace", "renderDigest": "sha256", "snapshot": "object",
                  "state": "enum:open|used|superseded|expired"},
    "fence": {"approvalId": "str", "outstanding": "list[str]", "since": "iso"},
    "activation": {"activationId": "str", "baselineId": "iso", "approvedPolicyDigest": "sha256?", "dashboard": "object?", "deployment": "object", "effective": "object",
                   "expiresAt": "iso", "keyIdFp": "sha256", "state": "enum:active|revoked", "vaultVersion": "str"},
    "freeze": {"epoch": "int?", "freezeAt": "iso?", "freezeId": "str?", "scopeKey": "str?",
               "teamCreatedAt": "iso?", "baselineAt": "iso?"},
    **R53_READ_TYPES,
}
# rev 9: read ``account`` with {"view": "summary", "project": <id>, "viewer": <person>}; Api only. Without a body it is unchanged.
out["accountSummary"] = {
    "asOf": "iso", "evidence": "enum:fresh|stale|unavailable", "balanceNano": "str?", "observedAt": "iso?",
    "countedNano": "str", "heldNano": "str", "unmatchedNano": "str", "recentNano": "str", "reserveNano": "str",
    "capacityNano": "str", "quoteId": "str?", "quoteMaxNano": "str?", "quoteShortNano": "str?",
    "baselineNano": "str", "lowestNano": "str", "postedNano": "str", "billedNano": "str?", "baselineSet": "bool",
    "ready": "bool", "planOpen": "bool", "admissionStopped": "bool", "dispatchStopped": "bool", "collectorEpoch": "int",
    "collectorGeneration": "int", "openConflicts": "int", "openBillAnomalies": "int"}
out["attemptV3Types"] = {"bindStatus": "enum:adoptable|bound_no_locator|none|rejected", "providerTerminal": "str?"}
with open("ledger_writer_protocol.json", "w") as f:
    f.write(json.dumps(out, indent=1, sort_keys=True) + "\n")
print("commands", len(out["commands"]), "reads", len(out["reads"]), "refusals", len(out["refusals"]["422"]))
