# Release 4 A20.5: settle the ONE A10 Fal request for the pilot job, in ONE command (Scott's decision
# D-speed-1, 2026-12-03: one approved command per live window). Windows PowerShell 5.1; runs in WSL Ubuntu-24.04.
#
#   powershell -ExecutionPolicy Bypass -File .\0025-r4-a20-settle-window.ps1 -Approve SETTLE-A10-WINDOW
#
# Steps, in order, each with its own evidence folder under r4-evidence\a20-settle-<time>\:
#   1 define   the read-only custom role "R4 B7 pilot blob reader" (blob read only, assignable in
#              rg-textvideo-dev only), or verify it exactly if it already exists.
#   2 grant    that role to Scott on the oneclip-pilot container ONLY, with an Azure condition that refuses
#              blob reads after the deadline (-Hours 1 or 2, default 1). Never the writer role.
#   3 settle   one_clip_settle_cli.py for the pinned A10 pilot (job bedab896..., request 01a2348b...):
#              before any ledger write it checks the live job row, the intent and the STORED BYTES against
#              the A10 pin (sha256 a9ab75e4..., 979,963 bytes) in oneclip-pilot, then captures Fal's request
#              record and billing events with the two READ-ONLY Fal keys (typed at hidden prompts; never
#              stored, never in the environment or logs), settles once and finalizes.
#              Keys (round 10, learned live 2026-12-04): the BILLING key must be on Fal's BILLING preset
#              (a custom key with the three documented permissions got HTTP 403 on billing-events); the
#              REQUESTS key needs models:requests:read. Both in the workspace that ran request 01a2348b.
#              Paste the billing key at the FIRST prompt. A hold prints its specific reason ("detail"). Render stays disabled:
#              no render key, every paid/render switch absent. Pending or conflicting evidence holds.
#   4 remove   ALWAYS (try/finally), bound to the assignment GUID THIS run chose and recorded (CLEANUP-PENDING.txt)
#              BEFORE the grant call; never another grant. Success needs a closure record for that exact ID
#              (a GUID that was never created is proven absent by exact ID and closed as never_created).
# Stops at the first problem; nothing after a failed define runs. Exit 0 only if settle completed AND the
# planned grant's closure is confirmed; 75 if removal needs reconciliation; otherwise 78. 64 usage.
# If cleanup is not confirmed (or this window is interrupted), CLEANUP-PENDING.txt stays in the evidence
# folder with the exact recovery command. Recovery needs only the two pinned role scripts:
#   powershell -ExecutionPolicy Bypass -File .\0025-r4-a20-settle-window.ps1 -Approve SETTLE-A10-WINDOW -RemoveOnly -AssignmentId <guid>
# Never re-run settlement to clean up.
param([string] $Approve = '', [ValidateRange(1, 2)] [int] $Hours = 1, [switch] $RemoveOnly,
      [ValidatePattern('^$|^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')] [string] $AssignmentId = '')
# v14 (A20.5 review 2): every run has its own exclusive evidence folder; the reader grant's GUID is chosen
# here, written to CLEANUP-PENDING.txt BEFORE the grant call, and bound through grant, settle, remove, closure.
$ErrorActionPreference = 'Stop'
$Distro = 'Ubuntu-24.04'
$Bundle = 'r4-b7\r4-b7-backend-a68c1fb.tar.gz'
$CleanupPins = @{
  'r4-b7\b7-role.sh' = 'e149a4f91d127852f46241ce83a6d04b72e6922c33aa1b929896256c8e47de88'
  'r4-b7\b7-common.sh' = '036183cb63eeaee00ae64510bf0f93c348acee6efc1f2a4d94e2ed29645b5bcb'
}
$SettlePins = @{
  'r4-b7\b7-wsl.sh' = '572d226f6c2561d2f0457e4b238e653b37665c423ee3b2e4f27b74b4c09c5a5f'
  'r4-b7\r4-b7-backend-a68c1fb.tar.gz' = 'a3d6c98ec26a751adcf127d5781f1915b2c17e5ba4487de9b2b6eb46a75a1f84'
}
$A10Sha = 'a9ab75e4b8f2df079b2f1f05bb3f32da8f66e9454ef45027b305b721d3a9d88f'; $A10Bytes = 979963
$here = $PSScriptRoot
$repo = Split-Path -Parent $here
$a10 = Join-Path $repo 'pilot-output\r3-a10-paid-bedab896.mp4'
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

