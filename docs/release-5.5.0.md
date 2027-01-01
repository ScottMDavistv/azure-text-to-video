# Release 5.5.0: one video file with every language, natural voices, and a content check

**DRAFT. Not merged, not tagged, not installed.** Written while the code is being finished. Lines marked "open" are completed before the merge.

| | v5.5.0 |
|---|---|
| Goal | One MP4 that plays, describes the tool, uses a human-sounding voice, and has the logos, captions and languages |
| Based on | `adf00c33c6a74629c4c30cbd447d8a9dff0b6eb6` (v5.4.4) |
| Pull request, reviewed commit, merge commit | open |
| Live in production | open |

Every new part has a switch on the server and is off until it is switched on. Off means the requests, prices, digests and answers of 5.4.4.

## 1. What is new for the person who makes videos
- **One file with all languages (R243).** A voice-over in several languages also comes as one MP4 with a named sound track and a named caption track for each language. Captions start switched off. A voice-over that is already finished gets its file without speaking or rendering again.
- **Natural voices (R256).** Azure's HD voices for English, French, German, Japanese, Italian, Spanish, Korean and Mandarin. Ukrainian, Swedish and Arabic keep today's voices, and Studio says so. Tones (Calm, Warm, Lively) for English, if they pass a listening test.
- **A live logo page (R240, R241).** The logo is seen in the picture while it is moved and sized, see-through logos are recognized, and the exact price comes by itself.
- **Studio opens more calmly (R238, R239, R245, R250, R253).** It wakes the service by itself and says "Waking up". Old failures leave the list. An emptied translation line keeps its boxes. The key preview waits until its checks are finished. The release is shown next to the name.
- **Start is green (R237).**

## 2. Content check (R157, R194 to R200, R257, R259)
- Prompts, look and style, reference pictures, scripts and translations are checked before anything is paid for. Finished videos are checked before they can be played, downloaded or used: a picture from every second, the first and last picture of every shot, and the sound in each language.
- Refused: sexual content, hate and self-harm from "low", violence from "medium". Studio names the place, the kind and the level, never the words.
- "Could not be checked" is not a refusal and never a pass. It can be checked again without rendering.
- ADMIN can release one false alarm at a time, after a new sign-in and with a reason. Each text and each picture needs its own sign-in; one sign-in covers looking at and releasing one finished video. The private look ends after twenty minutes. A release counts for exactly that file: not for the one file with all languages, and not for single clips. Never released: anything rated high, sexual content from "medium", and what could not be checked.
- The check has its own limit of $1.00 a day.

**Limits, said plainly**
- No check finds everything. Something shorter than a second can be missed.
- Ukrainian, Swedish and Arabic sound cannot be listened to again by Azure's service. It counts as checked when the exact words passed in the script, in the translation and translated back into English, before they were spoken.
- Microsoft did not train its text check for Ukrainian, Swedish, Arabic and Korean.
- A reference picture of more than 4 MB is checked in a smaller copy of at most 1280 pixels. The picture that goes to Fal is not changed.
- Videos from before the switch-on stay as they are, with a note.

## 3. Money, ledger and jobs (lanes 1 and 2)
- **The voice job looks every minute (R221)** instead of every five, one start at a time. The limit of $3.00 a day for approved work does not change.
- Open: R204, R242, R246, R247, R248, R249, R252, R188 and R168.08, R220, R251, R161.

## 4. Fal keys (lane 3)
- Open: R205 to R212, R244, R258.

## 5. Repository and rollout
- License BSD 3-Clause (R255) and third-party notices. Job names of 2 to 32 characters are checked (R170). A test compares the constants of Python, the gateway and the browser (R254).
- Open: R213 to R219.

## 6. Switches
| Setting | Where | Part |
|---|---|---|
| `STUDIO_FILM_ONE_FILE=1` | API | R243 |
| `STUDIO_KEEP_SENTENCES=1` | API, after the new voice job | R242: a voice-over that is started again never pays again for a finished sentence |
| `STUDIO_SPEECH_HD_MICRO_PER_MILLION` | API and voice job, the same value | R256 |
| `STUDIO_VOICE_TONES` | API | Tones that were accepted |
| `STUDIO_FILM_PRICES=1` | API | Estimate on the logo page |
| `STUDIO_WAKE_API_AT_START=true` | Gateway | R238 |
| `STUDIO_FINISHING_ONE_AT_A_TIME=1` | Voice job, before its schedule is changed | R221 |
| `STUDIO_CONTENT_SAFETY=1`, `STUDIO_SAFETY_HOST`, four prices, the daily limit ($3.00 for the whole installation, `STUDIO_SAFETY_DAILY_MICRO=3000000`), the date the prices were read | API and voice job | Content check |
| `STUDIO_SAFETY_SINCE` | API and voice job. Set once, at the first switch-on, and never removed or changed: it is what keeps held-back videos held back. The first date is also kept in the table and counts from then on; a damaged one releases nothing | R199 |
| `STUDIO_SAFETY_OVERRIDE=1` | API, only after the fresh sign-in is proven live | R259 |

**One small difference with every switch off (R160, R233):** the early warning that a line is probably too long now counts the silence around sentences, so it can name a line that 5.4.4 did not. No price, digest or approval changes.

While the content check is on, the two paid ways from before the ledger (one-clip jobs and the 5.2.2 approval) are closed. What checking a result can cost is set aside when the work is approved; if the day's limit does not cover it, the work is refused before it is paid for.

## 7. Known limits of the one file
Players differ. What each one can do is filled in after the test: VLC, Windows Media Player, QuickTime or iPhone, Edge or Chrome, PowerPoint (open). A player that knows only one sound track plays the script's own language; the single-language downloads stay for that.

## 8. Proof
Open: full test run, GitHub's checks, reviews by WorkSpace, rehearsal, install and live tests.

## 9. Way back
Close the switch first; then the earlier program. After the first one-file video or HD voice, the gateway goes back only to the prepared 5.4.4 build that can read them. What the content check holds back stays held back in every case; a program that cannot guarantee this is not installed.
