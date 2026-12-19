<#
R184 deployment P4b - record the three pilot-team key versions (metadata only), grant each R184
identity read on exactly its own secret, then close the Key Vault window. Draft 2026-12-19.

DEFAULT IS A DRY RUN (metadata reads only; needs the P4a window still open).
With -Apply, in this order:
  1. reads each secret's versions (list-versions returns NO values) and picks the newest version,
     which must have been created after the P4a window opened and must have an expiry;
  2. grants "Key Vault Secrets User" at SECRET scope:
        id-vr-prod-ledger-collector -> fal-billing-read, fal-requests-read
        id-vr-prod-lv-adopter       -> fal-adopter-read
     (the old 5.2.2 settlement grants on fal-billing-read/fal-requests-read are KEPT, Scott 12-19)
  3. closes the vault: removes the IP rule, public network access Disabled, default action Deny;
  4. removes Scott's Key Vault Secrets Officer assignment from P4a. If a delete lock on the resource
     group blocks that, it removes the lock, deletes the assignment and restores the lock with the
     same name, level and notes (lock window), then reads it back;
  5. reads everything back into a receipt with the pinned version IDs for the job settings.

Run:  pwsh -File .\p4b_vault_close_and_grant.ps1 -OfficerAssignment <id from the P4a receipt>            (dry run)
      pwsh -File .\p4b_vault_close_and_grant.ps1 -OfficerAssignment <id> -WindowOpenedUtc <utc from P4a> -Apply
#>
param([Parameter(Mandatory = $true)][string]$OfficerAssignment, [string]$WindowOpenedUtc, [switch]$Apply)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubId   = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'
$Rg      = 'rg-video-render-prod-foundation'
$RgIds   = 'rg-textvideo-r4-window'
$Vault   = 'kv-vr-prod-41fbffdc'
$Map     = [ordered]@{ 'fal-billing-read' = 'id-vr-prod-ledger-collector'; 'fal-requests-read' = 'id-vr-prod-ledger-collector';
                       'fal-adopter-read' = 'id-vr-prod-lv-adopter' }

function Az-Json([string[]]$A, [switch]$AllowFail) {
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --output json --only-show-errors 2>$errFile; $code = $LASTEXITCODE
          $err = Get-Content -Raw -Path $errFile -ErrorAction SilentlyContinue }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { if ($AllowFail) { return [pscustomobject]@{ failed = $true; error = $err } }
                       throw "az $($A[0..([Math]::Min(3,$A.Count-1))] -join ' ') failed: $err" }
    $t = ($out | Out-String).Trim(); if (-not $t) { return $null }; return ($t | ConvertFrom-Json)
}

$acct = Az-Json @('account', 'show', '--query', '{sub:id,user:user.name}')
if ($acct.sub -ne $SubId) { throw "Wrong subscription $($acct.sub)" }
$VaultId = "/subscriptions/$SubId/resourceGroups/$Rg/providers/Microsoft.KeyVault/vaults/$Vault"
$opened = if ($WindowOpenedUtc) { [datetimeoffset]::Parse($WindowOpenedUtc) } else { $null }

# ---- 1. versions (metadata only; no values) --------------------------------------------------------
$pins = [ordered]@{}
foreach ($name in $Map.Keys) {
    $v = @(Az-Json @('keyvault', 'secret', 'list-versions', '--vault-name', $Vault, '-n', $name,
                     '--query', '[].{id:id,enabled:attributes.enabled,created:attributes.created,expires:attributes.expires}'))
    if ($v.Count -eq 0) { throw "STOP: secret '$name' has no versions. Enter it in the portal first. Nothing changed." }
    $newest = $v | Sort-Object { [datetimeoffset]::Parse($_.created) } | Select-Object -Last 1
    $version = ($newest.id -split '/')[-1]
    $problems = @()
    if (-not $newest.enabled) { $problems += 'disabled' }
    if (-not $newest.expires) { $problems += 'no expiry' }
    if ($opened -and [datetimeoffset]::Parse($newest.created) -lt $opened) { $problems += 'created before the window opened (old version?)' }
    $pins[$name] = [ordered]@{ version = $version; created = $newest.created; expires = $newest.expires; versions = $v.Count; problems = $problems }
    Write-Host ("{0,-18} newest {1} created {2} expires {3} ({4} versions) {5}" -f $name, $version, $newest.created, $newest.expires, $v.Count, ($problems -join '; '))
}
$bad = @($pins.Values | Where-Object { $_.problems.Count -gt 0 })
if ($bad.Count -gt 0) { throw "STOP: fix the secrets listed above in the portal (the window is still open). Nothing changed." }

$officer = Az-Json @('role', 'assignment', 'list', '--scope', $VaultId, '--query', "[?name=='$OfficerAssignment'].{id:id,role:roleDefinitionName,principal:principalName}")
Write-Host "Officer assignment to remove: $(@($officer).Count) found ($(@($officer | ForEach-Object { $_.role + ' ' + $_.principal }) -join ', '))"
Write-Host "Plan: grant Secrets User (secret scope) collector->fal-billing-read, fal-requests-read; adopter->fal-adopter-read; close the vault; remove the Officer role."
if (-not $Apply) { Write-Host "`nDRY RUN: nothing was changed. Re-run with -Apply (and -WindowOpenedUtc) after approval."; return }

