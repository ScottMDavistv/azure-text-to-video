# Release 4 D61 / Q-C: upload the 68 R3 evidence files (plus their manifest) to the private r3-evidence
# container, in ONE command (D-speed-1). Windows PowerShell 5.1; runs in WSL Ubuntu-24.04.
#
#   powershell -ExecutionPolicy Bypass -File .\0027-r4-r3-evidence-upload-window.ps1 -Approve UPLOAD-R3-EVIDENCE-WINDOW
#
# Steps, in order, each with its own evidence folder under r4-evidence\r3-evidence-upload-<time>\:
#   1 container  r3-evidence: created with public access off ONLY if absent; verified private by exact ID.
#                An existing container is never changed. Nothing is ever deleted.
#   2 grant      the EXISTING custom role "R4 B7 pilot blob writer" (blob read/write/add; no delete) to Scott
#                on r3-evidence ONLY, with an Azure condition that refuses blob actions after the deadline
#                (-Hours 1 or 2, default 1). No new role definition.
#   3 upload     the local Powershell Scripts\r3-evidence set must match the manifest pinned by the A18 checker
#                (SHA256SUMS.txt sha256 9143bb2d...4e3e, 68 files, nothing extra). Absent blobs are uploaded with
#                --overwrite false; an existing blob must already match (else stop). Then every one of the 69
#                blobs is downloaded and compared (sha256, bytes): PASS only if all match.
#   4 remove     ALWAYS (try/finally), bound to the assignment GUID THIS run chose and recorded
#                (CLEANUP-PENDING.txt) BEFORE the grant call; never another grant.
# Exit 0 only if the upload PASSed AND the planned grant's closure is confirmed; 75 if removal needs
# reconciliation; otherwise 78. 64 usage. Recovery (removal only, exact ID):
#   powershell -ExecutionPolicy Bypass -File .\0027-r4-r3-evidence-upload-window.ps1 -Approve UPLOAD-R3-EVIDENCE-WINDOW -RemoveOnly -AssignmentId <guid>
param([string] $Approve = '', [ValidateRange(1, 2)] [int] $Hours = 1, [switch] $RemoveOnly,
      [ValidatePattern('^$|^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')] [string] $AssignmentId = '')
# Same grant/cleanup discipline as 0025 v14: own evidence folder; the evidence grant's GUID is chosen here,
# written to CLEANUP-PENDING.txt BEFORE the grant call, and bound through grant, upload, remove, closure.
$ErrorActionPreference = 'Stop'
$Distro = 'Ubuntu-24.04'
$CleanupPins = @{
  'r4-b7\ev-role.sh' = 'a6dcb359bc8281035a26650f34611ba690328bfd9225aee06605161e34af6da8'
  'r4-b7\b7-common.sh' = 'f1e99af66efec957d25fb686f15e740b6772341e5239b91b38a752c51dabfc8a'
}
$CheckPins = @{
  'r4-b7\ev-upload.sh' = 'f7fab111ef3662f969056330fa85fc82354a016b5326e236eb1832c5c4b4a215'
}
$ManifestSha = '9143bb2da8911743cbf3aefec3bc6cc7c56317b7268f72555567badd18ff4e3e'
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

if ($Approve -cne 'UPLOAD-R3-EVIDENCE-WINDOW') { Stop-B7 'needs -Approve UPLOAD-R3-EVIDENCE-WINDOW (Scott''s one approval for the whole window)' 64 }
if ($AssignmentId -and -not $RemoveOnly) { Stop-B7 '-AssignmentId is only for -RemoveOnly' 64 }
if ($RemoveOnly -and -not $AssignmentId) { Stop-B7 '-RemoveOnly needs -AssignmentId <guid> (from CLEANUP-PENDING.txt)' 64 }
Test-Pins $CleanupPins                       # cleanup needs only these two
$local = Join-Path $here 'r3-evidence'
if (-not $RemoveOnly) {
  Test-Pins $CheckPins
  $man = Join-Path $local 'SHA256SUMS.txt'
  if (-not (Test-Path -LiteralPath $man -PathType Leaf)) { Stop-B7 'r3-evidence\SHA256SUMS.txt not found' }
  if ((Sha $man) -ne $ManifestSha) { Stop-B7 'r3-evidence\SHA256SUMS.txt is not the pinned manifest' }
}

$stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMdd-HHmmss')
$evRoot = Join-Path $repo 'Powershell Scripts\r4-evidence'
if (-not (Test-Path -LiteralPath $evRoot)) { New-Item -ItemType Directory -Path $evRoot -Force | Out-Null }
$runId = [guid]::NewGuid().ToString('N').Substring(0, 8)
$root = Join-Path $evRoot ("r3-evidence-upload-{0}-{1}" -f $stamp, $runId)
New-Item -ItemType Directory -Path $root | Out-Null          # no -Force: an existing folder is an error (exclusive)
$summary = Join-Path $root 'window-summary.txt'
$pending = Join-Path $root 'CLEANUP-PENDING.txt'
$allPins = $CleanupPins.Clone(); if (-not $RemoveOnly) { foreach ($k in $CheckPins.Keys) { $allPins[$k] = $CheckPins[$k] } }
$hdr = ($allPins.Keys | Sort-Object | ForEach-Object { "$_=$($allPins[$_])" }) -join ' '
"D61 evidence upload window started {0:u} on {1}; hours={2}; removeOnly={3}; assignment={4}; files: {5}" -f (Get-Date).ToUniversalTime(), $env:COMPUTERNAME, $Hours, [bool]$RemoveOnly, $AssignmentId, $hdr |
  Set-Content -LiteralPath $summary -Encoding UTF8
