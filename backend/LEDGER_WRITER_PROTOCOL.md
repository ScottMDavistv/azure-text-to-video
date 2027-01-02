# Ledger writer protocol

Protocol version: 3

**Changes from v2** (v2 was frozen at 1b3ae49 as the offline client contract and never deployed; v3 is not frozen yet, and freeze-and-drain will add to it before it is):
- 12-18 single-pass build: the unified v3 contract (rev 4, APPROVED) is implemented: receipts by operation ID, the long-video fence, bind and archive receipts, terminal evidence (B1), activation by two attestations, typed result shapes (B4). §10 below lists every v3 command and read. Additions beyond rev 4, for review: the adopter (§12, owner decision), Settle commands `finalize_item`, `release_fence` and the read-only `pending_terminal_work`; the `freeze` read carries `teamCreatedAt` and `baselineAt`; `recon` rows carry the request and billed IDs and the writer decides what is unmatched; `reqterm` keys are `t-<request_id>`.
- Step 3j (2026-12-18): new read `pending_items {lane, after?}` for the lane's own Dispatch role. It returns the lane's admitted, unsent items whose approval is active, in key order, one page at a time (`limits.pendingPage`). The lane worker's work list comes from this read; the payload table is looked up by item key only, so stale payload rows can no longer hide a pending shot.
- `approve` is now refused with `cutoff_passed` when its `cutoff` is not in the future, so an approval can never commit after its cutoff (payload cleanup relies on this).
- `GET /healthz` reports `"protocol": 3`.

**Changes from v1** (v1 was tagged `r184-protocol-v1`, caa44b0, and never deployed):
- Steps 3h4–3h6 (2026-12-17): new commands `collector_claim_status` and `collector_claim {expected}` issue the collector's claim from a durable writer counter, as a compare-and-increment. `collector_start` and `publish_evidence` require a `claim` argument, which must be the **active** writer-issued claim. Both can be refused with `claim_superseded`. This is how collector ownership is enforced inside the writer's own transactions (see §4).
- Every other command, read and result is unchanged.
- The `/v1/...` route prefix is the URL path, not the protocol version, and it is unchanged.

v2 was first defined in step 3h4, where the collector made up the claim numbers. Step 3h5 revised it to writer-issued claims, and step 3h6 made issuing a claim conditional (compare-and-increment). None of these versions was frozen or deployed.

The machine-readable half of this contract is `ledger_writer_protocol.json`. It covers:
- per-command roles, owner flag, argument types and execution-ID requirement;
- result keys;
- read roles and fields;
- limits;
- the collector evidence schema;
- the exact owner-confirmation inputs per owner command.

Tests fail if the code and that file disagree.

This document is the one client contract for the R184 ledger writer (`ledger_writer_service.py`). It **supersedes design v6 §6.2–6.4** wherever the two differ. In particular, command IDs exist only where listed here, and refusal statuses are the ones below. `GET /healthz` returns `{"ok": true, "protocol": 3, "inventory": "<sha256>"}`, and a client must refuse to run against any other protocol version.

## 1. Transport, identity and addressing

- Internal ingress only. Every route except `/healthz` is `POST` with a JSON object body of at most 256 KiB. Duplicate keys are refused anywhere, and there are no extra fields: each field must match its schema exactly.
- **Required headers on every `/v1` call:**
  - `Authorization: Bearer <Entra v2 app-only token>`:
    - requested for the resource `api://<writer app id>`, which puts the bare app id GUID in `aud`;
    - `iss` is `https://login.microsoftonline.com/<tenant>/v2.0`;
    - exactly one `Ledger.*` role, no `scp`;
    - the caller's `oid` must be pinned for that role.
  - `X-Ledger-Account: <account fingerprint>` and `X-Ledger-Environment: <environment>`. These must equal this writer's inventory entry.
- **Additional headers on owner commands:**
  - `X-Ledger-Owner-Token`: the Admin's delegated v2 token for the same audience. Scope `Ledger.Owner`, `azp` the pinned Studio client, a `uti` claim, `iat` less than 10 minutes ago (Entra back-dates `iat` by about 5 minutes, 12-22), single use.
  - `X-Ledger-Confirm`: `sha256(canonical {a: account, c: command, e: environment, o: sorted object ids, v: values})` as lowercase hex (`fal_capacity_ledger.confirm_hash`).
- One writer exists per inventory entry: one account, one environment, one audience, one managed identity, one table. A real billing account appears once in the inventory; rehearsal entries are `synthetic-` accounts. All writers report the same inventory digest on `/healthz`.
- Every response carries `Cache-Control: no-store`. No response echoes a token, payload, prompt or exception text.

## 2. Responses

| Status | Body | Meaning | Client action |
|---|---|---|---|
| 200 | `{"result": ...}` | Committed (a command) or read | Use the result. For a mutation, this is the only receipt. |
| 400 | `{"code":"bad_request"}` | Malformed request; nothing read or written | Fix the client. |
| 401 | `{"code":"unauthenticated"}` | Token missing, invalid, expired, or for another audience | Get a new token. |
| 403 | `{"code":"forbidden"}` | Wrong role, unpinned caller, or wrong owner client or scope | Configuration error. |
| 404 | `{"code":"unknown_command"/"unknown_read"}` | Unknown route | Configuration error. |
| 409 | `{"code":"concurrent_update","retry":true}` | ETag conflict; nothing committed | Retry the same request. |
| 413 | `{"code":"too_large"}` | Body over the limit | Fix the client. |
| 421 | `{"code":"wrong_ledger"}` | Request addressed to another account or environment | Configuration error. |
| 422 | `{"code":"<refusal>"}` | The ledger refused; nothing committed **by this request** | See the per-command table. Never read it as "my earlier request committed". |
| 500 | `{"code":"internal"}` | Unexpected | **Unknown outcome** for a mutation. |
| 503 | `{"code":"outcome_unknown"}` | The write may or may not have committed | **Unknown outcome**: follow the command's read-back rule. |
| 503 | `{"code":"storage_unavailable"}` | A read failed before any write was attempted | Retry the same request. |
| 503 | `{"code":"identity_unavailable"}` | Signing keys unavailable; nothing decided | Retry later. |
| anything else | e.g. a gateway 502/504, an HTML error page, an unrecognised body | Not from the writer's contract | **Unknown outcome** for a mutation. Never treated as permission to retry; follow the read-back rule. For a read, retry. |

**Unknown outcome.** Any of these makes a mutation's outcome unknown:
- a transport timeout;
- a dropped connection;
- a malformed or truncated 200;
- a 500;
- 503 `outcome_unknown`;
- any status or body not in this table, including a gateway 502 or 504.

An unknown outcome is resolved **only** by the command's read-back rule below. A later refusal such as 422 `attempt_not_sending` shows that the state has changed. It does not show which request changed it.

## 3. Worker rules (step 3)

- **Never auto-retry `mark_sending` after an unknown outcome.** Go straight to `read recovery`. If an authorization arrives late, discard it and never send. A state-only replay of `mark_sending` exists only once the original command row (`cmd:<command_id>`) has committed; resending the same `command_id` then returns state, never a second nonce.
- **The send deadline runs from the first `mark_sending` request.** A worker takes `AUTH_TTL_SECONDS` (20 s) from the moment it sends the first `mark_sending` request, not from when the reply arrives. It is never restarted by an HTTP retry, and an authorization used after it is never sent.
- **Exactly one POST per authorization.** The worker sends the exact authorized bytes to the authorized endpoint, with `X-Fal-No-Retry: 1` and the issued `X-Fal-Tags`, once, and then reports with `record_send_result`, `record_unknown` or `burn_authorization`.
- **The work list comes from the ledger (v3).** The worker pages `read pending_items` up to its per-run cap and reads each shot's bytes from the payload table **by key only**. It never scans the payload table.
- **Recovery advice is advisory.** The recovery view tells the worker what the writer *should* accept now. The command's own 200 is the only receipt.
- **Stop.** Only a 200 means Stop committed. Anything else means Stop is **unconfirmed**. The client retries `stop` (safe at any time) and confirms with `read account` (`dispatchStopped: true` and a `stopVersion` higher than before). An authorization that committed before Stop follows the existing rule: the send may happen once inside its TTL, and nothing is authorized after Stop commits.

