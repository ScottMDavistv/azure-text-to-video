# Release 5.2.x closeout record

Covers v5.2.0 to v5.2.4. Prepared 2026-12-27 from `main` at `7b7a6c051d71b28b9188a845196311a0baa9d875`.

**A release in this repository is not a deployment.** Section 1 is what was merged and tagged. Section 2 is what runs.

## 1. Repository releases
Every tag is on `main` and points at the merge commit.

| Tag | Merge commit | Tree | PR and final head | Merged (UTC) |
|---|---|---|---|---|
| v5.2.0 | `d22d546def606189febf2db3bbe8760d3e551150` | `81bef65b58bb7f49727ec6e343569c8a0cd1326b` | #122, `f5c0a6dfd05c8252a32ba23bf6455e5a8a852d37` | 2026-12-14 01:58 |
| v5.2.1 | `595ff22d7bfbd0bfb0fc0d6fb8d5f9c617718c3a` | `eed07fa17cbd3e7afbaf6a3dfc33c4f547b040e7` | #123, `b269b961e1c3fd493f65d0306fddb0338bd4d0d7` | 2026-12-14 15:52 |
| v5.2.2 | `bc54864a6f2ab555df841b36ca7ed4fe1352d440` | `4e475d2adacfd32beb215e7c553f2b4ef5e272a8` | #125, `23331cb9a2e0230e31f0f7a2a74270f14649f6ea` | 2026-12-15 13:34 |
| v5.2.3 | `dcb029eb33f0e15d9eab4d01e89a000fcdf92506` | `422f8cedb171875d5ca4c670b4760c4decdf95b5` | #126, `a2005617cd13be5893981e29a859d5d2d8d97dac` | 2026-12-27 19:51 |
| v5.2.4 | `7b7a6c051d71b28b9188a845196311a0baa9d875` | `ace8e3d1b51423afc4da39dbaf577f6afcae9a8a` | #127, `a8f708846f78771b0970f51bbe088e34ed6d1803` | 2026-12-27 22:01 |

v5.2.0 is a lightweight tag. The others are annotated. PR #124 is not part of 5.2.x and is still open.

### CI on each final PR head
All four workflows passed on all five heads: backend, frontend, security and workflow isolation. The numbers are GitHub run IDs.

| Tag | Backend: main suite | Backend | Frontend | Security | Isolation |
|---|---|---|---|---|---|
| v5.2.0 | 3,869 passed, 104 skipped | 49193072910 | 49193072876 | 49193072963 | 49193072994 |
| v5.2.1 | 4,056 passed, 104 skipped | 49321632315 | 49321632398 | 49321632397 | 49325788094 |
| v5.2.2 | 4,216 passed, 104 skipped | 49545784472 | 49545784473 | 49545784481 | 49545785118 |
| v5.2.3 | 5,239 passed, 111 skipped | 52160032591 | 52160032588 | 52160032570 | 52160029856 |
| v5.2.4 | 5,259 passed, 111 skipped | 52176175085 | 52176175003 | 52176174992 | 52176175137 |

Each backend job also runs three small suites (26 tests), which passed. CI on the merge commit itself: found and passed for v5.2.0, v5.2.1, v5.2.3 and v5.2.4. No push run was found for v5.2.2.

### What each release added
| Tag | Content |
|---|---|
| v5.2.0 | Named intake scopes: long-video quotes while general intake is paused |
| v5.2.1 | Render scope, owner live stop, gateway relay fixes for long video |
| v5.2.2 | Long-video pilot prerequisites: split ledger, stamped quotes, setup job, owner download |
| v5.2.3 | R184 capacity ledger, HappyWan long video, Studio ledger setup, the deployment scripts in `deploy/r184` |
| v5.2.4 | A finished plan closes within minutes: an 8-hour billing look-back on ordinary runs, and a retried release |

## 2. Deployed runtime
**Live since 2026-12-27.** The rollout passed: both jobs run the v5.2.4 worker image, and the script proved that nothing else changed. The rollout left the ledger stopped, with nothing held or unmatched. The key check then passed on the new images, and the owner resumed the ledger at about 18:00 MT the same day. Admission and dispatch are open. No render or spend was part of this.

