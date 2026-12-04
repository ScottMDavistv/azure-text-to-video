# Release 4 A14.2/A14.3 (D114, D131): delete the Release 3 pilot leftovers in ONE command (D51), by EXACT ID.
# Windows PowerShell 5.1; the Azure CLI runs in WSL Ubuntu-24.04 (the same native az as the B7 scripts).
#
#   Read-only rehearsal (deletes nothing):
#     powershell -ExecutionPolicy Bypass -File .\0030-r4-a14-cleanup-window.ps1 -PlanOnly
#   The approved batch:
#     powershell -ExecutionPolicy Bypass -File .\0030-r4-a14-cleanup-window.ps1 -Approve A14-CLEANUP-BATCH
#
# Order (each step reads back before the next; the first failure stops the run, exit 78):
#   0 preflight (read-only): every target exists with its exact ID; the pilot job has no running execution;
#     neither custom role has any assignment; the evidence set and its manifest are intact.
#   1 pilot job job-vr-oneclip-pilot01                       -> readback: not found
#   2 the pilot identity's 4 role assignments (exact IDs)    -> readback: none left for principal 873dfdf8...
#   3 pilot identity id-textvideo-oneclip-pilot-dev          -> readback: not found
#   4 custom role "R4 B7 pilot blob writer" c6a05275...       -> readback: not listed
#   5 custom role "R4 B7 pilot blob reader" 8f39cacc...       -> readback: not listed
#   6 the 0017 claim folder on this PC (only after step 1 is confirmed, and only if its three files
#     hash-match the copies in r3-evidence\claim)           -> readback: folder gone
#   7 A14.3: the local evidence set still matches SHA256SUMS.txt (manifest 9143bb2d...4e3e)
# NEVER touched: the storage account, containers r3-evidence / oneclip-pilot / videos, the VideoJobs table,
# ACR and its images, Key Vault and its secret, the environment, the alerts, budgets, Scott's own roles.
param([string] $Approve = '', [switch] $PlanOnly)
$ErrorActionPreference = 'Stop'
$Distro = 'Ubuntu-24.04'
$Sub = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'
$Tenant = '773e9051-c546-4b75-9432-90f4f8242660'
$Rg = "/subscriptions/$Sub/resourceGroups/rg-textvideo-dev"
$Job = "$Rg/providers/Microsoft.App/jobs/job-vr-oneclip-pilot01"
$Identity = "$Rg/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-textvideo-oneclip-pilot-dev"
$PilotPrincipal = '873dfdf8-8656-4b27-adee-bdf85b553e12'
$Assignments = @(   # from 0029 (r4-evidence\a14-inventory-20261204-233213\roles-pilot-identity.json)
  "$Rg/providers/Microsoft.KeyVault/vaults/kv-textvideo-1794671698/secrets/fal-api-key/providers/Microsoft.Authorization/roleAssignments/3eba59ff-879d-406d-802b-23a775f2ff21",
  "$Rg/providers/Microsoft.Storage/storageAccounts/sttextvideo1794671698/tableServices/default/tables/VideoJobs/providers/Microsoft.Authorization/roleAssignments/8cc0bc8f-d13a-4928-bd31-8b8d7d86e956",
  "$Rg/providers/Microsoft.Storage/storageAccounts/sttextvideo1794671698/blobServices/default/containers/oneclip-pilot/providers/Microsoft.Authorization/roleAssignments/90f86b01-5214-40a7-862f-5ce590ae2895",
  "$Rg/providers/Microsoft.ContainerRegistry/registries/acrtextvideo1794671698/providers/Microsoft.Authorization/roleAssignments/61b1bae8-ac5a-4420-8be4-353b48d069a8"
)
$Roles = [ordered]@{
  'c6a05275-8d83-4197-8336-3d9e017851b3' = 'R4 B7 pilot blob writer'
  '8f39cacc-f6ac-497c-8d4f-ceb78506f69e' = 'R4 B7 pilot blob reader'
}
$Manifest = '9143bb2da8911743cbf3aefec3bc6cc7c56317b7268f72555567badd18ff4e3e'
$here = $PSScriptRoot
$Evidence = Join-Path $here 'r3-evidence'

