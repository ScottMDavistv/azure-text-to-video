# Release 5.5: rollout (R213 to R219)

Nothing here runs by itself. Every run needs ADMIN's approval of exactly the plan and the engine, each by its SHA-256.

| File | What |
|---|---|
| `Rollout.psm1` | The engine. Knows nothing about one release |
| `rollout.ps1` | Starts it. The only file that is called |
| `plans/1-mp4.json` | First part: voice job, API, Studio; then the switches for the one file, the HD voices and the look every minute |
| `plans/2-ledger-and-jobs.json` | Second part: ledger writer, settlement, balance reader, clip-saving job, rendering job |
| `plans/3-saved-clips.json` | The library, when it is to be switched on |
| `checks/*.py` | Three programs that only read. They run inside existing jobs and print one line |
| `keys/` | Lane 3: the Fal keys |
| `../../tools/rollout/seal_plan.py` | Fills a plan with the real values and seals it |
| `../../tools/rollout/rehearsal/` | The stand-in for Azure, and the comparison of old and new programs (`wire_compat.py`) |

## Before the first run
1. Images are built, tested and imported; their receipt is reviewed.
2. What makes something new or gives a right has its own script and approval. It is not part of a plan.
3. Read, with approval: the present images, the API's present revision, the voice job's JSON, the log workspace's ID. Put them into `values.json`, one file for each plan. No secret belongs there.
4. `python tools/rollout/seal_plan.py deploy/r55/plans/1-mp4.json values.json 1-mp4.sealed.json --job voice-job.json`. Parts that stay off: `--leave-out <step>`.
5. ADMIN presses Stop for the voice services and both stops of the ledger are set. The script proves this; it never presses or lifts a stop.
6. `rollout.ps1 … -CheckOnly`. It changes nothing.

**Order of the plans:** 1, 2, 3, then the keys. In plan 3 `KEYS_ANSWER` is what the API answers a stranger on the keys page: `404 not_found` while it is off, `401 identity_required` once it is on.

## What it guarantees
- **One change at a time, each sent once.** A lost answer is looked up. A change that never arrived stops the run; only `-SendAgain <step>` with ADMIN's word sends it a second and last time.
- **Right before each change:** the ledger is stopped, idle and unchanged, the voice services are stopped and empty (both proven within the last five minutes, counted from the start of the proof), every part is as this run left it, no run of the job is at work, the registry is private, the way back is saved.
- **After each change:** exactly the planned settings, the new revision healthy with the right share of visitors, its checks, the ledger again.
- **A stop** names its cause and the last checkpoint. Going on needs `-Continue <that hash>`; everything that was done is compared with Azure first.
- **Not kept:** secrets, prompts, keys, whole logs. Evidence holds only the fields that the plan names.

## Way back
`back-<step>.json` holds each part exactly as it was. Going back is never automatic. It is its own decision and its own plan, because some steps have no safe way back (`v5.5-design.md`, section 4): the ledger writer never goes back, and Studio and API not to plain 5.4.4 once a video with the one file exists.

## Time
Measured at 5.4.4 (Dec 31, 2026): 69 minutes for four changes, about 20 check runs one after another. Here the two checks run together, one proof serves the end of a step and the start of the next, and the five quiet minutes of the old API overlap the next step. **The goal of 30 minutes is not proven before the install**; the receipt shows the time of each phase, and apart from it what was waiting for Azure.
