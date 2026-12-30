# Release 5.4: design (revision 3)

Revision 3 answers the reviews of `c0ebc42` and `2ef909a` (section 13). It is based on `main` with the 5.3 release notes merged.

Base: `main` at `0c7b8165fcd9ef45cfef56c7a36d72db12d7faa1` (v5.3.1). Design only: no code, no Azure change, no render and no spend is part of this document.

**Goal:** give the owner more control over each shot, and let a finished video get a voice-over, captions and a logo without rendering it again.

## 1. Scope
| ID | Feature | Decided by the owner on 2026-12-29 |
|---|---|---|
| R190 | Shot length in whole seconds | 2 to 10, for new and redone shots. Archived 15-second clips still play and can be reused |
| R193 | Reference images per shot | Up to 4, as a guide to people and style |
| R160 | Voice-over | Ready-made voices. Warn when a line is too long and offer shorter wording. Keep scene sounds, quieter, under the voice |
| R192 | Captions | Off by default, one track per voice language, also as a separate file. None on a video without a voice-over |
| R201 | Logo | A description fills in a form the owner can adjust. Up to 3 appearances |
| R189 | Builds table | Play, Download, time, automatic description. Builds never approved are hidden |
| - | "No musical audio" | The model is asked for no music. Nothing is removed afterwards |
| - | Key activation without a screenshot | Nothing typed. What Fal cannot report becomes a plain reminder that never blocks |
| - | Automatic download | When Studio is open |
| - | Three existing-rule tests | `test_r184_unknown_outcome_fence.py` |
| R191 | The owner's own voice | **Stretch.** Needs Microsoft's approval. Nothing else may depend on it |

Not in 5.4: content safety checks of our own (5.5), rendering outside Fal, other providers.

## 2. Studio
Three pages replace the one long page: **New video**, **My videos**, **Money and key**. Under My videos: Watch a video, Redo some shots, Add a voice-over, Add a logo. These four open on the newest finished video, with a picker for another.

- Redo, voice-over and logo each make a **new version**. No version is ever changed or removed.
- When redoing a shot, **Start from the old prompt** fills in the prompt stored for that shot. Only the project owner can read it.
- A page that is closed cannot download. A finished video that has not been downloaded in this browser downloads the next time Studio is open. The switch can be turned off.

## 3. Two paths, kept apart
| | Render path (exists) | Finishing path (new) |
|---|---|---|
| Makes | Shots and the joined video | Versions with a voice-over, captions or a logo |
| Paid to | Fal | Azure |
| Money control | The ledger, unchanged | A maximum the owner approves for each job (section 7) |
| May send to Fal | The rendering job only | Never. It has no Fal key |

The ledger stays about Fal only. The finishing path cannot hold, release or change ledger money, and a failure there cannot affect a build.

## 4. Render path changes
### 4.1 Shot length
- One priced ledger shape per length, as today: HappyWan text-to-video for 2 to 10 seconds. Fal documents 2 to 45. The shape for 15 stays only so that old records keep their meaning; no new quote may use it.
- `STUDIO_DURATIONS` is used by old clip checks, by Wan 2.6 and by new quotes. It is split into *readable* lengths (2 to 10, and 15) and *offered* lengths per model: HappyWan 2 to 10, Wan 2.6 its existing 5 and 10.
- A redo takes its length from the request, not from the old shot. The film's total, the price and the digest follow from it. Reused clips keep their own length.
- Clip check: planned length plus or minus 0.5 s, as today, and 10% of the length for shots under 5 seconds (section 6.3).

### 4.2 One plan, two Fal endpoints
A shot with images uses Fal's HappyWan **reference-to-video** endpoint. A shot without images keeps text-to-video. Both cost the same per second at 720p, and images add nothing. One film may mix them.

Today `_approve_terms` requires one endpoint for the whole quote. That becomes one endpoint **per shot**, and nothing may fall back to a plan-wide one:

| Step | Rule |
|---|---|
| Quote | Each shot stores its endpoint, exact payload digest and price shape. All three are in the quote digest |
| Owner's confirmation | Lists endpoint, shape, length and digest for every shot, with the total maximum |
| Writer | The shot's shape must name exactly that endpoint. Every endpoint used must be in the approved policy. A mismatch is refused before any hold |
| Claim and send | The worker sends only to the endpoint in that shot's authorization, and checks the payload against that shot's shape |
| Adoption | The binding is compared with the shot's own ledger item, not with the approval's endpoint |
| Collection, prices and bills | Requests, estimates and bills are read for both endpoints and matched by the shot's endpoint, tag and request ID |

