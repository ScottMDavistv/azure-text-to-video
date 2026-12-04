# Release 4 A12: owner playback check of the settled A10 pilot clip, in ONE command (D-speed-1: one
# approved command per live window). READ-ONLY. Windows PowerShell 5.1; runs in WSL Ubuntu-24.04.
#
#   powershell -ExecutionPolicy Bypass -File .\0026-r4-a12-playback-window.ps1 -Approve PLAYBACK-A10-WINDOW
#
# Run it only AFTER the A20.5 settlement window (0025) completed. Steps, in order, each with its own
# evidence folder under r4-evidence\a12-playback-<time>\:
#   1 define    verify the read-only custom role "R4 B7 pilot blob reader" exactly (or create it).
#   2 grant     that role to Scott on the oneclip-pilot container ONLY, with an Azure condition that refuses
#               blob reads after the deadline (-Hours 1 or 2, default 1). Never the writer role.
#   3 playback  one_clip_playback_check.py --check-pilot: the finalized job row, the intent, the actual
#               settlement receipt, the private download (hash + one-clip validation) and an anonymous GET
#               that must be refused. No Fal key, nothing rendered, nothing written.
#   4 remove    ALWAYS (try/finally), bound to the assignment GUID THIS run chose and recorded
#               (CLEANUP-PENDING.txt) BEFORE the grant call; never another grant.
# Exit 0 only if playback PASSed AND the planned grant's closure is confirmed; 75 if removal needs
# reconciliation; otherwise 78. 64 usage. Recovery (removal only, exact ID):
#   powershell -ExecutionPolicy Bypass -File .\0026-r4-a12-playback-window.ps1 -Approve PLAYBACK-A10-WINDOW -RemoveOnly -AssignmentId <guid>
param([string] $Approve = '', [ValidateRange(1, 2)] [int] $Hours = 1, [switch] $RemoveOnly,
      [ValidatePattern('^$|^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')] [string] $AssignmentId = '')
