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
| `plans/5-content-check.json` | **Not part of 5.5.** ADMIN moved all content checks to 5.9 on January 1, 2027. Sealing refuses this plan |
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
4. `python tools/rollout/seal_plan.py deploy/r55/plans/1-mp4.json values.json 1-mp4.sealed.json --start start-1.json --receipts <receipt of 5.4.4-I1> [folder of every rollout of 5.5 so far, oldest first]`. Parts that stay off: `--leave-out <step>`. Sealing refuses if a new switch is already there, or if a step that is needed is not proven by its own receipt.
5. ADMIN presses Stop for the voice services and both stops of the ledger are set. The script proves this; it never presses or lifts a stop.
6. `rollout.ps1 … -CheckOnly`, with its own approval. It changes nothing, but starts a few short runs of existing jobs. It shows that the script works there, and whether Azure's answers and both logs hold every field that is needed. **It is no proof for an install days later;** the install proves everything again.
7. `rollout.ps1 … -NobodyElse`. That switch is ADMIN's word, see "Alone".

**Each plan is read and sealed when its turn comes,** because its start is the end of the one before. So each plan needs its own approval of its hash.

**Order of the plans:** 0, 1, 2, 3, then the keys. Plan 4 whenever its conditions hold, after plan 1. In plan 3 `KEYS_ANSWER` is what the API answers a stranger on the keys page: `404 not_found` while it is off, `401 identity_required` once it is on.

## Every minute (plan 4)
Azure has no limit for what the job's starts cost in a day. ADMIN's limit is $11 a day, knowing that the worst case is $77.76. So it stays at five minutes until the watching works:
1. **Watch first, for at least a whole day.** Two tasks in Windows' Task Scheduler on ADMIN's main PC, which must not sleep, each every 30 minutes: `voice_job.ps1 -Look -Folder <dir> -Approved <way back>` and `voice_job.ps1 -Late -Folder <dir>`. The first reads; the second only notices that the first has stopped. Both open a window and leave a file `ALERT-…txt` when something is wrong. **A PC that is switched off tells nobody.**
2. **The way back is approved before the schedule changes:** `voice_job.ps1 -Back` shows its SHA-256 while the job still looks every 300 seconds. Every look then checks that it still fits the job; if not, it says `HOLD`.
3. Plan 4 is sealed with `--looks <dir>`. Sealing refuses without 24 hours that are `OK`, with at least 40 looks and never more than an hour between two. **`BACK`** (two runs at once, or more than $11 in a UTC day or in the last 24 hours): go back at once, `voice_job.ps1 -Back -Approved <sha256> -NobodyElse`. **`HOLD`** twice in a row: the same. Nothing goes back by itself. One approval is good for one attempt; if its answer is lost, nothing is sent again until it is known what became of it (see "An open question"). Meanwhile ADMIN can press Stop in Studio: then no paid service is used, whatever Azure starts.
4. The watching ends when R222 replaces the schedule. The amounts are our own count at the list price, not Azure's bill; the cost report of Azure is compared once a week.

