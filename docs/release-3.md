# Release 3: one owner-operated paid Fal pilot on Azure (dev)

Source release from protected main at `93e69df496a61127b671ef716deea93981b43966`. It records the pilot's live outcome; it does not enable any paid path. Every paid and live switch stays off by default.

## What is in this release
Everything was merged through reviewed pull requests. #98 through #103 were each reviewed independently before merging.
- **One-clip paid lane (Wan 2.6, 5 s, 720p, 50¢):**
  - authenticated intake for one owner (`POST /projects/{id}/one-clip-jobs`), off by default;
  - a USD reservation that is fenced before any provider request;
  - a single-POST submission ledger, then GET-only polling;
  - strict local media validation, and writing to private storage;
  - owner-run settlement that requires two read-only Fal keys, entered at a hidden prompt and never stored.
- **Pilot worker job:**
  - a separate job (`infra/one-clip-pilot-job.bicep`) with one replica, no retries and a 1,800 s limit;
  - deployed with `--check` by default and every paid switch off;
  - the image is pinned by digest.
- **Start-template tool** (`scripts/one_clip_start_template.py`): builds the exact execution body for the one paid start from the live job's shape.
- **Budget tooling** (`backend/budget_limit_cli.py`) and the live Entra path (v2 delegated token, owner-only intake, IPv4 /32 ingress during intake only).

CI on this main commit: Backend tests and Security checks passed.

## Live pilot outcome (2026-12-01, dev environment, synthetic prompt)
**Verdict: HOLD.** The one paid provider request succeeded, but the pilot's own save-and-settle path did not complete.

**Worker image.** `textvideo-worker@sha256:750e19a057ae88044c59faba6c308169717f05a0c77b49b3448e1200e55ccb13`, built from `0c92318b`. The code merged after that (#101–#103) adds owner-side tools and template code that do not run inside the worker image.

**Rehearsal (no provider call).** One start with the deployed `--check` template. The execution succeeded, its template equalled the approved body, and the readiness line showed the key present and every paid switch off.

**Paid run.**
- One start with the approved body, whose fingerprint was reproduced independently. Azure's execution template equalled it.
- The worker made exactly **one** Fal request, after fencing a 50¢ reservation. Fal completed it in 46.5 s and charged **$0.50**.

**Why it is a HOLD: the media check.**
- The worker's media validator refused the result, because the MP4 does not signal a pixel aspect ratio (SAR and DAR unspecified). The validator requires an explicit 1:1 SAR and 16:9 DAR.
- Every other check passed: H.264, 1280×720, yuv420p, 5.0 s, AAC, and the container shape.
- The clip was collected by hand with one read-only result GET, so no second request was made.

**Settlement: deferred.** The settlement tool requires the stored, verified artifact. The 50¢ reservation stays fenced to the request until a fixed validator stores the clip.

**Not a fault in:** transport, storage, permissions, or the one-start design. No second start or second provider request occurred.

## Deferred and follow-ups
- **Validator fix** (later release, reviewed):
  - accept an unspecified SAR when the coded size is exactly 1280×720, or re-mux the clip with an explicit SAR;
  - then a GET-only collect run, which makes no new provider request;
  - then the normal two-key settlement.
- **Owner-script hardening:** time-bounded verification reads, stricter local records, and binding of the paid prerequisite. These were reviewed findings, accepted as residual risk for this pilot.
- **Worker diagnostics:** the worker reports every stop after admission as one generic line. Keep the line free of secrets, but make the cause class visible.
- **Cleanup** of the dev pilot resources follows the teardown inventory, with each removal approved separately.
