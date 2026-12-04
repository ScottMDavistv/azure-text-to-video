# Release 4 A14.2/A14.3: finish the 0030 batch, which stopped safely at step 4 (2026-12-04 23:51:22Z,
# r4-evidence\a14-cleanup-20261204-235004). Steps 1-3 are done and read back: pilot job, its 4 role
# assignments and the pilot identity are gone. 0030's role-definition delete used a resource-group scope,
# found no match there (the definitions live at subscription level) and exited 0 without deleting.
#
#   powershell -ExecutionPolicy Bypass -File .\0031-r4-a14-cleanup-finish.ps1 -Approve A14-CLEANUP-FINISH
#
# This script deletes by EXACT ARM ID only (no name lookup), in order, reading each back:
#   0 preflight: steps 1-3 of 0030 still read back as 404; each role definition still exists, has the
#     expected name and has NO assignment anywhere in the subscription; manifest intact; claim folder matches.
#   4 role definition c6a05275... "R4 B7 pilot blob writer"   -> ARM GET 404
#   5 role definition 8f39cacc... "R4 B7 pilot blob reader"   -> ARM GET 404
#   6 the 0017 claim folder on this PC                         -> gone (copies stay in r3-evidence\claim)
#   7 A14.3: every file in r3-evidence\SHA256SUMS.txt still matches
# The first failure stops the run (exit 78). Nothing else is touched.
param([string] $Approve = '')
$ErrorActionPreference = 'Stop'
$Distro = 'Ubuntu-24.04'
$Sub = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'
$Tenant = '773e9051-c546-4b75-9432-90f4f8242660'
$Rg = "/subscriptions/$Sub/resourceGroups/rg-textvideo-dev"
$Done = @(   # 0030 steps 1-3, must still be gone
  @("$Rg/providers/Microsoft.App/jobs/job-vr-oneclip-pilot01", '2024-03-01'),
  @("$Rg/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-textvideo-oneclip-pilot-dev", '2023-01-31')
)
$Roles = [ordered]@{
  "/subscriptions/$Sub/providers/Microsoft.Authorization/roleDefinitions/c6a05275-8d83-4197-8336-3d9e017851b3" = 'R4 B7 pilot blob writer'
  "/subscriptions/$Sub/providers/Microsoft.Authorization/roleDefinitions/8f39cacc-f6ac-497c-8d4f-ceb78506f69e" = 'R4 B7 pilot blob reader'
}
$ApiRd = '2022-04-01'
$Manifest = '9143bb2da8911743cbf3aefec3bc6cc7c56317b7268f72555567badd18ff4e3e'
$here = $PSScriptRoot
$Evidence = Join-Path $here 'r3-evidence'
if ($Approve -cne 'A14-CLEANUP-FINISH') { Write-Host 'needs -Approve A14-CLEANUP-FINISH (Scott''s one approval)'; exit 64 }
$out = Join-Path $here ('r4-evidence\a14-finish-' + (Get-Date).ToUniversalTime().ToString('yyyyMMdd-HHmmss'))
New-Item -ItemType Directory -Path $out | Out-Null
$log = Join-Path $out 'LOG.txt'
function Note($m) { $l = '{0:u}  {1}' -f (Get-Date).ToUniversalTime(), $m; Write-Host $l; Add-Content -LiteralPath $log -Value $l }
function Stop-Run($m) { Note "STOPPED: $m"; Note 'Nothing after this step was attempted.'; exit 78 }
# No argument contains a double quote (Windows PowerShell 5.1 strips them when calling wsl).
function Az([string] $azArgs) {
  $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
  try { $o = & wsl -d $Distro -- bash -c "timeout -k 5 180 az $azArgs 2>&1"; $c = $LASTEXITCODE } finally { $ErrorActionPreference = $old }
  $text = ($o | Where-Object { $_ -notmatch '(?i)devicelogin|enter the code' }) -join "`n"
  Add-Content -LiteralPath $log -Value ("    az $azArgs`n    exit $c`n" + (($text -split "`n" | ForEach-Object { '    | ' + $_ }) -join "`n"))
  return @{ code = $c; out = $text }
}
function Json([string] $azArgs) {
  $r = Az "$azArgs -o json"
  if ($r.code -ne 0) { return $null }
  $body = ($r.out -split "`n" | Where-Object { $_ -notmatch '^\s*(WARNING|INFO):' }) -join "`n"
  try { return ,($body | ConvertFrom-Json) } catch { return $null }
}
function ArmStatus([string] $id, [string] $api) {
  $r = Az "rest --method get --url 'https://management.azure.com$($id)?api-version=$api' -o none"
  if ($r.code -eq 0) { return 200 }
  if ($r.out -match '(?i)\(NotFound\)|ResourceNotFound|RoleDefinitionDoesNotExist|RoleAssignmentNotFound|404') { return 404 }
  return -1
}

