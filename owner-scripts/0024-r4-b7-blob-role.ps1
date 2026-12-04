# Release 4 B7 (v5): the custom role 'R4 B7 pilot blob writer' (blob read/write/add only) and Scott's
# deadline-bound grant of it on the oneclip-pilot container ONLY,
# for the A10 collect write (A20.4) and the A12 playback read. Windows PowerShell 5.1; runs in WSL Ubuntu-24.04.
#
#   Read-only:  powershell -ExecutionPolicy Bypass -File .\0024-r4-b7-blob-role.ps1 -Mode show
#   Define:     powershell -ExecutionPolicy Bypass -File .\0024-r4-b7-blob-role.ps1 -Mode define -Approve DEFINE-B7-ROLE   (once)
#   Grant:      powershell -ExecutionPolicy Bypass -File .\0024-r4-b7-blob-role.ps1 -Mode grant  -Approve GRANT-BLOB-ROLE [-Hours 1..4, default 2]
#   Remove:     powershell -ExecutionPolicy Bypass -File .\0024-r4-b7-blob-role.ps1 -Mode remove -Approve REMOVE-BLOB-ROLE
#
# The grant carries an Azure condition that refuses every blob data action after its deadline, so it
# expires even if remove never runs. Grant refuses if any matching assignment already exists; remove deletes
# only the assignment ID that grant recorded. Grant and remove are each Scott's separate approval. One role, one principal (d707e5a8-...), one scope
# (.../containers/oneclip-pilot). Grant is idempotent; remove deletes only matching assignments by ID and
# checks they are gone. Evidence goes to r4-evidence\b7-role-<mode>-<time>\. Exit 0 ok, 78 stopped, 64 usage,
# 75 reconcile-required (remove of a never-confirmed planned grant before its deadline; run remove again).
param([ValidateSet('show', 'define', 'grant', 'remove')] [string] $Mode = 'show', [string] $Approve = '', [ValidateRange(1, 4)] [int] $Hours = 2)
$ErrorActionPreference = 'Stop'
$Distro = 'Ubuntu-24.04'
$Pins = @{ 'r4-b7\b7-role.sh' = '53ee6e03367d3648ae74cedbc917c79acda2eb4746bd880f4755923f281c2c80'; 'r4-b7\b7-common.sh' = 'f1e99af66efec957d25fb686f15e740b6772341e5239b91b38a752c51dabfc8a' }
$here = $PSScriptRoot
$repo = Split-Path -Parent $here
function Stop-B7($m, $code = 78) { Write-Host "STOPPED: $m"; exit $code }
# B7-08: device codes are shown on screen but never written to the saved log.
function Test-Secret($l) { return ($l -match 'devicelogin' -or $l -match '(?i)enter the code') }
function Sha($p) { (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant() }
function To-Wsl($p) {
  $full = [IO.Path]::GetFullPath($p)
  if ($full -notmatch '^([A-Za-z]):\\(.*)$') { Stop-B7 "not a drive path: $full" }
  return '/mnt/' + $Matches[1].ToLowerInvariant() + '/' + ($Matches[2] -replace '\\', '/')
}
$need = @{ define = 'DEFINE-B7-ROLE'; grant = 'GRANT-BLOB-ROLE'; remove = 'REMOVE-BLOB-ROLE' }
if ($need.ContainsKey($Mode) -and $Approve -cne $need[$Mode]) { Stop-B7 "$Mode needs -Approve $($need[$Mode]) (a separate, approved run)" 64 }
foreach ($rel in $Pins.Keys) {
  $p = Join-Path $here $rel
  if (-not (Test-Path -LiteralPath $p -PathType Leaf)) { Stop-B7 "missing $rel" }
  if ((Sha $p) -ne $Pins[$rel]) { Stop-B7 "$rel is not the reviewed file" }
}
$stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMdd-HHmmss')
$evid = Join-Path $repo ("Powershell Scripts\r4-evidence\b7-role-{0}-{1}" -f $Mode, $stamp)
New-Item -ItemType Directory -Path $evid -Force | Out-Null
$log = Join-Path $evid 'b7-role-log.txt'
"B7 role $Mode started {0:u} on {1}; b7-role.sh={2}; b7-common.sh={3}" -f (Get-Date).ToUniversalTime(), $env:COMPUTERNAME, $Pins['r4-b7\b7-role.sh'], $Pins['r4-b7\b7-common.sh'] | Set-Content -LiteralPath $log -Encoding UTF8
# B7-02: nothing inherited reaches bash: --exec (no shell), env -i, no profile or rc files.
$wslArgs = @('-d', $Distro, '--exec', '/usr/bin/env', '-i', 'PATH=/usr/bin:/bin', 'LANG=C.UTF-8', '/bin/bash', '--noprofile', '--norc', (To-Wsl (Join-Path $here 'r4-b7\b7-role.sh')), $Mode, (To-Wsl $evid))
if ($Mode -eq 'grant') { $wslArgs += [string]$Hours }
$old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
$out = New-Object System.Collections.ArrayList
try { & wsl @wslArgs 2>&1 | ForEach-Object { $line = "$_"; Write-Host $line; [void]$out.Add($line) }; $code = $LASTEXITCODE }
finally { $ErrorActionPreference = $old }
$out | Where-Object { -not (Test-Secret $_) } | Add-Content -LiteralPath $log -Encoding UTF8
"exit=$code" | Add-Content -LiteralPath $log -Encoding UTF8
Write-Host "B7 role $Mode finished with exit $code. Evidence: $evid"
exit $code
