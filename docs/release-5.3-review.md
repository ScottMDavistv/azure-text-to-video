# Release 5.3 for review: Build Video

Base `5825ab051a273717017bf4fb4893487a015ba331`. Built and tested offline. Not pushed, merged or deployed. The plan and the owner's decision are in `docs/release-5.3-plan.md`.

## 1. What changed
One owner action, **Build Video**, starts a video. The scheduled jobs do the rest, and the page shows the server's own record.

| Area | Change |
|---|---|
| Ledger writer | 5 commands (`record_final`, `pending_recovery_work`, `close_stalled`, `adopt_proven_request`, `settle_never_arrived`) and 5 reads (`final`, `pending_finals`, `builds`, `build`, `open_challenge`). Protocol stays 3; contract revision `v3-rev6-2026-12-28` |
| Render job | Repeats a ledger step only when nothing was written; attests an open key check by itself |
| Collector job | Finishes an open key check by itself after a complete reading |
| Settlement job | Recovers, closes and releases before it asks for the fence |
| Adopter job | Joins and records every finished video, with or without the fence |
| API | Two owner-only reads; playback uses the ledger's receipt first; one send limit per quote |
| Gateway | Relays the two reads with every field checked |
| Studio | Build Video, live status, reads that recover, Resume with nothing to copy |
| Demo (R91) | `tools/demo`, outside every image |

## 2. Flow
```mermaid
flowchart LR
  subgraph Browser["Browser (can close after Build Video)"]
    B[Build Video] ; S[Your builds] ; P[Play or download]
  end
  B -- "owner sign-in, quote, maximum" --> API
  API -- "1. save shot requests" --> T[(Shot requests)]
  API -- "2. approve, one commit" --> W[Ledger writer]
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
  unconfirmed --> not_approved: quote expired 2 minutes ago and no approval exists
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
| 7 Plan validation | Existing `make_quote`, `_approve_terms`; `ledger_studio.cutoff_for` | `test_f_a_changed_or_unsigned_build_*`; `test_a_refused_build_can_be_tried_again_*`; existing plan suites |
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
| R91 Demo | `tools/demo`, `backend/tests/r53_synthetic.py` | `test_r53_demo.py`; `frontend/e2e/r53-build-video.browser.py` |

Acceptance A to H: `backend/tests/test_r53_acceptance.py`. Acceptance I: `backend/tests/test_r53_demo.py`. The R90/R91 tracker text itself is not in this repository; R91 follows the wording of the 5.3 authorization.

## 5. Existing tests that changed, and why
| Test | Change |
|---|---|
| `test_r184_ledger_studio` cutoff test | The six-hour send limit counts from when the quote was issued, so every review of one quote agrees |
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
4. The adopter also finds complete plans from the 14 days before the rollout. It re-joins them and records a receipt only if the result matches the stored video. If not, it reports `final_conflict` on each run until the 14 days pass. The old video still plays from its setting.
5. If the joining software changes between storing a final video and recording its receipt, the re-joined file may differ and the plan stays on "Finishing", then "Did not finish". The stored video is never overwritten.

**Low**
1. A shot takes about ten minutes even when Fal is faster, because the jobs run every five minutes. This is the approved schedule.
2. The build list shows the newest 50 plans of a project.
3. A project with several owners shows each owner every build's status. Playback stays with the owner who made the quote.
4. The gateway passes on refusal reasons for actions, not for status reads.

**Not tested here:** real Azure, Entra, Fal or their timing; the packaged images; the collector's real Fal reader inside the end-to-end tests (its own suites cover it); screen readers and phones.

## 7. Deployment plan (not authorized, not run)
No Bicep, schedule, permission or storage change. Each step needs the owner's approval.

1. Wait until no build is open. Record all image digests and settings. The administrator stops the ledger.
2. Build the images from the approved merge commit. Smoke-test each one.
3. Deploy the **ledger writer**. Confirm its health and contract revision 6. Older jobs keep working with it.
4. Deploy the **worker image** to settlement, collector and adopter, then the render job. *The new render job ends the current activation.*
5. Deploy the **API**, then the **gateway with Studio**. Until the gateway is updated, the Ledger setup page cannot show its status.
6. The owner renews the activation in Studio with a new render key, then selects **Resume the ledger**. There is nothing to copy.
7. Read-only checks: status, builds list, the two existing videos still play.
8. A live build needs its own approval and maximum.

**Rollback:** stop the ledger, then redeploy the recorded digests in reverse order: gateway, API, jobs, writer. The new ledger rows and fields are extra and older code ignores them. Two effects remain: a video published only by 5.3 needs the old receipt setting to play again, and a plan with a send settled under D1 would hold the older fence. So do not roll the writer back while such a plan still holds the fence. The previous render job also needs a new activation.
