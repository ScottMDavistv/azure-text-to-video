# Release 5.3: Build Video, redo chosen shots, and spending against the real balance

These notes cover all of 5.3: **v5.3.0** (Build Video and redoing shots) and **v5.3.1** (the funding fix). Both are merged to `main`, tagged, deployed and proven with real videos.

| | v5.3.0 | v5.3.1 |
|---|---|---|
| What it is | One action to build a video; redo only the shots you choose | Spending limit based on the current Fal balance |
| Pull request | #129 | #130 |
| Merge commit | `674832a60db5fa556c4a747c0113b1947a01306f` | `0c7b8165fcd9ef45cfef56c7a36d72db12d7faa1` |
| Reviewed commit | `a2993f7b8168bcffd89f93feb9fb98d182fbfd08` | `181d1033855d0bed0ef9f0c3783cb3fe6c4746c5` |
| Merged (UTC) | 2026-12-28 16:23 | 2026-12-29 15:06 |
| Size | 72 files, +7,036 / -205 | 29 files, +1,278 / -71 |
| Live in production | 2026-12-28 | 2026-12-29 |

**Contents**
1. The short version
2. What was wrong before
3. What is new in v5.3.0
4. What is new in v5.3.1
5. Problems solved, one by one
6. Money and safety rules
7. Proof: tests, reviews and production use
8. What is running now
9. What is missing, and known limits
10. What comes next
11. Upgrade and rollback notes

---

## 1. The short version

Before 5.3, making a long video took one approval and then a series of manual steps: scripts, check IDs copied by hand, a settings change before the video could be played, and someone watching for anything that got stuck.

With 5.3:

- The owner checks the maximum price and selects **Build Video** once. Rendering, billing checks, joining and publishing then run by themselves. The browser can be closed.
- If some shots are not right, **Redo some shots** makes only those again and reuses the rest. The earlier video is kept.
- Studio shows what is happening, what it has cost, and why something is waiting.
- Money added to the Fal account counts by itself. A build is limited by the money that is really there.

Two real videos were made this way in production. Each was a two-minute film of twelve ten-second shots. One redid four shots and the other redid three. Both were joined, published and closed without a script.

---

## 2. What was wrong before

The 5.2 releases proved that the system could render, join and publish a two-minute video without sending any shot twice. They also showed how much still depended on a person:

- A finished video could not be played until someone ran a script and changed a setting on the API.
- A video was joined only while its plan was still open in the ledger. If the plan closed first, the video was never joined.
- A failed shot, a price change or a passed time limit left the plan open and blocked every later build.
- Money held for shots that were never sent stayed held.
- A lost reply from Fal could stop a build for good, even when Fal's own records showed what had happened.
- One clash in the ledger, or a service that was slow to start, cost a full five-minute cycle.
- Closing the browser lost the view of the build. There was no list, no progress and no reason for a wait.
- Activation check IDs were copied by hand between Studio and a script, against a clock.
- To fix one bad shot, the whole video had to be made and paid for again.

---

## 3. What is new in v5.3.0

### Build Video
- **One approval.** The owner sees the maximum price and selects **Build Video**. That approval is tied to the exact plan: project, prompts, every shot, the time limit and the maximum.
- **The price is registered first.** Showing the maximum price records that exact quote in the ledger. Only a registered quote can be built, so a delayed or repeated click cannot start something else.
- **It carries on alone.** Scheduled jobs send each shot, collect it, check it, store it, join the video, verify it and publish it.
- **One send per shot.** Each shot is sent only after the previous one is final. A shot that may have reached Fal is never sent again.

### Redo some shots
- Works on a completed video that belongs to the signed-in owner and whose approved storage records and clips are all intact. That includes videos made before 5.3 that meet the same conditions. A redone video can be redone again.
- The owner chooses the shots and writes a full new prompt for each. Only those shots are held, sent and billed.
- The other clips are reused unchanged. Each one is pinned by its storage record, size and SHA-256, checked at the quote, checked again right before the approval, and read in full when the video is joined.
- The new video can be made silent. In that case no sound from any clip is used.
- The result is a new video. The earlier one, its clips and its records are not changed.

### Live build status
- **Your builds** lists builds with their state: waiting, rendering, finishing, ready, stopped or did not finish.
- It shows the shot in progress, how many are saved, the approved maximum, the amount charged and the amount still held.
- It says why a build is waiting or stopped, and when costs are final.
- The status comes from the server, so another browser or a later visit shows the same thing.