- The ledger item and the bill checks already use the shot's own endpoint. The places to change are `_approve_terms`, the stored approval, `check_bind`, and the wire format from Studio.
- **Old plans** keep their single `endpoint` field and are read exactly as before. New plans store `endpoints` as a list; a record with both or neither is refused.
- New shapes: reference-to-video for 2 to 10 seconds with 1 to 4 images. Resolution 720p, aspect ratio 16:9, whole-second duration, audio and Fal's safety check are explicit in both. Reference **video** and **audio** are refused by name, because reference video is billed.

### 4.2.1 Reference images
- **Upload:** PNG, JPEG or WebP, at most 10 MB and 8,000 pixels a side. The API decodes and re-encodes each image, which drops metadata and hidden content, then stores it privately under its SHA-256. An address typed or pasted by anyone is never accepted as an image.
- **Binding:** the order, SHA-256 and storage version of each image are part of the quote digest. They are checked again right before the approval and before each send.
- **Delivery to Fal.** Private storage is closed to the internet. Uploading to Fal would need a wider render key, and a stored payload may be at most 48 KB. So the Studio gateway serves the image through a **grant**:

| Rule | Detail |
|---|---|
| Address | 256 random bits, its expiry, a commitment (SHA-256) to its whole record, and a signature made with a key only the API and the gateway hold. It is created before the approval, so the approved payload digest covers all of it. The sender and the serving path both recompute the commitment, so a record changed after the approval is refused by both. The gateway checks the signature and expiry by itself: a made-up address costs no call behind it. It also limits a real one in memory (240 a minute, 8 at once). The lasting limit of 40 uses is in the table, taken before the record, the ledger or the picture is read, so a restart or a second replica starts from there |
| Record | Project, owner, plan, shot, position in the order, image SHA-256, storage version, purpose and expiry. The address works only through this record, so it can be revoked at once |
| When it answers | Only after the ledger has committed permission to send **that shot**, and until that shot is final. An approved or open build is not enough |
| What it returns | The exact stored bytes, hashed before the first byte leaves. No redirect, listing, range or cache |
| Limits | 20 requests and 10 times the image size per grant; then it closes |
| Expiry | 24 hours after the build's six-hour send limit, because Fal may accept a request just before the limit and fetch later. Final shots close it earlier |
| Refusals | All look the same |
| Logs | The gateway, proxy, telemetry and errors record a short hash of the grant, never the address |

- **A late or failed fetch never causes a second send.** It is a normal failed or uncertain shot and is settled from Fal's records.
- Studio tells the owner, next to **Add image**: "The image is sent to Fal to make this shot. Fal may keep a copy." Ending a grant does not remove what Fal has already fetched.

### 4.3 No musical audio
Choices: *Scene sounds and speech, no music* (default), *All sound*, *Silent*. The first adds one fixed sentence to the text sent to the model. The sentence is inside the payload and the digest. Studio says the model may not always follow it.

### 4.4 Activation
**Still required, and read by the system itself:** the key is in this team and is the one in the vault, Custom mode, exactly the approved permission, expiry in range, the exact vault version and deployment, and fresh attestations from both jobs.

**Removed from the routine:** the screenshot, and typing the model and address limits.

**Added:** the activation stores the digest of the approved policy (endpoints, permissions, egress addresses, longest lifetime, image and deployment). Resume, every approval and every send compare it with the policy in force. Any difference ends the activation's use until a new one is made.

**What this loses.** Fal does not report a key's model limits or address list. They become *stated by the owner and not verified*. If a render key with too-wide limits ever left the rendering job, it could be used outside this ledger, up to the Fal balance. No check here can prevent that. What reduces it: only the rendering job can read the key, it expires within 30 days, and it can only submit renders.

- This needs **one explicit acceptance by the owner**, recorded once with its date and wording. It is asked again only if the approved policy changes. It is not part of a build or of a normal key change. Without it, activation keeps today's rules.
- Studio shows verified facts and unverified reminders in separate groups and never mixes them.
- Old activations and their evidence stay as they are and are read under the old rules. No old record is reinterpreted or upgraded.

## 5. Versions
A version is one immutable record: project, owner, base film, settings, settings digest, state, receipt (path, ETag, size, SHA-256) and time.

