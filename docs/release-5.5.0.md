# Release 5.5.0: one video file with every language, and natural voices

**DRAFT. Not merged, not tagged, not installed.** Written while the code is being finished. Lines marked "open" are completed before the merge.

| | v5.5.0 |
|---|---|
| Goal | One MP4 that plays, describes the tool, uses a human-sounding voice, and has the logos, captions and languages |
| Based on | `adf00c33c6a74629c4c30cbd447d8a9dff0b6eb6` (v5.4.4) |
| Pull request, reviewed commit, merge commit | open |
| Live in production | open |

Every new part that changes a price, an approval, a file or a right has a switch on the server and is off until it is switched on. Off means the requests, prices, digests and answers of 5.4.4, with two exceptions: section 2 and the end of section 6. These have no switch and work from the install on: R161, R237, R239 to R241 (only the estimate of R241 has one), R245, R247, R249, R250, R252 and R253.

## 1. What is new for the person who makes videos
- **One file with all languages (R243).** A voice-over in several languages also comes as one MP4 with a named sound track and a named caption track for each language. Captions start switched off. A voice-over that is already finished gets its file without speaking or rendering again.
- **Natural voices (R256).** Azure's HD voices for English, French, German, Japanese, Italian, Spanish, Korean and Mandarin. Ukrainian, Swedish and Arabic keep today's voices, and Studio says so. Tones (Calm, Warm, Lively) for English; ADMIN heard and accepted all three on January 1, 2027.
- **A live logo page (R240, R241).** The logo is seen in the picture while it is moved and sized, see-through logos are recognized, and the exact price comes by itself.
- **Studio opens more calmly (R238, R239, R245, R250, R253).** It wakes the service by itself and says "Waking up". Old failures leave the list. An emptied translation line keeps its boxes. The key preview waits until its checks are finished. The release is shown next to the name.
- **Start is green (R237).**

## 2. Content check: not part of 5.5
ADMIN moved all content checks (R157, R194, R195, R197 to R200, R257, R259) to release 5.9 on January 1, 2027. Their code is in this release, but it is switched off: the install sets none of its switches, creates no Azure Content Safety service and gives no rights for it. **This release therefore makes no content check of its own.** Fal's own check stays on, as in 5.4.4.

**One difference while it is off:** before a finished video is played or downloaded, the API asks its own private table whether a content check was ever used. If that table does not answer, the video is not shown until it answers again. 5.4.4 did not ask.

## 3. Money, ledger and jobs
- **Approved videos stay usable (R247).** Videos and quotes are read by the rules of their own day. New limits block only new videos and redos; a video that was approved before is finished.
- **The exact sound words are part of the approval (R204).** With its switch on, every new approval covers the words and the whole request of each shot. From then on new videos can be made only with HappyWan, no longer with Wan 2.6, shots of older videos made with Wan 2.6 cannot be made again, and a price that was shown before but not approved has to be asked for again.
- **The price is proven twice (R248).** With price cards on, a shot is approved and sent only with Fal's own estimate and our price card for exactly this model and resolution. A bill above the maximum stops that kind of shot until a newer card covers it. Studio says what the maximum rests on. A card holds for at most 30 days, counted from the day on which the price was read, and is renewed with a plan of its own (`deploy/r55/renew/price-cards.json`). After it has ended, nothing new is approved and no further shot is sent; nothing in 5.5 warns before that day. ADMIN decided on January 1, 2027 to switch the cards on at the install. Wan 2.6 has no card. A higher price at Fal needs a new card and a change in the code.
- **Logs say what really happened (R249), and "Fal refused" is said only when Fal said so (R252).** Everything else stays "not confirmed" and is never sent again.
- **Held, booked and billed amounts are shown apart (R188, R168.08),** and every approved job keeps one lasting ID (R242). A voice-over that is started again never pays again for a sentence whose answer was saved. A sentence whose answer was lost may be asked for once more, within the approved maximum.
- **Saved clips (R220).** Every rendered shot can be listed, downloaded, put into a bin and taken back at any time. **Nothing is deleted in 5.5** (ADMIN, Jan 1, 2027); clips in the bin go on using storage.
- **A list of leftover shot texts (R251).** It only reads; nothing is deleted.
- **The project list comes on the first visit (R161).**
- **The voice job (R221)** works through its queue one start at a time, once its switch is on (plan 1). After the install it still looks for work every five minutes. It looks every minute only after a rollout plan of its own (plan 4), which follows at least a day of watching (ADMIN, Jan 1, 2027). In a fault, looking every minute is expected to cost at most about $10 a day; ADMIN's limit is $11. Azure has no technical limit for this, and the worst case is $77.76 a day. ADMIN takes it back to five minutes with one prepared command; it never goes back by itself. Rendering, settlement and assembly stay at five minutes in 5.5; they start on work in 5.6.
- **A lasting record of Fal's requests and bills (R246).** It is switched on by two plans of its own, at least a day apart: 6, it only records, and 7, it decides. *Open: the review. Until then both plans are refused. Needed by about March 20, 2027.*

