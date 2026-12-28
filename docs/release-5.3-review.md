# Release 5.3 for review: Build Video

Base `5825ab051a273717017bf4fb4893487a015ba331`. Built and tested offline. Not pushed, merged or deployed. The plan and the owner's decision are in `docs/release-5.3-plan.md`.

## 1. What changed
One owner action, **Build Video**, starts a video. The scheduled jobs do the rest, and the page shows the server's own record.

| Area | Change |
|---|---|
| Ledger writer | 9 commands (`prepare_build`, `open_build`, `decline_build`, `start_final_try`, `record_final`, `pending_recovery_work`, `close_stalled`, `adopt_proven_request`, `settle_never_arrived`) and 6 reads (`final`, `pending_finals`, `builds`, `build`, `open_challenge`, `tag_floor`). Protocol stays 3; contract revision `v3-rev8-2026-12-28` |
| Render job | Repeats a ledger step only when nothing was written; attests an open key check by itself |
| Collector job | Reads tags as far back as the open plan needs; finishes an open key check by itself after a complete reading |
| Settlement job | Recovers, closes and releases before it asks for the fence |
| Adopter job | Joins and records every finished video, with or without the fence |
| API | Two owner-only reads; playback uses the ledger's receipt first; one send limit per quote |
| Gateway | Relays the two reads with every field checked |
| Studio | Build Video, live status, reads that recover, Resume with nothing to copy |
| Redo shots (added 2026-12-28 by the owner) | A new quote makes only the chosen shots of a finished video and reuses its other clips |
| Demo (R91) | `tools/demo`, outside every image |

### Changes after review round 2 (commit `7a15523`: H2 open, redo required)
| Item | Change | Tests |
|---|---|---|
| H2 A Build delayed before it arrives was unknown to another browser | Showing the maximum price now registers the exact quote (`prepare_build`: project, owner, digest, expiry) and is answered only once that is on record, so Build is never offered without it. `open_build` and `approve` refuse any quote that is not registered. A fresh browser sees the registered quote. Asking for another price closes the owner's earlier unsent quote for good, with the same tombstone and account ETag as `decline_build`; a sent Build still blocks until it is decided. No extra click | `test_c_a_build_delayed_before_it_arrives_*` (the reviewer's scenario); `test_c_a_delayed_build_that_arrives_first_*`; `test_a_build_needs_its_registered_quote`; `test_a_new_price_closes_*`; `test_a_sent_or_someone_elses_*`; `test_a_build_and_a_new_price_at_the_same_moment_*`; Studio "a quote that was only priced" |
| Redo chosen shots | See below | `test_r53_redo.py`; `test_r53_redo_gateway.py`; Studio "redo" tests; browser walkthrough |

### Changes after review round 3 (commit `3f97388`, one High)
| High | Fix | Tests |
|---|---|---|
| A reused clip could change after the quote and before Build, so new shots were paid for a video that could not be joined; a redo of a redo read the current receipt, not the approved pin | One check (`_saved_clip`) for receipt, pin, path, ETag and size, used at the quote and again by `check_reused` right before every approve that is sent, retries included. It also needs each source plan complete and in this project. A failure closes the quote for good, with no hold and no send. Inherited clips are checked against the pins already approved. The full-byte checks at joining stay | `test_a_clip_that_changes_after_the_quote_*` (missing, replaced, receipt, source plan); `test_a_clip_that_changes_while_the_approval_is_being_retried_*`; `test_a_redo_of_a_redo_never_adopts_*`; `test_storage_that_cannot_be_read_*`; `test_an_approved_redo_stays_approved_*` |

### Hosted CI time limit
On `452ee12` the hosted backend job was stopped by its 25-minute limit at 78% with no failure; the 5.3 tests add about 5 minutes to a suite that already took 17 to 20. `backend-tests.yml` now allows 40 minutes. No step, test, permission or trigger changed.