## 4. Commands

Each entry gives:
- **roles**: which callers may use the command;
- **owner**: whether the owner headers are required;
- **args**: the exact field set;
- **result**: what a 200 returns;
- **refusals**: the 422 codes the command can return, beyond the common ones. Every command can also refuse with:
  - `role_denied` for the wrong role;
  - `*_missing` for an unknown object;
  - `lane_not_held` for an expired or other lease;
  - `attempt_owner_mismatch` when the caller is not the creating execution, or the lease epoch differs;
  - and, for owner commands, `owner_required`, `owner_token_stale`, `confirm_mismatch` or `owner_token_used`;
- **unknown outcome**: what to do when the result never arrives.

Types:
- `str`: 1–200 characters.
- `nano`: an integer from 0 to 2^63−1.
- `lane`: `one-clip` or `long-video`.
- `execution_id`: the ID returned by `acquire_lane_lock`, 1–64 characters.

### `stop`
- roles: Api. owner: no. args: `{}`.
- result: `null`. Latches admission and dispatch, and bumps `stopVersion`. The writer makes up to **5 attempts in total** on ETag conflicts before returning 409.
- unknown outcome: retry `stop`, then confirm with `read account`.
- Runs in its own reserved worker slots (2), separate from pause, cancel and ordinary requests.

### `pause_admission`
- roles: Api. owner: no. args: `{}`.
- result: `null`. Latches admission only. Up to 5 attempts in total on conflicts.
- unknown outcome: retry, then confirm with `read account` (`admissionStopped`).

### `cancel`
- roles: Api. owner: no. args: `{approval_id: str}`.
- result: `null`.
- unknown outcome: retry (cancel is safety-increasing), then confirm with `read approval`.

### `resume`
- roles: Api. owner: **yes** (values `{stopVersion}`). args: `{}`.
- refusals: `conflict_unresolved`, `bill_anomaly_unresolved`.
- unknown outcome: do not retry; the owner token is spent. Read `account`: committed if and only if `dispatchStopped` and `admissionStopped` are false with the `stopVersion` the Admin confirmed. Otherwise get a fresh confirmation.

### `record_cutover`
- roles: Api. owner: **yes**. args: `{legacy_exposure_nano: nano, inventory_digest: str, inventory_complete: bool}`.
- refusals: `cutover_recorded`, `legacy_exposure_unknown`.
- unknown outcome: read `account`. Committed if and only if **both** of these hold:
  - `cutover.inventoryDigest` equals the digest sent;
  - `cutover.legacyExposureNano` (a decimal string) equals `str(legacy_exposure_nano)` exactly.

  If `cutover` is null, get a fresh confirmation. If a cutover exists but either field differs, it is **not** a receipt. It is an existing cutover that the owner must reconcile, and the client never retries over it.

### `quiet_period_start`
- roles: Api. owner: **yes**. args: `{}`.
- refusals: `baseline_already_set`, `cutover_missing`, `work_open`, `balance_not_corroborated`, `not_quiet`.
- unknown outcome: read `account` (`baselineSet`).

### `resolve_bill_anomaly`
- roles: Api. owner: **yes**. args: `{row_key: str, amount_nano: nano}`.
- refusals: `anomaly_resolved`, `invalid_amount`.
- unknown outcome: read `anomaly` `{key: row_key}`. Committed if and only if `resolved: true` and `amountNano` equals the amount sent.

### `resolve_conflict`
- roles: Api. owner: **yes**. args: `{item_key: str}`.
- refusals: `conflict_not_closable`.
- unknown outcome: read `item`. Committed if and only if `resolvedVersion` equals the `conflictVersion` the Admin confirmed.

### `approve`
- roles: Api. owner: **yes** (values: lane, project, cutoff, maxChargeNano, shots, freshRender).
- args: `{approval_id: str, lane: lane, project: str, cutoff: str, shots: [ {logicalShotId: str, digest: str, shape: str} ×1..40 ], fresh_render?: [str]}`.
- result: `{approvalId, maxChargeNano}`.
- refusals: `invalid_request`, `cutoff_passed` (v3: the cutoff is not in the future), `shape_not_allowed`, `price_unavailable`, `price_invalid`, `not_ready`, `admission_stopped`, `approval_exists`, `insufficient_capacity`.
- Before `approve`, the Studio API writes every shot's exact request bytes to the payload table, create-only (`ledger_payload_rows.stage_and_approve`); each shot's `digest` is the sha256 of those bytes.
- unknown outcome: read `approval`. If it exists, the approval committed; a retry would return `approval_exists`.

### `reconcile_job`
- roles: Api. owner: **yes**. args: `{approval_id: str, amounts: {str: nano} (at most 1000 entries)}`.
- result: `{postedNano, exposureNano}`, or `{state: "reconciled"}` if the job was already reconciled.
- refusals: `job_still_running`.
- unknown outcome: read `approval` (`state: reconciled`).

### `acquire_lane_lock`
- roles: the lane's Dispatch role. owner: no. args: `{lane: lane}`.
- result: `{executionId, epoch}`.
- refusals: `lane_busy`, `lane_inflight`.
- unknown outcome: **not replayable**. If the first call committed, a retry gets `lane_busy` until that lease ends (10 minutes). Do not assume a new execution ID was issued. Wait and retry.

### `release_lane`
- roles: Dispatch. owner: no. args: `{lane: lane, execution_id}`.
- refusals: `lane_inflight`.
- unknown outcome: retry. `lane_not_held` after an unknown outcome means the lease is no longer this execution's, whether released or expired. Treat the lane as released by this worker.

### `create_intent`
- roles: Dispatch. owner: no. args: `{item_key: str, execution_id}`.
- result: `{attempt, sendCommandId, tag}`.
- refusals: `stopped`, `item_not_admitted`, `cutoff_passed`, `attempt_open`, `shot_already_sent`, `insufficient_capacity`, `price_unavailable`.
- unknown outcome: **not replayable**. Call `read recovery` for the item and follow `action`. The new attempt's `sendCommandId` and `tag` are not recoverable; that attempt is abandoned and a fresh intent is created.

### `mark_sending`
- roles: Dispatch. owner: no. args: `{attempt_key: str, command_id: str (the issued sendCommandId), payload_b64: base64 of the exact request bytes, execution_id}`.
- result: the attempt state. Only the committing call returns `authorization: {attempt, executionId, nonce, ttlSeconds, endpoint, payloadDigest}`. A send that the ledger's own rules decline is a committed 200 with `state: aborted_unsent`, a `reason` and no authorization. The reasons are `dispatch_stopped`, `approval_inactive`, `cutoff_passed`, `lane_inflight`, `shot_already_sent`, `payload_mismatch`, a billing-spec reason, `not_ready`, `price_stale`, `price_changed` and `insufficient_capacity`.
- refusals (422): `attempt_not_created`, `command_not_issued`, `command_owner_mismatch`, `command_payload_mismatch`, `payload_bytes_required`.
- unknown outcome: **do not retry.** Go to `read recovery` and follow `action` (`abandon_attempt`: created → aborted_unsent, sending → burned). Any authorization that arrives late is discarded unsent.