| Part | Source of the live image | Difference from v5.2.4 |
|---|---|---|
| Ledger writer | `65c8657` | None in the files it uses |
| API | `65c8657`, settings changed on 2026-12-27 | None in the files it uses |
| Studio and gateway | `65c8657` | Lint-only edits in one screen (`LedgerSetup.tsx`). The gateway is identical |
| Collector | `a8f7088` (v5.2.4) | None |
| Settlement | `a8f7088` (v5.2.4) | None |
| Adopter | `021906e` | Older worker. None in the files it uses |
| Render job (lane) | `f5a1888` | Older on purpose: a new image ends the current activation. Of the files it uses, only the diagnostics module differs |

Production is therefore not one build of one commit. Exact image digests, revisions and receipts are in the private archive.

**Proof of function:** on 2026-12-27 one 120-second video of 12 shots was rendered, joined and published, and the owner confirmed that it plays and downloads. There were 12 sends, none unknown and none repeated. The ledger closed with requests equal to bills.

## 3. What is in Git
- Product code and tests: `backend`, `frontend`, `gateway`.
- `deploy/r184`: 90 deployment scripts and checks, each at its final revision. Earlier revisions are in the file history.
- `deploy/templates/release-5.2.x`: templates of the v5.2.4 image build, rollout and key check, without account values.
- `docs/release-5.2.x-scripts.csv`: every script with its purpose, status, recorded result and SHA-256, as of tag v5.2.4.
- `docs/release-5.2.x-runbook.md`: deployment, test and operating procedures.
- `docs/R184-OBSERVABILITY.md` and `backend/LEDGER_WRITER_PROTOCOL.md`.
- `.gitignore` now excludes the private operations folders, because they can sit inside a local checkout.

## 4. What is not in Git
All of it is kept in the owner's private archive, with a SHA-256 for every file. Folder names are those of the archive.

| Kind | Archive folder | Why it is not here |
|---|---|---|
| Receipts, their hash files, baselines, rollback bodies | `evidence/` | Exact live state, identities and resource names |
| Run logs and read-only checks | `evidence/`, `live-checks/` | Same, plus ledger contents |
| 5.2.0 to 5.2.2 live-step scripts (numbered, never in Git) | `live-checks/` | Account values throughout; one-time steps, already done |
| Exact v5.2.4 image, rollout and key-check scripts, and the values file for the templates | `scripts/` | Account values. Templates are here |
| Superseded, withdrawn and unapproved scripts | `superseded/` | Must not be reused |
| Build contexts, including the pinned Python wheel package | `build-inputs/` | Large binaries. An exact image rebuild needs them |
| Release bundles, patches, reviews and test logs | `releases/` | Duplicate Git content, or name private paths |
| Creative brief, prompts and the commit that contains them | `private-creative/` | Private work. Never publish |
| The finished video | Production storage only | Private media; served to the owner through Studio |
| Script rehearsal simulators | `rehearsal/` | They replay recorded live responses |

## 5. Known limitations
- **No single command recreates the R184 system.** The scripts created its apps, jobs, identities and settings step by step. There is no Bicep for them.
- **`deploy/r184` contains real identifiers**: resource names, subscription, tenant and identity IDs, one egress address and the owner's sign-in name. They are not credentials, and they were public before this record. New files must not add more. Removing them from history would need a rewrite, which was not done.
- A finished video needs a manual step before Studio can download it (`p13j_final_receipt.ps1`).
- The ledger setup and its checks have short time limits and several manual steps. An activation check must finish within 15 minutes, and its ID is carried by hand.
- A shot that meets a ledger clash or a failed startup check waits for the next five-minute run.
- The API and Studio can be asleep. The first request may fail; refresh once.
- The activation has an end date. The render key and activation must be renewed before it.
- There is no manual tool to close a plan. Two attempts were withdrawn in review.

Work on these belongs to 5.3 and later, not to this record.
