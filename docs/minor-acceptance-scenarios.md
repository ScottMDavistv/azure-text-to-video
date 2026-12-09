# Queued acceptance cases: R29 and R50

These are written cases, not results or permission to run. Keep their outcomes
separate from the 4.4 paid pilot. No use of live provider or Azure credentials
is needed to review the code or fixtures.

## R29: spelling suggestions and project vocabulary (future Studio walkthrough)

- **Target:** Signed-in owner on the exact Studio release candidate, in a
  disposable project authorized for synthetic drafts. The fixture project's
  approved vocabulary contains the exact entry `Starvng Man Design`
  (`approvedTerms` is the JSON list `["Starvng Man Design"]` on the project
  record). The misspelling is intentional: it is not in the default approved
  list and is known to have a dictionary correction. Use an existing fixture
  with those terms, or request separate fixture approval before provisioning it.
  Do not add the fixture term to the application-wide default list.
- **Prompt:** `A slow camra pan acros a gray cube for Starvng Man Design`.
- **Baseline/control:** A future run of the offline composer fixture should show
  that `Starvng` is flagged when only the default vocabulary is supplied,
  and that the same token is not flagged with the project term supplied.
- **Steps:** Create one synthetic draft without confirming or queueing. Wait
  for the same project's vocabulary response to show its approved terms
  (`GET /projects/{project_id}/vocabulary`: 200, `source: "project"`, term
  present), then inspect **Possible spelling fixes**. Check that the full draft
  prompt still equals the input. Select **Keep as written** for `acros`;
  verify the prompt does not change and no draft revision was sent. Select
  **Use “camera”** only for `camra`; the draft and same-job readback must now
  equal `A slow camera pan acros a gray cube for Starvng Man Design`. Leave
  the draft unconfirmed and unqueued.
- **PASS:** The suggestions include `camera` and `across` but do not flag
  the approved term. Viewing and dismissing a suggestion each sends zero
  revisions; accepting one sends exactly one. Only the accepted occurrence
  changes and the approved term remains byte-for-byte intact. No confirmation,
  queue action, provider call, or spend.
- **FAIL:** Any spontaneous edit, unexpected revision, approved term flagged or
  rewritten after the vocabulary loads, wrong draft scope, or confirm/queue.
  Mark **not verified** if the approved vocabulary or draft readback cannot
  be established; a missing suggestions list is not protection evidence.
- **Evidence:** Candidate, UTC time, opaque project/job references and sanitized
  observed outcomes. Keep credentials, auth headers, and raw browser captures
  out of the report.

## R50: one 15-second clip, media and request-level settlement

The new 15-second test parameter in
`backend/tests/test_studio_one_clip.py::test_configured_render_preserves_old_hold`
uses a local 1280x720 H.264 MP4 color fixture, in-memory storage and a fake
provider. It retains the former 10-second parameter. It covers the local Studio
lane, not the hosted one-clip pilot, which is still pinned to five seconds.

- **Offline PASS:** Quote and approval bind 15 seconds / 150 cents and the
  fake provider receives exactly one 15-second request. The media validator
  accepts the fixture at the agreed duration and the authenticated stored
  download is byte-identical. Zero or 10 reported billed seconds leave the
  reservation intact, without posting a charge. One matching request-level
  event settles 150 cents; replay reads the result without charging again.
  The pre-existing five-second hold stays untouched.
- **Offline FAIL:** Shorten the clip to fit a limit, dispatch more than once,
  publish differing bytes, settle inconsistent usage, change the older hold,
  or spend/reserve the wrong amount.

**Future live proof (not part of this writing pass):** Run only in a separately
approved local owner lane that actually allows a 15-second request. Confirm
current model, resolution, price, project/global available cents and seconds,
and separately bound setup, execution and closeout costs. The fixture rate
implies 150 cents for the provider alone; a five-second or $1 approval does
not authorize it. If the candidate is the five-second hosted pilot, stop
rather than relaxing its limits.

Submit one rights-cleared 15-second / 720p job. Verify the exact approved job
and one matching provider request, playable private video near 15 seconds
(the validator uses ±0.2 s), and the download's byte count and SHA-256 against
the private artifact record. Match the provider terminal status and
request-level billing event to the same request ID, quantity 15, unit seconds,
approved unit price and arithmetic; verify one settlement and the single
credit to used duration. A true full discount can settle zero cents when the
correct nonzero usage is verified. Zero usage, different quantity, missing or
ambiguous evidence, or any prior unresolved submit outcome is HOLD: do not
resubmit, manually release the reservation, or treat a dashboard total as
request-level proof.
