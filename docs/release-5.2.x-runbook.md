# Release 5.2.x runbook

For the operator of the long-video system as released in v5.2.4. Every step that changes Production, handles a key or spends money needs the owner's own approval at that moment. This document grants none.

Script names refer to `deploy/r184`. Their status and hashes are in `release-5.2.x-scripts.csv`. **Those scripts are pinned to the live state of their day.** Check the pins, or make a new reviewed copy, before running one again.

## 1. Rules that always apply
- One change at a time, by script, from the private operations folder. Compare the SHA-256 with the approved one first.
- Run `-CheckOnly` first where the script has it. It changes nothing.
- A stop is a result. Do not edit the script, skip the check or start the job by hand to get past it.
- Keep every receipt, log and rollback file. Later scripts read some of them by hash.
- Keys are typed by the owner, only into the vault portal. Never into a script, a chat or a file.
- Never resend a shot with an unknown outcome.

## 2. Test procedure
Run all of this on the exact commit, before review.

| Check | Command | From |
|---|---|---|
| Backend | `python -m pytest -q` | `backend` |
| Gateway | `python -m pytest -q tests` | `gateway` |
| Studio | `npm ci`, `npm test`, `npm run lint`, `npm run build` | `frontend` |
| Studio browser race | `node e2e/run-browser-race.mjs` | `frontend` |
| Paid-path and secret tripwire | `python scripts/security_invariants.py` | repository root |
| Workflow isolation | `python scripts/check_ci_isolation.py --root .` | repository root |
| Deployment governance | `python scripts/check_azure_deployment_governance.py` | repository root |

- `test_dispatch_deployment_readiness.py` needs the Bicep tool. Without it, 12 tests fail.
- Some tests are skipped without Azurite or special video files.
- Read the exit code of every command, not only its last lines.
- **Deployment scripts:** parse them with PowerShell 7, then rehearse every stop and pass case against simulated cloud responses. The simulators are in the private archive.
- **CI must pass on the final PR head** before a merge.

## 3. Release
1. Freeze the commit. Record the commit, tree and changed files.
2. Independent review. Any open High blocks the release.
3. The owner approves the push, the merge and the tag.
4. Merge without rewriting history. Tag the merge commit. Never move an existing tag.

A release changes nothing live.

## 4. Deploy a new worker image to the collector and settlement
1. Make the build context from the released commit and record its SHA-256.
2. Fill `deploy/templates/release-5.2.x/worker_image.ps1.template`, have it reviewed, then run it. It ends with the Production registry read back as private.
   - If it says `REGISTRY NOT PROVEN PRIVATE`, stop everything else and use the recovery command in the receipt, with approval.
3. Verify the receipt: the tested, pushed and imported digests must be equal.
4. Fill, review and approve the rollout template. Run it with `-CheckOnly`.
5. The owner stops the ledger in Studio. No plan may be open.
6. Run the rollout. Expect 15 to 25 minutes. Do not use Studio while it runs.
7. Verify the receipt says `PASS`. Then follow section 5.

**Rollback:** each job's old template is saved before its change. The receipt holds the exact command. Use it only with approval, one job at a time, then read the job back.

Other parts: a new writer, API or Studio image follows `p13a_images.ps1` and `p13b_rollout.ps1`. A new lane image ends the activation and needs section 5 in full.

## 5. Verify and resume the ledger
1. Studio, **Ledger setup**: refresh the status.
2. Run the key check without an ID: `key_reverify.ps1.template`, filled and approved. It does its slow checks first, then prints `READY`. `p13e_attest.ps1` in `deploy/r184` is pinned to the images before v5.2.4 and stops.
3. Only then start an activation check in Studio with purpose **reverify**. It lasts 15 minutes. Write its ID into the one file that the script names. Wait for `RESULT: PASS`.
4. In Studio, choose **Resume** with the same ID, soon after the PASS. The evidence ages out in 10 minutes. The owner confirms with sign-in.
   - **Confirm in the first 15 seconds of a minute.** While the every-minute collector run is in progress, the ledger refuses with `evidence_incomplete` and writes nothing. Preview again and confirm early in the next minute.
   - If the API was asleep, refresh the status first and wait for the answer.
5. Refresh. Admission and dispatch must both be open, and the activation active.

## 6. Make a video
1. In Studio, enter the shared brief and the shots. Get a quote. It is free and lasts 10 minutes.
2. Check the number of shots, the total seconds and the maximum cost.
3. The owner reviews the hold and approves it with owner sign-in. **This is the spend approval.**
4. The schedules do the rest: one shot at a time, each saved and billed before the next is sent. Allow 1 to 2 hours for 12 shots.
5. When the plan is complete, run `p13j_final_receipt.ps1` with the quote ID. If it stops with `assembly_inputs_exceed_cap`, run it with `-LargeInputs`.
6. Studio, **Download a finished video**. The plan does not have to be closed first.

## 7. When something is wrong
| Sign | Do this |
|---|---|
| Anything unexpected while rendering | The owner stops the ledger in Studio. No new shot is sent; one already sent may still be billed |
| A send has an unknown outcome | Wait for the provider's records. Never send it again |
| A shot is late by one or two runs | Wait. The next five-minute run tries again |
| Studio or the API does not answer | Refresh once. They may have been asleep |
| A finished plan stays open | v5.2.4 closes it by itself within minutes. If it stays open, read the settlement log; do not force it |
| Requests and bills differ | Leave the ledger stopped until the difference is explained |