## What it guarantees
- **It begins only from the approved state,** whole, not only from the approved images.
- **One change at a time, each sent once.** A lost answer is looked up. A change that never arrived stops the run and is never sent again: what is left becomes a new plan, sealed from a new look, with `--leave-out` for the steps that are done.
- **New programs and settings are tried first:** a job's new image and settings run once as a check that only reads, before the job itself gets them. A new API revision is checked before it gets visitors.
- **Every replaced program is proven stopped twice, five minutes apart, before the next step,** Studio's old page too: exactly this revision by its ID, the time it was made, its image and settings; not active; no visitors by its own word and by the app's list; a list of its copies that is there and empty. For a job: every run has a proven end, before and after the change. A missing field is no zero and no empty list. Both proofs stand in the step's checkpoint.
- **Azure's list of runs is not simply believed.** Microsoft confirmed in June 2026 that it can hide new runs. It counts only while it shows a run that the script started itself a moment ago, and only if it names every run that the lasting log names, that we started, or that we proved before, in a time of at least an hour or four times the job's limit. An empty list, or one with only the newest run, is no exception. If one is missing, the script waits two minutes and stops, however short the list is. An entry in the log that could be a run of the job and that nobody knows stops it too; another job with a longer name is named in the plan under `other_jobs`. Every ended run needs times that are there, readable and in order, also one that came and went right before the change. That the ledger is stopped makes no run harmless. **What nobody can see from here:** a run that wrote nothing and that the list hides.
- **Reports are read twice:** from the run's own log at once, and from the lasting log before the stage ends. Both must be there and say the same; one alone does not count.
- **The last proof is as new as the first.** After the waiting for both logs, it is proven again that everything is stopped and idle, and both logs must show these checks too. If a proof has become older than five minutes by then, one more is made right at the end; the receipt names its two runs (`last_look`) and says `"evidence": "open"`. That ends the rollout well, but the next plan cannot be built on it yet: see "Before the next plan is sealed".
- **It begins where the last one ended.** The plan holds the hash of every receipt before it, back to exactly the receipt of the 5.4.4 install, and the last proven state of every part, also of parts that a plan in between did not name.
- **Right before each change:** the ledger is stopped, idle and unchanged, the voice services are stopped and empty (both proven within the last five minutes, counted from the start of the proof), every part is as this run left it, no run of the job is at work, the registry is private, the way back is saved. The last look at all parts is at most 60 seconds old when the change is sent; if writing the checkpoint took longer, the change is withdrawn and everything is looked at again.
- **After each change:** exactly the planned settings, the new revision healthy with the right share of visitors, its checks, the ledger again.
- **A stop** names its cause and the last checkpoint. Going on needs `-Continue <that hash>`; everything that was done is compared with Azure first.
- **Not kept:** secrets, prompts, keys, whole logs. Evidence holds only the fields that the plan names.

## Alone
Azure has no lock that stops others but not us. So there are three things, and only all together are the window in which changes are made:
1. **One lock file** on ADMIN's main PC, `.azure-text-to-video-maintenance.lock` in his user folder. Every script that changes something holds it from beginning to end: the rollout, the way back of the voice job (`Enter-OnlyOne` in `Rollout.psm1`) and the removal of the old keys (`keys/old_entries.ps1`). A second script ends at once. When a script dies, Windows gives the lock back.
2. **ADMIN's word, `-NobodyElse`:** while the script runs he is the only operator. Nobody, he included, presses Resume, Start or Stop, starts another script or a deployment, or changes anything in Azure. The ledger's own stop number, read before and after each change, shows a Resume.
3. **Azure's activity log supports it.** Every change and every start carries a number of our own, which Azure keeps. An entry without one of our numbers, or under the number of something else, stops the rollout; so does a log that does not answer. There is no PASS until the log shows each of our own changes and starts, which can take 20 minutes. It supports ADMIN's word and does not replace it. What is found foreign is found again by every later run of this rollout, from the same moment; so nothing can be built on it. If it was ADMIN himself, the 5.5 working chat decides with him how to go on.

## An open question
Each check is written down before Azure is asked, in `.r55-rollout/notes/ask-0001.json`, with a number that its run carries. **If the answer is lost, every later rollout on this computer stops there** until it is known what became of it. Three things close it: exactly one run with that number and a proven end; Azure's own log saying that exactly this question was refused (same operation, same resource, one single record, nothing beside it; the answer on the screen alone does not count); or what ADMIN found out. A list without the run, a later run and time close nothing. Never delete or move that folder.

**The same holds for a change.** If nobody knows whether Azure took it, no other plan can be sealed or run before it is settled. The same plan goes on with `-Settle -Continue <last checkpoint> -NobodyElse`, and `-Evidence` if needed. `-Settle` changes nothing: it finds out what became of everything and finishes the evidence. After any stop it is needed once before a new plan for what is left can be sealed.

**Before the next plan is sealed:** if the last run of a rollout said `"evidence": "open"`, if it stopped, or if `-CheckOnly` was run after it, the next command is `rollout.ps1 … -Settle -Continue <last checkpoint> -NobodyElse`, with the same plan. It waits until both logs show the last checks too, and changes nothing. This will be the usual case after a PASS, because Azure's logs are later than the last proof. Until it ends with SETTLED, sealing refuses. Going on with the next stage of the same plan needs no `-Settle`.