- **Every version is made from the original joined film, never from another version.** Adding a logo to a video with a voice-over makes one version with both, so the picture is re-encoded at most once.
- A voice-over alone does not touch the picture: the video stream is copied.
- A version may hold several languages. Each language has its own record: approved text and its digest, voice, measured timing, audio receipt, caption receipts and output receipt. A language is ready only by its own receipts, and the version is `ready` only when every chosen language is.
- States: `draft`, `approved`, `working`, `ready`, `failed` with a reason. A receipt is written once, only after the stored bytes are read back and hashed.
- Playback and download use the same owner checks as the film, and require the film's receipt and the version's receipt.
- A redo makes a new film. Earlier voice-over and logo settings are not carried over silently; Studio offers to apply them again, and checks the timing first.

## 6. Finishing job
A new Container Apps job, started by a storage queue and scaled to zero when there is no work. It runs with Studio closed. A schedule would cost money while idle. Letting the API start jobs is rejected: the right to start a job can also replace its command and image, so a broken-into API could run anything as the job's identity.

**Permissions**

| Part | May | May not |
|---|---|---|
| API | Write drafts and approvals; add a message to the queue | Start, change or run a job; read the queue; write outputs |
| Finishing job | Read films and uploads (read only); write new files under the versions path; take queue messages; call Speech, Translator and the language model | Change or delete a film, clip or receipt; reach the ledger or any Fal key |

The image and identity are fixed in the deployment. A message holds only a version ID.

**No lost and no double work**

A version row moves through `intent` (with an expiry of 15 minutes), then exactly one of `approved` or `expired`; an approved version ends as `ready` or `failed`. `expired`, `ready` and `failed` are final.

1. The API writes the `intent`, then adds the message, which has no expiry of its own. Then it commits `approved` in one conditional write that succeeds only on an unexpired `intent`. If adding the message fails, no approval is made.
2. **The job deletes a message only after it has read a final state.** On an unexpired `intent` it leaves the message to come back later. On an expired one it writes `expired` under the same condition the approval needs. So only one of the two can win: either the approval is refused for good, or it is committed while its message still exists. An approved version can never be left without a message, and no browser is involved.
3. Waiting on an `intent` does not count as a failed delivery. Failed deliveries of an approved version do: after five, the job writes `failed` with its reason, and only then deletes the message.
4. If the job cannot start at all, the messages stay, and an alert reports work older than 30 minutes. The next working image continues.
5. The job claims the version with a lease and a rising claim number. Every write carries that number, so a run that lost its lease can write nothing.
6. Before any paid call it checks the owner, version, settings digest, approval and remaining budget again.
7. **Every paid attempt is recorded before it is made.** One transaction writes the attempt (step, number, full possible price) and lowers the budget. Then the call is made. Then the result is stored once.
8. If a run dies after the service accepted a call and before the result was stored, the attempt stays `unknown` and stays counted. It is never assumed free or finished. Another attempt for that step needs a second attempt that was reserved in the original maximum; without one, the version fails with the reason.
9. Reading a status never starts, retries or pays for anything. A new try by the owner after `failed` is a new approval.

### 6.1 Voice-over
1. **Script:** pasted, or a UTF-8 `.txt` file of at most 20,000 characters. `Shot 3:` at the start of a line ties it to a shot. An unknown or repeated shot number is an error, not a guess.
2. **Languages:** English, French, German, Italian, Ukrainian, Swedish, Japanese, Mandarin, Korean, Arabic and Spanish. The script's own language can always be spoken and is chosen by default; its text is used as written, never translated. The others are translations. Examples: English script, spoken in English, French and Japanese; French script, spoken in French and English.
3. **Translation:** Azure Translator. The owner reads each translation, may edit it, and approves it. The approved text is part of the settings digest; any edit removes the approval.
4. **Fit:** before payment, an estimate for each line from the language's speaking rate. After synthesis, the real length. A line may run at most 8% faster to fit. If it still does not fit, the version stops with the line named. Speech is never cut off.
5. **Shorter wording** comes from the language model and must be accepted by the owner.
6. **Speech:** one request per sentence, using ready-made neural voices. Each sentence's real length is measured, so timing needs no extra service feature, and no job history with the script is kept at the speech service.
7. **Mix:** scene sound lowered while someone speaks (default 25%), voice at a fixed loudness, no clipping.

### 6.2 Captions
Built from the approved text and the final sentence times, measured after any change of speed, as WebVTT for the player and SRT for download. At most two lines at a time. Right-to-left and Japanese, Chinese and Korean line breaking are tested. Captions are never burned in.

