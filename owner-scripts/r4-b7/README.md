# R4 B7: owner-copy collect in WSL Ubuntu-24.04

- `0023-r4-b7-collect.ps1` (Windows PowerShell 5.1) checks the pinned files and the A10 clip, then runs `r4-b7/b7-wsl.sh` inside `Ubuntu-24.04`.
- `b7-wsl.sh`: native Linux `az` only; `az login --tenant 773e9051-…` (device code); tenant and object ID checked; role assignments on `sttextvideo1794671698` recorded (read-only); `one_clip_collect_cli.py --preflight` (no writes) or `--collect-only` (`-Mode collect -Approve STORE-A10-ONCE`, separately approved).
- The backend bundle `r4-b7-backend-c75d2d9.tar.gz` is `git archive` of `backend/` (tests excluded) at integration `c75d2d9`, gzip -n -9: sha256 `3e08a6d6ff77f981bdd9a93606def4425fd813e7ccd919dbcde46ce406c1f16c`. It is not committed; rebuild it from that commit to verify.
- Offline test: `r4-b7-mocktest/` (watcher-run on Scott's PC 2026-12-03 04:12Z: 13/13 PASS on PowerShell 5.1.26100). The bash runner was tested in Linux with a fake `az` (happy path through tenant-bound token acquisition; wrong tenant, wrong object ID, bundle hash, wrong/short file, link file and bad mode all stop).

## First real preflight (2026-12-03 04:18Z, Scott, read-only): exit 0, `preflight_ok`
- Ubuntu 24.04.5, Python 3.12.3, native az 2.94.0, ffmpeg 6.1.1; tenant `773e9051-…` and object ID `d707e5a8-…` confirmed.
- Inherited roles: Owner (subscription), Foundry User/Owner. Child-scope (table/container) assignments were not listed by that version; v2 of the runner records them, and the run log is now written as UTF-8 (5.1 Tee-Object appended UTF-16).

## Second real preflight (2026-12-03 04:22Z, read-only): exit 0, `preflight_ok`
- Child-scope roles: **Storage Table Data Contributor on `VideoJobs` only. No blob data role on `oneclip-pilot`.** Subscription Owner is control-plane only, so the collect blob write would fail (403) and leave an "uncertain" hold.
- v3 of the runner checks this: preflight prints a NOTE; collect STOPS before the Python step unless Storage Blob Data Contributor/Owner is on the container or the account.
- Collect therefore needs a time-bounded Storage Blob Data Contributor on `oneclip-pilot` for Scott (its own approval, removed afterwards).

## 0024 blob role (grant/remove/show)
- One role (Storage Blob Data Contributor `ba92f5b4-…`), one principal (Scott), one scope (`…/containers/oneclip-pilot`). Grant is idempotent and read back; remove deletes only matching assignments by ID (refuses any ID outside the container scope) and checks they are gone. `-Approve GRANT-BLOB-ROLE` / `REMOVE-BLOB-ROLE` required.
- Bash runner tested in Linux with a stateful fake `az` (grant, re-grant, remove, re-remove, foreign ID refused, wrong owner, create failure, no read-back, delete no-op). Watcher run 2026-12-03 04:29Z: 22/22 PASS (0023 + 0024) on PowerShell 5.1.