### Redo chosen shots
- **Request:** the owner sends shot positions, new prompts, "silent" and optionally a new shared brief. Never clip names, receipts or prices.
- **Quote** (`_redo`, `redo_film`): the API proves the owner, reads the finished plan and pins every reused clip from its archive receipt: plan, position, bind ID, ETag, size and SHA-256. Each reused clip must still be stored under that ETag and size, or there is no quote, and this is checked again right before the approval. All of it is in the plan digest, and so in the quote digest the owner approves.
- **Money:** the quote holds only the new shots. The ledger approves, sends, bills and settles only those. It needed no change for this.
- **Joining** (`stage_archived`): each place in order. A reused clip is read under the earlier plan's receipt, which must still equal the pinned one, and all its bytes are hashed. A silent video uses no sound from any clip; its sound track is silence.
- **Result:** a new video under the new plan's own path. The earlier video, its clips and its receipt are not written to. Playback also checks the reused clips' receipts.
- **Earlier videos:** works for videos finished before 5.3, from their approval and archive receipts. A redo can be redone.
- The release's own goal is one test: `test_four_of_twelve_shots_are_made_again_and_the_rest_reused_unchanged` (shots 2, 5, 10 and 12 of twelve 10-second shots).

### Changes after review round 1 (commit `717d946`, four Highs)
| High | Fix | Tests with the reviewer's scenario |
|---|---|---|
| H1 The lost-request rule accepted readings that disagreed | `_two_agreeing_reads`: both runs must have finished under their own claims, and each must show every request and bill known by then. A contradiction discards all earlier readings. Two empty lists prove nothing | `test_d1_any_doubt_*` (19 cases, including both reproduced examples); `test_d1_a_contradiction_*`; `test_d1_two_empty_lists_*`; `test_d1_a_lost_first_shot_*` |
| H2 A sent Build was known only to one browser | `open_build` records it in the ledger before any approval is asked for. It is in the server's list, and nothing else can be opened or approved until it is decided | `test_a_sent_build_is_listed_*`; `test_a_lost_answer_is_on_the_servers_record_*`; `test_without_the_record_*`; acceptance C; Studio "a fresh browser" |
| H3 Time decided "not approved" | Only `decline_build` says it: a permanent record under the same ETag every approval needs. The settlement job makes it after the quote expires; the API makes it after a refusal. Studio never clears on "unconfirmed" or a timer | `test_not_approved_is_a_permanent_record_*` (a delayed commit loses); `test_only_the_ledgers_permanent_record_*`; `test_settlement_decides_*`; Studio "after a refusal" |
| H4 Ten failing videos could hide a new one | `start_final_try` records each try before it starts and when the next is due. Untried and newest first; a run starts no new join after 10 minutes | `test_ten_videos_*`; `test_a_run_that_dies_*` |

Found by the author while fixing H1: ordinary readings look back only 8 hours for tags, so after a day neither the proof nor the fence release would have worked except by luck with the hourly run. `tag_floor` fixes it, and the synthetic world now uses the collector's real look-back.

One visible change: a refused Build closes its quote for good, so the owner gets a fresh quote.

## 2. Flow
```mermaid
flowchart LR
  subgraph Browser["Browser (can close after Build Video)"]
    B[Build Video] ; S[Your builds] ; P[Play or download]
  end
  B -- "owner sign-in, quote, maximum" --> API
  API -- "1. save shot requests" --> T[(Shot requests)]
  API -- "2. record the Build, then approve, one commit each" --> W[Ledger writer]
  W --- L[(Ledger: plan, holds, fence, receipts)]
  R[Render job] -- "one send per shot" --> F[Fal]
  R --- W
  C[Collector] -- "requests, bills, prices, balance" --> W
  F --> C
  A[Adopter] -- "fetch, check, save, join" --> V[(Private storage)]
  F --> A
  A -- "clip and final receipts" --> W
  X[Settlement] -- "final, recover, close, release" --> W
  S -- "builds, build" --> API
  P -- "owner, plan, all receipts, stored bytes" --> API
  API --> V
```

## 3. States
```mermaid
stateDiagram-v2
  [*] --> unconfirmed: Build Video sent, no answer yet
  [*] --> rendering: approved
  unconfirmed --> rendering: approval found in the ledger
  unconfirmed --> not_approved: the ledger records it for good (after expiry or a refusal)
  rendering --> finishing: every shot final and saved
  finishing --> ready: video joined, checked, receipt recorded
  finishing --> failed: not joined within 14 days
  rendering --> failed: shot failed, price rose, send lost, clip unavailable, time limit
  rendering --> stopped: owner's Stop
  ready --> [*]
```
```mermaid
stateDiagram-v2
  state "one send" as s {
    [*] --> created
    created --> aborted_unsent: proven unsent (may try again)
    created --> sending: permission committed
    sending --> submitted: Fal's request ID recorded
    sending --> unknown: answer lost
    sending --> burned: permission answer lost
    unknown --> submitted: exactly one request proven by tag, bill and end record
    unknown --> never_received: 24 h of complete records show none (D1)
    burned --> never_received: same proof
  }
```
Only `aborted_unsent` may be followed by another send. The fence opens when the plan is closed, every send is ended or proven never received, no request is unexplained, and a later complete reading agrees.

