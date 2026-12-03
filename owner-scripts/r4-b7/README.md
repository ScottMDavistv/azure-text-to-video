# R4 B7: owner-copy collect in WSL Ubuntu-24.04

- `0023-r4-b7-collect.ps1` (Windows PowerShell 5.1) checks the pinned files and the A10 clip, then runs `r4-b7/b7-wsl.sh` inside `Ubuntu-24.04`.
- `b7-wsl.sh`: native Linux `az` only; `az login --tenant 773e9051-…` (device code); tenant and object ID checked; role assignments on `sttextvideo1794671698` recorded (read-only); `one_clip_collect_cli.py --preflight` (no writes) or `--collect-only` (`-Mode collect -Approve STORE-A10-ONCE`, separately approved).
- The backend bundle `r4-b7-backend-c75d2d9.tar.gz` is `git archive` of `backend/` (tests excluded) at integration `c75d2d9`, gzip -n -9: sha256 `3e08a6d6ff77f981bdd9a93606def4425fd813e7ccd919dbcde46ce406c1f16c`. It is not committed; rebuild it from that commit to verify.
- Offline test: `r4-b7-mocktest/` (watcher-run on Scott's PC 2026-12-03 04:12Z: 13/13 PASS on PowerShell 5.1.26100). The bash runner was tested in Linux with a fake `az` (happy path through tenant-bound token acquisition; wrong tenant, wrong object ID, bundle hash, wrong/short file, link file and bad mode all stop).