### `abandon_attempt`
- roles: Dispatch (the creating execution, holding its lane at the same epoch). owner: no. args: `{attempt_key: str, execution_id}`.
- result: `{state}`: `aborted_unsent`, `burned`, or the current state if the attempt is already settled.
- unknown outcome: retry (idempotent; returns the settled state).

### `burn_authorization`
- roles: Dispatch (the creating execution). owner: no. args: `{attempt_key: str, execution_id}`.
- refusals: `attempt_not_sending`.
- unknown outcome: `read attempt` (own execution). `state: burned` means done. A refusal on retry is not a receipt.

### `record_send_result`
- roles: Dispatch (the creating execution). owner: no. args: `{attempt_key: str, request_id: str, execution_id}`.
- refusals: `attempt_not_sending`.
- unknown outcome: `read attempt` (own execution). **Report recorded** if and only if `state: submitted` and `requestId` equals the provider request ID. Recorded is not the same as bound.
- request bound: `read item`. **Bound** if and only if the ID is in `requests` and not in `rejectedRequests`. An ID already bound to another item is recorded but rejected, and in the same transaction the item gets `conflict: true` and a new `conflictVersion`, which latches both stops. The worker reports this. It never resends, and the owner resolves the conflict.

### `record_unknown`
- roles: Dispatch (the creating execution). owner: no. args: `{attempt_key: str, execution_id}`.
- refusals: `attempt_not_sending`.
- unknown outcome: `read attempt`. Done only if `state: unknown`.

### `abort_stale_unsent`
- roles: Dispatch (a **newer** execution holding the lane). owner: no. args: `{attempt_key: str, execution_id}`. Only for `created` (unsent) attempts. A `sending` attempt whose lease ended blocks the lane (`lane_inflight`) until Settle's `expire_sending`.
- refusals: `attempt_not_created`, `own_attempt`, `original_lease_current`.
- unknown outcome: `read recovery`. Done only if `attemptState` is `aborted_unsent` (`action: none`).

### `expire_sending`
- roles: Settle. owner: no. args: `{attempt_key: str}`.
- refusals: `attempt_not_sending`, `lane_still_held`.
- unknown outcome: `read attempt` (Settle). Done only if `state: unknown`.

### `release_credited_holds`
- roles: Settle. owner: no. args: `{request_id: str}`.
- result: `{released, remaining}`.
- unknown outcome: retry (idempotent; exact-key releases). The settlement tick's report (`repliedReleasedNano`, `replyLost`, `complete`, `remaining`) is progress, not a receipt.

### `pending_expiry_work`
- roles: Settle. owner: no. args: `{}`.
- result: `[attempt_key]`: every attempt still in `sending` whose sender no longer holds a live lease on its lane. These are exactly the attempts `expire_sending` will accept. The list is built from durable ledger rows alone, so a restarted settlement client needs no saved key.
- unknown outcome: retry (read-only).
- The scheduled settlement tick (`ledger_settlement.settlement_tick`) calls this first on every start and every tick, then `expire_sending` for each attempt, then the release work. In the tick's report, `expired` is a committed 200. `settled` means 422 `attempt_not_sending`: the attempt has left `sending`, but that refusal is not a receipt, and the next discovery pass shows whether the attempt is still pending. `lane_still_held` is re-checked on the next tick. A 409 or 503 `outcome_unknown` / `storage_unavailable` is retried (`expire_sending` only ever moves `sending` to `unknown`), and anything else halts the tick.

### `pending_release_work`
- roles: Settle. owner: no. args: `{}`.
- result: `[request_id]`.
- unknown outcome: retry (read-only effect).

### `sweep`
- roles: Settle. owner: no. args: `{item_key: str}`.
- result: `{releasedNano}`.
- refusals: `not_sweepable`.
- unknown outcome: `read item`. Done only if `state: released`.

### `collector_claim_status`
- roles: Collect. owner: no. args: `{}`.
- result: `{claim}`, the active claim, or 0 if none was ever issued: a non-negative integer within the wire range (`maxNano`). Read-only.
- unknown outcome: safe to call again.

### `collector_claim`
- roles: Collect. owner: no. args: `{expected: nano}`.
- result: `{claim}`, equal to `expected + 1`.
- **Compare-and-increment.** The writer issues `expected + 1` from the account's durable counter (`collectorClaim`, stored as a decimal string) **only if** the active claim still equals `expected`. Otherwise it refuses with `claim_changed` and changes nothing. A committed claim is the **only active claim**, and **this commit is the collector takeover**: from then on, every other claim is refused by `collector_start` and `publish_evidence`.
- **Required client sequence** (the runner, `ledger_collector.take_claim`):
  1. Take the claim on the collector's own state row (ETag-guarded, one owner at a time).
  2. `collector_claim_status`.
  3. Prove ownership of the state row again with an ETag write; this is the final check.
  4. `collector_claim {expected: <the status just read>}`.