## 4. Fal keys
- **A page for the four Fal keys (R205 to R207, R209 to R212, R244).** ADMIN pastes a new key; it travels encrypted to a small service of its own that may only add versions to exactly four entries of the private vault. The ledger judges account, rights and end date before anything is saved, and a key counts as proven only by its first good use. The ledger is never resumed by the page.
- **Only ADMIN, only after a new sign-in with a second factor (R208).** *Open: the live proof, and ADMIN's decision about it. Until then the page stays off.*
- **The four old entries (R258)** are taken out of use in three steps of their own, each with ADMIN's approval. *Open. Nothing was touched.*

## 5. Repository and rollout
- License BSD 3-Clause (R255) and third-party notices. Job names of 2 to 32 characters are checked (R170). A test compares the constants of Python, the gateway and the browser (R254).
- **A rollout script (R213 to R219)** that proves the ledger and the jobs stopped before every change, sends each change once, writes checkpoints, goes on after a stop, and says what it waits for and how long each phase took. The goal of 30 minutes (R213) is not reached in 5.5: every replaced program is proven stopped for five minutes, and Azure's own logs can take 20 minutes at the end of a stage. It was rehearsed offline with the old and the new programs. *Open: its first run on ADMIN's PC.*

## 6. Switches
"Studio" is the gateway program. Every way back is a decision and a plan of its own; only those marked "ready" are written.

