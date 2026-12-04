# Release 4 · A12 (0026) round 1: findings response (Lane 1)

Backend `claude/r4-a20-settle` **233b8db** (code as at `40b8e94`; `233b8db` adds only the D117 test fix below); owner scripts `claude/r4-b7-owner-scripts` **f937899** (scripts reviewed; later commits touch only this document); bundle `r4-b7-backend-40b8e94.tar.gz` sha256 `3f40a28240fbf7aff6bc0f2cd1810e176ead6543100af45ae3f7b783a2233e05`. A bundle built from `233b8db` is byte-identical (it carries no tests), so the 0026 pins are unchanged.

## Where things stand
- 0025 has settled live once (D99, run `a20-settle-20261204-182321-b3aebfc5`) and **will not run again**. Its pinned shell scripts changed in this round, so it now refuses to start.
- 0026 (A12) is the read-only owner check of that settlement and of the stored clip. It runs inside a temporary reader grant: one command, prepare → define → grant → check → remove.
- **Scope (Scott, D106):**
  - fixed here: M-03, D88 Q2, the queued Lows L-22, L-34, L-40, L-41 and L-47 to L-50, and the exact D99 receipt pin;
  - moved to Release 5: M-01, M-02, M-04 and D88 Q1/Q3. They guard a settlement write, and 0025 makes no further writes.

## Your live-evidence Medium: "A12 can pass without proving the exact D99 settlement"
Production A12 (`one_clip_playback_check.check_playback`, pin=None) now uses `PILOT_SETTLEMENT`. The settlement check passes only if all of the following hold:
1. The reservation is `settled` and USD, for the pinned request and project, with `actualCents == 50` (not only ≤ reserved).
2. The receipt row's key is canonical (derived from its stored receipt ID), its fields match, and `receiptId` equals exactly `fal-billing-v1:01a2348b-600e-7841-8444-4b142760b780:3d0d0dc1535f6303c3c4cd9d9e46a6c4`. The constant is derived from `PILOT_EVENT_SHA256`, and a test pins the literal.
3. The **provider-request guard row** (`provider_request_key('fal', request)`) exists, with jobId, providerRequestId, receiptKey and provider all matching.
4. There is **exactly one** `verified_receipt_settled` audit row for that receiptKey, with the same jobId and amount.
   - The lookup is one equality query on PartitionKey, eventType and receiptKey; the receiptKey is regex-checked as `receipt:<64 hex>` before it goes into the filter.
   - The read-only table wrapper allows `get_entity` and `query_entities` only.
5. The audit `createdAt`, reservation `settledAt`, receipt `createdAt` and guard `createdAt` all fall inside the **D99 run window, 18:23:21Z–18:24:42Z**.
   - The window runs from the run's start log to the exact-ID closure of its grant. Grant ran 18:23:53Z and remove started 18:24:35Z.
   - The stamps come from the settle CLI's own clock on the same PC.
   - This attributes the ledger write to D99 rather than to an earlier or later finalization.

Tests (`test_one_clip_playback_check.py`, 54 passed) cover:
- 49 cents, and a different receipt ID → FAIL;
- a guard row that is missing or points elsewhere → FAIL;
- an audit row that is missing, duplicated or for another amount → FAIL;
- a window that misses the settlement → FAIL; a window that covers it → PASS;
- the read-only wrapper refusing every write method.

Your Lows:
- **Key revocation:** Scott confirmed both D99 keys revoked at ~11:25 MT (recorded in lane-live; no key values).
- **Marker absence:** 0026 removes `CLEANUP-PENDING.txt` only after a matching closure record, as before. A positive absence check is not added in this round.

Q1 (where the D99 check lives): **in 0026**, in the reviewed check, so the readback and its grant closure are in one packet (Q3: yes). Q2 (audit row ID in future settlement receipts): noted for Release 5; no settlement write remains in Release 4.

## Queued Lows
- **L-40:**
  - The write phases (ledger/finalize/interrupted) are attached first.
  - `detail` is then rendered through `hold_detail` → `safe_detail`, an allow-list: text of ≤160 characters from `[A-Za-z0-9 _:;,.()/-]`; no key-shaped token (20+ characters mixing lowercase and digits); no `Key `. Anything else becomes `detail withheld`.
  - A render failure gives `detail unavailable` and still keeps the phases.
- **L-41:**
  - `capture()` prefixes every `CaptureFailed` with a fixed label: `request record:` or `billing events:`.
  - Every refusal in the ledger-boundary verifier records its reason in `progress['verify_hold']`: a OneClipHeld text, a pin or window failure, a None result with `last_code`, "Billing evidence changed between reads", or a request mismatch. The hold reports `at the ledger boundary: <reason>` instead of the wrapper's `BillingReviewRequired` / `FinanceDenied`.