Note "A14 cleanup finish started on $env:COMPUTERNAME"
Note ("files: 0031=" + (Get-FileHash -LiteralPath $PSCommandPath -Algorithm SHA256).Hash.ToLowerInvariant())
$acct = Json 'account show'
if ($null -eq $acct -or $acct.tenantId -ne $Tenant) {
  Write-Host 'Sign in (device code is shown on screen, never saved):'
  & wsl -d $Distro -- az login --tenant $Tenant --use-device-code --allow-no-subscriptions | Out-Null
}
$null = Az "account set --subscription $Sub"

# ---- 0 preflight ----
$m = (Get-FileHash -LiteralPath (Join-Path $Evidence 'SHA256SUMS.txt') -Algorithm SHA256).Hash.ToLowerInvariant()
if ($m -ne $Manifest) { Stop-Run "evidence manifest is $m, not the pinned $Manifest" }
foreach ($d in $Done) { if ((ArmStatus $d[0] $d[1]) -ne 404) { Stop-Run "expected already deleted (0030 step 1-3), but not 404: $($d[0])" } }
# The identity is deleted, so "--assignee <principal>" can no longer be resolved. Check the 4 deleted
# assignments by exact ID (404), and scan every assignment in the subscription by principal ID (none).
$Gone = @(
  "$Rg/providers/Microsoft.KeyVault/vaults/kv-textvideo-1794671698/secrets/fal-api-key/providers/Microsoft.Authorization/roleAssignments/3eba59ff-879d-406d-802b-23a775f2ff21",
  "$Rg/providers/Microsoft.Storage/storageAccounts/sttextvideo1794671698/tableServices/default/tables/VideoJobs/providers/Microsoft.Authorization/roleAssignments/8cc0bc8f-d13a-4928-bd31-8b8d7d86e956",
  "$Rg/providers/Microsoft.Storage/storageAccounts/sttextvideo1794671698/blobServices/default/containers/oneclip-pilot/providers/Microsoft.Authorization/roleAssignments/90f86b01-5214-40a7-862f-5ce590ae2895",
  "$Rg/providers/Microsoft.ContainerRegistry/registries/acrtextvideo1794671698/providers/Microsoft.Authorization/roleAssignments/61b1bae8-ac5a-4420-8be4-353b48d069a8"
)
foreach ($id in $Gone) { if ((ArmStatus $id '2022-04-01') -ne 404) { Stop-Run "deleted assignment does not read back 404: $id" } }
$all = Json 'role assignment list --all'
if ($null -eq $all) { Stop-Run 'subscription role assignments unreadable' }
if (@($all | Where-Object { $_.principalId -eq '873dfdf8-8656-4b27-adee-bdf85b553e12' }).Count -ne 0) { Stop-Run 'an assignment for the deleted pilot principal remains' }
Note 'preflight: pilot job, identity and its assignments are still gone'
$AlreadyGone = @()
foreach ($id in $Roles.Keys) {
  $st = ArmStatus $id $ApiRd
  if ($st -eq 404) { $AlreadyGone += $id; Note "preflight: role definition already deleted (exact-ID 404; 0030's delete propagated): $id"; continue }
  $r = Az "rest --method get --url 'https://management.azure.com$($id)?api-version=$ApiRd' -o json"
  if ($r.code -ne 0) { Stop-Run "role definition not readable by exact ID: $id" }
  try { $def = (($r.out -split "`n" | Where-Object { $_ -notmatch '^\s*(WARNING|INFO):' }) -join "`n") | ConvertFrom-Json } catch { Stop-Run "role definition read not JSON: $id" }
  if ($def.properties.roleName -ne $Roles[$id] -or $def.properties.type -ne 'CustomRole') { Stop-Run "role definition $id is not the custom role '$($Roles[$id])'" }
  $g = $id.Split('/')[-1]
  $u = Json "role assignment list --all --role $g"
  if ($null -eq $u -or @($u).Count -ne 0) { Stop-Run "role $g still has assignments (or the read failed)" }
}
Note 'preflight: each remaining custom role has the expected name and no assignments'
$claimRoot = Join-Path $env:LOCALAPPDATA 'r3-pilot'
$claims = @(Get-ChildItem -LiteralPath $claimRoot -Directory -ErrorAction SilentlyContinue | Where-Object { $_.Name -like '*-job-vr-oneclip-pilot01' })
if ($claims.Count -ne 1) { Stop-Run "expected exactly one claim folder under $claimRoot, found $($claims.Count)" }
$claim = $claims[0].FullName
foreach ($f in 'a10-rehearsal-attempt.json', 'a10-rehearsal-pass.json', 'a10-paid-attempt.json') {
  $a = Join-Path $claim $f; $b = Join-Path $Evidence "claim\$f"
  if (-not (Test-Path -LiteralPath $a) -or -not (Test-Path -LiteralPath $b) -or
      (Get-FileHash -LiteralPath $a -Algorithm SHA256).Hash -ne (Get-FileHash -LiteralPath $b -Algorithm SHA256).Hash) {
    Stop-Run "claim file $f does not match its copy in r3-evidence\claim" }
}
Note "preflight: claim folder $claim matches r3-evidence\claim (3 files)"