## 4. Requirements, code and tests
| Req | Code | Tests |
|---|---|---|
| 2 Cold start | `ledger_identity.connect`, `ledger_client.check_health`, `long_video_routes._r184_call`, `longVideoBuild.mjs` (`createBuildWatch`, `readWhenReady`) | `test_b_*`; `test_jobs_wait_for_a_starting_writer_*`; `test_a_starting_writer_is_a_503_*`; Studio "a starting service is read again" |
| 7 Plan validation | Existing `make_quote`, `_approve_terms`; `ledger_studio.cutoff_for` | `test_f_a_changed_or_unsigned_build_*`; `test_a_refused_build_is_closed_*`; existing plan suites |
| 8 Pricing | `approve_preview` shown as the maximum and bound to Build | `test_f_a_price_rise_*`; `test_f_stale_evidence_*`; Studio "a named refusal" |
| 9 Funding, reserve, capacity | `approve`; `ledger_builds.readiness` | `test_f_insufficient_funds_*`; `test_readiness_*` |
| 11 Ledger readiness, evidence | `read_open_challenge`; `attest_open_check` in both jobs; `ledgerResume.mjs` | `test_both_jobs_find_and_attest_*`; `test_attesting_never_resumes_*`; Studio "Resume" tests |
| 12 Scheduling, dispatch | Existing chain; `run_lane` | `test_a_*`, `test_h_*` |
| 13 Submission checks | `_provable`, `adopt_proven_request`; `_never_arrived`, `settle_never_arrived` | `test_e_*`; `test_a_proven_lost_reply_*`; `test_an_ambiguous_lost_reply_*`; `test_d1_*` (12 doubt cases) |
| 14 Contention | `run_shot`, `_step`, `_receipt`, `stage_and_approve` | `test_d_*`; `test_a_ledger_clash_*`; `test_an_unknown_answer_is_never_repeated`; `test_the_send_window_*`; `test_approve_repeats_only_*` |
| 15 Monitoring | `read_build`, `ledger_builds._waiting` | `test_every_stage_has_its_own_word_*`; gateway build-status tests |
| 16 Progression | Existing chain; recovery | `test_a_*`, `test_e_a_lost_provider_answer_*` |
| 17 Exceptions, reasons | `_stall_reason`, `close_stalled` | `test_f_a_failed_shot_*`; `test_a_failed_shot_closes_*`; `test_a_passed_cutoff_*` |
| 18 Safety stops | Existing latches, unchanged | `test_f_an_administrator_stop_*`; `test_f_a_stop_while_*`; `test_f_conflicting_evidence_*`; `test_f_a_wrong_render_key_*` |
| 19 Spend, hold, exposure | `read_build` (`billedNano`, `holdNano`, `postedNano`) | `test_build_status_matches_*`; `test_a_*` |
| 20 Archive, integrity | Existing `archive_write_once` | `test_g_*` |
| 21 Completion | Existing `_complete_ops` | `test_a_*`; `test_final_receipt_needs_*` |
| 22 Reconciliation, closing | `v3_tick`, `sweep` | `test_h_*`; `test_settlement_closes_*`; `test_f_the_owners_stop_*` |
| 23 Assembly | `assemble_complete`, `input_cap`, `publish_pending` | `test_g_an_interrupted_publication_*`; `test_one_held_video_*`; `test_the_input_cap_*` |
| 24 Private publication | `record_final`, `delivery_receipt`, `verified_final` | `test_the_owner_plays_*`; `test_a_ledger_receipt_that_does_not_match_*`; `test_g_a_damaged_final_*`; `test_g_nobody_else_*` |
| Redo shots | `long_video_plan._film`, `long_video_routes._redo`, `ledger_studio.redo_film`, `ledger_adopter.stage_archived`, `long_video_assembly`, `LongVideoRedo.tsx` | `test_r53_redo.py` |
| R91 Demo | `tools/demo`, `backend/tests/r53_synthetic.py` | `test_r53_demo.py`; `frontend/e2e/r53-build-video.browser.py` |

