"""Appends (or replaces) the protocol v3 reference section of LEDGER_WRITER_PROTOCOL.md from
ledger_writer_protocol.json plus a one-line purpose per command/read. Run from backend/."""
import json
import re

d = json.load(open("ledger_writer_protocol.json"))
PURPOSE = {
    "record_pilot_scope": "Owner. Records the pilot scope: fresh team, app-only coverage, exactly three read keys, the approved render policy (§10.0).",
    "freeze_for_baseline": "Owner. Latches both stops and opens a freeze; observations then accumulate (§10.1).",
    "cancel_freeze": "Owner. Abandons the open freeze.",
    "activation_challenge": "Owner. Opens a 15-minute challenge (`activate`, `reverify` or `replace`) for the two attestations (§10.3).",
    "record_activation": "Owner. Activates the render key from both attestations and fresh reconciliation evidence, for the approved key policy in force, which the owner must have accepted (`accept_key_policy`). 5.4: no dashboard values or screenshot; the activation stores the policy's digest, and Resume, every approval and every send refuse (`activation_mismatch`) once another policy is in force.",
    "accept_key_policy": "Owner. 5.4: accepts once, for exactly the approved policy in force, that Fal does not report a key's model or address limits, so they are not checked. Activates nothing. A changed policy needs its own.",
    "record_render_policy": "Owner. Replaces the approved render policy (endpoints and submit permissions only) while idle, stopped and without an active activation.",
    "revoke_activation": "Owner. Ends the current activation; long-video sends stop at once.",
    "attest_render": "Long-video Dispatch identity. Reports the key ID fingerprint, Vault version and deployment it actually loaded.",
    "attest_key_policy": "Collector identity. Reports what Fal's key list says about that key. Rev 5: `effective` carries only what Fal reports (mode, permissions, expiry); model limits and IP allowlist are not reported and not checked (`accept_key_policy`).",
    "record_provider_terminal": "Settle. Records Fal's terminal status for a sent attempt from a matching `reqterm` evidence row (B1). The status word must follow the numeric code.",
    "finalize_item": "Settle. FINAL when provider-terminal is 2xx and billing evidence posted a charge; otherwise UNRESOLVED (chain stops).",
    "pending_terminal_work": "Settle. Read-only discovery: sent attempts that have matching terminal evidence, and items ready to finalize. Durable rows only.",
    "release_fence": "Settle. Releases the long-video fence only when the approval is closed, nothing is created/sending, and every sent attempt is provider-terminal. No override.",
    "record_archive": "Adopter (`Ledger.AdoptLong`), its only write. Records the write-once archive receipt for a bound shot at the one allowed path, after re-hashing the stored bytes (B2).",
    "record_final": "Adopter. 5.3: records the write-once receipt of a complete plan's finished video at its one allowed path. Moves no money.",
    "start_final_try": "Adopter. 5.3: records a joining attempt and when the next is due, before it starts, so a failing plan never hides another.",
    "prepare_build": "Api. 5.3: registers one exact quote before Build is offered. Holds nothing. Closes the same owner's earlier registered quote for good, by the `decline_build` tombstone, unless its Build was sent. `max_charge_nano` (rev 9): the maximum shown for it, kept for the account summary only.",
    "open_build": "Api. 5.3: marks the registered Build as sent, before its approval is asked for. Holds nothing. No other plan can be prepared, opened or approved until it is decided. `approve` needs this record for the exact project, quote digest and expiry.",
    "decline_build": "Api, or Settle once the quote has expired. 5.3: decides that a Build was not approved, by a permanent tombstone under the account ETag; answers `approved` if the approval is there.",
    "pending_recovery_work": "Settle. 5.3, read-only discovery: undecided Builds whose quote expired (`decline`), proven lost replies (`adopt`), sends proven never received (`absent`), plans that can send nothing more (`close`), unsent holds of closed plans (`sweep`).",
    "close_stalled": "Settle. 5.3: closes (cancels) a plan that can no longer send or complete, with the reason. Releases nothing itself.",
    "adopt_proven_request": "Settle. 5.3: gives a lost-reply attempt the one request ID its terminal record and private tag both prove. Sends nothing.",
    "settle_never_arrived": "Settle. 5.3, owner decision D1: closes a lost send that complete provider records, at least 24 hours past it, prove was never received. Releases its hold; never re-sends. Late evidence posts the maximum and sets both Stops.",
}
READ_PURPOSE = {
    "approve_preview": "Api. Exactly what `approve` will ask the owner to confirm: objects, values and the confirm hash. Commits nothing.",
    "owner_preview": "Api. For one owner setup command and its own arguments (without operation_id): exactly what the command will ask the owner to confirm, built by the same code the command uses. Commits nothing.",
    "bind": "The writer's bind receipt for an item: request ID and Fal's canonical status/response URLs.",
    "archive": "The archive receipt for an item.",
    "final": "5.3: the receipt of a plan's finished video.",
    "pending_finals": "5.3: complete plans closed in the last 14 days without a final receipt.",
    "builds": "5.3: one project's long-video plans, newest first. The API proves the project owner first.",
    "tag_floor": "5.3: how far back the collector must read tags for the plan that holds the fence, or null.",
    "build": "5.3: one plan's progress, holds and charges. Advisory, never a receipt.",
    "open_challenge": "5.3: the activation check open for attestation, or null. It grants nothing and carries no nonce.",
    "key_policy": "5.4: the approved key policy in force, when the owner accepted it (null: not yet), and `format54At`, the time of the owner's first acceptance, which also confirms that going back is only to the 5.4 fallback set (null: not yet; until then nothing a release before 5.4 cannot read is written). `readKeysEndAt`: when the first read key ends, as Fal said at the last key check; for a warning only.",
    "op": "An owner command's receipt by operation ID (read-back after an unknown outcome).",
    "challenge": "An activation challenge's state; attesters also get the nonce.",
    "fence": "The long-video fence, or null.",
    "activation": "The current activation, or null.",
    "freeze": "The collector's window context: the open freeze, the team creation time and the baseline time; null before a freeze or baseline.",
}
lines = ["## 10. Protocol v3 reference (generated)", "",
         "Generated by `tools/build_protocol_doc_v3.py` from `ledger_writer_protocol.json`. The unified contract "
         "(`R184-PROTOCOL-V3-CONTRACT.md`, rev 4 plus the 12-18 adopter change) governs behaviour; this section "
         "names every v3 command and read so no route is unspecified.", ""]