### 6.3 Timeline
- **The rule:** in the joined film every clip takes exactly `length x 24` frames and `length x 48,000` samples, mono. A missing sound track becomes silence. So shot boundaries are exact and small differences cannot add up.
- **A gap in today's code, found by the reviewer.** A HappyWan clip may be 0.5 s off its planned length, but joining adds at most 2 frames to a short clip. A local test with the same filter confirmed it: a clip 0.4 s short gives 233 of 240 frames. The final check then refuses the film. Nothing wrong is published and the paid clips are kept, but the video does not finish. Part 1 fixes this for every length:
  - The number of added frames is the accepted shortfall in frames plus one (13 for 0.5 s), and never more.
  - Before joining, each clip's frames are decoded and counted. Fewer than the planned frames minus the accepted shortfall is refused.
  - After joining, the frames are decoded and counted, not read from the file's header.
  - The sound is decoded and its samples counted. AAC may add a last partial block, so the count must be at least the exact number and less than 1,024 above it, and the file's own play length must be exact.
- A clip more than 0.5 s off its planned length is refused. For lengths under 5 seconds the limit becomes 10% of the length, unless a measured real clip shows Fal needs more; that change would come back for review.
- The finishing job takes shot boundaries from the film's plan, not from the picture, and checks the film's frame count, sample count, codecs and SHA-256 before it starts.
- The output must have the film's exact frame count and length. Speech and captions must lie inside the film and inside their shot. The largest allowed difference between a caption and its sentence is one frame.
- Any version, with every language and the logo together, can be made again from the film's receipt and the saved settings, with no send to Fal.

### 6.4 Logo
- PNG, JPEG or WebP, at most 5 MB, decoded and re-encoded as above. SVG is refused, because it can carry active content.
- Optional: remove a plain background, make it white.
- Each appearance: start, end, position (corner or center), size as a share of the width, fades, and fade to black behind it.
- The description is turned into those values by the language model. Only values inside the allowed ranges are accepted; anything else leaves the field empty. The owner always sees and can change the form.
- Stills at the start, middle and end of each appearance are made before the version. Studio warns when a cut falls inside an appearance or the contrast is low.

### 6.5 Descriptions in the table
Facts (shots, redone, reused, length, sound) come from the records. One short sentence comes from the language model, made from the private prompts, stored privately and shown only to the owner. If it fails, the facts stand alone.

## 7. Money
- **Fal:** unchanged rules. Fal's page shows a 50% discount until 2027-01-14. Holds already use the list price, so nothing breaks when it ends, but real charges double from then.
- **Azure Speech:** the public price list shows $15 per million characters for standard neural voices in East US. A two-minute script of about 1,600 characters is about **$0.03 per language**, so about $0.27 for all eleven. Translation and the language model are smaller still; their prices must be confirmed before the build.
- The cost is small, but the risk is a fault that repeats. So the server enforces a budget, and an alert alone is not enough.

**The budget**

| Limit | Proposed |
|---|---|
| Each version, approved by the owner | The shown maximum, never above $1.00 |
| Previews, translations, shorter wording, logo descriptions and table descriptions together | $0.25 a day for the project |
| Everything paid by use in this section | $3.00 a day for the project |
| Stored versions, uploads and previews | 50 GB for the project |

**Paid by use**
1. **One rule at every moment:** money spent today, plus everything still reserved, may never pass the daily limit. "Reserved" covers **every** open version, whatever day it was approved.
2. An approval succeeds only if its maximum fits that rule. The reservation and the approval are one transaction, so two approvals at the same moment cannot both take the last dollar.
3. When a call is made, its full possible price moves from reserved to spent, on the day of the call. At midnight UTC the spent amount starts at zero, but open reservations stay. A version approved at 23:59 therefore uses up part of the new day before anyone can approve more.
4. Previews and descriptions have no reservation. Each is counted, before the call, against both the $0.25 and the daily limit.
5. A lost answer stays counted. A retry needs an attempt already reserved in the same maximum.
6. **Hard ceilings:** characters, tokens, number of calls, attempts for each step, run time and output size, for each version and each kind of call.
7. **Prices** come from a table with a source and a date. A missing price, or one older than 30 days, stops paid work.

**Compute.** Each version reserves the price of all five allowed runs at their longest run time. A run first records itself; without room for it, it ends at once. A start that dies before it can record anything is limited by the deployment instead: one run at a time, no automatic retry inside a run, a fixed longest run time and a slow, growing wait between deliveries. The deployment plan must state the worst cost of a full day of such starts, show that it fits inside the $3.00, and hold that amount back from the daily limit.

