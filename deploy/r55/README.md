# Release 5.5: rollout (R213 to R219)

Nothing here runs by itself. Every run needs ADMIN's approval of exactly the plan and the engine, each by its SHA-256.

| File | What |
|---|---|
| `Rollout.psm1` | The engine. Knows nothing about one release |
| `rollout.ps1` | Starts it |
| `read_start.ps1` | Reads how every part is now, for the sealing. Only reads |
| `plans/0-older-revisions.json` | Before everything: switches off the API's older revisions that nobody visits but that are still active (about 15 on Dec 31, 2026). Nothing is deleted. Plan 3 refuses to start while one is there |
| `plans/1-mp4.json` | First part: voice job, API, Studio; then the switches for the one file and the HD voices |
| `plans/2-ledger-and-jobs.json` | Second part: ledger writer, settlement, balance reader, clip-saving job, rendering job |
| `plans/3-saved-clips.json` | The library, when it is to be switched on |
| `plans/4-voice-every-minute.json` | The voice job looks every minute instead of every five. Last, and only as described below |
| `plans/5-content-check.json` | The content check, first in the voice job, then in the API; then ADMIN's release of a held item, which stays left out until his fresh sign-in was proven live |
| `back/r246.json` | The way back from the lasting Fal record (R246), when it was switched on. Never automatic |
| `voice_job.ps1` | Watches what the voice job really costs; the way back to every five minutes |
| `checks/*.py` | Six programs that only read. They run inside existing jobs and print one line |
| `keys/` | Lane 3: the Fal keys |
| `../../tools/rollout/seal_plan.py` | Fills a plan with the real values and seals it |
| `../../tools/rollout/rehearsal/` | The stand-in for Azure, and the comparison of old and new programs (`wire_compat.py`) |

## Before the first run
1. Images are built, tested and imported; their receipt is reviewed.
2. What makes something new or gives a right has its own script and approval. It is not part of a plan.
3. Read, with approval: `read_start.ps1 -Plan plans\1-mp4.json -Subscription <id> -Out start-1.json`. It holds every part whole: settings, identity, profile, network, start rule, active revisions, visitors. Put images, addresses and the log workspace's ID into `values.json`, one file for each plan. No secret belongs there.
4. `python tools/rollout/seal_plan.py deploy/r55/plans/1-mp4.json values.json 1-mp4.sealed.json --start start-1.json`. Parts that stay off: `--leave-out <step>`. Sealing refuses if a new switch is already there, or if a step that stays needs one that is left out and not installed.
5. ADMIN presses Stop for the voice services and both stops of the ledger are set. The script proves this; it never presses or lifts a stop.
6. `rollout.ps1 … -CheckOnly`, with its own approval. It changes nothing, but starts two short runs of existing jobs. It shows that the script works there. **It is no proof for an install days later;** the install proves everything again.

**Each plan is read and sealed when its turn comes,** because its start is the end of the one before. So each plan needs its own approval of its hash.

**Order of the plans:** 0, 1, 2, 3, 5, then the keys. Plan 4 whenever its conditions hold, after plan 1. In plan 5 `CLIPS_ANSWER` is `404 segments_off`, or `401 identity_required` once plan 3 ran. In plan 3 `KEYS_ANSWER` is what the API answers a stranger on the keys page: `404 not_found` while it is off, `401 identity_required` once it is on.

## Every minute (plan 4)
Azure has no limit for what the job's starts cost in a day. ADMIN's limit is $11 a day, knowing that the worst case is $77.76. So it stays at five minutes until the watching works:
1. `voice_job.ps1 -Look -Folder <dir> …` runs every 30 minutes, by Windows' Task Scheduler on ADMIN's main PC, which must not sleep. One look reads only. Start it at least a day before plan 4, until it says `OK`.
2. Plan 4 is sealed and run. Right after it `voice_job.ps1 -Back` shows the way back with its SHA-256; ADMIN approves it then, so that it is ready.
3. **`BACK`** (two runs at once, or more than $11 in a UTC day or in the last 24 hours): go back at once, `voice_job.ps1 -Back -Approved <sha256>`. **`HOLD`** (something is not known) twice in a row: the same. Nothing goes back by itself.
4. The watching ends when R222 replaces the schedule. The amounts are our own count at the list price, not Azure's bill; the cost report of Azure is compared once a week.