Acceptance A to H: `backend/tests/test_r53_acceptance.py`. Acceptance I: `backend/tests/test_r53_demo.py`. The R90/R91 tracker text itself is not in this repository; R91 follows the wording of the 5.3 authorization.

## 5. Existing tests that changed, and why
| Test | Change |
|---|---|
| `test_r184_ledger_studio` refusals | A refusal leaves the permanent "not approved" record, holding nothing, instead of no record |
| `test_r184_ledger_studio` cutoff test | The six-hour send limit counts from when the quote was issued, so every review of one quote agrees |
| `test_r184_protocol_v3`, `test_r184_ledger_studio`, `test_r53_*` | Approvals register their quote first, as Studio does; a refused quote no longer shows a price |
| `test_r52_intake_scopes` | The redo route is in the matrix; it uses the existing quote scope |
| `test_r184_export` | The ledger's `final` is read first |
| `test_r184_adopter_main`, `test_r184_v524_prompt_close`, `test_r184_ledger_runners`, `test_r184_ledger_writer_service` | Fakes and exact lists know the new calls |
| `test_r60_happywan_paid_plan` | Its dummy ledger must now accept the final receipt; the assertions stay |
| Gateway setup status, Studio `r184Ledger`, `r522DownloadComponent` | New `check` field and modules |
| Browser `long-video-stop`, `long-video-model-quotes` | Already failing on the base: they assumed Wan 2.6 is the default model |

## 6. Known limits
No open High is known to the author. Independent review is still required.

**Medium**
1. **D1 loosens one money rule** (owner's decision). Please review `_never_arrived` closely.
2. If a send permission is lost, or a send never reaches Fal, the next build waits about a day.
3. If the adopter is down from a shot's end until two hours after the six-hour limit, the plan closes and that paid clip is not collected.
4. The adopter also finds complete plans from the 14 days before the rollout. It re-joins them and records a receipt only if the result matches the stored video. If not, it reports `final_conflict` and tries less and less often, at most daily, until the 14 days pass. The old video still plays from its setting.
5. If the joining software changes between storing a final video and recording its receipt, the re-joined file may differ and the plan stays on "Finishing", then "Did not finish". The stored video is never overwritten.

**Low**
1. A shot takes about ten minutes even when Fal is faster, because the jobs run every five minutes. This is the approved schedule.
2. The build list shows the newest 50 plans of a project.
3. A project with several owners shows each owner every build's status. Playback stays with the owner who made the quote.
4. A lost Build answer that was not approved blocks the next build for up to about 15 minutes. With several owners, one owner's unsent quote blocks another's for the same time.
5. The page shows Fal's charge, not the higher amount the ledger books for a finished shot.
6. The gateway passes on refusal reasons for actions, not for status reads.
7. A redo keeps the model, the shot lengths and the order. The old prompts are not shown; the owner writes the new ones in full.
8. A reused clip changed after the approval is still caught only when the video is joined; the new shots are then paid and kept.

**Not tested here:** real Azure, Entra, Fal or their timing; the packaged images; the collector's real Fal reader inside the end-to-end tests (its own suites cover it); screen readers and phones.

## 7. Deployment plan (not authorized, not run)
No Bicep, schedule, permission or storage change. Each step needs the owner's approval.

1. Wait until no build is open. Record all image digests and settings. The administrator stops the ledger.
2. Build the images from the approved merge commit. Smoke-test each one.
3. Deploy the **ledger writer**. Confirm its health and contract revision 8. Older jobs keep working with it. The older API cannot approve against it, so keep the ledger stopped until step 5 is done.
4. Deploy the **worker image** to settlement, collector and adopter, then the render job. *The new render job ends the current activation.*
5. Deploy the **API**, then the **gateway with Studio**. Until the gateway is updated, the Ledger setup page cannot show its status.
6. The owner renews the activation in Studio with a new render key, then selects **Resume the ledger**. There is nothing to copy.
7. Read-only checks: status, builds list, the two existing videos still play.
8. A live build needs its own approval and maximum.

**Rollback:** stop the ledger, then redeploy the recorded digests in reverse order: gateway, API, jobs, writer. The new ledger rows and fields are extra and older code ignores them. Two effects remain: a video published only by 5.3 needs the old receipt setting to play again, and a plan with a send settled under D1 would hold the older fence. So do not roll the writer back while such a plan still holds the fence. The previous render job also needs a new activation.