function Note($t) { Write-Host $t; $t | Add-Content -LiteralPath $summary -Encoding UTF8 }

# Role steps: output is captured (device-code lines filtered) into the step's log.
function Invoke-Role($mode, $sub, $extra) {
  $evid = Join-Path $root $sub; New-Item -ItemType Directory -Path $evid -Force | Out-Null
  $log = Join-Path $evid 'b7-role-log.txt'
  "B7 role $mode started {0:u}" -f (Get-Date).ToUniversalTime() | Set-Content -LiteralPath $log -Encoding UTF8
  $a = $Clean + @((To-Wsl (Join-Path $here 'r4-b7\ev-role.sh')), $mode, (To-Wsl $evid))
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
  $rm = Invoke-Role 'remove' '4-remove' $guid
  if ($rm -ne 0) { return $rm }
  $closed = Join-Path (Join-Path $root '4-remove') 'b7-role-receipt-closed.json'
  if (-not (Test-Path -LiteralPath $closed -PathType Leaf)) { Note 'remove reported success but left no closure record'; return 78 }
  $rec = Get-Content -LiteralPath $closed -Raw | ConvertFrom-Json
  if ($rec.state -ne 'closed' -or -not ([string]$rec.id).EndsWith('/roleAssignments/' + $guid)) { Note 'closure record does not match the planned assignment'; return 78 }
  Note "closure confirmed for planned assignment $guid"
  return 0
}
function Set-Pending($guid) {
  @("Cleanup of evidence-window assignment $guid is NOT confirmed. Do not run another window before it is removed.",
    'Recover (exact ID, removal only):',
    "  powershell -ExecutionPolicy Bypass -File .\0027-r4-r3-evidence-upload-window.ps1 -Approve UPLOAD-R3-EVIDENCE-WINDOW -RemoveOnly -AssignmentId $guid") |
    Set-Content -LiteralPath $pending -Encoding UTF8
}

if ($RemoveOnly) {
  Set-Pending $AssignmentId; $rm = Invoke-Cleanup $AssignmentId
  if ($rm -eq 0 -and (Test-Path -LiteralPath $pending)) { Remove-Item -LiteralPath $pending }
  Note "D61 window (remove only) finished: remove $rm. Evidence: $root"
  exit $rm
}

# Step 1 (container) runs before any grant: a container-scope grant needs the container.
function Invoke-Ev($sub, $wslArgs) {
  $evid = Join-Path $root $sub; New-Item -ItemType Directory -Path $evid -Force | Out-Null
  $log = Join-Path $evid 'ev-log.txt'
  $a = @($Clean + @((To-Wsl (Join-Path $here 'r4-b7\ev-upload.sh'))) + $wslArgs) | ForEach-Object { if ($_ -ceq 'EVID') { To-Wsl $evid } else { $_ } }
  $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
  $out = New-Object System.Collections.ArrayList
  try { & wsl @a 2>&1 | ForEach-Object { $line = "$_"; Write-Host $line; [void]$out.Add($line) }; $code = $LASTEXITCODE }
  finally { $ErrorActionPreference = $old }
  $out | Where-Object { -not (Test-Secret $_) } | Set-Content -LiteralPath $log -Encoding UTF8
  "exit=$code" | Add-Content -LiteralPath $log -Encoding UTF8
  Note "step ${sub}: exit $code"
  return $code
}
Write-Host 'If a device code appears, open the link and enter it.'
$cont = Invoke-Ev '1-container' @('container', 'EVID')
if ($cont -ne 0) { Note "D61 window stopped at the container step (exit $cont); nothing was granted or uploaded. Evidence: $root"; exit 78 }
$grant = -1; $check = -1
$planned = [guid]::NewGuid().ToString().ToLowerInvariant()
Set-Pending $planned                          # recovery record exists BEFORE the grant call (host death included)
try {
  $grant = Invoke-Role 'grant' '2-grant' "$Hours`n$planned"
  if ($grant -eq 0) {
    $check = Invoke-Ev '3-upload' @('upload', (To-Wsl $local), 'EVID', $planned)
  } else {
    Note "grant did not complete (exit $grant): upload skipped"
  }
} finally {
  # Always: bound to the GUID recorded before the grant call, whatever happened after it.
  $rm = Invoke-Cleanup $planned
  if ($rm -eq 0) { Remove-Item -LiteralPath $pending -ErrorAction SilentlyContinue }
}
if ($rm -eq 75) {
  Note "D61 window: upload $check; CLEANUP PENDING (remove needs reconcile, exit 75). See CLEANUP-PENDING.txt. Evidence: $root"
  exit 75
}
if ($rm -ne 0) { Note "D61 window: upload $check; CLEANUP PENDING (remove exit $rm). See CLEANUP-PENDING.txt. Evidence: $root"; exit 78 }
if ($check -eq 0) { Note "D61 window finished: all 69 blobs uploaded or present and verified; grant closure confirmed. Evidence: $root"; exit 0 }
Note "D61 window finished without a PASS: grant $grant, upload $check (see 3-upload\ev-upload-result.json), cleanup confirmed. Nothing was deleted. Evidence: $root"
exit 78