- A request still in transit from a replaced run carries an older `expected`, so it is refused once any newer claim has been issued.
- If such a request lands first, it wins only a claim its run cannot use: that run has lost the state row, and its next ownership write fails before it can roll or publish. The current owner gets a definitive `claim_changed`, repeats steps 2–4 (at most 3 times), and its claim supersedes the stale one.
- **Receipt rule (step 3h7):** a 200 is a receipt only if its `claim` equals the request's `expected + 1` exactly. Any other well-formed 200 is an **unknown** outcome (`receipt_mismatch`): the client halts, does not refresh its expectation, and does not roll or publish.
- `409 concurrent_update` (the writer's own conflict retries ran out) committed nothing, so it is definitive. The client may repeat steps 2–4, within the same bound of 3 tries.
- refusals: `claim_changed`, `invalid_request` (`expected` not a non-negative integer).
- unknown outcome: **not replayable, and never retried blindly**. The runner halts. The next run reads the status again and claims again. A claim that was issued but never used is simply superseded.

### `collector_start`
- roles: Collect. owner: no. args: `{claim: nano}`.
- `claim` must equal the active claim, exactly, checked in the same transaction that would roll the epoch. Anything else is refused with `claim_superseded`: an older claim, or a number the writer never issued. A claim that is not a positive integer is `invalid_request`.
- result: `{epoch}`.
- refusals: `claim_superseded`, `invalid_request`.
- unknown outcome: **not replayable**. The lost reply may have started a new epoch. The runner's rule, which every v2 client must follow:
  - The run halts with its state row still marked in flight. It records that a roll was in progress before sending `collector_start`.
  - The next run treats that as abandoned work. It takes a **fresh** claim (`collector_claim_status`, an ownership write, then `collector_claim`) and rolls again with that claim.
  - The client never retries `collector_start` with the old claim.
  - A stale epoch is refused (`epoch_stale`), so no evidence is skipped or applied twice.

### `publish_evidence`
- roles: Collect. owner: no. args: `{epoch: nano, rows: [object ×1..MAX_EVIDENCE_ROWS], claim: nano}`. Each row is validated by the ledger against `EVIDENCE_SCHEMA`.
- The claim is checked **first**, before the epoch, with the same rule as `collector_start`: it must be the active claim. A publish never changes the claim.
- A **committed fault receipt** (200 with non-empty `faults`) is different from a **refused request** (422). A fault receipt commits the latched stops and the audit, but no rows. A refusal (`claim_superseded`, `epoch_stale`, `evidence_batch_size`, `evidence_invalid`) commits nothing at all.
- result: `{recorded, faults}`. If `faults` is non-empty, **the whole batch was rejected**: `recorded` is 0 and no row in the batch was published, not only the listed ones. In the same transaction, admission and dispatch latch (a safety event). The collector must not advance its generation or cursor past that batch. It reports the fault, and the batch stays unpublished until the owner resolves it.
- text length (rev 11, 5.4.1): a text field holds at most `limits.maxEvidenceStr` characters, except the fields named in `limits.maxEvidenceStrByField`: `recon.requestIds` and `recon.billedIds` (32,000: 800 request IDs) and `obs.prices` (16,000). A row over its bound refuses the whole batch with `evidence_invalid`. Only the writer checks this; the rows and the client are unchanged.
- refusals: `claim_superseded`, `invalid_request`, `epoch_stale`, `evidence_batch_size`, `evidence_invalid`.
- unknown outcome: retry the same batch (evidence keys are create-only, and an exact replay is skipped). Before each retry, prove again that the run still owns its claim. Never skip a generation.

## 5. Reads

Wire types follow `ledger_writer_protocol.json` → `wireTypes`:
- Nano amounts are decimal strings.
- `requests` and `rejectedRequests` are **JSON-encoded string arrays**: decode them before use.
- Versions and counts are integers.
- A field that the row does not have yet is absent (for example `rejectedRequests` before any send result, or `resolvedVersion` before any conflict resolution).
- `cutover` is null until it is recorded.

Reads are role-scoped before any lookup. A row the caller may not see answers exactly like a missing row (422 `not_found`).

### read `account`
- roles: Api, Settle. body: `{}`.
- result: `{capacityNano, baselineSet, ready, postedNano, exposureNano, unmatchedNano, reserveNano, admissionStopped, dispatchStopped, stopVersion, collectorEpoch, cutover: {inventoryDigest, legacyExposureNano} | null, openBillAnomalies, openConflicts}`.

### read `anomaly`
- roles: Api, Settle. body: `{key: row_key}`.
- result: `{RowKey, resolved, amountNano}`.

### read `approval`
- roles: Api, Settle, and the approval lane's Dispatch role. body: `{key: str}`.
- result: `{RowKey, lane, project, cutoff, state, maxChargeNano}`.

### read `item`
- roles: Api, Settle, and the item lane's Dispatch role. body: `{key: str}`.
- result: `{RowKey, approval, lane, logicalShotId, shape, endpoint, state, sent, maxChargeNano, holdNano, appliedDebitNano, requests, rejectedRequests, conflict, conflictVersion, resolvedVersion}`. A field the row does not have yet is absent.

### read `attempt`
- roles: Api and Settle send `{key}`. Dispatch sends `{key, execution_id}`, and only for its own oid, execution and lane.
- result: `{RowKey, item, lane, state, createdAt, sendingAt, requestId, reason}`. Never a nonce, command ID or tag.

### read `recovery`
- roles: Api and Settle send `{item_key}`. The item lane's Dispatch role sends `{item_key, execution_id}`.
- result: `{item, itemState, sent, attempts, activeAttempt, attemptState, ownExecution, holdsLane, action, advisory: true}`. Never a nonce, command ID, tag or execution ID.

`action` is advisory:

| Active attempt | Caller | action |
|---|---|---|
| none, or aborted_unsent | any | `none` |
| created or sending | the creating execution, still holding its lane at the same epoch | `abandon_attempt` |
| created | the creating execution, lease ended | `reacquire_lane` (then read again as the new execution) |
| sending | the creating execution, lease ended | `settlement`. The lane stays `lane_inflight` until the settlement tick discovers the attempt (`pending_expiry_work`) and expires it to `unknown`. The hold stays, and there is never a resend. |
| created | a newer execution holding the lane | `abort_stale_unsent` |
| created | anyone else | `wait` |
| sending (another execution), submitted, unknown, burned | — | `settlement` (never a resend) |

### read `pending_items`
- roles: the lane's own Dispatch role only. Any other lane is refused (403) before any lookup.
- body: `{lane}` for the first page, then `{lane, after}` with the previous page's `next`.
- result: `{items: [item key], next: item key | null}`. Items are the lane's `admitted`, unsent items whose approval is `active`, in strictly increasing key order, all after `after`, at most `limits.pendingPage`. `next` is the last item when more remain, else null.
- The client refuses a page that breaks any of these rules; the worker then stops its work list for that run (never guesses).

## 6. Deployment gate (step 4)

A matching inventory digest proves only that the writers hold the same document. Before any writer serves traffic, the deployment check must verify each endpoint's `/healthz` and configuration against the expected digest and against its intended entry:
- account and environment;
- audience;
- managed identity, with actual credential isolation: no other identity has data rights on that table;
- table.

The check must refuse a real billing account in a rehearsal environment.

## 7. Stop latency objective

This is an objective, measured offline, not a guarantee.
- **Slots:** Stop runs in 2 reserved slots that pause, cancel and ordinary requests cannot occupy.
- **Signing keys:** a cached key is served without a lock. A cold or expired key set waits at most 3 s for the refresh lock, and the fetch has a 5 s deadline; past either, the writer fails closed with 503.
- **Storage:** each call is bounded at 2 s connect / 3 s read, with no SDK retries. Stop makes one read and one transaction.
- **Conflicts:** the writer makes up to 5 attempts in total on ETag conflicts, then returns 409.
- **Measured offline:** Stop committed in under 3 s with every other pool full and two competing commits ahead of it. Stop also committed in about 1 s when its own token needed a 1 s key refresh that Stop paid itself; barriers proved the control and general pools were full first.
- **Live measurement:** the step 5 rehearsal measures the live figure.
- **Not a bound:** socket timeouts do not bound the whole credential, storage and contention path end to end. The client rule in §3 decides: no 200 means Stop is unconfirmed, so retry and confirm.

## 10. Protocol v3 reference (generated)

Generated by `tools/build_protocol_doc_v3.py` from `ledger_writer_protocol.json`. The unified contract (`R184-PROTOCOL-V3-CONTRACT.md`, rev 4 plus the 12-18 adopter change) governs behaviour; this section names every v3 command and read so no route is unspecified.

### `accept_key_policy`

Owner. 5.4: accepts once, for exactly the approved policy in force, that Fal does not report a key's model or address limits, so they are not checked. Activates nothing. A changed policy needs its own.

- Roles: Ledger.Api. Owner: yes.
- Arguments: `operation_id`: str.
- Result: `{"policyDigest": "sha256"}`.

### `activation_challenge`

Owner. Opens a 15-minute challenge (`activate`, `reverify` or `replace`) for the two attestations (§10.3).

- Roles: Ledger.Api. Owner: yes.
- Arguments: `operation_id`: str, `purpose`: str.
- Result: `{"challengeId": "str", "expiresAt": "iso", "nonce": "str"}`.

### `adopt_proven_request`

Settle. 5.3: gives a lost-reply attempt the one request ID its terminal record and private tag both prove. Sends nothing.

- Roles: Ledger.Settle. Owner: no.
- Arguments: `attempt_key`: str.
- Result: `{"requestId": "str"}`.

### `attest_key_policy`

Collector identity. Reports what Fal's key list says about that key. Rev 5: `effective` carries only what Fal reports (mode, permissions, expiry); model limits and IP allowlist are not reported and not checked (`accept_key_policy`).

- Roles: Ledger.Collect. Owner: no.
- Arguments: `challenge_id`: str, `found`: bool, `key_list_digest`: sha256, `nonce`: str, `obs_gen`: int, `effective`?: object, `key_ends`?: object, `key_id_fp`?: sha256, `team_fp`?: str.
- Result: `null`.

### `attest_render`

Long-video Dispatch identity. Reports the key ID fingerprint, Vault version and deployment it actually loaded.

- Roles: Ledger.DispatchLong. Owner: no.
- Arguments: `challenge_id`: str, `deployment`: object, `key_id_fp`: sha256, `nonce`: str, `vault_version`: str.
- Result: `null`.

### `cancel_freeze`

Owner. Abandons the open freeze.

- Roles: Ledger.Api. Owner: yes.
- Arguments: `freeze_id`: str, `operation_id`: str.
- Result: `null`.

### `close_stalled`

Settle. 5.3: closes (cancels) a plan that can no longer send or complete, with the reason. Releases nothing itself.

- Roles: Ledger.Settle. Owner: no.
- Arguments: `approval_id`: str.
- Result: `{"reason": "enum:shot_failed|price_changed|send_lost|clip_unavailable|cutoff_passed"}`.

### `decline_build`

Api, or Settle once the quote has expired. 5.3: decides that a Build was not approved, by a permanent tombstone under the account ETag; answers `approved` if the approval is there. 5.5: also the one way to free a saved clip that a plan holds
(`ledger_studio.close_if_never_approved`); never `cancel`, which stops approved work too.

- Roles: Ledger.Api, Ledger.Settle. Owner: no.
- Arguments: `approval_id`: str.
- Result: `{"state": "enum:not_approved|approved|stopped"}`.

### `finalize_item`

Settle. FINAL when provider-terminal is 2xx and billing evidence posted a charge; otherwise UNRESOLVED (chain stops).

- Roles: Ledger.Settle. Owner: no.
- Arguments: `item_key`: str.
- Result: `{"state": "enum:final|unresolved"}`.

### `freeze_for_baseline`

Owner. Latches both stops and opens a freeze; observations then accumulate (§10.1).

- Roles: Ledger.Api. Owner: yes.
- Arguments: `operation_id`: str.
- Result: `{"freezeId": "str"}`.

### `open_build`

Api. 5.3: marks the registered Build as sent, before its approval is asked for. Holds nothing. No other plan can be prepared, opened or approved until it is decided. `approve` needs this record for the exact project, quote digest and expiry.

- Roles: Ledger.Api. Owner: no.
- Arguments: `approval_id`: str, `owner_ref`: sha256, `project`: str, `quote_digest`: sha256, `quote_expires_at`: str.
- Result: `{"state": "enum:unconfirmed"}`.

### `pending_recovery_work`

Settle. 5.3, read-only discovery: undecided Builds whose quote expired (`decline`), proven lost replies (`adopt`), sends proven never received (`absent`), plans that can send nothing more (`close`), unsent holds of closed plans (`sweep`).

- Roles: Ledger.Settle. Owner: no.
- Arguments: none.
- Result: `{"absent": "list[str]", "adopt": "list[str]", "close": "list[str]", "decline": "list[str]", "sweep": "list[str]"}`.

### `pending_terminal_work`

Settle. Read-only discovery: sent attempts that have matching terminal evidence, and items ready to finalize. Durable rows only.

- Roles: Ledger.Settle. Owner: no.
- Arguments: none.
- Result: `{"finalize": "list[str]", "terminal": "any"}`.

### `prepare_build`

Api. 5.3: registers one exact quote before Build is offered. Holds nothing. Closes the same owner's earlier registered quote for good, by the `decline_build` tombstone, unless its Build was sent. `max_charge_nano` (rev 9): the maximum shown for it, kept for the account summary only.

- Roles: Ledger.Api. Owner: no.
- Arguments: `approval_id`: str, `owner_ref`: sha256, `project`: str, `quote_digest`: sha256, `quote_expires_at`: str, `max_charge_nano`?: str.
- Result: `{"state": "enum:prepared|unconfirmed"}`.

### `record_activation`

Owner. Activates the render key from both attestations and fresh reconciliation evidence, for the approved key policy in force, which the owner must have accepted (`accept_key_policy`). 5.4: no dashboard values or screenshot; the activation stores the policy's digest, and Resume, every approval and every send refuse (`activation_mismatch`) once another policy is in force.

- Roles: Ledger.Api. Owner: yes.
- Arguments: `challenge_id`: str, `operation_id`: str, `replaces`?: str.
- Result: `{"activationId": "str"}`.

### `record_archive`

Adopter (`Ledger.AdoptLong`), its only write. Records the write-once archive receipt for a bound shot at the one allowed path, after re-hashing the stored bytes (B2).

- Roles: Ledger.AdoptLong. Owner: no.
- Arguments: `bind_id`: sha256, `blob_etag`: str, `blob_key`: str, `sha256`: sha256, `size_bytes`: int.
- Result: `{"archived": "true"}`.

### `record_final`

Adopter. 5.3: records the write-once receipt of a complete plan's finished video at its one allowed path. Moves no money.

- Roles: Ledger.AdoptLong. Owner: no.
- Arguments: `approval_id`: str, `blob_etag`: str, `blob_key`: str, `sha256`: sha256, `size_bytes`: int.
- Result: `{"recorded": "true"}`.

### `record_pilot_scope`

Owner. Records the pilot scope: fresh team, app-only coverage, exactly three read keys, the approved render policy (§10.0).

- Roles: Ledger.Api. Owner: yes.
- Arguments: `operation_id`: str, `scope`: object.
- Result: `{"scopeKey": "str"}`.

### `record_provider_terminal`

Settle. Records Fal's terminal status for a sent attempt from a matching `reqterm` evidence row (B1). The status word must follow the numeric code.

- Roles: Ledger.Settle. Owner: no.
- Arguments: `attempt_key`: str, `evidence_key`: str, `request_id`: str, `status`: str.
- Result: `null`.

### `record_render_policy`

Owner. Replaces the approved render policy (endpoints and submit permissions only) while idle, stopped and without an active activation.

- Roles: Ledger.Api. Owner: yes.
- Arguments: `approved_render`: object, `operation_id`: str.
- Result: `{"policyDigest": "sha256"}`.

### `release_fence`

Settle. Releases the long-video fence only when the approval is closed, nothing is created/sending, and every sent attempt is provider-terminal. No override.

- Roles: Ledger.Settle. Owner: no.
- Arguments: none.
- Result: `{"released": "bool"}`.

### `revoke_activation`

Owner. Ends the current activation; long-video sends stop at once.

- Roles: Ledger.Api. Owner: yes.
- Arguments: `activation_id`: str, `operation_id`: str.
- Result: `null`.

### `settle_never_arrived`

Settle. 5.3, owner decision D1: closes a lost send that complete provider records, at least 24 hours past it, prove was never received. Releases its hold; never re-sends. Late evidence posts the maximum and sets both Stops.

- Roles: Ledger.Settle. Owner: no.
- Arguments: `attempt_key`: str.
- Result: `{"releasedNano": "int"}`.

### `start_final_try`

Adopter. 5.3: records a joining attempt and when the next is due, before it starts, so a failing plan never hides another.

- Roles: Ledger.AdoptLong. Owner: no.
- Arguments: `approval_id`: str.
- Result: `{"tries": "int"}`.

### read `activation`

The current activation, or null.

- Roles: Ledger.Api, Ledger.DispatchLong, Ledger.Settle.
- Fields: `{"activationId": "str", "approvedPolicyDigest": "sha256?", "baselineId": "iso", "dashboard": "object?", "deployment": "object", "effective": "object", "expiresAt": "iso", "keyIdFp": "sha256", "state": "enum:active|revoked", "vaultVersion": "str"}`.
- Nullable: yes.

### read `approve_preview`

Api. Exactly what `approve` will ask the owner to confirm: objects, values and the confirm hash. Commits nothing.

- Roles: Ledger.Api.
- Fields: `{"confirm": "sha256", "objects": "list[str]", "values": "object"}`.
- Nullable: no.

### read `archive`

The archive receipt for an item.

- Roles: Ledger.AdoptLong, Ledger.Api, Ledger.Settle.
- Fields: `{"bindId": "sha256", "blobEtag": "str", "blobKey": "str", "committedAt": "iso", "item": "str", "sha256": "sha256", "sizeBytes": "int"}`.
- Nullable: no.

### read `bind`

The writer's bind receipt for an item: request ID and Fal's canonical status/response URLs.

- Roles: Ledger.AdoptLong, Ledger.Api, Ledger.Settle.
- Fields: `{"acceptedAt": "iso", "approvalId": "str", "attemptId": "str", "bindId": "sha256", "endpoint": "str", "item": "str", "payloadDigest": "sha256", "requestId": "str", "responseUrl": "str?", "statusUrl": "str?"}`.
- Nullable: no.

### read `build`

5.3: one plan's progress, holds and charges. Advisory, never a receipt.

- Roles: Ledger.Api.
- Fields: `{"activationValid": "bool", "approvalId": "str", "approvedAt": "iso?", "asOf": "iso", "billedNano": "str", "closeReason": "str?", "closedAt": "iso?", "cutoff": "iso?", "evidenceFresh": "bool", "fenced": "bool", "finalAt": "iso?", "holdNano": "str", "maxChargeNano": "str", "postedNano": "str", "project": "str?", "quoteDigest": "sha256?", "shots": "any", "state": "enum:active|complete|cancelled|reconciled", "stopped": "bool", "tombstone": "bool"}`.
- Nullable: no.

### read `builds`

5.3: one project's long-video plans, newest first. The API proves the project owner first.

- Roles: Ledger.Api.
- Fields: `{"builds": "any", "opened": "any", "unconfirmed": "bool"}`.
- Nullable: no.

### read `challenge`

An activation challenge's state; attesters also get the nonce.

- Roles: Ledger.Api, Ledger.Collect, Ledger.DispatchLong.
- Fields: `{"expiresAt": "iso", "keyIdFp": "sha256", "nonce": "str", "policyDigest": "sha256", "purpose": "enum:activate|reverify|replace", "renderDigest": "sha256", "snapshot": "object", "state": "enum:open|used|superseded|expired"}`.
- Nullable: no.

### read `fence`

The long-video fence, or null.

- Roles: Ledger.AdoptLong, Ledger.Api, Ledger.DispatchLong, Ledger.Settle.
- Fields: `{"approvalId": "str", "outstanding": "list[str]", "since": "iso"}`.
- Nullable: yes.

### read `final`

5.3: the receipt of a plan's finished video.

- Roles: Ledger.AdoptLong, Ledger.Api.
- Fields: `{"approvalId": "str", "blobEtag": "str", "blobKey": "str", "committedAt": "iso", "project": "str", "sha256": "sha256", "sizeBytes": "int"}`.
- Nullable: no.

### read `freeze`

The collector's window context: the open freeze, the team creation time and the baseline time; null before a freeze or baseline.

- Roles: Ledger.Api, Ledger.Collect.
- Fields: `{"baselineAt": "iso?", "epoch": "int?", "freezeAt": "iso?", "freezeId": "str?", "scopeKey": "str?", "teamCreatedAt": "iso?"}`.
- Nullable: yes.

### read `key_policy`

5.4: the approved key policy in force, when the owner accepted it (null: not yet), and `format54At`, the time of the owner's first acceptance, which also confirms that going back is only to the 5.4 fallback set (null: not yet; until then nothing a release before 5.4 cannot read is written). `readKeysEndAt`: when the first read key ends, as Fal said at the last key check; for a warning only.

- Roles: Ledger.Api.
- Fields: `{"acceptedAt": "iso?", "approvedRender": "object?", "format54At": "iso?", "policyDigest": "sha256?", "readKeysEndAt": "iso?"}`.
- Nullable: no.

### read `op`

An owner command's receipt by operation ID (read-back after an unknown outcome).

- Roles: Ledger.Api.
- Fields: `{"committedAt": "iso", "requestDigest": "sha256", "result": "any"}`.
- Nullable: no.

### read `open_challenge`

5.3: the activation check open for attestation, or null. It grants nothing and carries no nonce.

- Roles: Ledger.Api, Ledger.Collect, Ledger.DispatchLong.
- Fields: `{"challengeId": "str", "expiresAt": "iso", "policyAttested": "bool", "purpose": "enum:activate|reverify|replace", "renderAttested": "bool"}`.
- Nullable: yes.

### read `owner_preview`

Api. For one owner setup command and its own arguments (without operation_id): exactly what the command will ask the owner to confirm, built by the same code the command uses. Commits nothing.

- Roles: Ledger.Api.
- Fields: `{"attested": "object", "command": "enum:record_cutover|record_pilot_scope|freeze_for_baseline|cancel_freeze|quiet_period_start|activation_challenge|record_activation|resume|record_render_policy|revoke_activation|accept_key_policy", "confirm": "sha256", "objects": "list[str]", "values": "object"}`.
- Nullable: no.

### read `pending_finals`

5.3: complete plans closed in the last 14 days without a final receipt.

- Roles: Ledger.AdoptLong.
- Fields: `{"approvals": "list[str]"}`.
- Nullable: no.

### read `tag_floor`

5.3: how far back the collector must read tags for the plan that holds the fence, or null.

- Roles: Ledger.Collect.
- Fields: `{"from": "iso"}`.
- Nullable: yes.

### read `account`, view `summary`

Api only (rev 9). Body `{"view": "summary", "project": <id>, "viewer": <the verified signed-in person>}`, refused (`owner_required`) unless the viewer is an owner of the ledger; an empty body still returns the earlier exact shape. One account snapshot (checked again by ETag before it is returned) and the same capacity function as `approve`: `countedNano` (the lower of Fal's last two balance readings; a single one, as after a collector restart, counts for no more than `lowestNano`) less `heldNano`, `unmatchedNano`, `recentNano` and `reserveNano`. Writes nothing. `baselineNano`, `lowestNano`, `postedNano` (finished shots at their full maximum) and `billedNano` are history and limit nothing. `capacityNano` can be negative. `quote*` describe the registered quote of that project only.

- Fields: `{"admissionStopped": "bool", "asOf": "iso", "balanceNano": "str?", "baselineNano": "str", "baselineSet": "bool", "billedNano": "str?", "capacityNano": "str", "collectorEpoch": "int", "collectorGeneration": "int", "countedNano": "str", "dispatchStopped": "bool", "evidence": "enum:fresh|stale|unavailable", "heldNano": "str", "lowestNano": "str", "observedAt": "iso?", "openBillAnomalies": "int", "openConflicts": "int", "planOpen": "bool", "postedNano": "str", "quoteId": "str?", "quoteMaxNano": "str?", "quoteShortNano": "str?", "ready": "bool", "recentNano": "str", "reserveNano": "str", "unmatchedNano": "str"}`.

## 5.5: price cards (R248), off unless the writer has `LEDGER_PRICE_CARDS`

Without cards every rule, answer, row and digest is that of 5.4.4. With cards a shape has a price only when **both** are
there: a fresh exact estimate from Fal (the collector marks it `"exact": true` in `obs.prices`, switch `LEDGER_PRICE_EXACT=1`)
and a valid card for the same model, resolution, aspect ratio and unit. A card names its rate, source, the day it was
checked and its end, at most 30 days later. No exact estimate, no valid card, or a figure of Fal's above the card:
`price_unavailable` before an approval or an attempt, `price_stale` before a send. A different card than the approved one:
`price_changed`. No new refusal code exists, so an older client reads each of them as it does today.

`approve` then confirms `cardValues`: today's inputs and `prices`, one entry a shape with the model, resolution and length, one
shot's maximum, the card's digest, rate, source and dates, and Fal's rate and estimate. Each item keeps the card's digest and the estimate with its time.

**An item with a card's digest needs exactly that card until it is closed.** Without it (missing, expired, or cards switched
off) no attempt and no send is possible; the item and its hold stay as approved. That card has to qualify
by itself: valid, at least Fal's price, and newer than any stop of its shape. Another card that does is no evidence for it; a send
then answers `price_changed`.

**One selection.** `approve` chooses Fal's price and one card for each shape once. The confirmation, the shots, their maximum and
the row `basis:` all come from that choice. Right before the write the same choice has to come out again, or nothing is held.

**Nothing outlasts its price basis.** Right before its write, `approve` needs the card, Fal's estimate (10 minutes) and the quote
to be valid for 10 seconds more. Right before its write, `mark_sending` needs the card, the estimate (2 minutes) and the
approval's cutoff to be valid for the whole life of the send right (20 seconds, unchanged) and 5 seconds more; if not, it
answers `price_stale` or `cutoff_passed` and gives no right. The quote's own end limits the approval, not a send.

**One maximum.** Studio's API prepares a build only if the ledger's maximum is exactly the quote's own price, which it checked
against today's spending limit. `approve` holds only the maximum that was prepared and shown; any other is `confirm_mismatch`.

**The real commit decides** (the log says `approval_stored_late` or `approval_time_unknown`). `approve` writes a row `basis:` with the moment of its decision and the end of its price basis in the same transaction, and never
changes it. Before every attempt and every send the ledger compares both with the storage's own time of the row: not before the decision (the
storage's clock may be 5 seconds behind), and before the end; the end itself is too late. Later, or unknown: `item_not_admitted` for an attempt, `approval_inactive` for a send; never sent, also when the answer to the approval was lost. The hold stays until ADMIN stops the
video or its cutoff ends it.

A bill above an item's approved maximum is posted in full and sets both stops, as before. It also stops that shape, for work
with and without a card, as soon as cards are or ever were in use (`priceCardsUsed` on the account): nothing of it is approved or
sent, also after Resume and also without cards, until a newer card covers the billed amount.

**Renewing a card:** put the new card beside the old one in `LEDGER_PRICE_CARDS` (at most two of one kind, checked at different
times). New approvals take the newest valid one; a video being made keeps its own until that ends. Taking the old card out while
a video is being made stops that video. Work approved before cards were switched on needs a valid card too, but its maximum is
compared with Fal's own figures only, so a card above it does not stop it while Fal's price is not.

Order of switching on: writer and collector of 5.5 first, then `LEDGER_PRICE_EXACT=1`, then `LEDGER_PRICE_CARDS`.

## 5.5: lasting coverage (R246), off unless the writer has `LEDGER_COVERAGE`

Fal shows requests and bills for 90 days. The ledger keeps what it showed: one create-only row for each request (`seen:req:`),
its end (`seenend:`), each bill (`seen:bill:`) and each bill of the tagged list (`seen:tag:`, also without our tag), and for
each of the three lists how far it is covered since the baseline without a gap (`cov:`). Switched off, `record_coverage`
answers `unknown_command` and the read `coverage` answers `unknown_read`, as a 5.4.4 writer does, and no such row exists.

| Setting | Value | Meaning |
|---|---|---|
| Writer `LEDGER_COVERAGE` | `record` | keeps the record, decides nothing |
| | `enforce` | activation, Resume, the proof for a lost send and `ready` use the record |
| Balance reader `LEDGER_COVERAGE` | `both` | sends the lists in the new form, and the old `recon` row as well, up to 200 IDs |
| | `only` | no longer reads every ID since the baseline |
| Writer `LEDGER_COVERAGE_RESIDUAL` | the value `residual` of the read `coverage` | ADMIN accepts that a bill later than 89 days cannot be found at Fal, for exactly this account, baseline and limit. Anything else stops the writer at its start or counts for nothing |

### `record_coverage`
- roles: Collect. owner: no. args: `epoch`, `claim`, `gen`, `read`, `facts`; one part of one complete read of one list. `read` is
`{feed, kind, start, end, part, parts, digest, scope}`; a part holds at most 42 requests or 84 bills. `digest` binds every field of
every fact of the whole list, `scope` the models that were asked for. It answers `{state, problem}`: `partial`, `complete`,
`refused` or `narrowed`. A part sent again is answered without a write; a missing, changed or reordered part is refused.
- Coverage moves only with the last part, in the same transaction, and only if the list is exactly the announced one, holds every
fact known from its time unchanged, every bill and every tag is in the ledger with the same content, and it starts where the
list is settled, or earlier. A list is settled two hours after its time. Otherwise `problem` is `gap`, `contradicted`,
`conflict`, `bill_not_recorded`, `tag_not_recorded` or `scope_changed`.
- kinds: `recent` goes on from what is covered; `sweep` reads an old piece again; `check` reads the place of a contradiction
again. Without facts: `failed`, it is proven that nothing came: the list was never asked for, the transport itself
says that it ran out of time while connecting, or Fal itself answered with an error; `unusable`, everything else: an answer that could
not be read or taken, a part of one, one that came too late, any other fault of the connection (also a refused one or an unknown name),
or a run that stopped before anybody knew; `dense`, a piece
holds more than a run can carry, so the next one is half as long.
- The reader notes every wanted time before its first call. When a run is cut off, each of them stays `unusable` unless its own outcome
is known. Only a run that ends before it asked for the first list can still say that nothing came; a killed one cannot.
- `failed` is said only of a time of which no list of that run, whoever asked for it, brought anything or may have brought anything. It does
not matter whether the list could be used, in which order the reads came, or how the run ended.
- A time that no read of its own has named is `unusable` if a list that holds it came only in part, or says something about it that cannot be
used. A list that was too long came only in its first pages. A time that no read has named is then not reported; the writer still wants it.
A run that is cut off or ends too late leaves no such time out: each one of the first note stays, unless its own outcome is known.
- Assumed, because Fal does not say it: its list of requests is cut by the time at which a request was sent.

### A contradiction
Something shown before is missing (`contradicted`), or is different now (`conflict`): also an ended request that is open again, a
bill that differs from the one in the ledger, or a request we sent that Fal's list lacks. It becomes a row of its own
(`covissue:`, its facts in `covfact:`) in the same moment, also when the rest of that read never arrives. The row keeps **each
disputed fact whole**: what had to be there, what was shown, and the run, claim and read it came from. Every other answer about a
disputed fact is a dispute of its own. Many disputes take several rows. What does not fit even then leaves a row that counts them
(`unrecorded`); no read ever closes that one, and it stops everything until a separate decision.

Each dispute is settled by itself, only when **two complete reads of two finished runs, each with its own claim,** show exactly that
fact as it had to be, with no doubt about it in between. Each of the two is written down for this one dispute (`covsight:`): the
dispute's own identity (row, number, expected and shown fact), the exact fact that was shown now, and the lasting receipt of that
read, whose time has to hold the fact. Proof about another fact, or about a time, settles nothing; nor does a good read that merely
lacks the fact, one that shows the other version again, or both, or one that is itself refused for any reason. Disputes side by side
are therefore read apart, in smaller and smaller pieces. If the ledger has booked the other version of a bill or a tag, Fal's list
alone cannot settle it. The last settled fact closes the row once the second run has ended. The row stays; if one of its receipts is
ever gone or changed, it is open again.

### Receipts
Every complete read of history, of a disputed place or with a doubt in it leaves one row (`covpiece:`) that is created once and never
changed: list, time, number and digest of all facts, models, account, baseline, run (epoch, generation, claim), result, and a digest
of the receipt itself. Its name says what it was: a piece of one numbered round, a look at a doubt, or a refused read. The facts are in
their own rows. An ordinary read up to now leaves `covgen:`, one for each run, also never replaced. What a run covered or closed counts
only when that run has ended (its `tick` with the same claim); otherwise the next run starts from where it was before.

### The start
The record is ready for the first time only when all of the time since the baseline was read whole **in two rounds** (`not_read_again`
until then). Each round has its own row (`covround:`) and its own receipts, which have to join by themselves from the baseline to its
end, and no claim may be in both. The record rests on these two for good: if a receipt of either is missing or changed, it is
`start_unproven`, however whole the other round and all later ones are. Once every run of a round has ended, the round is sealed with a
digest of its receipts, so that the usual check needs only those; activation and Resume look every run up again, and also need all
receipts together to join up to the end of the last round. After the start one complete, new run is enough for ordinary work, while
nothing is open. A new model needs everything Fal still shows read in two rounds again.

### Time that is not proven whole
A wanted read that is proven to have brought nothing (`read_failed`), an answer that could not be used, came only in part or too late, was
too large for one run, or was not taken by the writer, and what nobody knows (`answer_not_usable`), a read that stopped halfway (`unfinished`; what was already wrong in it has its own row), one that starts too late (`gap`), one for other models (`scope_changed`) and a bill or a
tag the ledger does not have (`bill_not_recorded`, `tag_not_recorded`) leave an open row with that time (`covhole:`). Only a complete
read of exactly that list and time closes it. The reader tells of a failed read before anything else (`kind` `failed`, `unusable` or `dense`, no
facts); if even that cannot be written, its run does not end as a good one. What is read again is cut to what fits, by the facts already
known from there, so that a busy day is no gap each time. Time that was never read and is too old for Fal now is `covaged:` with the state `open` (`aged_out`);
so is the time before a new model was added: that nothing was billed does not show that nothing was asked for. The risk ADMIN accepts
with `LEDGER_COVERAGE_RESIDUAL` is about late bills in time that **was** read whole. It does not cover such a row.

A gap at the edge of what Fal shows is asked for again, first of all, for nearly a day. After that it blocks for good, with one exception:
`read_failed`, for time that two different rounds had read whole, each at least two hours after that time. It becomes a
`covaged:` row with the state `residual` that names those receipts and their digest. `residual` in the read `coverage` is then another
value, so ADMIN has to accept it anew. If one of the receipts is ever gone or changed, the row is open again and the value changes too.

**With `enforce`, any open row stops at once, however new the last good read is:** nothing new is approved, sent, resumed or given
back. So does a last run that ended without one of the three lists, or an earlier run that never ended (`last_read_incomplete`): only
the newest run may still be under way, for at most 90 seconds. A closed row stays as it is; the next one gets its own.

### The history the ledger already had
When all three lists are whole for the first time, they are compared with everything the ledger recorded since the baseline
(`covhistory`), each source with its own list: every `bill` row, whoever made it, in the list of bills with request, model and
amount; every `tag` row in the tagged list; every `reqterm` row with the same end; every send and bind in the list of requests, and there as
exactly what was sent: the same shot and attempt in both of our rows, its model, its time (within 10 minutes) and, where billed, its tag;
and every ID of the older `recon` rows. A billed ID there carries no source: it has to be in the list its own recorded row came
from. If the ledger has no such row, nothing says what the ID was; finding it again does not either, and it stays open. A row counts as older than the baseline only if it was
recorded before it. A time that Fal gave it is no proof of that; that a later read lacks it is the disagreement itself, and excuses nothing. Anything missing: `history_missing`, and nothing new. Activation and Resume compare again each time, and so does every run that still reads the
old list too (reader `both`). The baseline is never set again.

### The way out
1. **Proof.** Two finished runs show exactly the disputed fact, or the open time is read whole. It then goes on by itself; nobody has to do anything.
2. **Hold.** Without proof it stays stopped. Clips that are under way are still collected and their money is still booked. Nothing is lost and nothing is given back.
3. **No other way.** No command, setting or button closes a row without that proof, and no row is edited by hand. `held` names every
open row with its problem and the digest of its present state, for the written recovery procedure. What Fal can never show again stays blocked
until a separate decision about exactly that case.

### read `coverage`
- roles: Collect, Api. body: `{}`. result, or null before a baseline: `{back, baselineAt, feeds, held, next, oldList, problem, residual, terms}`.
- `feeds`: for each list from where it is wanted; `to` null means up to now. It reaches back to what is settled, the first send of
the open plan and the newest fact known, so a list that wrongly comes back empty is a contradiction.
- `next`: pieces to read on their own, the most urgent first: the place of an open row, then history not read yet, oldest first, then
history to read again. A piece holds at most 200 facts; each finished piece is kept, so a run that dies loses one piece only.
All of the last 89 days are read again at least every 3 days, or nothing new is approved (`not_read_again`).

With `enforce`, a problem makes `ready` false: an approval or a send is refused with the codes of today (`not_ready`,
`insufficient_capacity`), and it goes on by itself once the lists are whole again. After a pause of more than 89 days the gap
can never be closed from Fal; see "The way out".

**A lost send** is given back only after two finished runs, at least an hour apart and both after the last contradiction was
resolved. Each has its own receipt (`covgen:`): that run's observation, claim, account, baseline and models, and for each list its
time, number of facts and the digest of every field of every fact. With the finished tick of the same claim it is the evidence's
identity: what ADMIN approves at activation and Resume names it, and the two receipts of a proof are kept with the shot.

**A good run is not yet a complete record.** The balance reader's report says it apart: `coverage.complete` is true only if this
run read all three lists up to now and the writer knows of no problem. Whoever switches R246 on waits for that, not for exit code 0.

**Order:** writer and balance reader of 5.5; writer `record`; reader `both`; when `coverage.complete` is true in several runs in a
row, writer `enforce`; then reader `only`. **Way back:** reader `both`, then wait for a `recon` row that
was read whole (at most two runs; up to 200 IDs), then writer `record`. Above 200 IDs 5.4.4 cannot read its list at Fal's speed any more,
so then there is no way back to its rule, only to a stopped ledger: that is the boundary, and `oldList` turns false there.
**Facts for the rollout:** `back` in the read `coverage`. `ok` is true only if all of them are: `fits` (at most 200 IDs in each list),
`sameRequests` and `sameBills` (the last old `recon` row read whole holds exactly the same IDs), `booked` (every bill and tag is in the ledger's
own evidence with the same content), `tagsKnown` (no bill of the tagged list without our tag, for which 5.4.4 has no row), `nothingOpen`,
`explained`, and `idle` (both Stops on, nothing under way). Beside them: `open`, the whole number of open rows (`held` lists at most 20), and
`oldReadRun` and `oldReadTo`, the run that last read the old list whole and up to when. The rollout has to read it right before any change. It is a statement about the
data, not a permission: that the old image itself reads everything whole has to be proven separately. If anything is missing, the
ledger stays stopped and is repaired forward. There is never an automatic way back. The rows stay. The
first read must happen while the baseline is less than 89 days old (baseline about Dec 22, 2026: before about Mar 20, 2027).
**A new model** needs the last 89 days read again with it before anything new is approved (`scope_changed`, `not_read_again`).