if (-not $PlanOnly -and $Approve -cne 'A14-CLEANUP-BATCH') { Write-Host 'needs -PlanOnly, or -Approve A14-CLEANUP-BATCH (Scott''s one approval for the whole batch)'; exit 64 }
$mode = if ($PlanOnly) { 'plan' } else { 'cleanup' }
$out = Join-Path $here ("r4-evidence\a14-$mode-" + (Get-Date).ToUniversalTime().ToString('yyyyMMdd-HHmmss'))
New-Item -ItemType Directory -Path $out | Out-Null
$log = Join-Path $out 'LOG.txt'
function Note($m) { $l = '{0:u}  {1}' -f (Get-Date).ToUniversalTime(), $m; Write-Host $l; Add-Content -LiteralPath $log -Value $l }
function Stop-Run($m) { Note "STOPPED: $m"; Note 'Nothing after this step was attempted.'; exit 78 }
# One az call, bounded to 180 s; returns @{ code; out } (stderr folded in, device codes never logged).
function Az([string] $azArgs) {
  $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
  try { $o = & wsl -d $Distro -- bash -c "timeout -k 5 180 az $azArgs 2>&1"; $c = $LASTEXITCODE } finally { $ErrorActionPreference = $old }
  $text = ($o | Where-Object { $_ -notmatch '(?i)devicelogin|enter the code' }) -join "`n"
  Add-Content -LiteralPath $log -Value ("    az $azArgs`n    exit $c`n" + (($text -split "`n" | ForEach-Object { '    | ' + $_ }) -join "`n"))
  return @{ code = $c; out = $text }
}
# Windows PowerShell 5.1 strips embedded double quotes when calling wsl, so no az argument here contains
# a double quote: results come back as JSON and are parsed in PowerShell.
function Json([string] $azArgs) {
  $r = Az "$azArgs -o json"
  if ($r.code -ne 0) { return $null }
  $body = ($r.out -split "`n" | Where-Object { $_ -notmatch '^\s*(WARNING|INFO):' }) -join "`n"   # stderr is folded in
  try { return ,($body | ConvertFrom-Json) } catch { return $null }
}
function ArmStatus([string] $id, [string] $api) {   # exact-ID ARM read: 200, 404 or other
  $r = Az "rest --method get --url 'https://management.azure.com$($id)?api-version=$api' -o none"
  if ($r.code -eq 0) { return 200 }
  if ($r.out -match '(?i)\(NotFound\)|ResourceNotFound|RoleAssignmentNotFound|404') { return 404 }
  return -1
}
$ApiJob = '2024-03-01'; $ApiId = '2023-01-31'; $ApiRa = '2022-04-01'
function Gone([string] $id, [string] $api) { return ((ArmStatus $id $api) -eq 404) }

Note "A14 $mode window started on $env:COMPUTERNAME"
Note ("files: 0030=" + (Get-FileHash -LiteralPath $PSCommandPath -Algorithm SHA256).Hash.ToLowerInvariant())
$acct = Json 'account show'
if ($null -eq $acct -or $acct.tenantId -ne $Tenant) {
  Write-Host 'Sign in (device code is shown on screen, never saved):'
  & wsl -d $Distro -- az login --tenant $Tenant --use-device-code --allow-no-subscriptions | Out-Null
}
$null = Az "account set --subscription $Sub"