# Same grant/cleanup discipline as 0025 v14: own evidence folder; the reader grant's GUID is chosen here,
# written to CLEANUP-PENDING.txt BEFORE the grant call, and bound through grant, playback, remove, closure.
$ErrorActionPreference = 'Stop'
$Distro = 'Ubuntu-24.04'
$Bundle = 'r4-b7\r4-b7-backend-a68c1fb.tar.gz'
$CleanupPins = @{
  'r4-b7\b7-role.sh' = 'e149a4f91d127852f46241ce83a6d04b72e6922c33aa1b929896256c8e47de88'
  'r4-b7\b7-common.sh' = '036183cb63eeaee00ae64510bf0f93c348acee6efc1f2a4d94e2ed29645b5bcb'
}
$PilotJob = 'bedab896-f256-52ca-a017-7231c9c48009'
$CheckPins = @{
  'r4-b7\b7-playback.sh' = '4a09d09a439886b7d408c38633e578fafe0f1f02484c8addf85bd466d81a899e'
  'r4-b7\r4-b7-backend-a68c1fb.tar.gz' = 'a3d6c98ec26a751adcf127d5781f1915b2c17e5ba4487de9b2b6eb46a75a1f84'
}
$here = $PSScriptRoot
$repo = Split-Path -Parent $here
function Stop-B7($m, $code = 78) { Write-Host "STOPPED: $m"; exit $code }
# B7-08: device codes are shown on screen but never written to the saved logs.
function Test-Secret($l) { return ($l -match 'devicelogin' -or $l -match '(?i)enter the code') }
function Sha($p) { (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant() }
function To-Wsl($p) {
  $full = [IO.Path]::GetFullPath($p)
  if ($full -notmatch '^([A-Za-z]):\\(.*)$') { Stop-B7 "not a drive path: $full" }
  return '/mnt/' + $Matches[1].ToLowerInvariant() + '/' + ($Matches[2] -replace '\\', '/')
}
function Test-Pins($pins) {
  foreach ($rel in $pins.Keys) {
    $p = Join-Path $here $rel
    if (-not (Test-Path -LiteralPath $p -PathType Leaf)) { Stop-B7 "missing $rel" }
    if ((Sha $p) -ne $pins[$rel]) { Stop-B7 "$rel is not the reviewed file" }
  }
}
# B7-02: nothing inherited reaches bash: --exec (no shell), env -i, no profile or rc files.
$Clean = @('-d', $Distro, '--exec', '/usr/bin/env', '-i', 'PATH=/usr/bin:/bin', 'LANG=C.UTF-8', '/bin/bash', '--noprofile', '--norc')

if ($Approve -cne 'PLAYBACK-A10-WINDOW') { Stop-B7 'needs -Approve PLAYBACK-A10-WINDOW (Scott''s one approval for the whole window)' 64 }
if ($AssignmentId -and -not $RemoveOnly) { Stop-B7 '-AssignmentId is only for -RemoveOnly' 64 }
if ($RemoveOnly -and -not $AssignmentId) { Stop-B7 '-RemoveOnly needs -AssignmentId <guid> (from CLEANUP-PENDING.txt)' 64 }
Test-Pins $CleanupPins                       # cleanup needs only these two
if (-not $RemoveOnly) { Test-Pins $CheckPins }

$stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMdd-HHmmss')
$evRoot = Join-Path $repo 'Powershell Scripts\r4-evidence'
if (-not (Test-Path -LiteralPath $evRoot)) { New-Item -ItemType Directory -Path $evRoot -Force | Out-Null }
$runId = [guid]::NewGuid().ToString('N').Substring(0, 8)
$root = Join-Path $evRoot ("a12-playback-{0}-{1}" -f $stamp, $runId)
New-Item -ItemType Directory -Path $root | Out-Null          # no -Force: an existing folder is an error (exclusive)
$summary = Join-Path $root 'window-summary.txt'
$pending = Join-Path $root 'CLEANUP-PENDING.txt'
$allPins = $CleanupPins.Clone(); if (-not $RemoveOnly) { foreach ($k in $CheckPins.Keys) { $allPins[$k] = $CheckPins[$k] } }
$hdr = ($allPins.Keys | Sort-Object | ForEach-Object { "$_=$($allPins[$_])" }) -join ' '
"A12 playback window started {0:u} on {1}; hours={2}; removeOnly={3}; assignment={4}; files: {5}" -f (Get-Date).ToUniversalTime(), $env:COMPUTERNAME, $Hours, [bool]$RemoveOnly, $AssignmentId, $hdr |
  Set-Content -LiteralPath $summary -Encoding UTF8
function Note($t) { Write-Host $t; $t | Add-Content -LiteralPath $summary -Encoding UTF8 }

# Role steps: output is captured (device-code lines filtered) into the step's log.
function Invoke-Role($mode, $sub, $extra) {
  $evid = Join-Path $root $sub; New-Item -ItemType Directory -Path $evid -Force | Out-Null
  $log = Join-Path $evid 'b7-role-log.txt'
  "B7 role $mode started {0:u}" -f (Get-Date).ToUniversalTime() | Set-Content -LiteralPath $log -Encoding UTF8
  $a = $Clean + @((To-Wsl (Join-Path $here 'r4-b7\b7-role.sh')), $mode, (To-Wsl $evid))
  if ($extra) { $a += @(([string]$extra) -split "`n") }
  $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
  $out = New-Object System.Collections.ArrayList
  try { & wsl @a 2>&1 | ForEach-Object { $line = "$_"; Write-Host $line; [void]$out.Add($line) }; $code = $LASTEXITCODE }
  finally { $ErrorActionPreference = $old }
  $out | Where-Object { -not (Test-Secret $_) } | Add-Content -LiteralPath $log -Encoding UTF8
  "exit=$code" | Add-Content -LiteralPath $log -Encoding UTF8
  Note "step $sub ($mode): exit $code"
  return $code
}
# Cleanup bound to one planned assignment; returns 0 only with a matching closure record.
function Invoke-Cleanup($guid) {
  $rm = Invoke-Role 'remove-reader' '4-remove' $guid
  if ($rm -ne 0) { return $rm }
  $closed = Join-Path (Join-Path $root '4-remove') 'b7-role-receipt-closed.json'
  if (-not (Test-Path -LiteralPath $closed -PathType Leaf)) { Note 'remove reported success but left no closure record'; return 78 }
  $rec = Get-Content -LiteralPath $closed -Raw | ConvertFrom-Json
  if ($rec.state -ne 'closed' -or -not ([string]$rec.id).EndsWith('/roleAssignments/' + $guid)) { Note 'closure record does not match the planned assignment'; return 78 }
  Note "closure confirmed for planned assignment $guid"
  return 0
}
# L-34: a run that stops after preparing but before the check removes its own prepared directory.
function Invoke-Discard {
  $a = $Clean + @((To-Wsl (Join-Path $here 'r4-b7\b7-playback.sh')), 'discard', $runId)
  $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
  try { $o = & wsl @a 2>&1; $c = $LASTEXITCODE } finally { $ErrorActionPreference = $old }
  $o | ForEach-Object { "$_" } | Where-Object { -not (Test-Secret $_) } | ForEach-Object { Note $_ }
  Note "discard prepared run ${runId}: exit $c"
}
function Set-Pending($guid) {
  @("Cleanup of reader assignment $guid is NOT confirmed. Do not run another window before it is removed.",
    'Recover (exact ID, removal only):',
    "  powershell -ExecutionPolicy Bypass -File .\0026-r4-a12-playback-window.ps1 -Approve PLAYBACK-A10-WINDOW -RemoveOnly -AssignmentId $guid") |
    Set-Content -LiteralPath $pending -Encoding UTF8
}

if ($RemoveOnly) {
  Set-Pending $AssignmentId; $rm = Invoke-Cleanup $AssignmentId
  if ($rm -eq 0 -and (Test-Path -LiteralPath $pending)) { Remove-Item -LiteralPath $pending }
  Note "A12 window (remove only) finished: remove $rm. Evidence: $root"
  exit $rm
}

# Review 8: everything that does not need the grant -- fresh bundle extraction, the hash-locked install,
# sign-in and the existing-role checks -- runs BEFORE it, in 0-prepare. After the grant the check only
# verifies the sealed preparation, looks up the grant (bounded) and runs the read-only Python step.
$pevid = Join-Path $root '0-prepare'; New-Item -ItemType Directory -Path $pevid | Out-Null
$plog = Join-Path $pevid 'b7-prepare-log.txt'
$a = $Clean + @((To-Wsl (Join-Path $here 'r4-b7\b7-playback.sh')), 'prepare', (To-Wsl (Join-Path $here $Bundle)),
                $CheckPins[$Bundle], (To-Wsl $pevid), $runId)
Write-Host 'Prepare (before any grant): if a device code appears, open the link and enter it.'
$old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
$out = New-Object System.Collections.ArrayList
try { & wsl @a 2>&1 | ForEach-Object { $line = "$_"; Write-Host $line; [void]$out.Add($line) }; $prep = $LASTEXITCODE }
finally { $ErrorActionPreference = $old }
$out | Where-Object { -not (Test-Secret $_) } | Set-Content -LiteralPath $plog -Encoding UTF8
"exit=$prep" | Add-Content -LiteralPath $plog -Encoding UTF8
Note "step 0-prepare (prepare): exit $prep"
if ($prep -ne 0) { Note "A12 window stopped at prepare (exit $prep); nothing was defined or granted. Evidence: $root"; exit 78 }

$def = Invoke-Role 'define-reader' '1-define' $null
if ($def -ne 0) { Invoke-Discard; Note "A12 window stopped at define (exit $def); nothing was granted. Evidence: $root"; exit 78 }
$grant = -1; $check = -1
$planned = [guid]::NewGuid().ToString().ToLowerInvariant()
Set-Pending $planned                          # recovery record exists BEFORE the grant call (host death included)
try {
  $grant = Invoke-Role 'grant-reader' '2-grant' "$Hours`n$planned"
  if ($grant -eq 0) {
    # Read-only check; output captured with device-code lines filtered (as the role steps), result line
    # in 3-playback\b7-playback-result.json. It runs only on the reader grant whose ID is $planned.
    $evid = Join-Path $root '3-playback'; New-Item -ItemType Directory -Path $evid | Out-Null
    $log = Join-Path $evid 'b7-playback-log.txt'
    $a = $Clean + @((To-Wsl (Join-Path $here 'r4-b7\b7-playback.sh')), 'run', (To-Wsl (Join-Path $here $Bundle)),
                    $CheckPins[$Bundle], (To-Wsl $evid), $planned, $runId)
    Write-Host 'Playback check (prepared before the grant; nothing is installed now).'
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    $out = New-Object System.Collections.ArrayList
    try { & wsl @a 2>&1 | ForEach-Object { $line = "$_"; Write-Host $line; [void]$out.Add($line) }; $check = $LASTEXITCODE }
    finally { $ErrorActionPreference = $old }
    $out | Where-Object { -not (Test-Secret $_) } | Set-Content -LiteralPath $log -Encoding UTF8
    "exit=$check" | Add-Content -LiteralPath $log -Encoding UTF8
    Note "step 3-playback (check): exit $check"
    # Review 7: exit 0 alone is not enough. The receipt must be a PASS for the pinned job, all five checks.
    if ($check -eq 0) {
      $rcpt = Join-Path $evid 'b7-playback-result.json'
      $okReceipt = $false
      try {
        $lines = @(Get-Content -LiteralPath $rcpt -ErrorAction Stop | Where-Object { $_.Trim() -like '{*' })
        $r = $lines[-1] | ConvertFrom-Json
        $names = @($r.checks | ForEach-Object { $_.check }) -join ','
        $states = @($r.checks | Where-Object { $_.state -ne 'pass' }).Count
        $okReceipt = ($r.result -ceq 'PASS' -and $r.job_id -ceq $PilotJob -and $names -ceq 'job,intent,settlement,artifact,anonymous' -and $states -eq 0 -and $r.writes -eq 0)
      } catch { $okReceipt = $false }
      if (-not $okReceipt) { Note 'playback exited 0 but its receipt is missing, malformed or not a PASS for the pinned job: not a PASS'; $check = 78 }
    }
  } else {
    Note "grant did not complete (exit $grant): playback check skipped"
    Invoke-Discard
  }
} finally {
  # Always: bound to the GUID recorded before the grant call, whatever happened after it.
  $rm = Invoke-Cleanup $planned
  if ($rm -eq 0) { Remove-Item -LiteralPath $pending -ErrorAction SilentlyContinue }
}
if ($rm -eq 75) {
  Note "A12 window: check $check; CLEANUP PENDING (remove needs reconcile, exit 75). See CLEANUP-PENDING.txt. Evidence: $root"
  exit 75
}
if ($rm -ne 0) { Note "A12 window: check $check; CLEANUP PENDING (remove exit $rm). See CLEANUP-PENDING.txt. Evidence: $root"; exit 78 }
if ($check -eq 0) { Note "A12 window finished: playback PASS and grant closure confirmed. Evidence: $root"; exit 0 }
Note "A12 window finished without a PASS: grant $grant, check $check (see 3-playback\b7-playback-result.json), cleanup confirmed. Evidence: $root"
exit 78