**Storage and other standing costs** go on for as long as a video is kept, so they are not part of a version's price. They get their own limit:
- At 50 GB no new version, upload or preview can be made. Studio warns at 80%.
- Nothing is ever deleted to make room. Raising the limit is the owner's decision.
- The deployment plan states the monthly cost at the full 50 GB and of the queue, network and logs, for the owner's separate approval.

When any limit is reached, new paid work stops with a clear reason. Playing and downloading always work. Azure cost alerts are added as a second warning. They stop nothing.

## 8. New Azure resources
Speech, Translator, one small language model deployment, one queue-started job, one queue, one identity, one private container and one table. The deployment plan must prove that the queue can start the job inside the private network. All use managed identities, with no keys. All are billed by use, with no fixed monthly fee expected; confirm this in the deployment plan. Nothing is created without the owner's approval.

**Private text sent to these services:** scripts, prompts, descriptions. They stay in the owner's Azure subscription. The deployment plan must show the retention and logging settings of each service.

## 9. Privacy and safety
- Scripts, translations, prompts, images, logos, captions and descriptions are visible to the project owner only, and never appear in logs, errors, metrics or the repository.
- Uploads are never served back in their original form.
- FFmpeg gets only files the system decoded itself, with the same restrictions as today's joining step.
- Text from a language model or a file is data. It can fill a form field; it can never start, approve or pay for anything.
- Content safety checks arrive in 5.5. Until then uploads and scripts stay limited to the project owner.

## 10. Build order
One rollout, four reviewed parts:

| Part | Contents | Images changed |
|---|---|---|
| 1 | Lengths, reference images, sound choice, activation, the three tests | Writer, API, gateway, all four jobs |
| 2 | Versions, finishing job, logo | API, gateway, new job |
| 3 | Voice-over and captions | API, gateway, new job |
| 4 | New Studio pages, table, descriptions, automatic download | Gateway with Studio, API |

- Part 1 changes the rendering job's image and the key's allowed models, so the rollout needs **one new render key and one activation**. Doing it once covers every 5.4 change to the render path. It also brings the exact "Fal refused a shot" message.
- Each part has its own pull request and HIGH-only review.
- **Before the rollout:** no open plan, nothing held or unmatched, both stops set, every image and setting pinned and recorded.
- **During it:** no approval or send until every render component is updated and checked, the new activation is recorded and a full reconciliation has passed. No mixed set of render components may run.
- **Data:** new fields and tables only. No old record is rewritten. Old films, plans and activations are tested against the new code before the rollout.
- **Rollback.** Finishing a plan does not remove its record, and older code would still meet it in history, reconciliation and playback. So:

| When | Way back |
|---|---|
| Before the owner accepts the key policy (nothing new-format can be written until then) | The recorded v5.3.1 images, on a drained ledger, with its own approval |
| After it | **Never to v5.3.1.** Back to the *fallback set*: images built from the 5.4 code with every new writer switched off. They read old and new records, finish and settle open plans, play every film and version, and accept only the kinds of build that v5.3.1 accepts |

  - The fallback set is built, reviewed and rehearsed together with the release, before the rollout.
  - **The barrier comes first.** The owner's acceptance of the key policy also confirms, in its own words, that there is no way back past 5.4. It writes the marker in the same transaction, once and for good. Without the marker the ledger refuses an activation, a per-shot approval, and any approval with a shape 5.3.1 does not know, however the endpoint is given; and the API refuses every HappyWan quote, picture and grant. The rollback script refuses the v5.3.1 images once the marker is there.
  - A fault in the 5.4 readers themselves is repaired forward. No record is deleted, rewritten or reinterpreted to make a rollback work.
  - Parts 2 to 4 also have a switch each. With them off, films and finished versions still play.

**Settings the rollout adds for part 1.** `STUDIO_REFERENCE_KEY` (32 random bytes as hex, made by the rollout script straight into the vault, read by the API and the gateway, shown to nobody); `STUDIO_REFERENCE_CONTAINER` and `STUDIO_PUBLIC_ORIGIN` (API and rendering job); the reference price shapes, which name that same exact address; `STUDIO_FAL_COLLECTOR_CLIENT_ID` on the finishing job, which now refuses to start without it. The API's role on the payload table is add and read only, so it cannot change a grant.