### Automatic recovery and closing
- Finished videos are found, joined and published even if their plan has already closed.
- A plan that cannot finish is closed to new sends, with the reason. Money held for unsent shots is released.
- A lost reply from Fal is matched to the one request it can belong to, using Fal's request and billing records. The build then continues.
- A send that never reached Fal can be settled as "never received" after 24 hours of complete records that agree. It is not sent again.
- Jobs repeat a ledger step only when the answer proves that nothing was written.

### Easier ledger administration
- **No more check IDs.** The jobs find an open activation check and complete it. The administrator signs in, approves and selects Resume.
- Resume waits for a running billing check instead of failing.

### Sleeping services
- The API and Studio can be asleep when nobody uses them. Studio now says that a service is starting and reads again by itself. It never repeats a Build by itself.

### Offline demo
- `tools/demo` runs the whole Build Video path on one computer, with synthetic Fal, storage and sign-in. It spends nothing, refuses to start when real cloud settings are present, and is in no deployed image.
- Quick check: `python tools/demo/build_video_demo.py --check`

---

## 4. What is new in v5.3.1

### The incident
After v5.3.0 went live, a small build was refused for lack of money although the Fal account had enough. Adding more money at Fal did not help.

**Cause:** the spending limit was a starting balance, minus the list price of every shot ever finished, minus the reserve. It could only go down. It did not see money added later, and it counted list prices, which can be higher than the real charges.

### The new rule
> **Usable money = Fal's current balance, less money held for open work, charges not matched to a shot yet, recent charges the balance may not show yet, and a $2 reserve.**

- The balance used is the lower of the last two readings. A drop counts at once. A rise needs two readings made at different times.
- Only readings from the current run period of the billing reader count, and only those within ten minutes of the newest. If that leaves a single reading, for example after a restart or a long gap, it counts for no more than the lowest balance on record.
- **Recent charges** are those recorded after a point ten minutes before the older of the balance readings in use. The window therefore reaches back a little further than ten minutes from now. It goes by the time the ledger recorded the charge. Charges already counted as "not matched" are not taken off twice.
- For a few minutes a charge can be counted twice, once in the balance and once as recent. That errs on the safe side.
- A balance older than ten minutes blocks new builds and every send.
- Money added at Fal counts by itself. There is nothing to type or confirm.
- The old starting balance and list-price total stay on record and no longer limit anything.

### Money available, in Studio
Studio now shows the Fal balance, money held for open work, new charges, the reserve and the amount that can be used. If a plan does not fit, it says why. Only the ledger's owner sees these figures.

### If money runs out during a build
- If the balance falls too low, sending waits and continues by itself when there is enough, within the build's six-hour limit.
- If Fal refuses a shot, sending stops. Nothing is repeated, and the money stays held until Fal's records settle it, which takes about a day.

### How the design changed
Two earlier designs were built and dropped before release. The first tried to prove from billing records which money was new. The second asked the owner to confirm each deposit. The owner chose the simpler rule above: trust Fal's balance, and let Fal refuse if the money is not there.

---

## 5. Problems solved, one by one

| Problem | Solved by | Release |
|---|---|---|
| A script and a settings change were needed before a video could be played | The final record is written to the ledger and read by the API | v5.3.0 |
| A video was never joined if its plan closed first | Closed plans without a final video are found and finished | v5.3.0 |
| Joining stopped at 400 MB of clips | The limit follows the number of shots | v5.3.0 |
| A failed shot or passed time limit blocked the next build | Such plans close by themselves, with a reason | v5.3.0 |
| Money stayed held for shots that were never sent | It is released once the shot is proven unsent | v5.3.0 |
| A lost reply from Fal stopped a build | The request is proven from Fal's records and the build goes on | v5.3.0 |
| A request that never reached Fal blocked builds for good | Settled after 24 hours of agreeing, complete records | v5.3.0 |
| One ledger clash cost five minutes | Safe, limited retries inside the same run | v5.3.0 |
| No progress, list or reasons after closing the browser | Your builds, from the server's record | v5.3.0 |
| It was unclear whether a Build had been accepted | The quote and the Build are both on record; "not approved" is said only when it is permanent | v5.3.0 |
| Several clicks and a separate review to start | One **Build Video** action | v5.3.0 |
| A sleeping service showed errors | Studio waits and reads again | v5.3.0 |
| Check IDs were copied by hand | The jobs complete the check themselves | v5.3.0 |
| One bad shot meant paying for the whole video again | **Redo some shots** | v5.3.0 |
| A reused clip could change between the price and the approval | Checked again right before every approval | v5.3.0 |
| Several failing videos could hide a new one | Newest and untried videos go first; failures are tried less often | v5.3.0 |
| A build was refused although there was enough money | The limit follows Fal's current balance | v5.3.1 |
| Money added at Fal was not counted | It counts by itself after two readings | v5.3.1 |
| Studio did not explain the spending limit | **Money available** | v5.3.1 |

