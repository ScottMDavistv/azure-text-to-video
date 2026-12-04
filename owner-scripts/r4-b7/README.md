# R4 B7: owner-copy collect in WSL Ubuntu-24.04

- `0023-r4-b7-collect.ps1` (Windows PowerShell 5.1) checks the pinned files and the A10 clip, then runs `r4-b7/b7-wsl.sh` inside `Ubuntu-24.04`.
- `b7-wsl.sh`: native Linux `az` only; `az login --tenant 773e9051-…` (device code); tenant and object ID checked; role assignments on `sttextvideo1794671698` recorded (read-only); `one_clip_collect_cli.py --preflight` (no writes) or `--collect-only` (`-Mode collect -Approve STORE-A10-ONCE`, separately approved).
- The backend bundle `r4-b7-backend-c75d2d9.tar.gz` is `git archive` of `backend/` (tests excluded) at integration `c75d2d9`, gzip -n -9: sha256 `3e08a6d6ff77f981bdd9a93606def4425fd813e7ccd919dbcde46ce406c1f16c`. It is not committed; rebuild it from that commit to verify.
- Offline test: `r4-b7-mocktest/` (watcher-run on Scott's PC 2026-12-03 04:12Z: 13/13 PASS on PowerShell 5.1.26100). The bash runner was tested in Linux with a fake `az` (happy path through tenant-bound token acquisition; wrong tenant, wrong object ID, bundle hash, wrong/short file, link file and bad mode all stop).

## First real preflight (2026-12-03 04:18Z, Scott, read-only): exit 0, `preflight_ok`
- Ubuntu 24.04.5, Python 3.12.3, native az 2.94.0, ffmpeg 6.1.1; tenant `773e9051-…` and object ID `d707e5a8-…` confirmed.
- Inherited roles: Owner (subscription), Foundry User/Owner. Child-scope (table/container) assignments were not listed by that version; v2 of the runner records them, and the run log is now written as UTF-8 (5.1 Tee-Object appended UTF-16).

## Second real preflight (2026-12-03 04:22Z, read-only): exit 0, `preflight_ok`
- Child-scope roles: **Storage Table Data Contributor on `VideoJobs` only. No blob data role on `oneclip-pilot`.** Subscription Owner is control-plane only, so the collect blob write would fail (403) and leave an "uncertain" hold.
- v3 of the runner checks this: preflight prints a NOTE; collect STOPS before the Python step unless Storage Blob Data Contributor/Owner is on the container or the account.
- Collect therefore needs a time-bounded Storage Blob Data Contributor on `oneclip-pilot` for Scott (its own approval, removed afterwards).

## 0024 blob role (grant/remove/show)
- One role (Storage Blob Data Contributor `ba92f5b4-…`), one principal (Scott), one scope (`…/containers/oneclip-pilot`). Grant is idempotent and read back; remove deletes only matching assignments by ID (refuses any ID outside the container scope) and checks they are gone. `-Approve GRANT-BLOB-ROLE` / `REMOVE-BLOB-ROLE` required.
- Bash runner tested in Linux with a stateful fake `az` (grant, re-grant, remove, re-remove, foreign ID refused, wrong owner, create failure, no read-back, delete no-op). Watcher run 2026-12-03 04:29Z: 22/22 PASS (0023 + 0024) on PowerShell 5.1.

## v4 (answers ChatGPT's B7 review of 3fe11c4)
- **B7-01:** the grant carries an Azure condition that refuses every Blob Data Contributor data action after `@Environment[UtcNow]` reaches the deadline (`-Hours` 1–4, default 2). Durable receipt `~/r4-b7/role-receipt.json` in WSL.
- **B7-02:** every run hashes a private copy of the bundle, extracts it into a fresh `mktemp -d` (0700) and builds a fresh venv with `pip install --require-hashes --only-binary=:all: --no-deps --no-cache-dir` from `requirements-b7.lock` (20 wheels, CPython 3.12, no fal-client; the run stops if `fal_client` is importable). The run directory is deleted on exit. Python 3.12 is required.
- **B7-03:** grant refuses if any matching assignment exists; remove deletes only the receipt's ID (re-verified), never a baseline; a lost create acknowledgement is reconciled by read-back under the lock.
- **B7-04:** collect requires the receipt's exact assignment (ID, principal, role definition, container scope, deadline in the condition, at least 15 minutes left) and, separately, an unconditional Storage Table Data Contributor at the exact `VideoJobs` scope. Role records are labelled as configuration evidence, not write proof.
- **B7-05 / B7-06:** backend (see diff): preflight reads the exact target blob (absent / matching / conflict → hold); an identical committed artifact is a no-op; one B7 run at a time (`flock`).
- **B7-07:** the first live sequence is grant → preflight → collect once → remove. A12 is a later, separate step after settlement (A20.5), with its own read-only, deadline-bound role.
- **B7-08:** device-code lines are shown on screen and filtered out of the saved logs at capture time.
- Bundle: `r4-b7-backend-a12cb8a.tar.gz` (integration `a12cb8a` backend without tests + `requirements-b7.lock`, deterministic tar), sha256 `41616117…93e1`.
- Offline: end-to-end runs of both runners with a stateful fake `az` and real Python 3.12 + the hash-locked wheels; watcher 2026-12-03 04:52Z: 26/26 PASS on PowerShell 5.1.

## v5 (answers ChatGPT's B7 round 2 on 6658662)
- Custom role **"R4 B7 pilot blob writer"** (owner decision): data actions blobs `read`, `write`, `add/action` only; no actions, notActions or notDataActions; assignable only in `rg-textvideo-dev`. `0024 -Mode define -Approve DEFINE-B7-ROLE` creates it once or verifies it exactly; every grant re-verifies it.
- **B7-01:** the live condition must equal the expected full condition (whitespace-normalized) for exactly those three actions with `DateTimeLessThan '<deadline>.0Z'`, and `conditionVersion` must be `2.0`.
- **B7-03:** the grant chooses the assignment GUID and records it (state `planned`) before `az role assignment create --name <guid>`; reconciliation looks only for that exact ID. Remove verifies ownership (ID, name, principal, role, scope), deletes, and closes the receipt only after a clean read shows that ID absent; any failed or ambiguous read keeps the receipt and exits 78.
- **B7-02:** both runners re-exec under `env -i` (HOME, PATH=/usr/bin:/bin, LANG) before anything else; fixed `/usr/bin/az` and `/usr/bin/python3.12`; no test overrides; venv via `python3.12 -I -m venv`; pip with `-I`, `PIP_CONFIG_FILE=/dev/null`, `PYTHONNOUSERSITE=1`, `--no-input`.
- **B7-04:** the table role is checked field by field (principal, built-in role ID, exact scope, no condition).
- **B7-05/B7-06/Q3:** backend: only `BlobNotFound` is absence; an already-recorded artifact is verified read-only with no upload attempt; uncertain outcomes point to the read-only preflight; results carry `outcome` = fresh / already_recorded / preflight_ok / uncertain / held, and `target`.
- Bundle `r4-b7-backend-081e434.tar.gz`, sha256 `d69eabd8e088feb6c5e31bcb3906dda5f6756bc5c21ded3fd054bbd94c2f1873`.
- Offline: `test-runners.sh` (28/28) against `fake-az-for-tests.py` installed at `/usr/bin/az` in a sandbox, with real Python 3.12 and the hash-locked wheels. Watcher 2026-12-03 13:38Z: 28/28 on PowerShell 5.1.

## v6 (answers ChatGPT's B7 round 3 on 4ca4c84)
- **B7-03:** exact-ID reads (`az rest GET …/roleAssignments/<guid>?api-version=2022-04-01`, Role Assignments – Get By ID): `present` only for a parsed assignment with the same ID and populated principal/role/scope; `absent` only for `RoleAssignmentNotFound`; anything else is `unknown` (3 tries). Receipt written atomically (temp file + `os.replace`). Grant never closes a receipt: if the chosen ID is not confirmed present, it stays `planned` and remove settles it. Remove deletes only if present and ours, and closes only on a confirmed `RoleAssignmentNotFound`.
- **B7-02:** the wrappers start `wsl --exec /usr/bin/env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /bin/bash --noprofile --norc <script>`; the scripts refuse any other environment variable (no trusted marker) or PATH; HOME comes from `getent passwd`.
- **B7-04/B7-05/B7-06 (backend):** preflight returns `container_read: ok` (Get Container Properties succeeded through the owner's existing access); a conflict hold carries `target: conflict`; any hold after a possible write is reported as uncertain with the read-only reconciliation instruction.
- Bundle `r4-b7-backend-e83bade.tar.gz`, sha256 `99fdb07d433e388b90137960e4120dc37daa2321d5a478a9e025673b2176a7f7`.
- Offline: `test-runners.sh` 37/37 (run as a dedicated non-root user with a clean environment), including the two reproduced receipt-loss cases (R3a, R3b). Watcher 2026-12-03 14:44Z: 28/28 on PowerShell 5.1.

## v7 (answers ChatGPT's B7 round 4 on 6c0b021: the two remaining B7-03 closure cases)
- **Absence proof:** `absent` only when `az rest` reports exactly one error line `ERROR: Not Found(<body>)` (HTTP 404 reason phrase) and the body's top-level object is `{"error": {...}}` with `code == "RoleAssignmentNotFound"`. CLI `WARNING:` lines are ignored; any other text, reason, shape or code (including a different error that mentions RoleAssignmentNotFound, or a nested one) is `unknown`, and the receipt is kept.
- **Planned grants:** a receipt whose create was never confirmed is never closed before its deadline. Remove then exits **75 (reconcile-required)** with the receipt kept, which also blocks a new grant; it still deletes the grant if it has appeared. After the deadline, a confirmed absence closes it (any late assignment is inert by its condition).
- Offline: `test-runners.sh` 44/44, including R4a (both initial reads miss the assignment) and R4b (look-alike error text). Watcher 2026-12-03 15:29Z: 29/29 on PowerShell 5.1 (adds exit-75 passthrough).

## v8 (answers ChatGPT's B7 round 5 on 751f23d: the last two B7-03 closure cases)
- **Strict receipt check:** before any time comparison, `remove` validates the receipt in Python: state is exactly `planned` or `active`, the ID is under the container scope, and the deadline is canonical UTC `YYYY-MM-DDTHH:MM:SSZ`; a clock before 2026 is refused. Any failure keeps the receipt unchanged and exits 78, which also blocks a new grant.
- **Absence from the real HTTP status:** the exact-ID read now calls Azure Resource Manager directly (Python standard library). The ARM token comes from the native az and is passed on stdin, never in argv, the environment or logs. `absent` needs HTTP 404 and a strictly parsed body (duplicate keys anywhere rejected) that is exactly `{"error": {...}}` with `code == "RoleAssignmentNotFound"`. HTTP 200 with the same ID and populated fields is `present`; everything else is `unknown` and keeps the receipt.
- Offline: `test-runners.sh` 58/58 against `fake-az-for-tests.py` plus `fake-arm-for-tests.py` (a local HTTPS stand-in for management.azure.com via a hosts entry and a test CA). New: R5a (four malformed deadlines and an unknown state: same receipt kept, exit 78, regrant blocked), R5b (duplicate `code`, duplicate `error`, extra top-level key, 404 with another code, 400 naming RoleAssignmentNotFound: after the delete, the same receipt is kept and regrant blocked), and a control (clean 404 closes; token sent only as a Bearer header).

## v9 (answers ChatGPT's B7 round 6 on e88533c)
- **Authenticated readback (High):** the ARM reader's Python program is now passed with `-c` (from a shell variable), so stdin carries only the token. Round 6 found that a heredoc had replaced the piped token, so v8 sent an empty bearer credential. An empty token, or one with whitespace, makes no request and is `unknown`. The fake ARM server now requires the exact fixture token on every read and answers 401 otherwise. A direct check of the v8 reader against it shows `auth=WRONG → unknown`; v9 shows `auth=exact`.
- **No redirects (Medium):** the reader uses an opener whose redirect handler refuses every 3xx, so a 3xx is `unknown` and the bearer header is never forwarded. The response must also come from the exact requested URL.
- **Strict receipts (Medium):** every receipt read (`b7_receipt_phase`, `b7_check_receipt`, `pyfield`) uses one strict loader that rejects duplicate keys at any depth. The receipt ID must match the container scope plus a 36-character GUID. Any ambiguity keeps the receipt and exits 78.
- Offline: `test-runners.sh` 64/64. The runner now starts the fake ARM server and hosts entry itself. New cases:
  - **R6a:** empty token or wrong token. Grant is not verified and the receipt stays planned.
  - **R6b:** after delete, a 302 to a 404. It is not followed, the same receipt is kept and regrant is blocked.
  - **R6c:** duplicate `state` keys in the receipt. It is kept unchanged, exits 78 and regrant is blocked.
  - **Control:** every ARM read carried the exact token.

## v10 (ChatGPT B7 round 7 on cd6095a: PASS for the first live window; two Lows fixed)
- The strict JSON loader also rejects nonstandard constants (`NaN`, `Infinity`, `-Infinity`) via `parse_constant`, for ARM responses and receipts alike. A 404 with the right code plus `NaN` elsewhere is `unknown`.
- The receipt's assignment GUID must parse as a UUID in canonical lowercase 8-4-4-4-12 form. Anything else stops with 78, receipt kept, before any ARM read.
- Offline: `test-runners.sh` 69/69 (adds the NaN case to R5b and three non-canonical GUIDs as R7).

## v11 (ChatGPT window-1 review on 0150bc2: PASS; two evidence Lows fixed)
- The 0024 and 0023 logs record the **full** sha256 of every pinned script (0024: b7-role.sh and b7-common.sh).
- On a confirmed absence, remove writes a **closure record** to the evidence folder (`b7-role-receipt-closed.json`) and to state. The record holds the receipt's fields plus `state: closed`, `prior_state`, `closed` (UTC) and `final_readback`. If that write fails, the active receipt is kept (exit 78).
- Collect window order per the review: grant → fresh read-only preflight → collect once → exact-ID remove. A12 comes later, after verified removal, with its own read-only role and approval.
- Offline: `test-runners.sh` 70/70 (adds W1).

## v12 (A20.5 settlement, one command per window: Scott's decision D-speed-1, 2026-12-03)
- **`0025-r4-a20-settle-window.ps1 -Approve SETTLE-A10-WINDOW` [-Hours 1|2, default 1]:** one approved run for the whole window: define-reader → grant-reader → settle → remove-reader.
  - Stops at the first problem; nothing runs after a failed define.
  - **Remove always runs** after any grant attempt, including a failed one.
  - Exit codes: 0 only when settled and removal is confirmed; 75 when removal needs reconciling (`-RemoveOnly -Approve SETTLE-A10-WINDOW` removes only); otherwise 78; 64 for usage errors.
  - Evidence: `r4-evidence\a20-settle-<time>\` with `1-define`, `2-grant`, `3-settle`, `4-remove` and `window-summary.txt` (full pins).
- **Read-only role kind:** "R4 B7 pilot blob reader" (blob **read** only, assignable in rg-textvideo-dev).
  - `b7-role.sh <mode>-reader`; its state lives in `~/r4-b7-reader`, separate from the writer.
  - The condition refuses reads after the deadline.
  - The writer's condition text is byte-identical to v11.
  - The writer role is never used for settlement, and a writer grant is refused while a reader window is open.
- **`b7-wsl.sh settle`:**
  - Needs the active **reader** window (at least 15 minutes left) and the owner's table role. A writer window does not count.
  - Runs `one_clip_settle_cli.py` for the pinned A10 pilot with settlement enabled, storage pinned and every render/paid switch absent.
  - The two read-only Fal keys are typed at hidden prompts, so it needs a console. Its log is written by bash with device-code lines filtered out.
- **Backend `claude/r4-a20-settle` at `a9916de`, bundled as `r4-b7-backend-a9916de.tar.gz`, sha256 `7cc05b50ceeef4cb1df3c41574b8786ecb3d0cd31d9d06a7c35217862659117a`:**
  - Settlement storage comes from `owner_file_deps` (owner- and tenant-bound; account, VideoJobs and oneclip-pilot; no `videos` default).
  - `pilot_pin_check` runs before any Fal read or ledger write. It checks the IDs, the container, the job row's sha256/bytes/blobName and state, that the intent is bound to `01a2348b…`, and the stored bytes against the pin.
  - `mkbundle.py` reproduces both bundles byte for byte.
- **Offline results:**
  - backend `test_one_clip_settle_pins.py` 15/15; full backend suite 2013 passed, 85 skipped;
  - `test-runners.sh` 84/84, adding K1–K5 (reader kind) and S1–S4 (settle in a real pty: keys typed, never on screen or in any file; it holds at the pin check offline);
  - PowerShell 5.1 watchers: `r4-a20-settle-mocktest` 18/18 and `r4-b7-mocktest` 29/29.

## v13 (A20.5 review 1 on 1fbbafb: REQUEST CHANGES; all findings addressed)
- **High (backend `claude/r4-a20-settle` at `9e78d98`; bundle sha256 `b011b4f72b934608d77a98f09a19c9b394e1f76435df87f6f28d11d00ff32faf`):** the pins hold on every read settlement acts on.
  - `settle_one_clip(pin=, not_after=)` checks the job's artifact sha256/bytes/blobName and the intent's request ID and state at three points: on settlement's first read (before any Fal read), in the ledger-boundary verifier (fresh job and intent reads, immediately before mutation), and before finalization.
  - The request ID comes from the pin. Captures query only the pinned request.
  - Job and reservation writes are ETag-conditional.
- **Medium, windows serialize:**
  - One lock for both kinds (`~/.r4-b7-window.lock`).
  - A grant of either kind is refused while a receipt of either kind exists.
  - Grant writes `b7-role-planned.txt` (the GUID) before create.
  - `remove <guid>` touches only that planned assignment. It succeeds only with a matching closure record, and an already-closed planned assignment re-supplies its record.
- **Medium, cleanup always runs:**
  - In `0025`, grant and settle are inside try/finally, and cleanup is bound to the GUID planned in this run. A run that planned nothing removes nothing.
  - `CLEANUP-PENDING.txt` holds the exact recovery command and is deleted only after closure is confirmed.
  - `-RemoveOnly -AssignmentId <guid>` checks only the two role scripts' pins: no bundle, no clip and no settle code are needed.
  - The messages never suggest re-running settlement.
- **Medium, window deadline:**
  - `b7-wsl.sh settle` passes the verified window deadline as `--not-after`.
  - The CLI refuses to prompt if under 5 minutes remain, and the key prompts give up after 300 seconds.
  - The window (5-minute margin) is re-checked before any Fal read, at the ledger boundary and before finalization.
  - Billing reads keep their 30-second per-request timeout.
- **Low:**
  - K3 now defines the writer role first, so the overlap check is what refuses.
  - The suite exits nonzero on any failure.
  - The transcript is a full rerun at the exact head.
- **Offline results:**
  - backend `test_one_clip_settle_pins.py` 30/30, including the reviewer's consistent-drift reproduction, which fails on a9916de; full backend suite 2028 passed, 85 skipped;
  - `test-runners.sh`, full exact-head transcript;
  - watchers: `r4-a20-settle-mocktest` 25/25 and `r4-b7-mocktest` 29/29.

## v14 (A20.5 review 2 on d230cd6: REQUEST CHANGES; all findings addressed)
- **High, the exact rows of the final writes are bound (backend `9b3fda7`; bundle sha256 `c51815fa4f53982079e7e77b46d98d99b731732579d442dd81311f8df20047bb`):**
  - `finance_recovery.settle_unique_receipt(binding_check=)` validates the exact reservation and project rows that the atomic batch is built from and writes against (their ETags). It runs immediately before the batch is sent: the reservation must belong to this job and project, the project row must be this project's, and the window is re-checked.
  - `paid_job_finalization.finalize_paid_job(expect=)` validates the exact job row it completes or replays (and that row's ETag): the pinned artifact and request, this scope, and the settled receipt key, request and amount. The window is re-checked.
- **Medium, the time budget covers the reads:**
  - `capture(deadline=)` gives each page only the remaining time (at most 30 seconds) and starts no page after the budget is spent. Reads end before the write margin.
  - The CLI reports the ledger outcome: `not_written`, `committed` (a later step held) or `uncertain` (reconcile read-only before any retry).
- **Medium, per-run binding in 0025:**
  - Each run gets an exclusive evidence folder (`a20-settle-<time>-<random>`, created without -Force).
  - 0025 chooses the reader assignment GUID and writes it to `CLEANUP-PENDING.txt` before the grant call. It then passes it to grant (`b7-role.sh grant-reader <evid> <hours> <guid>`), to settle (`b7-wsl.sh settle … <guid>`, which refuses any other active reader grant) and to remove and its closure check.
  - `finally` always cleans up from that GUID. A GUID that was never created is proven absent by exact ID and closed as `never_created`.
  - `-RemoveOnly` requires `-AssignmentId`.
- **Low:** the pinned-request test parses both endpoint URLs and requires exactly the pinned `request_id`.
- **Offline results:**
  - backend `test_one_clip_settle_pins.py` 37/37 (the reviewer's reproductions fail on 9e78d98); full backend suite 2035 passed, 85 skipped;
  - `test-runners.sh` 98/98 at the exact head;
  - watchers: `r4-a20-settle-mocktest` 27/27 (adds grant-throws-after-create and remove-only-without-id) and `r4-b7-mocktest` 29/29.

## v15 (A20.5 review 3 on ee9b337: no High left; four Mediums addressed)
- **Recovery wins the race:**
  - Closing a never-created GUID writes a tombstone (`~/r4-b7-reader/cancelled-<guid>`) under the shared lock.
  - Grant refuses a cancelled GUID, and any GUID that already has a closure record.
- **Backend `3f1fd18`, bundle sha256 `d6d8c60d8773ba9d9bb8fb5e3cf140bb89628f04c7d832730f108f6d561d6506`:**
  - The Fal read deadline is absolute through body consumption: a page that finishes late is rejected.
  - The bound finalization write is sent once (`retry_total=0`), and a lost acknowledgement is reported as `finalize: uncertain`.
  - Ctrl-C or any interruption keeps the tracked write phase: a possibly-sent batch is `ledger: uncertain`, with "reconcile read-only, never re-run settlement".
- **Offline results:**
  - settle pins 42/42; backend 2040 passed, 85 skipped;
  - `test-runners.sh` at the exact head (adds R1–R3);
  - watchers 27/27 and 29/29.

## v15.1 (A20.5 review 4 on ea99a73: no High; three Mediums addressed in the backend)
- **Shell scripts:** unchanged. (At v15.1) 0025 and its harness pinned bundle `r4-b7-backend-d943230.tar.gz`, sha256 `c97c7954bc7a2add530b2c1a813f33566b9e7e5233f6868d18e93e23380670e7`.
- **Backend `d943230`:**
  - One cancellable deadline per Fal page (worker thread; the caller waits only the remaining time and closes the response on expiry).
  - The completion send is bound at dispatch (`raw_request_hook` refuses a late send; connection and read timeouts get the remaining time).
  - After dispatch only a 412 is a definite rejection; anything else, including a 500 or Ctrl-C, is `finalize: uncertain`.
- **Offline results:** settle pins 49/49; backend 2047 passed, 85 skipped; `test-runners.sh` 101/101; watcher 27/27.

## v15.2 (A20.5 review 5 on 9bdc465: no High; two Mediums and one Low addressed in the backend)
- **Shell scripts:** unchanged except `test-runners.sh` now checks the settle bundle against its fixed hash. 0025 and its harness pin bundle `r4-b7-backend-399fe73.tar.gz`, sha256 `cb1bf58053b7b51e6542578f7f724e9bf6c1d713eb4d34ad636edbc016e9df16`.
- **Backend `c3d8e74` + pre-review fixes `399fe73`** (the completion never follows a redirect; a replay reports applied; 1 KiB Fal chunks):
  - On the page deadline the caller only flags the page abandoned and returns; the reading thread closes the response (a caller-side `close()` waited on the buffered reader's lock). Tested on a real loopback trickle stream with requests 2.34.2 / urllib3 2.8.0.
  - The completion's connection and read timeouts are set inside the dispatch hook, from the time left at that moment, on the request's transport options; under 2 s left the send is refused. Tested through the real azure-data-tables 12.7.0 pipeline.
  - Ctrl-C after an acknowledged completion reports `finalize: applied` with the no-rerun instruction.

## v16 (A20.5 review 6 on 800ccdb: no High; two Mediums and three Lows addressed) + A12 playback window
- **Bundle:** 0025 and 0026 both pin `r4-b7-backend-4d5ef7b.tar.gz`, sha256 `090d9be0d4a29509b6fb0bda53988700d05db8fb464a024ca650f90e60d3fade` (backend `4d5ef7b` = `f23e5d4` + API Dockerfile `COPY deadline_send.py` + the pre-review fixes: the guard is a per-retry policy checked at every pass, including an auth-challenge resend).
- **Backend `f23e5d4`:** one deadline mechanism (`deadline_send.DeadlineSend`) for the ledger batch and the completion: at most one send, no retries or redirects, never under 2 s left or after the caller gave up, and one total deadline for the caller. Lows: no late Fal GET; a Ctrl-C during output teardown keeps the known result; the 412 message says never repeat the settlement command. Also carries A12's read-only `one_clip_playback_check.py` (`c3f02bc`).
- **0025:** the hold message says never repeat the settlement command; reconcile read-only.
- **New: 0026 (A12, read-only)** `0026-r4-a12-playback-window.ps1 -Approve PLAYBACK-A10-WINDOW`: define/verify reader → grant reader (planned GUID) → `b7-playback.sh` (job row, intent, settlement receipt, private download + hash + one-clip validation, anonymous GET refused) → remove always. `b7-wsl.sh` is unchanged.
- **Harness:** `r4-a12-playback-mocktest` (27 cases); `test-runners.sh` adds P1–P6 for `b7-playback.sh`.

## v17: D61 / Q-C evidence upload window (0027), built, not run
- **`0027-r4-r3-evidence-upload-window.ps1 -Approve UPLOAD-R3-EVIDENCE-WINDOW`** (one command):
  1. **container:** `r3-evidence` is created with public access off only if absent, then verified private by exact ID. It is never changed or deleted.
  2. **grant:** the existing writer role (blob read/write/add, no delete) on `r3-evidence` only, deadline-conditioned, with the planned GUID recorded before the grant.
  3. **upload:** the local set must match the A18-pinned manifest (`9143bb2d…4e3e`, 68 files, nothing extra). The upload uses `--overwrite false`, and an existing blob must already match. All 69 blobs are then read back in full and compared.
  4. **remove:** always, by exact ID.
- **`ev-role.sh`** is `b7-role.sh` v15 with the scope, state folder and cross-window check overridden after sourcing the unchanged `b7-common.sh`, and no define mode. **`ev-upload.sh`** holds the container and upload modes. Both share `~/.r4-b7-window.lock`. An evidence grant is refused while any B7 receipt is open.
- **Tests:** `test-runners.sh` E1–E15 (the fake az adds container and blob commands); PC harness `r4-r3-evidence-mocktest` 28/28.
- **Residual:** `b7-role.sh` (unchanged, pinned) does not look at `~/r4-ev`, so a B7 grant is not refused while an evidence receipt is open. The shared lock still serializes every step, and the windows are run one at a time by Scott.

## v18 (A20.5 review 7 on cdd6ccc: 1 High, 5 Mediums, 2 Lows): round 8
- **Bundle:** 0025 and 0026 pin `r4-b7-backend-de0e048.tar.gz`, sha256 `ade4539552aada325ca07a3ae1e76ef0632cc837d3217c15cd1716b633411fdb`.
- **`b7-common.sh` v14:**
  - `b7_container_read_ok`: an existing unconditional role at or above `oneclip-pilot` whose actions cover `blobServices/containers/read`. That covers Get Container Properties; Scott has subscription Owner. Nothing is granted.
  - `b7_table_read_ok`: Table Data Reader or Contributor.
- **`b7-wsl.sh`:** settle and collect require container read.
- **`b7-playback.sh` v2:** container read, table read, and `--not-after` passed through.
- **0026:** requires a PASS receipt for the pinned job, with all five checks, before exit 0.
- **Harness:** five receipt cases; 32/32.
- **Retired:** 0023 and 0024 and the `r4-b7-mocktest` harness still pin `b7-common.sh` v13, so they now refuse to run. They're done and must not be rerun.

## v19 (A20.5 review 8 on 9b892be: 4 Mediums): round 9
- **Bundle:** 0025 and 0026 pin `r4-b7-backend-63045a6.tar.gz`, sha256 `9e257e7e084609be0ae024f58e23d39e136524d3555a6e1bd79f1236404227e3` (backend round 9: the first-write gate, fence on every exit, late results rejected).
- **Nothing slow runs after the temporary grant (Medium 4):**
  - `b7-wsl.sh` v10 adds `prepare-settle`; `b7-playback.sh` v3 has `prepare` and `run`.
  - **Before the grant (`0-prepare`):** runtime, fresh private bundle extraction, fresh hash-locked venv, owner-file check, sign-in, and the existing-role checks. The prepared directory (`~/r4-b7-reader/prep-settle` or `prep-playback`) is sealed with a sha256 over every file and link, the window's run id and the bundle sha. Prepare refuses if a reader grant is already recorded.
  - **After the grant:** local seal check only (same run id, same bundle, sealed under an hour ago, digest unchanged; the directory is consumed), then the grant lookup, then the Python step. Every Azure CLI call after the grant goes through a wrapper bounded by `B7_POST_GRANT_SECONDS` (180 s in total), so the wrapper always reaches exact-ID cleanup.
  - **0025 / 0026:** order is now prepare → define → grant → settle/check → remove. A failed prepare stops before define (nothing granted).
- **`b7-common.sh` v15:** `b7_prepare_bundle`, `b7_seal_prepared`, `b7_use_prepared`, `b7_prep_digest`, `b7_bound_az_after_grant`, `b7_runid_ok`. 0027 is re-pinned to it (its own scripts are unchanged).
- **Tests:** runner cases S4 (prepare before grant), Q1–Q9; harnesses add `prepare-fail` / `prepare-throws` and check the run id is the same for prepare and the post-grant step.

## v20 (A20.5 round 10, after the live 0025 hold of 2026-12-04 07:44 MT)
- **Bundle:** 0025 and 0026 pin `r4-b7-backend-94a6186.tar.gz`, sha256 `23c49d18314e624662a948b012b9e66d754c988a839f78b62de5573eb83efce8`.
  - The backend accepts Fal's real billing unit `seconds`.
  - Holds print their specific reason (`detail`).
- **0025 header:** the billing key must be on Fal's BILLING preset (a custom key with the three documented permissions got HTTP 403); the requests key needs `models:requests:read`; paste the billing key first. Shell scripts unchanged since v19.
- **0028** (new, read-only, Fal only):
  - six GETs: each key against the request record and the billing events, plus each key's key list;
  - its answers on 2026-12-04 found both causes of the hold.

## v21 (A20.5 round 11)
- **Bundle:** 0025 and 0026 pin `r4-b7-backend-a68c1fb.tar.gz`, sha256 `a3d6c98ec26a751adcf127d5781f1915b2c17e5ba4487de9b2b6eb46a75a1f84`.
  - The A10 re-run settles only Fal's exact observed billing event: every field, the fingerprint and 50¢.
  - The rotation test runs on FFmpeg 5.1.9 and asserts that the rotation was written (L-36/L-39).
- **0028 is retired:** it refuses to run (review 10). Its evidence is kept.
- Shell scripts are unchanged since v19.

## v22 (A12 / 0026 round, D106)
- **0025 is done and runs no more.** It settled live (D99). Its pins (`b7-common.sh` `036183cb…`, `b7-role.sh` `e149a4f9…`) no longer match, so it refuses to start.
- **Bundle:** 0026 pins `r4-b7-backend-40b8e94.tar.gz`, sha256 `3f40a28240fbf7aff6bc0f2cd1810e176ead6543100af45ae3f7b783a2233e05`. The build is deterministic.
  - **A12 settlement check:** the exact D99 receipt ID (`fal-billing-v1:01a2348b…:3d0d0dc1535f6303c3c4cd9d9e46a6c4`) and 50¢; the provider-request guard row; exactly one `verified_receipt_settled` audit row; all stamps inside the D99 run window (18:23:21Z–18:24:42Z).
  - **Settlement code** (Lows L-40, L-41, L-47 to L-50; not run again): an allow-listed hold detail; named reads and verifier holds; duplicate JSON keys refused; an explicit evidence policy; the three-read, zero-write acceptance test.
- **L-22:** the containers/read check compares scopes case-insensitively, follows management-group/root ancestry, and requires an effective `container-rm show` read.
- **L-34:**
  - the preparation seal covers the owner and mode of every entry;
  - the prepared directory (700) and READY (600) are checked at use;
  - the bounded az path is quoted;
  - `b7-playback.sh discard <runid>` removes only that run's preparation, and 0026 calls it after a failed define or grant.
- **M-03 / D88 Q2:**
  - any interactive sign-in happens first (`b7_login_if_needed`, a 60 s bounded check);
  - grant is then bounded at `B7_GRANT_SECONDS=150`;
  - remove has its own reserved `B7_CLEANUP_SECONDS=300`, starting when remove starts;
  - exact-ID readback retries stop at the budget.
- **Deferred to Release 5 (D106):** M-01, M-02, M-04, D88 Q1/Q3.
- **Runners:** new cases M1–M5 and L34a–e. **A12 mock harness:** discard mode; define-fail and grant-fail expect `playback-discard`.
