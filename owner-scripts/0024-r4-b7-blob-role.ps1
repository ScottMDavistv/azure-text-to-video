# Release 4 B7: Scott's time-bounded Storage Blob Data Contributor on the oneclip-pilot container ONLY,
# for the A10 collect write (A20.4) and the A12 playback read. Windows PowerShell 5.1; runs in WSL Ubuntu-24.04.
#
#   Read-only:  powershell -ExecutionPolicy Bypass -File .\0024-r4-b7-blob-role.ps1 -Mode show
#   Grant:      powershell -ExecutionPolicy Bypass -File .\0024-r4-b7-blob-role.ps1 -Mode grant  -Approve GRANT-BLOB-ROLE
#   Remove:     powershell -ExecutionPolicy Bypass -File .\0024-r4-b7-blob-role.ps1 -Mode remove -Approve REMOVE-BLOB-ROLE
#
# Grant and remove are each Scott's separate approval. One role, one principal (d707e5a8-...), one scope
# (.../containers/oneclip-pilot). Grant is idempotent; remove deletes only matching assignments by ID and
# checks they are gone. Evidence goes to r4-evidence\b7-role-<mode>-<time>\. Exit 0 ok, 78 stopped, 64 usage.
param([ValidateSet('show', 'grant', 'remove')] [string] $Mode = 'show', [string] $Approve = '')
$ErrorActionPreference = 'Stop'
$Distro = 'Ubuntu-24.04'
$Pins = @{ 'r4-b7\b7-role.sh' = '8d6e1cdcf7b6c5eac54008635ed2050fcf0fd7e0d29f525a202808cadd092e48' }
$here = $PSScriptRoot
$repo = Split-Path -Parent $here
function Stop-B7($m, $code = 78) { Write-Host "STOPPED: $m"; exit $code }
function Sha($p) { (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant() }
function To-Wsl($p) {
  $full = [IO.Path]::GetFullPath($p)
  if ($full -notmatch '^([A-Za-z]):\\(.*)$') { Stop-B7 "not a drive path: $full" }
  return '/mnt/' + $Matches[1].ToLowerInvariant() + '/' + ($Matches[2] -replace '\\', '/')
}
$need = @{ grant = 'GRANT-BLOB-ROLE'; remove = 'REMOVE-BLOB-ROLE' }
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
"B7 role $Mode started {0:u} on {1}; b7-role.sh={2}" -f (Get-Date).ToUniversalTime(), $env:COMPUTERNAME, $Pins['r4-b7\b7-role.sh'].Substring(0,12) | Set-Content -LiteralPath $log -Encoding UTF8
$wslArgs = @('-d', $Distro, '--', 'bash', (To-Wsl (Join-Path $here 'r4-b7\b7-role.sh')), $Mode, (To-Wsl $evid))
$old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
$out = New-Object System.Collections.ArrayList
try { & wsl @wslArgs 2>&1 | ForEach-Object { $line = "$_"; Write-Host $line; [void]$out.Add($line) }; $code = $LASTEXITCODE }
finally { $ErrorActionPreference = $old }
$out | Add-Content -LiteralPath $log -Encoding UTF8
"exit=$code" | Add-Content -LiteralPath $log -Encoding UTF8
Write-Host "B7 role $Mode finished with exit $code. Evidence: $evid"
exit $code