for name in sorted(PURPOSE):
    c = d["commands"][name]
    args = ", ".join([f"`{k}`: {v}" for k, v in c["required"].items()] +
                     [f"`{k}`?: {v}" for k, v in c["optional"].items()]) or "none"
    res = d["resultTypes"].get(name) or d["results"].get(name)
    lines += [f"### `{name}`", "", PURPOSE[name], "",
              f"- Roles: {', '.join(c['roles'])}. Owner: {'yes' if c['owner'] else 'no'}.",
              f"- Arguments: {args}.", f"- Result: `{json.dumps(res)}`.", ""]
for kind in sorted(READ_PURPOSE):
    r = d["reads"][kind]
    lines += [f"### read `{kind}`", "", READ_PURPOSE[kind], "",
              f"- Roles: {', '.join(r['roles'])}.",
              f"- Fields: `{json.dumps(d['readTypes'].get(kind, r.get('fields')))}`.",
              f"- Nullable: {'yes' if kind in d['nullableReads'] else 'no'}.", ""]
lines += ["### read `account`, view `summary`", "",
          "Api only (rev 9). Body `{\"view\": \"summary\", \"project\": <id>, \"viewer\": <the verified signed-in person>}`, refused (`owner_required`) unless the viewer is an owner of the ledger; an empty body still returns the earlier "
          "exact shape. One account snapshot (checked again by ETag before it is returned) and the same capacity function "
          "as `approve`: `countedNano` (the lower of Fal's last two balance readings; a single one, as after a collector restart, counts for no more than `lowestNano`) less `heldNano`, `unmatchedNano`, "
          "`recentNano` and `reserveNano`. Writes nothing. `baselineNano`, `lowestNano`, `postedNano` (finished shots at "
          "their full maximum) and `billedNano` are history and limit nothing. `capacityNano` can be negative. "
          "`quote*` describe the registered quote of that project only.", "",
          f"- Fields: `{json.dumps(d['accountSummary'])}`.", ""]
text = open("LEDGER_WRITER_PROTOCOL.md").read()
text = re.split(r"\n## 10\. Protocol v3 reference \(generated\)\n", text)[0].rstrip("\n")
open("LEDGER_WRITER_PROTOCOL.md", "w").write(text + "\n\n" + "\n".join(lines))
print("ok", len(PURPOSE), len(READ_PURPOSE))
