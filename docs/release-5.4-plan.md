# Release 5.4: design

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
- Clip check: planned length plus or minus 0.5 s, as today. For a 2-second shot that is a quarter of the clip, so the first real 2-second clip is measured before the tolerance is confirmed.

### 4.2 Reference images
- A shot with images uses Fal's HappyWan **reference-to-video** endpoint. A shot without images keeps text-to-video. Both cost the same per second, and images add nothing.
- New ledger shapes for that endpoint: 2 to 10 seconds, 1 to 4 images. Reference video and audio are refused, because reference video is billed.
- **Upload:** PNG, JPEG or WebP, at most 10 MB and 8,000 pixels a side. The API decodes and re-encodes each image, which drops metadata and hidden content, then stores it privately under its SHA-256.
- **Binding:** the order and the SHA-256 of each image are part of the quote digest the owner approves. They are checked again right before the approval and right before each send.
- **Delivery to Fal.** Private storage is closed to the internet, so Fal cannot read from it. Options:

| Option | For | Against |
|---|---|---|
| **A. A signed address on the Studio gateway (recommended)** | No new Fal permission. The address is fixed at approval, so the approved payload digest still covers the exact bytes sent | One new public route |
| B. Upload to Fal's own storage | No public route here | The render key may only submit renders. It would need wider permission, and Fal would keep a copy |
| C. Put the image inside the request | No route, no upload | A stored payload may be at most 48 KB |

  Rules for A: the address holds a random ID and a signature over image, shot and expiry; it expires with the build's six-hour limit; it answers only while that build is open; it returns that one image, read only, with no listing and no redirect; every refusal looks the same; addresses are never logged.
- A missing or changed image stops the shot before it is sent.

### 4.3 No musical audio
Choices: *Scene sounds and speech, no music* (default), *All sound*, *Silent*. The first adds one fixed sentence to the text sent to the model. The sentence is inside the payload and the digest. Studio says the model may not always follow it.

### 4.4 Activation
- The ledger keeps every fact it reads from Fal: key in this team, Custom mode, exactly the approved permission, expiry in range.
- The owner's dashboard values and the screenshot hash are dropped from the command, the confirmation and the stored activation.
- **What is lost:** the record that someone looked at the key's model and address limits. **What still protects:** the ledger refuses every endpoint outside its approved list, and only the rendering job can read the key.
- Studio shows two reminders, with no box to tick. Old activations stay valid and readable.
- Places that read the dashboard's model list before a send use the approved policy instead.

## 5. Versions
A version is one immutable record: project, owner, base film, settings, settings digest, state, receipt (path, ETag, size, SHA-256) and time.

- **Every version is made from the original joined film, never from another version.** Adding a logo to a video with a voice-over makes one version with both, so the picture is re-encoded at most once.
- A voice-over alone does not touch the picture: the video stream is copied.
- States: `draft`, `approved`, `working`, `ready`, `failed` with a reason. A receipt is written once, only after the stored bytes are read back and hashed.
- Playback and download use the same owner checks as the film, and require the film's receipt and the version's receipt.
- A redo makes a new film. Earlier voice-over and logo settings are not carried over silently; Studio offers to apply them again, and checks the timing first.

## 6. Finishing job
A new Container Apps job with its own identity. It can read films and uploads, write only under the versions path, and call Azure Speech. It has no Fal key and no ledger role.

It does not run on a schedule, so it costs nothing when idle. The API starts it after an approval, with permission to start that one job only. If a start is lost, the next status read of an approved version starts it again. Work is claimed with a lease and every output is write-once, so two runs cannot make two results.