if ($Approve -cne 'SETTLE-A10-WINDOW') { Stop-B7 'needs -Approve SETTLE-A10-WINDOW (Scott''s one approval for the whole window)' 64 }
if ($AssignmentId -and -not $RemoveOnly) { Stop-B7 '-AssignmentId is only for -RemoveOnly' 64 }
if ($RemoveOnly -and -not $AssignmentId) { Stop-B7 '-RemoveOnly needs -AssignmentId <guid> (from CLEANUP-PENDING.txt)' 64 }
Test-Pins $CleanupPins                       # cleanup needs only these two
if (-not $RemoveOnly) {
  Test-Pins $SettlePins
  if (-not (Test-Path -LiteralPath $a10 -PathType Leaf)) { Stop-B7 'A10 file not found in pilot-output' }
  $item = Get-Item -LiteralPath $a10
  if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { Stop-B7 'A10 file is a link' }
  if ($item.Length -ne $A10Bytes -or (Sha $a10) -ne $A10Sha) { Stop-B7 'A10 file is not the pinned clip' }
}

$stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMdd-HHmmss')
$evRoot = Join-Path $repo 'Powershell Scripts\r4-evidence'
if (-not (Test-Path -LiteralPath $evRoot)) { New-Item -ItemType Directory -Path $evRoot -Force | Out-Null }
$runId = [guid]::NewGuid().ToString('N').Substring(0, 8)
$root = Join-Path $evRoot ("a20-settle-{0}-{1}" -f $stamp, $runId)
New-Item -ItemType Directory -Path $root | Out-Null          # no -Force: an existing folder is an error (exclusive)
$summary = Join-Path $root 'window-summary.txt'
$pending = Join-Path $root 'CLEANUP-PENDING.txt'
$allPins = $CleanupPins.Clone(); if (-not $RemoveOnly) { foreach ($k in $SettlePins.Keys) { $allPins[$k] = $SettlePins[$k] } }
$hdr = ($allPins.Keys | Sort-Object | ForEach-Object { "$_=$($allPins[$_])" }) -join ' '
"A20.5 settle window started {0:u} on {1}; hours={2}; removeOnly={3}; assignment={4}; files: {5}" -f (Get-Date).ToUniversalTime(), $env:COMPUTERNAME, $Hours, [bool]$RemoveOnly, $AssignmentId, $hdr |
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
function Set-Pending($guid) {
  @("Cleanup of reader assignment $guid is NOT confirmed. Do not re-run settlement.",
    'Recover (exact ID, removal only):',
    "  powershell -ExecutionPolicy Bypass -File .\0025-r4-a20-settle-window.ps1 -Approve SETTLE-A10-WINDOW -RemoveOnly -AssignmentId $guid") |
    Set-Content -LiteralPath $pending -Encoding UTF8
}

if ($RemoveOnly) {
  Set-Pending $AssignmentId; $rm = Invoke-Cleanup $AssignmentId
  if ($rm -eq 0 -and (Test-Path -LiteralPath $pending)) { Remove-Item -LiteralPath $pending }
  Note "A20.5 window (remove only) finished: remove $rm. Evidence: $root"
  exit $rm
}