**Waking the API.** Opening the page wakes a sleeping API only for a browser the owner has signed in on within 30 days. A signed mark in a cookie shows that; it opens nothing else. No other visitor can cause a wake, whatever restarts.

**Part 2 as built.** `film_versions` (states, money, transactions), `film_logo`, `finishing_media`, `finishing_job_main` with its own image `Dockerfile.finishing`, `film_version_routes`, gateway `versions`.
- An approval refused by a limit ends the intent at once, so its message starts no more runs.
- Stills are a small job of the same kind (`kind: stills`), because the API has no FFmpeg. They come with two warnings: a cut inside an appearance, and a logo as bright as what is behind it.
- **After the review of `0bf8fea`:** stills have the $0.25 daily limit of their own (two runs at most); the run price is part of the approval and is checked again, with its date, before each run; the job checks the approved digest and the film's path before any paid run; an approval holds storage for every run it allows, and a run that never said how it ended keeps its room for good; every upload is counted before it is written; a run stores and publishes only inside its lease; no approval is sent in the last minute of an intent, and the job refuses one the table stamped after the intent's end.
- **After the review of `dda697a`:** an approval also writes a row that is never changed. A version row that no longer agrees with it, or an approval without the table's own time inside the deadline, is held: no run, no result, and no one's money moves. A second row that is never changed is written with every version; no list, status, still or download is given for a version that disagrees with it, and none is approved or run. No run starts in the last minute before midnight UTC, and a run stays reserved until it has ended: it is counted when it starts, and if it ends on another day it is counted on that day too, in the same write that gives the reservation up. So no other approval can take the amount in between. A result needs a minute of lease left, and one the table stored after the lease is shown as failed. Without the storage limit's settings, reference pictures are off too; the containers are new in 5.4, so no upload can be older than the limit.
- A logo can lose a plain background or turn white. Each result is kept as another logo.
- Filling the form in from a description needs the language model, which arrives with translation in part 3. Until then the form is filled in by hand.
- **Settings:** `STUDIO_FINISHING_DAILY_MICRO`, `_VERSION_MICRO`, `_HELD_BACK_MICRO`, `_RUN_MICRO`, `_PREVIEW_MICRO`, `_STORAGE_BYTES`, `_PRICES_READ`; `STUDIO_VERSIONS_TABLE_ACCOUNT`, `STUDIO_VERSIONS_TABLE`, `STUDIO_VERSIONS_CONTAINER`, `STUDIO_FINISHING_QUEUE`, `STUDIO_FILMS_CONTAINER` (job); gateway `STUDIO_ENABLE_FILM_VERSIONS`; intake scope `film-versions`. A missing one keeps the feature off.
- **Rights:** API: add and change rows in the versions table, add queue messages, create uploads, read versions. Job: the same table, take queue messages, read films and uploads, create versions. No Fal key, vault or ledger for the job; it refuses to start with such a setting.
- **Deployment must set:** one run at a time, no retry inside a run, a longest run of 900 seconds, and an alert for messages older than 30 minutes. The held-back amount must cover every start that charges nothing here: expired, refused and repeated messages, waits for a lease, and the start that closes a version after its last run. The rollout record shows that sum for a full day.

