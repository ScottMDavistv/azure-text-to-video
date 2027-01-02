# Ways back

None is automatic. Each is a decision and an approved plan of its own. For R246's two files see `../r246/README.md`.

## Studio, after the first video with the one file or an HD voice (`studio.json`)
Plain 5.4.4 refuses the whole list of versions then. So Studio goes back to a prepared 5.4.4 that also reads what 5.5 wrote (branch `claude/v5.4.4-gateway-way-back`). The API, the jobs and the ledger stay on 5.5.

**Before plan 1: build it.** `build_studio.ps1`, with ADMIN's approval of its own, before plan 0 or between two rollouts whose evidence is finished. **Never between two stages of a rollout, nor after a stop:** the lock does not notice that, and the rollout could then never finish. So `-Build` needs ADMIN's word, `-NobodyElse`. What may be built stands in `studio-build.json`. Beside the script belong `studio-back.tar`, `r55-versions.json`, `studio_reads.py` and `studio-build.json`.
- `studio-back.tar` is made on Linux, in a clean checkout of the commit in `studio-build.json`, with `umask 022`: `bash gateway/build_context_durable_prod.sh <folder> r54`. It is then `<folder>.tar`. `r55-versions.json` is `gateway/tests/fixtures/r55-versions.json` of the same commit.
- **Exactly these reviewed files are handed to ADMIN's PC.** They are never made again or checked out on Windows, because line ends and rights would change them. The script refuses any other file.
- After a run that was interrupted, the registry is read once more on its own. If it is not private, the script's closing command is run, with ADMIN's approval.

**After the build, so that the plan can be sealed:** until then `held_for` and `forms` both refuse it. From the receipt with PASS, the exact image goes into `forms`, `STUDIO_BACK_IMAGE` (with `\\.` for each point), and `held_for` is taken out. The page already stands there. Then only this pair is taken, never the image of plain 5.4.4.

**Before it runs:**
- **Plan 1 is finished.** If it stopped just before `api-switches-old-off`, finish it first with `-Continue`.
- **No change of a Fal key is open.** This Studio has no keys page. While a change is open, the ledger refuses Resume, and nobody could finish the change. So finish or discard it on the page "Fal keys" first. The plan does not check this: ADMIN looks at the page.
- The voice services are stopped and empty. The plan checks that.

**Meanwhile Studio does not have:** the Fal keys page, "Saved clips" with its bin, the job list and the amounts of each shot, the one file, the HD voices and tones. Nothing of it is lost; it is there again with 5.5. A logo on a video whose last voice-over has an HD voice or a tone is made without that voice-over, and the page says so before the price.

If the content check of release 5.9 was ever switched on, this way back needs a new review first.