# ---- 0 preflight (read-only) ----
$m = (Get-FileHash -LiteralPath (Join-Path $Evidence 'SHA256SUMS.txt') -Algorithm SHA256).Hash.ToLowerInvariant()
if ($m -ne $Manifest) { Stop-Run "evidence manifest is $m, not the pinned $Manifest" }
if ((ArmStatus $Job $ApiJob) -ne 200) { Stop-Run "pilot job not readable by exact ID: $Job" }
if ((ArmStatus $Identity $ApiId) -ne 200) { Stop-Run "pilot identity not readable by exact ID: $Identity" }
foreach ($id in $Assignments) { if ((ArmStatus $id $ApiRa) -ne 200) { Stop-Run "assignment not readable by exact ID: $id" } }
Note 'preflight: job, identity and the 4 assignments exist by exact ID'
$ex = Json 'containerapp job execution list -g rg-textvideo-dev -n job-vr-oneclip-pilot01'
if ($null -eq $ex) { Stop-Run 'pilot job executions unreadable' }
if (@($ex | Where-Object { $_.properties.status -eq 'Running' }).Count -ne 0) { Stop-Run 'pilot job has a running execution' }
$ra = Json "role assignment list --assignee $PilotPrincipal --all"
if ($null -eq $ra) { Stop-Run 'pilot identity assignments unreadable' }
$have = @($ra | ForEach-Object { $_.id.ToLowerInvariant() } | Sort-Object)
$want = @($Assignments | ForEach-Object { $_.ToLowerInvariant() } | Sort-Object)
if (($have -join '|') -ne ($want -join '|')) { Stop-Run "pilot identity assignments are not exactly the 4 recorded ones: $($have -join ', ')" }
foreach ($g in $Roles.Keys) {
  $d = Json "role definition list --name $g --custom-role-only true"
  if ($null -eq $d -or @($d).Count -ne 1 -or @($d)[0].roleName -ne $Roles[$g]) { Stop-Run "custom role $g is not exactly '$($Roles[$g])'" }
  $u = Json "role assignment list --all --role $g"
  if ($null -eq $u -or @($u).Count -ne 0) { Stop-Run "custom role $g still has assignments (or the read failed)" }
}
Note 'preflight: no running execution; 4 pilot assignments; both custom roles exist and are unassigned; manifest intact'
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
if ($PlanOnly) { Note 'PLAN ONLY: every preflight check passed; nothing was deleted.'; exit 0 }

# ---- 1 pilot job ----
$r = Az 'containerapp job delete -g rg-textvideo-dev -n job-vr-oneclip-pilot01 --yes -o none'
if ($r.code -ne 0) { Stop-Run "job delete failed: $($r.out)" }
if (-not (Gone $Job $ApiJob)) { Stop-Run 'job delete answered, but the exact-ID readback did not show NotFound' }
Note "1 deleted, readback NotFound: $Job"
# ---- 2 the four role assignments ----
foreach ($id in $Assignments) {
  $r = Az "role assignment delete --ids '$id'"
  if ($r.code -ne 0) { Stop-Run "role assignment delete failed: $id :: $($r.out)" }
  if (-not (Gone $id $ApiRa)) { Stop-Run "role assignment exact-ID readback is not 404 after delete: $id" }
  Note "2 deleted: $id"
}
$ra = Json "role assignment list --assignee $PilotPrincipal --all"
if ($null -eq $ra -or @($ra).Count -ne 0) { Stop-Run "assignments remain for $PilotPrincipal (or the read failed)" }
Note "2 readback: no role assignments remain for $PilotPrincipal"
# ---- 3 pilot identity ----
$r = Az 'identity delete -g rg-textvideo-dev -n id-textvideo-oneclip-pilot-dev'
if ($r.code -ne 0) { Stop-Run "identity delete failed: $($r.out)" }
if (-not (Gone $Identity $ApiId)) { Stop-Run 'identity delete answered, but the exact-ID readback did not show NotFound' }
Note "3 deleted, readback NotFound: $Identity"
# ---- 4, 5 custom role definitions ----
$n = 4
foreach ($g in $Roles.Keys) {
  $r = Az "role definition delete --name $g --custom-role-only true --scope '$Rg'"
  if ($r.code -ne 0) { Stop-Run "role definition delete failed: $g :: $($r.out)" }
  $d = Json "role definition list --name $g --custom-role-only true"
  if ($null -eq $d -or @($d).Count -ne 0) { Stop-Run "role definition $g still listed (or the read failed)" }
  Note "$n deleted, readback not listed: $g ($($Roles[$g]))"; $n++
}
# ---- 6 claim folder (the job is confirmed gone, so nothing is left to start) ----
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
Note "A14 cleanup batch complete. Evidence: $out"
exit 0