**Part 3 as built.** `film_voice` (script, sentences, timing, captions), `film_words` (translate, shorten, logo form), `finishing_services` (Speech, Translator and the language model, with the job's own identity and no keys), `finishing_sound` (mix), and two new kinds of version: `voice` and `words`.
- **Money.** The design records every paid call by itself. As built, a run is the unit: its price is its computing plus the full price of every paid call it may make, each made at most once, and two runs are allowed. So the whole amount is reserved with the approval and counted before the first call, by the rules reviewed in part 2. A meter in the job stops a call beyond the approved units before it is made. A lost answer is never assumed free.
- **Text.** Every approved text is kept once under its own SHA-256, and that name is in the settings the owner confirms. Another word is another name and needs another approval. The job checks the bytes.
- **One failing language.** All languages are tried and every line that does not fit is named. A version is ready only when every chosen language is, and nothing is stored before.
- **Suggestions.** Translations, shorter lines and logo values are files the owner reads. They change nothing by themselves. Values outside the ranges are no answer.
- **Voices** are Azure's ready-made neural voices, two for each of the eleven languages.
- **After the review of `a1f5a54`:** characters are counted as each service counts them, or higher (Translator: two outside the first plane; Speech: the escaped text, East Asian twice). An approval names the exact services, model, version, SKU, prices and price date by one digest; the job compares it before a run is paid. Before its first paid call to an account, a run reads that account from Azure: the address that is called must be that account's own, in the approved region and SKU. Before each model call it also reads the deployment: another model, version or SKU, or one that may upgrade by itself, is not called. A token is fetched before the last look at the time and no call starts with less than 60 seconds left. A call runs in the job's own thread on a socket whose every step has only the time that is left, so after 60 seconds its connection is closed and nothing goes on beside it. A faster line is measured again after the change and never cut. The warning before the payment uses the same placing rules as the real speech. It says for every language how many lines do not fit, and names the first twenty.
- **Settings:** `STUDIO_SPEECH_URL`, `STUDIO_SPEECH_RESOURCE`, `STUDIO_SPEECH_SKU`, `STUDIO_TRANSLATOR_HOST`, `STUDIO_TRANSLATOR_RESOURCE`, `STUDIO_TRANSLATOR_SKU`, `STUDIO_MODEL_HOST`, `STUDIO_MODEL_RESOURCE`, `STUDIO_MODEL_SKU` (each SKU as `SKU/region`), `STUDIO_MODEL_NAME`, `STUDIO_MODEL_VERSION` (`model/version/SKU`), the same for API and job; `STUDIO_SPEECH_MICRO_PER_MILLION`, `STUDIO_TRANSLATOR_MICRO_PER_MILLION`, `STUDIO_MODEL_IN_MICRO_PER_MILLION`, `STUDIO_MODEL_OUT_MICRO_PER_MILLION` (API and job); `STUDIO_FINISHING_SERVICES=1` (API). Without them only these two kinds are off.
- **To prove at the rollout, with a few cents and the owner's approval:** the exact speech address and sign-in form on the private network, that all 22 voices exist, how each service counts characters, the prices, and that no service keeps the texts.

**Part 4 as built.** Studio's pages (`StudioPages`, `StudioVoice`, `StudioLogo`, `filmVersions`) around the same quotes, approvals and builds as before: `LongVideoStudio` stays the one owner of those, so no money rule moved.
- **Table.** Each finished video with its time, length, cost and facts from the build record, Play and Download. Builds that were never approved are not shown; the ones that did not finish are in a closed list.
- **Descriptions.** The API asks for one by itself for a finished video (`POST film-descriptions`): a name and one sentence from the private prompts, stored with the versions and shown only to the owner. It is a language task like the others, inside the small daily limit. One a video; after a failure at most one new try a day and three in all. A row of its own for each video counts the tries, whatever any list shows; a try and its intent are one write, so a request that stalls, also over midnight, never makes a second one. A lost queue message is sent again for the same try, and an intent past its time is shown as over. Without a description the facts stand alone.
- **Old prompts.** `GET long-video/quotes/{id}/prompts`, for the owner alone and only when "Start from the old prompt" is chosen. A reused shot gives the prompt of the video it came from.
- **One video on the page.** The redo form, its price and Build Video are shown only for the video that is chosen there. Another choice removes them at once, also while the other video's record is still being read.
- **Approvals of versions.** The ID of an operation is made from the project and the digest of its settings, so the same settings have the same ID in every page, tab and visit, and the server makes one version of them. Only after that one has failed or run out of time is the next one new. Leaving a page never cancels an approval. **A film has one version in the making at a time**, decided by the server in the same write as the intent, whichever tab or browser asks. The price that the owner sees ends after 15 minutes, by the server's clock, and a request that arrives later makes nothing. An approval without a clear answer (any 5xx, a timeout, a broken line) is followed above the pages and in every open tab, by its ID and also after a reload. Only the server ends that: by its record, or because its own clock is past the end of that price.
- **Voice-over.** The owner says which language the script is in; English is one of the others. Captions are made only when asked for, and are off in the player until they are turned on.
- **Voice-over and logo together** are one version from the original: either page offers to keep the other from the last version.
- **Automatic download.** Every video or version that is finished from then on, once in each browser for each signed-in person and project, when Studio is open. What was already there the first time, or while it was turned off, is only remembered. IndexedDB holds the IDs without a limit and gives each video to one page in one transaction, with a token: only the page that still holds it may finish it and save the file, after a last look that the same person is signed in. A download that stopped is tried at most three times. A browser without IndexedDB has only the Download button.
- **The small daily limit.** A language task or a set of test pictures reserves two whole runs of 900 seconds, like any other version. At about 5 cents a run, $0.25 a day is about four of them. The rollout shows the real price, and the owner decides then whether to raise this limit.
- **Not built:** a voice sample to listen to first (it would be a paid call of its own), and a price that follows every keystroke: the price is read with one button, as today.
- **Switches:** `VITE_ENABLE_STUDIO_PAGES` and `VITE_ENABLE_FILM_VERSIONS` (build mode `r54`); without them the 5.3 page is unchanged.

**Four older findings, added on 12-29 at the owner's request.** Studio warns 14 days before the first Fal key ends; the API image no longer runs as root; the finishing job checks the clips' total size and the free disk space before it downloads anything; the finishing job requires the collector's identity in its settings, so it can prove it is not that identity.

- **More rights for the job:** read the three service accounts and the model's deployment (Azure's reader role on those three accounts only), and reach Azure's management address. The deployment must have automatic upgrades off.