---

## 6. Money and safety rules

**Unchanged**
- Nothing is rendered without the owner's approval of an exact plan and maximum price.
- No shot is ever sent twice. An uncertain send keeps its full hold until it is proven.
- An administrator's Stop is never cleared automatically.
- Render keys must be limited to submitting renders and must have an expiry date.
- Billing records must be recent and complete before money is released.
- Finished videos are private and are served only to the owner.

**Changed, by the owner's decision**
1. **Lost sends (v5.3.0).** A send with no trace in 24 hours of complete, agreeing Fal records may be settled as never received. Before, it blocked the ledger for good. If a trace appears later, the full price is booked and the ledger stops.
2. **Spending limit (v5.3.1).** The limit is the current balance and no longer a fixed total. The old ceiling also capped total spending since the start; that cap is gone. The Fal balance and the maximum of each build are now the limits.
3. **Late charges (v5.3.1).** Fal does not promise when a charge appears in its balance. The recent-charge window in section 4 covers that delay. If a charge has left the window and the balance still does not show it, this can overstate the usable amount until it does. The owner accepted this risk.

---

## 7. Proof: tests, reviews and production use

### Automated tests
| | v5.2.4 | v5.3.0 | v5.3.1 |
|---|---|---|---|
| Backend passed | 5,259 | 5,491 | 5,597 |
| Backend failed | 0 | 0 | 0 |
| Gateway passed | not listed | 618 | 653 |
| Studio passed | not listed | 259 | 263 |

- The backend figures for v5.2.4 and v5.3.1 are from GitHub. The v5.3.0 figures, and all gateway and Studio figures, are from local runs before the merge.
- All four GitHub checks passed on the final commit of both pull requests: backend, frontend, security and workflow isolation.
- Browser tests cover Build Video, redoing shots, a used-up balance and added money.
- An end-to-end acceptance suite runs the real API, ledger and jobs against a synthetic Fal and storage.
- The hosted backend test limit went from 25 to 40 minutes, because the suite has grown.

### Independent review
- **v5.3.0: four rounds.** Round 1 found four serious problems, round 2 left one of them open, and round 3 found one new one. All were fixed before approval.
- **v5.3.1: five rounds.** The last passed the exact commit that was merged.

### Production
- **First build on v5.3.0:** four of twelve shots redone and eight reused. The video was published about 52 minutes after approval, and the plan closed by itself two minutes later. There were no uncertain sends.
- **First build on v5.3.1:** three of twelve shots redone and nine reused. The video was ready about 35 minutes after approval. Its costs were final minutes later, with nothing left held. The owner checked and accepted the video.

### What went wrong during rollout
- The first v5.3.0 rollout stopped itself partway, because a job's log expired before the script read it. Nothing was rendered or spent. The script was corrected, reviewed again and completed.
- A new render key was refused because it had no expiry date. That is the rule working as intended. A key with an expiry date was accepted.
- The first attempt to resume the ledger after v5.3.1 timed out while the API was starting. The second attempt worked.

---

## 8. What is running now

| Part | Version |
|---|---|
| Ledger writer | v5.3.1 |
| API | v5.3.1 |
| Studio and gateway | v5.3.1 |
| Rendering, billing, settlement and joining jobs | v5.3.0 |

The four jobs were left on v5.3.0 on purpose. A new image for the rendering job ends its key activation and requires a new one. One message is affected; see the first item below.

---

## 9. What is missing, and known limits

### Not finished
- **The exact "Fal refused a shot" message.** The code is in v5.3.1, but the rendering job still runs v5.3.0. Until that job is updated, Studio says the shot was not confirmed and asks the owner to check Fal's billing page. Sending still stops, and the money is still protected.
- **Activation still needs manual entry.** It requires a screenshot of the key's settings and typed limits. The plan is for Studio to read what it can from Fal and show a plain reminder for the rest.
- **Finished videos do not download by themselves.** The owner selects **Save MP4**.
- **No tool to close a plan by hand.** Plans now close by themselves, so this is needed only for unusual cases.
- **No single command builds the whole system from nothing.** The ledger's apps, jobs and identities were created by scripts, step by step.
- **The project has no license file yet.** Pull request #118 is still open. So is #124, an unrelated check of job names.

### Not in this release
- No voice-over, translation or added music.
- No logos or titles added by Studio.
- Shot lengths are fixed at 5, 10 or 15 seconds. A redone shot keeps its old length.
- No reference images for shots.
- No rendering outside Fal.
- **No content safety checks of our own.** Fal's built-in safety checker is requested for every render. The system does not separately check prompts or finished videos.

