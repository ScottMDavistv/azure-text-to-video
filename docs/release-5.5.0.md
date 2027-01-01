# Release 5.5.0: one video file with every language, and natural voices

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
- **Natural voices (R256).** Azure's HD voices for English, French, German, Japanese, Italian, Spanish, Korean and Mandarin. Ukrainian, Swedish and Arabic keep today's voices, and Studio says so. Tones (Calm, Warm, Lively) for English; ADMIN heard and accepted all three on January 1, 2027.
- **A live logo page (R240, R241).** The logo is seen in the picture while it is moved and sized, see-through logos are recognized, and the exact price comes by itself.
- **Studio opens more calmly (R238, R239, R245, R250, R253).** It wakes the service by itself and says "Waking up". Old failures leave the list. An emptied translation line keeps its boxes. The key preview waits until its checks are finished. The release is shown next to the name.
- **Start is green (R237).**

## 2. Content check (R157, R194, R195, R197 to R200, R257, R259): not part of 5.5
**ADMIN moved all content checks to release 5.9 on January 1, 2027. Their code is in this release, switched off, and its switches are not set by the 5.5 install.** With the switches off, this release makes no content check of its own; Fal's own check stays on. The text below describes what the code does for 5.9.

- Prompts, look and style, reference pictures, scripts and translations are checked before anything is paid for. Finished videos are checked before they can be played, downloaded or used: a picture from every second, the first and last picture of every shot, and the sound in each language. The sound is turned into text, and quiet or unclear speech can be missed; ADMIN accepted that on January 1, 2027. The one file with all languages holds only exact copies and uses the results of its parts. Each exact picture, text and sound is asked about at most twice when an answer is lost. The first failure stops every question that was not sent yet; up to seven others may already be under way, and their cost is counted beforehand. If an answer arrives after a video already passed, the video is held back until its result was worked out again with that answer. Right before a video or a voice-over is approved, all its decisions are read once more, together; a finding that was recorded meanwhile stops the approval. The rendering job and the voice job look again before each paid request and send nothing more after a finding. From the beginning of that last look to the request lie at most 20 seconds, usually about one; after that the look proves nothing and nothing is sent. Something that shows only between two of these pictures can be missed; ADMIN accepted that on January 1, 2027, and Studio says it under each checked video.
- Refused: sexual content, hate and self-harm from "low", violence from "medium". Studio names the place, the kind and the level, never the words.
- "Could not be checked" is not a refusal and never a pass. It can be checked again without rendering.
- ADMIN can release one false alarm at a time, after a new sign-in and with a reason. Each text and each picture needs its own sign-in; one sign-in covers looking at and releasing one finished video. The private look ends after twenty minutes. A release counts for exactly that file: not for the one file with all languages, and not for single clips. Never released: anything rated high, sexual content from "medium", and what could not be checked.
- The checks have their own limit of $3.00 a day, one for the whole installation.

**Limits, said plainly**
- No check finds everything. Something shorter than a second can be missed.
- Ukrainian, Swedish and Arabic sound cannot be listened to again by Azure's service. It counts as checked when the exact words passed in the script, in the translation and translated back into English, before they were spoken.
- Microsoft did not train its text check for Ukrainian, Swedish, Arabic and Korean.
- A reference picture of more than 4 MB is checked in a smaller copy of at most 1280 pixels. The picture that goes to Fal is not changed.
- Videos from before the switch-on stay as they are, with a note.

## 3. Money, ledger and jobs
- **Approved videos stay usable (R247).** Videos and quotes are read by the rules of their own day. New limits block only new videos and redos; a video that was approved before is finished.
- **The exact sound words are part of the approval (R204).** With its switch on, every new approval covers the words and the whole request of each shot.
- **The price is proven twice (R248).** With price cards on, a shot is approved and sent only with Fal's own estimate and our price card for exactly this model and resolution. A bill above the maximum stops that kind of shot until a newer card covers it. Studio says what the maximum rests on.
- **Logs say what really happened (R249), and "Fal refused" is said only when Fal said so (R252).** Everything else stays "not confirmed" and is never sent again.
- **Held, booked and billed amounts are shown apart (R188, R168.08),** and every approved job keeps one lasting ID (R242). A voice-over that is started again never pays twice for a finished sentence.
- **Saved clips (R220).** Every rendered shot can be listed, downloaded, put into a bin and taken back at any time. **Nothing is deleted in 5.5** (ADMIN, Jan 1, 2027); clips in the bin go on using storage. While the content check is on, a single clip cannot be downloaded, because it has no check of its own (ADMIN, January 1, 2027); finished videos can.
- **A list of leftover shot texts (R251).** It only reads; nothing is deleted.
- **The project list comes on the first visit (R161).**
- **The voice job (R221)** works through its queue one start at a time. After the install it still looks for work every five minutes. It looks every minute only after a rollout plan of its own (plan 4), which follows at least a day of watching (ADMIN, Jan 1, 2027). In a fault, looking every minute is expected to cost at most about $10 a day; ADMIN's limit is $11. Azure has no technical limit for this, and the worst case is $77.76 a day. ADMIN takes it back to five minutes with one click; it never goes back by itself.
- *Open: the lasting record of Fal's requests and bills (R246), needed by about March 20, 2027.*