# ---- 4, 5 role definitions, by exact ARM ID ----
$n = 4
foreach ($id in $Roles.Keys) {
  if ($AlreadyGone -contains $id) { Note "$n already deleted, exact-ID readback 404: $id ($($Roles[$id]))"; $n++; continue }
  $r = Az "rest --method delete --url 'https://management.azure.com$($id)?api-version=$ApiRd' -o none"
  if ($r.code -ne 0) { Stop-Run "role definition delete failed: $id :: $($r.out)" }
  $ok = $false
  foreach ($try in 1..6) {   # role definition deletes can take a few seconds to read back
    if ((ArmStatus $id $ApiRd) -eq 404) { $ok = $true; break }
    Start-Sleep -Seconds 10
  }
  if (-not $ok) { Stop-Run "role definition exact-ID readback is not 404 after delete (60 s): $id" }
  Note "$n deleted, exact-ID readback 404: $id ($($Roles[$id]))"; $n++
}
# ---- 6 claim folder ----
Remove-Item -LiteralPath $claim -Recurse -Force
if (Test-Path -LiteralPath $claim) { Stop-Run "claim folder still present: $claim" }
Note "6 removed: $claim (copies remain in r3-evidence\claim)"
# ---- 7 A14.3 evidence check ----
$bad = 0; $count = 0
foreach ($line in (Get-Content -LiteralPath (Join-Path $Evidence 'SHA256SUMS.txt'))) {
  if ($line -notmatch '^([0-9a-fA-F]{64})\s+\*?(.+)$') { continue }
  $count++; $p = Join-Path $Evidence $Matches[2].Trim()
  if (-not (Test-Path -LiteralPath $p) -or (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLowerInvariant() -ne $Matches[1].ToLowerInvariant()) { $bad++; Note "evidence mismatch: $($Matches[2])" }
}
if ($bad) { Stop-Run "A14.3: $bad of $count evidence files do not match SHA256SUMS.txt" }
Note "7 A14.3: $count evidence files match SHA256SUMS.txt (manifest $Manifest)"
Note "A14 cleanup complete (0030 steps 1-3 + 0031 steps 4-7). Evidence: $out"
exit 0