- **L-47:** Fal pages are decoded with an `object_pairs_hook` that refuses duplicate keys (`CaptureFailed`). 5 → 5.0 stays a hold, as you advised.
- **L-48:** `CapturedBillingSource(pinned_event=...)` has no default, and a non-bool value is refused. Production passes True.
- **L-49:** a permanent full-path test, `test_a_changed_event_on_any_of_the_three_billing_reads_writes_nothing[1|2|3]`.
  - It changes the event on exactly one of the three reads and checks that the finance and job rows are byte-identical, `ledger=not_written`, and that the run stopped at that read.
  - A guard test asserts that a clean settlement performs exactly three reads, so removing a verifier call breaks it.
- **L-50:** the test detects `-display_rotation` in `ffmpeg -h long` instead of parsing the version. Test IDs are unchanged: the M-13 manifest (`backend/tests/test_one_clip_media.testcases.txt`, sha256 `ef760770…96e5`, committed for Lane 3) still matches `--collect-only`.
- **L-22:** `b7_container_read_ok` compares scopes case-insensitively, accepts management-group/root ancestry, and then requires an effective `az storage container-rm show`, so a deny assignment stops at prepare (before any grant). Runner cases Q11 and Q12.
- **L-34:**
  - The seal digest covers uid and mode for every file, directory and link, plus the root.
  - At use, the prepared directory must be ours with mode 700, and READY ours with mode 600 and not a link.
  - The bounded az wrapper quotes the executable path.
  - `b7-playback.sh discard <runid>` removes the prepared directory only if its READY names that run ID. 0026 calls it after a failed define or grant.
  - Runner cases L34a–e; harness cases define-fail, grant-fail and grant-refused expect `playback-discard`.

## M-03 and D88 Q2 (grant and cleanup budgets)
- `b7-role.sh`:
  - takes the lock;
  - does any interactive sign-in first (`b7_login_if_needed`: a 60 s bounded check, then a device-code login bounded at 900 s);
  - then bounds **every** Azure call of the mode through the az wrapper and the direct ARM read: grant `B7_GRANT_SECONDS=150`, remove `B7_CLEANUP_SECONDS=300`.
- The cleanup budget starts when remove starts, so nothing in grant or check can spend it.
- `b7_get_assignment_settled` stops retrying when ≤5 s remain.
- A stalled create or readback ends the grant step with the receipt `planned` and releases the lock. 0026's `finally` then runs remove on its own budget.
- Runner cases:
  - **M1:** a hung create ends in ≤40 s with `planned` and the lock free;
  - **M2:** cleanup after that settles the GUID;
  - **M3:** a hung cleanup ends in its budget with the receipt kept;
  - **M4:** order checks;
  - **M5:** a sign-in needed at cleanup happens before the budget, and cleanup completes.

## Pre-review (fresh agent, read-only) and what was done
- **High, the stale pins:** done. 0026, the runners and the harness are pinned to the `40b8e94` bundle and the new scripts.
- **Medium, L-41 gaps:** fixed as above, with a test for a changed-but-settleable event on the verifier read.
- **Medium, sign-in inside the cleanup budget:** fixed (`b7_login_if_needed`).
- **Lows:**
  - L1 (the BOUND temp-dir trap set late) is fixed.
  - Queued for Scott (D62):
    - L2: ancestry matching is looser, and the account/RG are hardcoded in the effective-read check;
    - L3: `safe_detail` misses uppercase hex tokens and a lowercase `key `;
    - L4: A12 imports `fal_settlement_evidence` for three constants (no Fal call; no import-time side effects);
    - L5: the trap is set before the owner check in `b7_use_prepared`;
    - L6: a run that stops before `b7_use_prepared` leaves its preparation until the next prepare.

## Evidence in this packet
- Backend full suite at `40b8e94`: see `evidence/backend-full-suite-40b8e94.txt`. The one environment-dependent test, which shells out to `/usr/bin/az`, is run separately because the runner sandbox replaces az.
- `evidence/test-runners-f937899.txt` (150/150).
- PC A12 harness (Windows PowerShell 5.1, via the watcher): `evidence/a12-harness-40b8e94.txt`.

## Questions
1. Is the D99 attribution (four stamps inside the run window, with one audit row and one guard row) sufficient to call the D99 ledger write independently verified, once 0026 PASSes live?
2. Does any change in this round reach a write, a Fal call or a grant left behind in 0026?
3. Is 0026 at this pin acceptable to offer Scott for its single live run?

## Added on resume (D117, 15:20 MT)
- `test_settle_key_entry.py::test_production_deps_never_touch_the_environment` no longer reaches a real Azure sign-in.
  - It replaces `one_clip_collect_cli.owner_file_deps` and makes any `subprocess.Popen` fail the test.
  - It checks that the approved owner OID was requested, `pinned_event is True` and `session.trust_env is False`.
  - It passes with no `az` on PATH (38/38 in the file).
- The full backend suite at `40b8e94` was 2183 passed, 85 skipped. This test was deselected there and now passes on its own.