## 11. Tests
| Area | Must prove |
|---|---|
| Two endpoints | A 3-second text shot and a 7-second image shot in one plan give exactly two sends to the right endpoints and two matched bills; swapping endpoint, payload or shape is refused before any hold or send; old plans read the same |
| Lengths | 2 to 10 quote correctly; 1, 11, 15, fractions and text are refused with no hold; old 15-second films play and can be redone; a redo with a new length gives the right total and price |
| Images | Order and hash reach the exact payload; a swapped or missing image stops before the send |
| Grants | A copied address before permission to send, after the shot is final, after expiry and after revoking; another owner's image; changed bytes; too many requests; a fetch late in the queue; no address in any log. A failed fetch never causes a second send |
| Activation | Every fact from Fal still blocks; a changed policy, wrong key, wrong vault version and expired check are refused; no path without the recorded acceptance; old activations read unchanged; a key with wider limits is shown as unverified |
| Budget | Approvals at the same moment, a version from yesterday running beside new ones, repeated status reads, messages, previews, failed deliveries and lost answers never pass a limit; an old price stops paid work; an empty budget or full storage stops new work and not playback; nothing is deleted |
| Queue | An approval delayed past the message's wait, and one that races with `expired`; an approval that never commits; a crash after every step, above all between Azure's acceptance and the stored result; repeated and reordered messages; a stale lease. One set of results each time, and no approved version without a message |
| Versions | No version changes another; a crash at any step leaves no false `ready`; two runs give one result; another owner is refused everywhere |
| Voice-over | Marked and unmarked scripts, all languages, too-long lines, an edit after approval, a lost speech answer, the character limit, one language failing while the others finish |
| Rollback | Complete, stopped and failed plans with two endpoints, new activations, new lengths and all versions are read, settled, listed and played by the fallback set; the v5.3.1 images are refused after the first new record |
| Timeline | The shortest and longest accepted clip at every length; one frame too short is refused; decoded frame and sample counts; caption and speech times in every language. Films that mix silent, sound and reused clips and every length from 2 to 10 have exact frame and sample counts; all languages and a logo together can be made again from the receipt with no Fal send |
| Captions | Timing against the measured sentences, right-to-left text, correct track after a language change |
| Logo | The two treatments the owner approved by hand on 2026-12-29, all corners, cuts, damaged and hostile files |
| Language model | Output outside the ranges, instructions hidden in a prompt or script, no answer |
| Privacy | No private text in any log or error |
| Render path | The whole 5.3 acceptance suite still passes |

## 12. Open points
1. The owner's one-time acceptance in 4.4.
2. The owner's agreement to the four limits in section 7.
3. Prices for translation and the language model, before part 2.

## 13. Reviews and answers
| Finding | Review 2 | Answer |
|---|---|---|
| H1 Mixed endpoints | Closed | 4.2 |
| H2 Image delivery | Closed in design. The build must prove atomic limits and that no address reaches a log | 4.2.1 |
| H3 Activation | Closed in design. The owner's acceptance is still needed | 4.4 |
| H4 Azure spending | Open | Section 7: spent today plus all open reservations stay under the daily limit, across midnight; compute reserved by run; storage has its own limit and approval |
| H5 Job durability | Open | Section 6: a message is deleted only after a final state, and approval and expiry exclude each other; every attempt is recorded and paid for in one transaction before the call |
| H6 Media integrity | Open | 6.3: padding matches the accepted shortfall; decoded frame and sample counts |
| H7 Rollback | New | Section 10: after the first new record, only the fallback set that reads both formats |
