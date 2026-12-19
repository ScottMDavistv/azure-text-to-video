<#
R184 deployment P4a - open a short Key Vault window so Scott can type the three pilot-team read keys
into kv-vr-prod-41fbffdc himself (same method as 12-15 step 0251). Draft 2026-12-19.

DEFAULT IS A DRY RUN. With -Apply it:
  1. grants Scott (the signed-in user) "Key Vault Secrets Officer" on the vault;
  2. sets the vault to public network access Enabled with default action Deny, bypass None, and adds
     ONE IP rule: this PC's current public IP /32.
Nothing else. It reads no secret value. P4b closes the window and removes the role.

Then, in the Azure portal (Key vaults > kv-vr-prod-41fbffdc > Objects > Secrets), Scott creates new
versions / secrets named exactly:
     fal-billing-read     (new version)   - pilot team, Billing preset key
     fal-requests-read    (new version)   - pilot team, Custom requests key
     fal-adopter-read     (new secret)    - pilot team, Custom models:requests:read key
each with an expiration date (for example 60-90 days). Then run P4b straight away.

Run:  pwsh -File .\p4a_vault_open_window.ps1            (dry run)
      pwsh -File .\p4a_vault_open_window.ps1 -Apply
#>
param([switch]$Apply)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubId   = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'
$Rg      = 'rg-video-render-prod-foundation'
$Vault   = 'kv-vr-prod-41fbffdc'

function Az-Json([string[]]$A) {
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --output json --only-show-errors 2>$errFile; $code = $LASTEXITCODE
          $err = Get-Content -Raw -Path $errFile -ErrorAction SilentlyContinue }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { throw "az $($A[0..([Math]::Min(3,$A.Count-1))] -join ' ') failed: $err" }
    $t = ($out | Out-String).Trim(); if (-not $t) { return $null }; return ($t | ConvertFrom-Json)
}

$acct = Az-Json @('account', 'show', '--query', '{sub:id,user:user.name}')
if ($acct.sub -ne $SubId) { throw "Wrong subscription $($acct.sub)" }
$me    = Az-Json @('ad', 'signed-in-user', 'show', '--query', '{id:id,upn:userPrincipalName}')
$ip    = (Invoke-RestMethod -Uri 'https://api.ipify.org' -TimeoutSec 15).Trim()
if ($ip -notmatch '^\d{1,3}(\.\d{1,3}){3}$') { throw "Could not read this PC's public IPv4 (got '$ip')." }
$VaultId = "/subscriptions/$SubId/resourceGroups/$Rg/providers/Microsoft.KeyVault/vaults/$Vault"
$before = Az-Json @('keyvault', 'show', '-n', $Vault, '-g', $Rg, '--query',
                    '{public:properties.publicNetworkAccess,default:properties.networkAcls.defaultAction,bypass:properties.networkAcls.bypass,ips:properties.networkAcls.ipRules[].value}')

Write-Host "Signed in as $($me.upn). This PC's public IP: $ip"
Write-Host "Vault now: public=$($before.public) default=$($before.default) bypass=$($before.bypass) ips=$(@($before.ips) -join ',')"
Write-Host "Plan: grant Key Vault Secrets Officer on $Vault to $($me.upn); public access Enabled, Deny, bypass None, IP rule $ip/32."
if (-not $Apply) { Write-Host "`nDRY RUN: nothing was changed. Re-run with -Apply after approval."; return }

$ra = Az-Json @('role', 'assignment', 'create', '--assignee-object-id', $me.id, '--assignee-principal-type', 'User',
                '--role', 'Key Vault Secrets Officer', '--scope', $VaultId, '--query', '{id:name}')
Az-Json @('keyvault', 'update', '-n', $Vault, '-g', $Rg, '--public-network-access', 'Enabled', '--default-action', 'Deny', '--bypass', 'None') | Out-Null
Az-Json @('keyvault', 'network-rule', 'add', '-n', $Vault, '-g', $Rg, '--ip-address', "$ip/32") | Out-Null

$after = Az-Json @('keyvault', 'show', '-n', $Vault, '-g', $Rg, '--query',
                   '{public:properties.publicNetworkAccess,default:properties.networkAcls.defaultAction,bypass:properties.networkAcls.bypass,ips:properties.networkAcls.ipRules[].value}')
$rb = [ordered]@{ kind = 'r184-p4a-vault-open'; utc = (Get-Date).ToUniversalTime().ToString('o'); user = $me.upn
                  officerAssignment = $ra.id; ip = "$ip/32"; before = $before; after = $after }
$stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$path = Join-Path (Get-Location) "r184-p4a-receipt-$stamp.json"
$rb | ConvertTo-Json -Depth 8 | Set-Content -Path $path -Encoding utf8NoBOM
Write-Host "Window OPEN. Officer assignment: $($ra.id). Vault: public=$($after.public) default=$($after.default) ips=$(@($after.ips) -join ',')"
Write-Host "Receipt: $path"
Write-Host "Role changes can take 1-5 minutes to apply. Now enter the three secrets in the portal, then run P4b."
