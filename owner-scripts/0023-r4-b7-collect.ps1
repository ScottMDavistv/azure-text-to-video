# Release 4 B7: owner-copy collect (A20.2) for the A10 pilot clip, run inside WSL Ubuntu-24.04
# (Scott's decision 2026-12-02, preapprovals section 8). Windows PowerShell 5.1.
#
#   Read-only preflight (no writes anywhere):
#     powershell -ExecutionPolicy Bypass -File .\0023-r4-b7-collect.ps1 -Mode preflight
#   Collect (writes the A10 clip ONCE; needs Scott's separate approval AND the active 0024 window grant):
#     powershell -ExecutionPolicy Bypass -File .\0023-r4-b7-collect.ps1 -Mode collect -Approve STORE-A10-ONCE
#
# What it does:
#   1. Checks the pinned files next to it: r4-b7\b7-wsl.sh and the reviewed backend bundle (sha256).
#   2. Checks the A10 file in pilot-output\ (sha256 and exact byte count).
#   3. Runs r4-b7\b7-wsl.sh inside Ubuntu-24.04. That script uses the NATIVE Linux az only, signs in with
#      az login --tenant <approved> (device code: open the link it prints and enter the code), checks the
#      tenant and object ID, records your role assignments on the storage account (read-only), and runs
#      one_clip_collect_cli.py --preflight (or --collect-only) in a clean environment.
#   4. Saves everything to r4-evidence\b7-<mode>-<time>\ and exits with the runner's code
#      (0 ok, 78 held/stopped, 64 usage).
# Never: no Fal call, no render key, no role change, no deployment.
param([ValidateSet('preflight', 'collect')] [string] $Mode = 'preflight', [string] $Approve = '')
$ErrorActionPreference = 'Stop'
$Distro = 'Ubuntu-24.04'
$Pins = @{
  'r4-b7\b7-wsl.sh' = 'f8bdbaa5da2676ee070a11355f85f9b73d335a45105e13b815c203d4f9298ffd'
  'r4-b7\b7-common.sh' = 'c8c5aff7841f5dcca7ed4689bdf98361a19b9eb864b4e5970bce8943137a932a'
  'r4-b7\r4-b7-backend-e83bade.tar.gz' = '99fdb07d433e388b90137960e4120dc37daa2321d5a478a9e025673b2176a7f7'
}
$A10Sha = 'a9ab75e4b8f2df079b2f1f05bb3f32da8f66e9454ef45027b305b721d3a9d88f'; $A10Bytes = 979963
$here = $PSScriptRoot
$repo = Split-Path -Parent $here
$a10 = Join-Path $repo 'pilot-output\r3-a10-paid-bedab896.mp4'
function Stop-B7($m, $code = 78) { Write-Host "STOPPED: $m"; exit $code }
# B7-08: device codes are shown on screen but never written to the saved log.
function Test-Secret($l) { return ($l -match 'devicelogin' -or $l -match '(?i)enter the code') }
function Sha($p) { (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant() }
function To-Wsl($p) {
  $full = [IO.Path]::GetFullPath($p)
  if ($full -notmatch '^([A-Za-z]):\\(.*)$') { Stop-B7 "not a drive path: $full" }
  return '/mnt/' + $Matches[1].ToLowerInvariant() + '/' + ($Matches[2] -replace '\\', '/')
}

if ($Mode -eq 'collect' -and $Approve -cne 'STORE-A10-ONCE') { Stop-B7 'collect needs -Approve STORE-A10-ONCE (a separate, approved run)' 64 }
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
$evid = Join-Path $repo ("Powershell Scripts\r4-evidence\b7-{0}-{1}" -f $Mode, $stamp)
New-Item -ItemType Directory -Path $evid -Force | Out-Null
$log = Join-Path $evid 'b7-run-log.txt'
$bundle = Join-Path $here 'r4-b7\r4-b7-backend-e83bade.tar.gz'
# B7-02: nothing inherited reaches bash: --exec (no shell), env -i, no profile or rc files.
$wslArgs = @('-d', $Distro, '--exec', '/usr/bin/env', '-i', 'PATH=/usr/bin:/bin', 'LANG=C.UTF-8', '/bin/bash', '--noprofile', '--norc', (To-Wsl (Join-Path $here 'r4-b7\b7-wsl.sh')), $Mode,
             (To-Wsl $bundle), $Pins['r4-b7\r4-b7-backend-e83bade.tar.gz'], (To-Wsl $a10), (To-Wsl $evid))
"B7 $Mode started {0:u} on {1}; files: {2}" -f (Get-Date).ToUniversalTime(), $env:COMPUTERNAME,
  (($Pins.Keys | Sort-Object | ForEach-Object { "$_=$($Pins[$_].Substring(0,12))" }) -join ' ') | Set-Content -LiteralPath $log -Encoding UTF8
Write-Host "Running in $Distro. If a device code appears, open the link and enter the code to sign in."
$old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
# Lines are shown live and kept; the log is written once as UTF-8 (Tee-Object would append UTF-16 on 5.1).
$out = New-Object System.Collections.ArrayList
try { & wsl @wslArgs 2>&1 | ForEach-Object { $line = "$_"; Write-Host $line; [void]$out.Add($line) }; $code = $LASTEXITCODE }
finally { $ErrorActionPreference = $old }
$out | Where-Object { -not (Test-Secret $_) } | Add-Content -LiteralPath $log -Encoding UTF8
"exit=$code" | Add-Content -LiteralPath $log -Encoding UTF8
Write-Host "B7 $Mode finished with exit $code. Evidence: $evid"
exit $code