| Setting and value at the install | Program | Plan | Way back |
|---|---|---|---|
| `STUDIO_VERSIONS_TABLE_ID`: the table's whole Azure name | API | 1, with the new program | Stays. Without it no new plan can use a saved clip (R220) |
| `STUDIO_FILM_ONE_FILE=1` | API | 1 | Take it out, then wait until no approved version with it is open. Finished files stay (R243) |
| `STUDIO_SPEECH_HD_MICRO_PER_MILLION` | Voice job and API, the same value | 1 | Take it out of both while the voice services are stopped and nothing is open, because it changes the digest (R256) |
| `STUDIO_VOICE_TONES=calm,warm,lively` | API | 1 | Take it out (R256) |
| `STUDIO_FINISHING_PRICES_READ`: the day on which the prices were read | Voice job and API, the same value | 1 | None needed. It has to be renewed with the prices |
| `STUDIO_FINISHING_ONE_AT_A_TIME=1` | Voice job | 1 | Only after the job is back at five minutes (R221) |
| `STUDIO_FILM_PRICES=1` | API | 1 | Take it out (R241) |
| `STUDIO_WAKE_API_AT_START=true` | Studio | 1 | Take it out (R238) |
| `LEDGER_DEPLOYMENT_IMAGE_DIGEST`: the new worker's digest | Rendering job | 2 | Goes with its program. An older one needs its own key approval |
| `STUDIO_SEGMENT_LIBRARY=1`, then `STUDIO_ENABLE_SEGMENT_LIBRARY=true` | API, then Studio | 3 | Studio first, then the API. Any value but `1`, or taking it away, switches the page off; whether clips are in the bin is known from a lasting row in the table. An API of 5.4.4 only after the three proofs in `deploy/r55/README.md`, "The bin" (R220) |
| No setting: the voice job looks every 60 seconds in place of 300 | Voice job's start rule | 4 | Ready: `voice_job.ps1 -Back` (R221) |
| `STUDIO_KEEP_SENTENCES=1` | API | 8 | Take it out. Versions approved with it keep it (R242) |
| `STUDIO_WORK_IDS=1`, then `STUDIO_ENABLE_WORK_IDS=true` | API, then Studio | 8 | Studio first, then the API (R242) |
| `STUDIO_MONEY_APART=1`, then `STUDIO_ENABLE_MONEY_APART=true` | API, then Studio | 8 | Studio first, then the API (R188, R168.08) |
| `STUDIO_QUOTE_WORDS_BOUND=1` | API | 8 | Take it out. Prices not approved yet have to be asked for again (R204) |
| `LEDGER_PRICE_EXACT=1`, then `LEDGER_PRICE_CARDS` | Balance reader, then ledger writer. Set but empty stops the writer | 8, then a renewal before the day on which the card ends | Cards first, then the reader, only while no video is being made. A shot approved with a card can never be sent without it (R248) |
| `LEDGER_KEY_VERSIONS=1`, `LEDGER_KEY_JOBS`, `LEDGER_ROLE_OIDS` | Ledger writer | Keys, first half | The writer's switch stays on. Order: `deploy/r55/keys/README.md` |
| `STUDIO_FAL_KEYS=1`, `STUDIO_FAL_KEYS_ADMIN`, `STUDIO_FAL_KEYS_START`, `FAL_KEY_SERVICE_URL`, `FAL_KEY_SERVICE_AUDIENCE`; then `STUDIO_ENABLE_FAL_KEYS=true` | API; then Studio | Keys, first half | Studio, then the API, after the jobs |
| `LEDGER_KEY_VERSIONS=1`; the balance reader also `FAL_KEY_SERVICE_URL`, `FAL_KEY_SERVICE_AUDIENCE` | Balance reader, clip-saving job, rendering job | Keys, second half | First of all, rendering job first |
| `FAL_KEY_SERVICE`, `FAL_KEY_SERVICE_TENANT`, `FAL_KEY_SERVICE_AUDIENCE`, `FAL_KEY_SERVICE_CALLERS`, `FAL_KEY_VAULT_URL` | The new private key service, a program of its own | Its own set-up, before the keys' plan | It can stay; without the API's switch nobody calls it |
| `LEDGER_COVERAGE=record`, and `both` | Ledger writer, and balance reader | 6, not approved | Ready: `back/r246-record.json` |
| `LEDGER_COVERAGE=enforce`, and `only` | Ledger writer, and balance reader | 7, not approved | Ready: `back/r246.json`, only while every fact is proven |
| `LEDGER_COVERAGE_RESIDUAL` | Ledger writer | A plan of its own for late bills, not approved: ADMIN's own decision, before about March 20, 2027 | Goes with `back/r246.json` |
| `VITE_ENABLE_FAL_KEYS`, `VITE_ENABLE_MONEY_APART`, `VITE_ENABLE_WORK_IDS` | Studio's page, set by the build type `r55` | The build, not a plan | Another build |
| `STUDIO_FAL_EXPIRY_DAYS` | API | Not set in 5.5 | Later, once Fal's own expiry is on (R220) |
| `STUDIO_CONTENT_SAFETY`, `STUDIO_SAFETY_OVERRIDE`, every other `STUDIO_SAFETY_…`, `LEDGER_INPUT_CHECK` | None | Not set in 5.5 | Release 5.9. Plan 5 cannot be sealed |

Plan 0 has no setting: it switches off the API's old revisions that nobody visits.

**Two small differences with every switch off:** the one in section 2, and this (R160, R233): the early warning that a line is probably too long now counts the silence around sentences, so it can name a line that 5.4.4 did not. No price, digest or approval changes.

## 7. Known limits of the one file
Players differ. What each one can do is filled in after the test: VLC, Windows Media Player, QuickTime or iPhone, Edge or Chrome, PowerPoint (open). A player that knows only one sound track plays the script's own language; the single-language downloads stay for that.

## 8. Proof
Open: full test run, GitHub's checks, reviews by WorkSpace, rehearsal, install and live tests.

## 9. Folders to keep on ADMIN's PC
The install scripts and the voice job's way back remember what they did on ADMIN's own PC. **Never delete, move or change these folders:**

| Folder | Where | What is in it |
|---|---|---|
| `.r55-rollout` | ADMIN's user folder | Every question and change that was sent to Azure, and what became of it |
| `.r55-voice-back` | ADMIN's user folder | A numbered chain of every attempt to set the voice job back to five minutes |
| `rollout-…` | Beside each sealed plan | One for each part of the install: its plan, checkpoints and receipts. The next part cannot be prepared without them |

They appear when the scripts first run. If one is missing or changed, the scripts stop and change nothing. Programs that are running and videos are not touched. Studio names the first two on the page "Money and key". ADMIN, January 1, 2027: in release 6.1 these records move to Azure Storage.

## 10. Way back
Close the switch first, as the table in section 6 says; then the earlier program. After the first one-file video or HD voice, Studio's gateway goes back only to a prepared 5.4.4 build that can read them. It is coded and tested offline (branch `claude/v5.4.4-gateway-way-back`). *Open: its image has to be built and written down before the second half of plan 1.*