## What it guarantees
- **It begins only from the approved state,** whole, not only from the approved images.
- **One change at a time, each sent once.** A lost answer is looked up. A change that never arrived stops the run and is never sent again: what is left becomes a new plan, sealed from a new look, with `--leave-out` for the steps that are done.
- **New programs and settings are tried first:** a job's new image and settings run once as a check that only reads, before the job itself gets them. A new API revision is checked before it gets visitors.
- **A replaced revision is proven stopped twice, five minutes apart, before the next step.** Only Studio's old page is proven once, as the last step of its stage: old Studio and new API work side by side.
- **Azure's list of runs is not simply believed.** Microsoft confirmed in June 2026 that it can hide new runs. It counts only while it shows a run that the script started itself a moment ago.
- **Right before each change:** the ledger is stopped, idle and unchanged, the voice services are stopped and empty (both proven within the last five minutes, counted from the start of the proof), every part is as this run left it, no run of the job is at work, the registry is private, the way back is saved. The last look at all parts is at most 60 seconds old when the change is sent; if writing the checkpoint took longer, the change is withdrawn and everything is looked at again.
- **After each change:** exactly the planned settings, the new revision healthy with the right share of visitors, its checks, the ledger again.
- **A stop** names its cause and the last checkpoint. Going on needs `-Continue <that hash>`; everything that was done is compared with Azure first.
- **Not kept:** secrets, prompts, keys, whole logs. Evidence holds only the fields that the plan names.

## Way back
`back-<step>.json` holds each part exactly as it was. Going back is never automatic. It is its own decision and its own plan, because some steps have no safe way back (`v5.5-design.md`, section 4): the ledger writer never goes back, and Studio and API not to plain 5.4.4 once a video with the one file exists.

**The content check (plan 5).** Before it, with approvals of their own: Azure's Content Safety service exists, and the identities of the API **and** of the voice job may use it. `SAFETY_ADDRESS` is its address, the prices are in millionths of a dollar (texts and pictures for a thousand, sound for an hour). `SAFETY_SINCE` is the moment in which ADMIN pressed Stop for the voice services before this plan, with offset: every video finished after it needs a check, so it must lie neither in the future nor before the last finished video. It is kept for good. The first step tries the new settings in the voice job and asks the service about one harmless sentence, which costs less than a tenth of a cent; **it is the only paid call of the rollout.** Whether the API's identity may use the service is seen only at the first new video; until then a wrong right refuses new work and lets nothing through. To leave ADMIN's release out: `--leave-out api-release api-release-visitors api-release-old-off`. It is added later with the same plan, leaving out the first four steps; sealing proves that they are installed.

**The way back from R246 (`back/r246.json`).** Switches only; no program goes back. First the balance reader reads the old list of every ID beside the record. Then the writer's own facts (`back` in the read `coverage`) must all be true, read twice, under both stops. Then the reader goes back to the old list alone and must read it whole three times in a row. Only then does the writer go back to the old rule. Any fact that is false or missing ends it: the ledger stays stopped and is repaired forward. To install the programs of 5.4.4 again is not part of it and would need its own proof and review.

**The bin (plan 3).** Every API of 5.5 reads one lasting row before a saved clip goes into a new plan, whatever its setting says. An API of 5.4.4 does not know that row. So plan 3 first proves that the API that runs is of 5.5 and the only active one. **Every API of 5.5 needs `STUDIO_VERSIONS_TABLE_ID` from its first start:** the whole Azure name of the approved table, `/subscriptions/…/storageAccounts/<account>/tableServices/default/tables/<table>`. Without it, or if it does not fit the table that the API opens, no new plan may use a saved clip. A way back to an API of 5.4.4 needs these proofs while the ledger is stopped: `checks/bin.py` with that same name: no clip is in the bin, and the plans that hold clips, by their numbers; `checks/holds.py money`, in settlement's job about exactly those plans: none is at work, none could still be approved, and `"idle": true`, which says that both Stops are set and that nothing of any plan is held or in doubt; `checks/holds.py files`, in the clip job: which of them have a receipt. `tools/rollout/clips_way_back.py` compares the three answers plan by plan and names everything that is not proven. Besides, every API of 5.5 must be proven stopped. **There is no such plan in this folder; it would need its own review.**

## Time
Measured at 5.4.4 (Dec 31, 2026): 69 minutes for four changes, about 20 check runs one after another. Here the two checks run together, and one proof serves the end of a step and the start of the next. Since review V14 the quiet minutes no longer overlap the next step: the first plan has two such pauses, so ten minutes of its time are fixed. **The goal of 30 minutes is not proven before the install and has become harder**; the receipt shows for each phase what was waiting, what were calls to Azure, and what was the script's own time.