### 6.1 Voice-over
1. **Script:** pasted, or a UTF-8 `.txt` file of at most 20,000 characters. `Shot 3:` at the start of a line ties it to a shot. An unknown or repeated shot number is an error, not a guess.
2. **Languages:** English, French, German, Italian, Ukrainian, Swedish, Japanese, Mandarin, Korean, Arabic and Spanish, without the script's own language.
3. **Translation:** Azure Translator. The owner reads each translation, may edit it, and approves it. The approved text is part of the settings digest; any edit removes the approval.
4. **Fit:** before payment, an estimate for each line from the language's speaking rate. After synthesis, the real length. A line may run at most 8% faster to fit. If it still does not fit, the version stops with the line named. Speech is never cut off.
5. **Shorter wording** comes from the language model and must be accepted by the owner.
6. **Speech:** one request per sentence, using ready-made neural voices. Each sentence's real length is measured, so timing needs no extra service feature, and no job history with the script is kept at the speech service.
7. **Mix:** scene sound lowered while someone speaks (default 25%), voice at a fixed loudness, no clipping.

### 6.2 Captions
Built from the approved text and the measured sentence times, as WebVTT for the player and SRT for download. At most two lines at a time. Right-to-left and Japanese, Chinese and Korean line breaking are tested. Captions are never burned in.

### 6.3 Logo
- PNG, JPEG or WebP, at most 5 MB, decoded and re-encoded as above. SVG is refused, because it can carry active content.
- Optional: remove a plain background, make it white.
- Each appearance: start, end, position (corner or center), size as a share of the width, fades, and fade to black behind it.
- The description is turned into those values by the language model. Only values inside the allowed ranges are accepted; anything else leaves the field empty. The owner always sees and can change the form.
- Stills at the start, middle and end of each appearance are made before the version. Studio warns when a cut falls inside an appearance or the contrast is low.

### 6.4 Descriptions in the table
Facts (shots, redone, reused, length, sound) come from the records. One short sentence comes from the language model, made from the private prompts, stored privately and shown only to the owner. If it fails, the facts stand alone.

## 7. Money
- **Fal:** unchanged rules. Fal's page shows a 50% discount until 2027-01-14. Holds already use the list price, so nothing breaks when it ends, but real charges double from then.
- **Azure Speech:** the public price list shows $15 per million characters for standard neural voices in East US. A two-minute script of about 1,600 characters is about **$0.03 per language**, so about $0.27 for all eleven. Translation and the language model are smaller still; their prices must be confirmed before the build.
- Before **Make the voice-over**, Studio shows a maximum from the exact character count and a price table with its date. The job refuses to synthesize more characters than were approved, and at most 100,000 per version.
- A sentence whose request failed without an answer may be sent once more. Both are counted.
- A daily limit for the project stops a fault from repeating.

## 8. New Azure resources
Speech, Translator, one small language model deployment, one job, one identity, one private container and one table. All use managed identities, with no keys. All are billed by use, with no fixed monthly fee expected; confirm this in the deployment plan. Nothing is created without the owner's approval.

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
- Rollback: parts 2 to 4 can be switched off without touching the render path.

## 11. Tests
| Area | Must prove |
|---|---|
| Lengths | 2 to 10 quote correctly; 1, 11, 15, fractions and text are refused with no hold; old 15-second films play and can be redone; a redo with a new length gives the right total and price |
| Images | Order and hash reach the exact payload; a swapped, missing or late image stops before the send; the address fails when expired, reused for another image or shot, after the build closes, and with a changed signature |
| Activation | Every fact from Fal still blocks; no dashboard field is accepted; old activations still work |
| Versions | No version changes another; a crash at any step leaves no false `ready`; two runs give one result; another owner is refused everywhere |
| Voice-over | Marked and unmarked scripts, all languages, too-long lines, an edit after approval, a lost speech answer, the character limit |
| Captions | Timing against the measured sentences, right-to-left text, correct track after a language change |
| Logo | The two treatments the owner approved by hand on 2026-12-29, all corners, cuts, damaged and hostile files |
| Language model | Output outside the ranges, instructions hidden in a prompt or script, no answer |
| Privacy | No private text in any log or error |
| Render path | The whole 5.3 acceptance suite still passes |

## 12. Questions for the reviewer
1. Reference images: is option A acceptable, and are its rules enough?
2. Activation: is dropping the owner's dashboard evidence safe with the protections in 4.4?
3. Is a separate Azure limit outside the ledger the right boundary?
4. May the API identity start the one finishing job, or is a schedule preferred despite its idle cost?
5. Is one rollout with one activation better than shipping part 1 first?