# Review 8: everything that does not need the grant -- fresh bundle extraction, the hash-locked install,
# the owner-file check, sign-in and the existing-role checks -- runs BEFORE it, in 0-prepare. After the
# grant, settle only verifies the sealed preparation, looks up the grant (bounded) and runs the CLI.
$pevid = Join-Path $root '0-prepare'; New-Item -ItemType Directory -Path $pevid | Out-Null
$plog = Join-Path $pevid 'b7-prepare-log.txt'
$a = $Clean + @((To-Wsl (Join-Path $here 'r4-b7\b7-wsl.sh')), 'prepare-settle', (To-Wsl (Join-Path $here $Bundle)),
                $SettlePins[$Bundle], (To-Wsl $a10), (To-Wsl $pevid), $runId)
Write-Host 'Prepare (before any grant): if a device code appears, open the link and enter it.'
$old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
$out = New-Object System.Collections.ArrayList
try { & wsl @a 2>&1 | ForEach-Object { $line = "$_"; Write-Host $line; [void]$out.Add($line) }; $prep = $LASTEXITCODE }
finally { $ErrorActionPreference = $old }
$out | Where-Object { -not (Test-Secret $_) } | Set-Content -LiteralPath $plog -Encoding UTF8
"exit=$prep" | Add-Content -LiteralPath $plog -Encoding UTF8
Note "step 0-prepare (prepare-settle): exit $prep"
if ($prep -ne 0) { Note "A20.5 window stopped at prepare (exit $prep); nothing was defined or granted. Evidence: $root"; exit 78 }

$def = Invoke-Role 'define-reader' '1-define' $null
if ($def -ne 0) { Note "A20.5 window stopped at define (exit $def); nothing was granted. Evidence: $root"; exit 78 }
$grant = -1; $settle = -1
$planned = [guid]::NewGuid().ToString().ToLowerInvariant()
Set-Pending $planned                          # recovery record exists BEFORE the grant call (host death included)
try {
  $grant = Invoke-Role 'grant-reader' '2-grant' "$Hours`n$planned"
  if ($grant -eq 0) {
    # Settle runs attached to the console (the hidden key prompts need it); b7-wsl.sh keeps its own
    # filtered log and writes the one result line to 3-settle\b7-settle-result.json. It runs only on
    # the reader grant whose ID is $planned.
    $evid = Join-Path $root '3-settle'; New-Item -ItemType Directory -Path $evid | Out-Null
    $a = $Clean + @((To-Wsl (Join-Path $here 'r4-b7\b7-wsl.sh')), 'settle', (To-Wsl (Join-Path $here $Bundle)),
                    $SettlePins[$Bundle], (To-Wsl $a10), (To-Wsl $evid), $planned, $runId)
    Write-Host 'Settle (prepared before the grant): type the two READ-ONLY Fal keys at the hidden prompts.'
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try { & wsl @a; $settle = $LASTEXITCODE } finally { $ErrorActionPreference = $old }
    Note "step 3-settle (settle): exit $settle"
  } else {
    Note "grant did not complete (exit $grant): settle skipped"
  }
} finally {
  # Always: bound to the GUID recorded before the grant call, whatever happened after it.
  $rm = Invoke-Cleanup $planned
  if ($rm -eq 0) { Remove-Item -LiteralPath $pending -ErrorAction SilentlyContinue }
}
if ($rm -eq 75) {
  Note "A20.5 window: settle $settle; CLEANUP PENDING (remove needs reconcile, exit 75). See CLEANUP-PENDING.txt. Evidence: $root"
  exit 75
}
if ($rm -ne 0) { Note "A20.5 window: settle $settle; CLEANUP PENDING (remove exit $rm). See CLEANUP-PENDING.txt. Do not re-run settlement. Evidence: $root"; exit 78 }
if ($settle -eq 0) { Note "A20.5 window finished: settled and grant closure confirmed. Evidence: $root"; exit 0 }
Note "A20.5 window finished with a hold: grant $grant, settle $settle, cleanup confirmed. Never repeat the settlement command; reconcile read-only (see 3-settle\b7-settle-result.json); any recovery write is a separate decision. Evidence: $root"
exit 78