### Known limits when building
- A shot takes about ten minutes even if Fal is faster, because the jobs run every five minutes.
- One video is built at a time.
- If a send is lost, the next build can wait about a day while Fal's records are checked.
- A Build whose answer was lost and that was not approved can block the next one for up to about 15 minutes.
- If the joining job is down from a shot's end until two hours after the six-hour limit, that paid clip is not collected.
- If a reused clip changes after the approval, it is caught only at joining. The new shots are then already paid for, and are kept.
- If the joining software changes between storing a video and recording it, the build can stay on "Finishing". The stored video is never overwritten.
- Before joining, the total size of the clips is checked against a limit, but only after they have been downloaded. There is no check of total size or free disk space before the download starts.

### Known limits in Studio
- The first visit after a quiet period can be slow while the services start.
- A redo keeps the model, order and lengths. The old prompts are not shown, so each new prompt must be written in full.
- The build list shows the newest 50 builds, as a plain list. Some older builds show "Unknown time", and quotes that were never approved are listed too.
- In a project with several owners, each owner sees the status of every build. Only the owner who made a video can play it.
- The billing summary at the bottom of the page can show "Unavailable".
- During activation, the preview does not refresh by itself when the key checks finish.

### Not tested
- Phones and screen readers.
- Several owners building in the same project in production.
- A real balance running out, or Fal refusing a shot, in production. Both are tested only against a synthetic Fal.
- A real lost send, or the 24-hour rule, in production.

---

## 10. What comes next

Planned, not started. Details may change.

**v5.4**
- **Voice-over** from a script that is uploaded or pasted, in up to ten languages, with a check that it fits the video and a chance to read each translation first. It can be added to a finished video, as a separate version, without rendering any shot again.
- **Your own voice:** record a sample and use it for the voice-over. This needs clear consent, is private to the signed-in account, and can be withdrawn and deleted. What the speech service supports still has to be confirmed.
- **Captions** in the language of the voice-over, which viewers can turn on or off.
- **"No musical audio"** in place of "no audio". The aim is to leave out music and keep scene sounds, dialogue and voice-over. How well music can be separated is not proven yet.
- **Reference images** for each shot, next to its length and prompt, if the chosen model accepts them.
- **Shot lengths in whole seconds**, up to 10, for new and redone shots.
- **Logo upload:** describe where and when a logo appears, check still pictures, and get a new version of the finished video. No shot is rendered again.
- **A table of builds** with play and download, the time built and a short description.

**v5.5**
- **Content safety**, using Azure's content safety services: screen inputs (prompts, scripts, reference images and voice recordings) before paid video generation or voice synthesis, and screen generated outputs (videos, audio and captions) before publication.

**Later:** activation without a screenshot, automatic download, and rendering on Azure.

---

## 11. Upgrade and rollback notes

- **From 5.2.x:** update the ledger writer first, then the jobs, then the API, then the gateway and Studio. Keep the ledger stopped until the API is updated. The new rendering job needs a new key activation.
- **From v5.3.0 to v5.3.1:** only the ledger writer, API, and gateway with Studio need to change.
- **Schedules, permissions and storage:** no changes.
- **Rollback is not a routine step.** Each one needs its own approval from the owner, and these conditions:
  - The ledger is stopped and proven drained: no open plan, nothing held, nothing unmatched and no uncertain send.
  - Only the exact images and settings in the recorded deployment receipts are restored, and each part is checked before the next.
  - **Ledger writer back to v5.3.0:** the old spending limit returns with it. Builds may be refused again although there is money, and Resume may be refused too.
  - **Rendering job to another image:** this can end the key activation and require a new one.
  - **Ledger writer back to 5.2:** not while a plan with a "never received" shot is still open. A video published only by 5.3 needs the old settings step to play on 5.2.

More detail: [`docs/release-5.3-plan.md`](https://github.com/ScottMDavistv/azure-text-to-video/blob/v5.3.1/docs/release-5.3-plan.md), [`docs/release-5.3-review.md`](https://github.com/ScottMDavistv/azure-text-to-video/blob/v5.3.1/docs/release-5.3-review.md) (written before the merge, so it says "not deployed") and [`backend/LEDGER_WRITER_PROTOCOL.md`](https://github.com/ScottMDavistv/azure-text-to-video/blob/v5.3.1/backend/LEDGER_WRITER_PROTOCOL.md).

**All changes:** [v5.2.4...v5.3.1](https://github.com/ScottMDavistv/azure-text-to-video/compare/v5.2.4...v5.3.1)
