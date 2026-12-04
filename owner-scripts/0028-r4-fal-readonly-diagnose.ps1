# 0028 -- RETIRED (A20.5 settle review 10, 2026-12-04).
# The read-only Fal diagnosis ran three times on 2026-12-04 (14:53Z, 16:22Z, 16:24Z; v1, Fal GETs only) and
# found both causes of the 0025 hold. ChatGPT's round-10 review asked that it not be run again as-is (its
# redaction scrubbed raw text before parsing; error bodies were read unbounded). It is not needed again, so
# this version refuses to run. The evidence stays in r4-evidence\fal-diagnose-*\. The last runnable version
# is in git history (c96e07b).
Write-Host '0028 is retired and does nothing. See owner-scripts/r4-b7/README.md (v21).'
exit 64
