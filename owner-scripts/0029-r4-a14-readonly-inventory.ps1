# Release 4 A14 (D114): READ-ONLY inventory of the Release 3 pilot leftovers in rg-textvideo-dev.
# Windows PowerShell 5.1; runs the Azure CLI inside WSL Ubuntu-24.04 (the same native az as the B7 scripts).
#
#   powershell -ExecutionPolicy Bypass -File .\0029-r4-a14-readonly-inventory.ps1
#
# Every command below is a `show` or `list`. Nothing is created, changed, granted or deleted.
# No Fal call, no key. Output: r4-evidence\a14-inventory-<time>\*.json plus SUMMARY.txt.
# Exit 0 if every read answered; 78 if any read failed (the failing reads are listed in SUMMARY.txt).
$ErrorActionPreference = 'Stop'
$Distro = 'Ubuntu-24.04'
$Sub = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'
$Tenant = '773e9051-c546-4b75-9432-90f4f8242660'
$Rg = 'rg-textvideo-dev'
$RgId = "/subscriptions/$Sub/resourceGroups/$Rg"
$Sa = 'sttextvideo1794671698'
$Acr = 'acrtextvideo1794671698'
$PilotPrincipal = '873dfdf8-8656-4b27-adee-bdf85b553e12'   # id-textvideo-oneclip-pilot-dev
$OwnerPrincipal = 'd707e5a8-c225-40f3-a3c2-978ab90114b7'   # Scott
$here = $PSScriptRoot
$out = Join-Path $here ('r4-evidence\a14-inventory-' + (Get-Date).ToUniversalTime().ToString('yyyyMMdd-HHmmss'))
New-Item -ItemType Directory -Path $out | Out-Null

# name -> az arguments (read-only verbs only; checked below)
$reads = [ordered]@{
  'account'                 = "account show --query `"{tenant:tenantId,user:user.name,sub:id}`" -o json"
  'rg-resources'            = "resource list -g $Rg -o json"
  'pilot-job'               = "containerapp job show -g $Rg -n job-vr-oneclip-pilot01 -o json"
  'pilot-job-executions'    = "containerapp job execution list -g $Rg -n job-vr-oneclip-pilot01 -o json"
  'pilot-identity'          = "identity show -g $Rg -n id-textvideo-oneclip-pilot-dev -o json"
  'roles-pilot-identity'    = "role assignment list --all --assignee $PilotPrincipal --include-inherited -o json"
  'roles-owner-in-rg'       = "role assignment list --scope $RgId --assignee $OwnerPrincipal --include-inherited -o json"
  'roles-all-in-rg'         = "role assignment list --scope $RgId --all -o json"
  'custom-role-defs'        = "role definition list --custom-role-only true --scope $RgId -o json"
  'containers'              = "storage container-rm list -g $Rg --storage-account $Sa -o json"
  'tables'                  = "storage table list --account-name $Sa --auth-mode login -o json"
  'acr-repos'               = "acr repository list -n $Acr -o json"
  'acr-worker-manifests'    = "acr manifest list-metadata -r $Acr -n textvideo-worker -o json"
  'alerts'                  = "monitor metrics alert list -g $Rg -o json"
  'action-groups'           = "monitor action-group list -g $Rg -o json"
  'budgets'                 = "consumption budget list -o json"
}
foreach ($k in $reads.Keys) {
  $verb = ($reads[$k] -split ' ') | Where-Object { $_ -in @('show','list','list-metadata') } | Select-Object -First 1
  if (-not $verb -or $reads[$k] -match '\b(create|delete|update|set|add|remove|purge|assign)\b') { throw "not a read: $k" }
}

"A14 read-only inventory started {0:u} on {1}" -f (Get-Date).ToUniversalTime(), $env:COMPUTERNAME | Set-Content (Join-Path $out 'SUMMARY.txt')
& wsl -d $Distro -- az account show --query tenantId -o tsv 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) {
  Write-Host 'Sign in (device code is shown on screen, never saved):'
  & wsl -d $Distro -- az login --tenant $Tenant --use-device-code --allow-no-subscriptions | Out-Null
}
& wsl -d $Distro -- az account set --subscription $Sub
$failed = @()
foreach ($k in $reads.Keys) {
  $file = Join-Path $out "$k.json"
  $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
  try { $o = & wsl -d $Distro -- bash -c "az $($reads[$k]) 2>/dev/null"; $c = $LASTEXITCODE } finally { $ErrorActionPreference = $old }
  ($o -join "`n") | Set-Content -LiteralPath $file -Encoding UTF8
  $line = "{0,-24} exit {1}" -f $k, $c
  Add-Content (Join-Path $out 'SUMMARY.txt') $line; Write-Host $line
  if ($c -ne 0) { $failed += $k }
}
Get-ChildItem $out -Filter *.json | ForEach-Object { '{0}  {1}' -f (Get-FileHash $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant(), $_.Name } |
  Set-Content (Join-Path $out 'SHA256SUMS.txt')
if ($failed.Count) { Add-Content (Join-Path $out 'SUMMARY.txt') ("failed reads: " + ($failed -join ', ')); Write-Host "Done with failed reads: $($failed -join ', '). Evidence: $out"; exit 78 }
Write-Host "Done, all reads answered. Evidence: $out"; exit 0