# ---- 2. per-secret reader grants -----------------------------------------------------------------------
$grants = [ordered]@{}
foreach ($name in $Map.Keys) {
    $pid_ = (Az-Json @('identity', 'show', '-g', $RgIds, '-n', $Map[$name], '--query', 'principalId'))
    $scope = "$VaultId/secrets/$name"
    $have = Az-Json @('role', 'assignment', 'list', '--scope', $scope, '--assignee', $pid_, '--role', 'Key Vault Secrets User', '--query', '[].name')
    if (-not $have) {
        $g = Az-Json @('role', 'assignment', 'create', '--assignee-object-id', $pid_, '--assignee-principal-type', 'ServicePrincipal',
                       '--role', 'Key Vault Secrets User', '--scope', $scope, '--query', 'name')
        Write-Host "Granted Secrets User on $name to $($Map[$name])"
        $grants["$name/$($Map[$name])"] = $g
    } else { $grants["$name/$($Map[$name])"] = $have }
}

# ---- 3. close the vault -----------------------------------------------------------------------------------
$ips = @(Az-Json @('keyvault', 'show', '-n', $Vault, '-g', $Rg, '--query', 'properties.networkAcls.ipRules[].value'))
foreach ($ip in $ips) { if ($ip) { Az-Json @('keyvault', 'network-rule', 'remove', '-n', $Vault, '-g', $Rg, '--ip-address', $ip) | Out-Null } }
Az-Json @('keyvault', 'update', '-n', $Vault, '-g', $Rg, '--public-network-access', 'Disabled', '--default-action', 'Deny', '--bypass', 'None') | Out-Null
Write-Host "Vault closed."

# ---- 4. remove Scott's Officer role (lock window if needed) -----------------------------------------------
$lockLog = $null
if (@($officer).Count -gt 0) {
    $del = Az-Json @('role', 'assignment', 'delete', '--ids', $officer[0].id) -AllowFail
    if ($del -and $del.PSObject.Properties.Name -contains 'failed') {
        $locks = @(Az-Json @('lock', 'list', '-g', $Rg, '--query', '[].{name:name,level:level,notes:notes}'))
        if ($locks.Count -ne 1) { throw "Officer removal failed and the lock situation is unexpected ($($locks.Count) locks). Vault is CLOSED; Officer role still present. Stop and tell Claude." }
        $lk = $locks[0]
        Az-Json @('lock', 'delete', '-g', $Rg, '-n', $lk.name) | Out-Null
        try { Az-Json @('role', 'assignment', 'delete', '--ids', $officer[0].id) | Out-Null }
        finally {
            $args_ = @('lock', 'create', '-g', $Rg, '-n', $lk.name, '--lock-type', $lk.level)
            if ($lk.notes) { $args_ += @('--notes', $lk.notes) }
            Az-Json $args_ | Out-Null
        }
        $lockLog = [ordered]@{ lock = $lk; restored = (Az-Json @('lock', 'list', '-g', $Rg, '--query', '[].{name:name,level:level,notes:notes}')) }
        Write-Host "Officer role removed in a lock window; lock '$($lk.name)' restored."
    } else { Write-Host "Officer role removed." }
}

# ---- 5. read-back ------------------------------------------------------------------------------------------
$rb = [ordered]@{ kind = 'r184-p4b-vault-close-grant'; utc = (Get-Date).ToUniversalTime().ToString('o') }
$rb.pins = $pins
$rb.envSettings = [ordered]@{
    STUDIO_FAL_VAULT_NAME = $Vault
    STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION  = $pins['fal-billing-read'].version
    STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_VERSION = $pins['fal-requests-read'].version
    ADOPTER_FAL_SECRET_VERSION                   = $pins['fal-adopter-read'].version }
$rb.grants = $grants
$rb.vault = Az-Json @('keyvault', 'show', '-n', $Vault, '-g', $Rg, '--query',
                      '{public:properties.publicNetworkAccess,default:properties.networkAcls.defaultAction,bypass:properties.networkAcls.bypass,ips:properties.networkAcls.ipRules}')
$rb.vaultScopeAssignments = Az-Json @('role', 'assignment', 'list', '--scope', $VaultId, '--query', "[?scope=='$VaultId'].{id:name,role:roleDefinitionName,principal:principalName}")
$rb.secretScopeAssignments = [ordered]@{}
foreach ($name in $Map.Keys) {
    $rb.secretScopeAssignments[$name] = Az-Json @('role', 'assignment', 'list', '--scope', "$VaultId/secrets/$name",
                                                  '--query', '[].{id:name,role:roleDefinitionName,principal:principalId}')
}
$rb.lockWindow = $lockLog
$stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$path = Join-Path (Get-Location) "r184-p4b-receipt-$stamp.json"
$rb | ConvertTo-Json -Depth 10 | Set-Content -Path $path -Encoding utf8NoBOM
$hash = (Get-FileHash -Algorithm SHA256 -Path $path).Hash.ToLower()
"$hash  $(Split-Path $path -Leaf)" | Set-Content -Path "$path.sha256" -Encoding ascii
Write-Host "Vault: public=$($rb.vault.public) default=$($rb.vault.default) ipRules=$(@($rb.vault.ips).Count); vault-scope assignments: $(@($rb.vaultScopeAssignments).Count)"
Write-Host "Receipt: $path"
Write-Host "SHA-256: $hash"