## 4. Fal keys
- **A page for the four Fal keys (R205 to R207, R209 to R212, R244).** ADMIN pastes a new key; it travels encrypted to a small service of its own that may only add versions to exactly four entries of the private vault. The ledger judges account, rights and end date before anything is saved, and a key counts as proven only by its first good use. The ledger is never resumed by the page.
- **Only ADMIN, only after a new sign-in with a second factor (R208).** *Open: the live proof, and ADMIN's decision about it. Until then the page stays off.*
- **The four old entries (R258)** are taken out of use in three steps of their own, each with ADMIN's approval. *Open. Nothing was touched.*

## 5. Repository and rollout
- License BSD 3-Clause (R255) and third-party notices. Job names of 2 to 32 characters are checked (R170). A test compares the constants of Python, the gateway and the browser (R254).
- **A rollout script (R213 to R219)** that proves the ledger and the jobs stopped before every change, sends each change once, writes checkpoints, goes on after a stop, and says what it waits for and how long each phase took. It was rehearsed offline with the old and the new programs. *Open: its first run on ADMIN's PC.*

## 6. Switches
| Setting | Where | Part |
|---|---|---|
| `STUDIO_FILM_ONE_FILE=1` | API | R243 |
| `STUDIO_KEEP_SENTENCES=1` | API, after the new voice job | R242: a voice-over or a language task that is started again never pays again for an answer that was saved |
| `STUDIO_SPEECH_HD_MICRO_PER_MILLION` | API and voice job, the same value | R256 |
| `STUDIO_VOICE_TONES=calm,warm,lively` | API | Tones that were accepted |
| `STUDIO_FILM_PRICES=1` | API | Estimate on the logo page |
| `STUDIO_WAKE_API_AT_START=true` | Gateway | R238 |
| `STUDIO_FINISHING_ONE_AT_A_TIME=1` | Voice job, before its schedule is changed | R221 |
| `STUDIO_QUOTE_WORDS_BOUND=1` | API, when every program that reads quotes is on 5.5 | R204 |
| `LEDGER_PRICE_EXACT=1`, then `LEDGER_PRICE_CARDS` | Balance reader, then ledger writer. Set but empty stops the writer. Cards are changed only while nothing is built | R248 |
| `STUDIO_MONEY_APART=1`, `STUDIO_ENABLE_MONEY_APART=true`, `VITE_ENABLE_MONEY_APART` | API, gateway, Studio's build | R188, R168.08 |
| `STUDIO_WORK_IDS=1`, `STUDIO_ENABLE_WORK_IDS=true`, `VITE_ENABLE_WORK_IDS` | API, gateway, Studio's build | R242 |
| `STUDIO_SEGMENT_LIBRARY=1`, then `STUDIO_ENABLE_SEGMENT_LIBRARY=true` | API, then gateway. To switch it off again: `closed` in the API, never removed | R220 |
| `LEDGER_KEY_VERSIONS`, `STUDIO_FAL_KEYS`, `STUDIO_FAL_KEYS_ADMIN`, `FAL_KEY_SERVICE…`, `STUDIO_ENABLE_FAL_KEYS`, `VITE_ENABLE_FAL_KEYS` | Order and values: `deploy/r55/keys/README.md` | R205 to R212, R244 |
| `STUDIO_CONTENT_SAFETY=1`, `STUDIO_SAFETY_HOST`, four prices, the daily limit ($3.00 for the whole installation, `STUDIO_SAFETY_DAILY_MICRO=3000000`), the date the prices were read | API and voice job | Content check |
| `LEDGER_INPUT_CHECK=1`, `STUDIO_VERSIONS_TABLE_ACCOUNT`, `STUDIO_VERSIONS_TABLE` | Rendering job, before the API's content check is switched on. It needs the right to read this one table. Set but not whole: nothing is sent | R157: a last look right before each shot is sent |
| `STUDIO_SAFETY_SINCE` | API and voice job. Set once, at the first switch-on, and never removed or changed: it is what keeps held-back videos held back. The first date is also kept in the table and counts from then on; a damaged one releases nothing | R199 |
| `STUDIO_SAFETY_OVERRIDE=1`, `STUDIO_SAFETY_ADMIN` | API, only after the fresh sign-in is proven live. The second is ADMIN's account ID in Entra; without it nobody can release anything | R259 |

**One small difference with every switch off (R160, R233):** the early warning that a line is probably too long now counts the silence around sentences, so it can name a line that 5.4.4 did not. No price, digest or approval changes.

While the content check is on, the two paid ways from before the ledger (one-clip jobs and the 5.2.2 approval) are closed. What checking a result can cost is set aside when the work is approved; if the day's limit does not cover it, the work is refused before it is paid for.

## 7. Known limits of the one file
Players differ. What each one can do is filled in after the test: VLC, Windows Media Player, QuickTime or iPhone, Edge or Chrome, PowerPoint (open). A player that knows only one sound track plays the script's own language; the single-language downloads stay for that.

## 8. Proof
Open: full test run, GitHub's checks, reviews by WorkSpace, rehearsal, install and live tests.

## 9. Way back
Close the switch first; then the earlier program. After the first one-file video or HD voice, the gateway goes back only to the prepared 5.4.4 build that can read them. What the content check holds back stays held back in every case; a program that cannot guarantee this is not installed.