What was closed as never taken, by Azure's refusal or by ADMIN's evidence, is looked at again for a day: if Azure's log shows later that it was taken after all, everything stops.

For the third way ADMIN writes `evidence-0001.json` beside it: `note` (SHA-256 of the ask file), `number`, `outcome` (`not accepted` or `ended`), for `ended` also `run` (the whole ID), `status`, `start` and `end`, then `seen_where`, `what_it_says`, `seen_at` (UTC), `seen_by`, `reviewed_by` (two different names). It is refused if Azure's own log or the run itself says something else. The script shows the file's SHA-256; he approves it with `-Evidence <sha256>`.

## Way back
`back-<step>.json` holds each part exactly as it was. Going back is never automatic. It is its own decision and its own plan, because some steps have no safe way back (`v5.5-design.md`, section 4): the ledger writer never goes back, and Studio and API not to plain 5.4.4 once a video with the one file exists.

**The content check (plan 5; not in 5.5, kept for 5.9).** Before it, with approvals of their own: Azure's Content Safety service exists, and the identities of the API **and** of the voice job may use it. `SAFETY_ADDRESS` is its address, the prices are in millionths of a dollar (texts and pictures for a thousand, sound for an hour). `SAFETY_SINCE` is the moment in which ADMIN pressed Stop for the voice services before this plan, with offset: every video finished after it needs a check, so it must lie neither in the future nor before the last finished video. It is kept for good. The first step tries the new settings in the voice job and asks the service about one harmless sentence, which costs less than a tenth of a cent; **it is the only paid call of the rollout.** Whether the API's identity may use the service is seen only at the first new video; until then a wrong right refuses new work and lets nothing through. To leave ADMIN's release out: `--leave-out api-release api-release-visitors api-release-old-off`. It is added later with the same plan, leaving out the first four steps; sealing proves that they are installed.

**The way back from R246 (`back/r246.json`).** Switches only; no program goes back. First the balance reader reads the old list of every ID beside the record. Then the writer's own facts (`back` in the read `coverage`) must all be true, read twice, under both stops. Then the reader goes back to the old list alone and must read it whole three times in a row. Only then does the writer go back to the old rule. Any fact that is false or missing ends it: the ledger stays stopped and is repaired forward. To install the programs of 5.4.4 again is not part of it and would need its own proof and review.

**The bin (plan 3).** Every API of 5.5 reads one lasting row before a saved clip goes into a new plan, whatever its setting says. An API of 5.4.4 does not know that row. So plan 3 first proves that the API that runs is of 5.5 and the only active one. **Every API of 5.5 needs `STUDIO_VERSIONS_TABLE_ID` from its first start:** the whole Azure name of the approved table, `/subscriptions/…/storageAccounts/<account>/tableServices/default/tables/<table>`. Without it, or if it does not fit the table that the API opens, no new plan may use a saved clip. A way back to an API of 5.4.4 needs these proofs while the ledger is stopped: `checks/bin.py` with that same name: no clip is in the bin, and the plans that hold clips, by their numbers; `checks/holds.py money`, in settlement's job about exactly those plans: none is at work, none could still be approved, and `"idle": true`, which says that both Stops are set and that nothing of any plan is held or in doubt; `checks/holds.py files`, in the clip job: which of them have a receipt. `tools/rollout/clips_way_back.py` compares the three answers plan by plan and names everything that is not proven. Besides, every API of 5.5 must be proven stopped. **There is no such plan in this folder; it would need its own review.**

## Time
Measured at 5.4.4 (Dec 31, 2026): 69 minutes for four changes, about 20 check runs one after another. **The goal of 30 minutes is given up for 5.5** (WorkSpace, January 1, 2027). The first plan has four changes after which an old program is proven stopped for five minutes, and at the end of each stage Azure's activity log can take 20 minutes more. The receipt still shows for each phase what was waiting, what were calls to Azure, and what was the script's own time.
