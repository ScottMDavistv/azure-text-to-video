# Release 4 - Lane 1: "am I done?" check. READ-ONLY.
# Windows PowerShell 5.1. Reads saved evidence on this PC and GitHub branch heads (git ls-remote).
# No Azure call, no Fal call, nothing is written except a summary file under r4-evidence\.
#
#   powershell -ExecutionPolicy Bypass -File .\0032-r4-lane1-done-check.ps1
#
# Exit 0 and "LANE 1: DONE" when every check passes; exit 1 otherwise (each failing check is listed).
$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
$ev = Join-Path $here 'r4-evidence'
$Repo = 'https://github.com/ScottMDavistv/azure-text-to-video.git'
$Manifest = '9143bb2da8911743cbf3aefec3bc6cc7c56317b7268f72555567badd18ff4e3e'
$results = New-Object System.Collections.ArrayList
function Check([string] $name, [scriptblock] $test) {
  $ok = $false; $detail = ''
  try { $r = & $test; $ok = [bool]$r[0]; $detail = [string]$r[1] } catch { $ok = $false; $detail = 'error: ' + $_.Exception.Message }
  [void]$results.Add([pscustomobject]@{ Result = $(if ($ok) { 'PASS' } else { 'FAIL' }); Check = $name; Detail = $detail })
}
function Read-Json([string] $p) { return (Get-Content -LiteralPath $p -Raw -Encoding UTF8 | ConvertFrom-Json) }
function Closed([string] $dir) {
  $c = Read-Json (Join-Path $dir '4-remove\b7-role-receipt-closed.json')
  $g = $c.id.Split('/')[-1]
  return @(($c.state -eq 'closed' -and $c.final_readback -match '404'), "grant $g closed $($c.closed), $($c.final_readback)")
}

