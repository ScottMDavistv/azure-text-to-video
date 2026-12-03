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
#              stored, never in the environment or logs), settles once and finalizes. Render stays disabled:
#              no render key, every paid/render switch absent. Pending or conflicting evidence holds.
#   4 remove   the step-2 grant by its exact ID, ALWAYS, whatever happened in step 3 (also after a failed grant).
# Stops at the first problem; nothing after a failed define runs. Exit 0 only if settle completed AND the
# grant was confirmed removed; 75 if removal needs reconciliation (then run this script again later with
# -RemoveOnly -Approve SETTLE-A10-WINDOW, which only removes); otherwise 78. 64 usage.
param([string] $Approve = '', [ValidateRange(1, 2)] [int] $Hours = 1, [switch] $RemoveOnly)
$ErrorActionPreference = 'Stop'
$Distro = 'Ubuntu-24.04'
$Bundle = 'r4-b7\r4-b7-backend-a9916de.tar.gz'
$Pins = @{
  'r4-b7\b7-role.sh' = '46bc64f64ecc4f5975c5e364ecc67063333f9dbdd5c8b281ffe2c3d35ff2613f'
  'r4-b7\b7-common.sh' = '681e6472c32ea28e61571fab7fcbee9d06d582e3aa596b8c89700a4b748eca88'
  'r4-b7\b7-wsl.sh' = '307ae325e678cc484f5c1114641c797e3e32a13f2aa3773adf00d98afbf82385'
  'r4-b7\r4-b7-backend-a9916de.tar.gz' = '7cc05b50ceeef4cb1df3c41574b8786ecb3d0cd31d9d06a7c35217862659117a'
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
# B7-02: nothing inherited reaches bash: --exec (no shell), env -i, no profile or rc files.
$Clean = @('-d', $Distro, '--exec', '/usr/bin/env', '-i', 'PATH=/usr/bin:/bin', 'LANG=C.UTF-8', '/bin/bash', '--noprofile', '--norc')

if ($Approve -cne 'SETTLE-A10-WINDOW') { Stop-B7 'needs -Approve SETTLE-A10-WINDOW (Scott''s one approval for the whole window)' 64 }
foreach ($rel in $Pins.Keys) {
  $p = Join-Path $here $rel
  if (-not (Test-Path -LiteralPath $p -PathType Leaf)) { Stop-B7 "missing $rel" }
  if ((Sha $p) -ne $Pins[$rel]) { Stop-B7 "$rel is not the reviewed file" }
}
if (-not (Test-Path -LiteralPath $a10 -PathType Leaf)) { Stop-B7 'A10 file not found in pilot-output' }
$item = Get-Item -LiteralPath $a10
if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { Stop-B7 'A10 file is a link' }
if ($item.Length -ne $A10Bytes -or (Sha $a10) -ne $A10Sha) { Stop-B7 'A10 file is not the pinned clip' }

$stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMdd-HHmmss')
$root = Join-Path $repo ("Powershell Scripts\r4-evidence\a20-settle-{0}" -f $stamp)
New-Item -ItemType Directory -Path $root -Force | Out-Null
$summary = Join-Path $root 'window-summary.txt'
$hdr = ($Pins.Keys | Sort-Object | ForEach-Object { "$_=$($Pins[$_])" }) -join ' '
"A20.5 settle window started {0:u} on {1}; hours={2}; removeOnly={3}; files: {4}" -f (Get-Date).ToUniversalTime(), $env:COMPUTERNAME, $Hours, [bool]$RemoveOnly, $hdr |
  Set-Content -LiteralPath $summary -Encoding UTF8
function Note($t) { Write-Host $t; $t | Add-Content -LiteralPath $summary -Encoding UTF8 }

# Role steps: output is captured (device-code lines filtered) into the step's log.
function Invoke-Role($mode, $sub) {
  $evid = Join-Path $root $sub; New-Item -ItemType Directory -Path $evid -Force | Out-Null
  $log = Join-Path $evid 'b7-role-log.txt'
  "B7 role $mode started {0:u}" -f (Get-Date).ToUniversalTime() | Set-Content -LiteralPath $log -Encoding UTF8
  $a = $Clean + @((To-Wsl (Join-Path $here 'r4-b7\b7-role.sh')), $mode, (To-Wsl $evid))
  if ($mode -eq 'grant-reader') { $a += [string]$Hours }
  $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
  $out = New-Object System.Collections.ArrayList
  try { & wsl @a 2>&1 | ForEach-Object { $line = "$_"; Write-Host $line; [void]$out.Add($line) }; $code = $LASTEXITCODE }
  finally { $ErrorActionPreference = $old }
  $out | Where-Object { -not (Test-Secret $_) } | Add-Content -LiteralPath $log -Encoding UTF8
  "exit=$code" | Add-Content -LiteralPath $log -Encoding UTF8
  Note "step $sub ($mode): exit $code"
  return $code
}

if ($RemoveOnly) {
  $rm = Invoke-Role 'remove-reader' '4-remove'
  Note "A20.5 window (remove only) finished: remove $rm. Evidence: $root"
  exit $rm
}

$def = Invoke-Role 'define-reader' '1-define'
if ($def -ne 0) { Note "A20.5 window stopped at define (exit $def); nothing was granted. Evidence: $root"; exit 78 }
$grant = Invoke-Role 'grant-reader' '2-grant'
$settle = -1
if ($grant -eq 0) {
  # Settle runs attached to the console (the hidden key prompts need it); b7-wsl.sh keeps its own
  # filtered log and writes the one result line to 3-settle\b7-settle-result.json.
  $evid = Join-Path $root '3-settle'; New-Item -ItemType Directory -Path $evid -Force | Out-Null
  $a = $Clean + @((To-Wsl (Join-Path $here 'r4-b7\b7-wsl.sh')), 'settle', (To-Wsl (Join-Path $here $Bundle)),
                  $Pins[$Bundle], (To-Wsl $a10), (To-Wsl $evid))
  Write-Host 'Settle: if a device code appears, open the link and enter it. Then type the two READ-ONLY Fal keys at the hidden prompts.'
  $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
  try { & wsl @a; $settle = $LASTEXITCODE } finally { $ErrorActionPreference = $old }
  Note "step 3-settle (settle): exit $settle"
} else {
  Note "grant did not complete (exit $grant): settle skipped; removing whatever grant may exist"
}
$rm = Invoke-Role 'remove-reader' '4-remove'
if ($rm -eq 75) {
  Note "A20.5 window: settle $settle; REMOVE NEEDS RECONCILE (exit 75). Run again later with -RemoveOnly -Approve SETTLE-A10-WINDOW. Evidence: $root"
  exit 75
}
if ($settle -eq 0 -and $rm -eq 0) { Note "A20.5 window finished: settled and grant removed. Evidence: $root"; exit 0 }
Note "A20.5 window finished with a hold: grant $grant, settle $settle, remove $rm. Do not repeat settle without review. Evidence: $root"
exit 78