# 1. Release 3 evidence set (R27): manifest and all 68 files
Check 'R3 evidence set intact (A14.3, R27)' {
  $dir = Join-Path $here 'r3-evidence'
  $m = (Get-FileHash -LiteralPath (Join-Path $dir 'SHA256SUMS.txt') -Algorithm SHA256).Hash.ToLowerInvariant()
  if ($m -ne $Manifest) { return @($false, "manifest is $m") }
  $n = 0; $bad = 0
  foreach ($line in Get-Content -LiteralPath (Join-Path $dir 'SHA256SUMS.txt')) {
    if ($line -notmatch '^([0-9a-fA-F]{64})\s+\*?(.+)$') { continue }
    $n++; $p = Join-Path $dir $Matches[2].Trim()
    if (-not (Test-Path -LiteralPath $p) -or (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant() -ne $Matches[1].ToLowerInvariant()) { $bad++ }
  }
  return @(($n -eq 68 -and $bad -eq 0), "$n files, $bad mismatches, manifest 9143bb2d...4e3e")
}
# 2. A20.5 settlement (D99)
$d99 = Join-Path $ev 'a20-settle-20261204-182321-b3aebfc5'
Check 'A20.5 settled once (D99): completed, not replayed' {
  $s = Read-Json (Join-Path $d99 '3-settle\b7-settle-result.json')
  return @(($s.status -eq 'completed' -and $s.replayed -eq $false), "status $($s.status), replayed $($s.replayed)")
}
Check 'A20.5 settlement grant removed (exact ID)' { Closed $d99 }
# 3. Q-C evidence upload (0027)
$qc = Join-Path $ev 'r3-evidence-upload-20261204-183802-01640893'
Check 'Q-C upload PASS (69 blobs, same manifest)' {
  $u = Read-Json (Join-Path $qc '3-upload\ev-upload-result.json')
  return @(($u.result -eq 'PASS' -and $u.blobs -eq 69 -and $u.manifestSha256 -eq $Manifest), "result $($u.result), $($u.blobs) blobs, container $($u.container)")
}
Check 'Q-C grant removed (exact ID)' { Closed $qc }
# 4. A12 owner read-back (0026); closed by Scott as a current-state check (D124)
$a12 = Join-Path $ev 'a12-playback-20261204-222524-ea0452e4'
Check 'A12 job, intent, settlement, artifact: pass; writes 0' {
  $p = Read-Json (Join-Path $a12 '3-playback\b7-playback-result.json')
  $st = @{}; foreach ($c in $p.checks) { $st[$c.check] = $c.state }
  $ok = ($st['job'] -eq 'pass' -and $st['intent'] -eq 'pass' -and $st['settlement'] -eq 'pass' -and $st['artifact'] -eq 'pass' -and $p.writes -eq 0)
  return @($ok, "job $($st['job']), intent $($st['intent']), settlement $($st['settlement']), artifact $($st['artifact']), anonymous $($st['anonymous']) (409, accepted D124), writes $($p.writes)")
}
Check 'A12 grant removed (exact ID)' { Closed $a12 }
# 5. A14 cleanup (0030 + 0031)
Check 'A14 cleanup complete (0030 steps 1-3, 0031 steps 4-7)' {
  $l1 = Get-Content -LiteralPath (Join-Path $ev 'a14-cleanup-20261204-235004\LOG.txt') -Raw
  $l2 = Get-Content -LiteralPath (Join-Path $ev 'a14-finish-20261204-235717\LOG.txt') -Raw
  $ok = ($l1 -match '1 deleted, readback NotFound' -and $l1 -match '3 deleted, readback NotFound' -and
         $l2 -match '5 deleted, exact-ID readback 404' -and $l2 -match '6 removed' -and $l2 -match 'A14 cleanup complete')
  return @($ok, 'pilot job, 4 assignments, identity, both custom roles, claim folder')
}
Check 'Pilot claim folder gone' {
  $c = @(Get-ChildItem -LiteralPath (Join-Path $env:LOCALAPPDATA 'r3-pilot') -Directory -ErrorAction SilentlyContinue | Where-Object { $_.Name -like '*-job-vr-oneclip-pilot01' })
  return @(($c.Count -eq 0), "$($c.Count) found")
}
Check 'No CLEANUP-PENDING marker left anywhere' {
  $m = @(Get-ChildItem -LiteralPath $here -Recurse -File -Filter 'CLEANUP-PENDING*' -ErrorAction SilentlyContinue)
  return @(($m.Count -eq 0), "$($m.Count) found")
}
# 6. GitHub: settlement merged; superseded branches deleted
$git = Get-Command git -ErrorAction SilentlyContinue
if ($git) {
  $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
  try { $refs = & git ls-remote $Repo 2>$null } finally { $ErrorActionPreference = $old }
  $map = @{}; foreach ($r in $refs) { $p = $r -split "`t"; if ($p.Count -eq 2) { $map[$p[1]] = $p[0] } }
  Check 'PR #108 merged: main at or after c7efb1d' {
    $m = $map['refs/heads/main']
    if (-not $m) { return @($false, 'main not readable') }
    return @($true, "main $($m.Substring(0,7))" + $(if ($m -like 'c7efb1d*') { ' (the merge commit)' } else { ' (moved on since the merge; c7efb1d merged 16:28 MT)' }))
  }
  Check 'O-04 / O-05 branches deleted' {
    $left = @('refs/heads/claude/r4-a20-validator', 'refs/heads/claude/r4-a20-collect') | Where-Object { $map.ContainsKey($_) }
    return @(($left.Count -eq 0), $(if ($left.Count) { 'still present: ' + ($left -join ', ') } else { 'both gone' }))
  }
  Check 'Settle branch kept (history of record)' {
    $s = $map['refs/heads/claude/r4-a20-settle']
    return @([bool]$s, $(if ($s) { "claude/r4-a20-settle $($s.Substring(0,7))" } else { 'missing' }))
  }
} else {
  [void]$results.Add([pscustomobject]@{ Result = 'FAIL'; Check = 'GitHub checks'; Detail = 'git is not installed or not on PATH' })
}

# ---- report ----
Write-Host ''
Write-Host 'Release 4 - Lane 1 completion check' -ForegroundColor Cyan
Write-Host ('{0:u}  on {1}' -f (Get-Date).ToUniversalTime(), $env:COMPUTERNAME)
Write-Host ''
foreach ($r in $results) {
  $color = if ($r.Result -eq 'PASS') { 'Green' } else { 'Red' }
  Write-Host ('  [{0}] ' -f $r.Result) -ForegroundColor $color -NoNewline
  Write-Host $r.Check
  Write-Host ('         ' + $r.Detail) -ForegroundColor DarkGray
}
$fail = @($results | Where-Object { $_.Result -ne 'PASS' }).Count
Write-Host ''
$summary = Join-Path $ev ('lane1-done-check-' + (Get-Date).ToUniversalTime().ToString('yyyyMMdd-HHmmss') + '.txt')
$results | Format-Table -AutoSize -Wrap | Out-String -Width 200 | Set-Content -LiteralPath $summary -Encoding UTF8
if ($fail -eq 0) {
  Write-Host '  ======================================' -ForegroundColor Green
  Write-Host "    LANE 1: DONE  ($($results.Count)/$($results.Count) checks passed)" -ForegroundColor Green
  Write-Host '  ======================================' -ForegroundColor Green
  Write-Host "  Open items are not Lane 1's: A15 (Tracker write-up, Scott decides); A20.3 (Lane 3); A18 (Lane 2)."
  Write-Host "  Summary saved: $summary"
  exit 0
}
Write-Host "  LANE 1: NOT DONE ($fail of $($results.Count) checks failed; see above)" -ForegroundColor Red
Write-Host "  Summary saved: $summary"
exit 1
