<#
R184 deployment P0 - READ-ONLY preflight (draft 2026-12-18, for Scott's approval before running).

What it does: reads the Production resources R184 will use and writes one JSON receipt plus its
SHA-256. Every command below is a read (show / list / GET). It creates, changes and deletes nothing,
reads no secret value, and calls no Fal endpoint.

Run on Scott's PC, signed in with `az login` to tenant Starving Man Design LLC:
    pwsh -File .\p0_readonly_preflight.ps1
Output: .\r184-p0-receipt-<UTC stamp>.json and .sha256 next to it. Send both back to Claude.
#>
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

# ---- pinned names (from the 12-15 read-back and the R184 deployment plan) --------------------
$Sub        = '41fbffdc'                       # Video Render (prefix; the full id is checked below)
$RgRuntime  = 'rg-textvideo-r4-window'
$RgFound    = 'rg-video-render-prod-foundation'
$Env        = 'cae-textvideo-priv'
$Storage    = 'stvrprod41fbffdc'
$Vault      = 'kv-vr-prod-41fbffdc'
$Registry   = 'acrv437adb5497afca'
$ApiApp     = 'ca-textvideo-api-v44-pilot'
$StudioApp  = 'ca-textvideo-studio-v44-pilot'
$Jobs       = @('job-v501-prod-render', 'job-v501-prod-settlement', 'job-v501-prod-assembly')
$NewTables  = @('LvCapF184', 'LvCapS184', 'LvShotPayloads', 'LvCollectorState')     # D-T (Scott 12-18)
$NewIds     = @('id-vr-prod-ledger-writer', 'id-vr-prod-ledger-collector', 'id-vr-prod-lane-long',
                'id-vr-prod-ledger-settle', 'id-vr-prod-lv-adopter')
$WriterApp  = 'vr-ledger-writer'

function Read-Az([string[]]$AzArgs) {
    # One read. Returns parsed JSON, or an object recording the error text (never a secret value).
    # stdout (the JSON) and stderr (warnings, errors) are kept apart; warnings never break parsing.
    $errFile = [System.IO.Path]::GetTempFileName()
    try {
        $out = & az @AzArgs --output json --only-show-errors 2>$errFile
        $code = $LASTEXITCODE
        $err = (Get-Content -Raw -Path $errFile -ErrorAction SilentlyContinue)
    } finally {
        Remove-Item -Path $errFile -ErrorAction SilentlyContinue
    }
    if ($code -ne 0) { return [pscustomobject]@{ error = ("exit $code; " + ($err | Out-String).Trim()) } }
    $text = ($out | Out-String).Trim()
    if (-not $text) { return $null }
    try { return ($text | ConvertFrom-Json) }
    catch { return [pscustomobject]@{ error = 'unparseable output: ' + $text.Substring(0, [Math]::Min(200, $text.Length)) } }
}

$r = [ordered]@{}
$r.kind        = 'r184-p0-readonly-preflight'
$r.utc         = (Get-Date).ToUniversalTime().ToString('o')
$r.account     = Read-Az @('account', 'show', '--query', '{subscription:id,name:name,tenant:tenantId,user:user.name}')
if ($r.account.subscription -notlike "$Sub*") { throw "Wrong subscription: $($r.account.subscription). Run az account set first." }
$SubId = $r.account.subscription

# ---- runtime and foundation ------------------------------------------------------------------
$r.environment = Read-Az @('containerapp', 'env', 'show', '-g', $RgRuntime, '-n', $Env,
                           '--query', '{id:id,vnet:properties.vnetConfiguration,logs:properties.appLogsConfiguration.destination,profiles:properties.workloadProfiles[].name}')
$r.envDiagnostics = Read-Az @('monitor', 'diagnostic-settings', 'list', '--resource',
                              "/subscriptions/$SubId/resourceGroups/$RgRuntime/providers/Microsoft.App/managedEnvironments/$Env")
$r.api = Read-Az @('containerapp', 'show', '-g', $RgRuntime, '-n', $ApiApp,
                   '--query', '{revisionMode:properties.configuration.activeRevisionsMode,latest:properties.latestRevisionName,traffic:properties.configuration.ingress.traffic,image:properties.template.containers[0].image,identity:identity.userAssignedIdentities}')
$r.apiRevisions = Read-Az @('containerapp', 'revision', 'list', '-g', $RgRuntime, '-n', $ApiApp,
                            '--query', '[].{name:name,active:properties.active,traffic:properties.trafficWeight,image:properties.template.containers[0].image}')
$r.studio = Read-Az @('containerapp', 'show', '-g', $RgRuntime, '-n', $StudioApp,
                      '--query', '{latest:properties.latestRevisionName,image:properties.template.containers[0].image}')
$r.jobs = @{}
foreach ($j in $Jobs) {
    $r.jobs[$j] = Read-Az @('containerapp', 'job', 'show', '-g', $RgRuntime, '-n', $j,
                            '--query', '{trigger:properties.configuration.triggerType,image:properties.template.containers[0].image,identity:identity.userAssignedIdentities}')
}

# ---- storage: account, tables (ARM list, no data-plane read), role assignments -----------------
$StorageId = "/subscriptions/$SubId/resourceGroups/$RgFound/providers/Microsoft.Storage/storageAccounts/$Storage"
$r.storage = Read-Az @('storage', 'account', 'show', '--ids', $StorageId,
                       '--query', '{publicNetworkAccess:publicNetworkAccess,allowSharedKeyAccess:allowSharedKeyAccess,minTls:minimumTlsVersion,defaultAction:networkRuleSet.defaultAction}')
$tables = Read-Az @('rest', '--method', 'get', '--url',
                    "https://management.azure.com$StorageId/tableServices/default/tables?api-version=2023-01-01")
$r.tables = if ($tables.PSObject.Properties.Name -contains 'value') { @($tables.value | ForEach-Object { $_.name }) } else { $tables }
$r.newTablesAlreadyExist = @($NewTables | Where-Object { $r.tables -contains $_ })
$r.storageRoleAssignments = Read-Az @('role', 'assignment', 'list', '--scope', $StorageId, '--include-inherited',
                                      '--query', '[].{id:name,principal:principalId,principalName:principalName,role:roleDefinitionName,scope:scope,condition:condition}')

# ---- Key Vault: settings and role assignments (names only; no secret is listed or read) ---------
$VaultId = "/subscriptions/$SubId/resourceGroups/$RgFound/providers/Microsoft.KeyVault/vaults/$Vault"
$r.vault = Read-Az @('keyvault', 'show', '--ids', $VaultId,
                     '--query', '{rbac:properties.enableRbacAuthorization,publicNetworkAccess:properties.publicNetworkAccess,privateEndpoints:properties.privateEndpointConnections[].properties.privateLinkServiceConnectionState.status}')
$r.vaultRoleAssignments = Read-Az @('role', 'assignment', 'list', '--scope', $VaultId, '--include-inherited',
                                    '--query', '[].{id:name,principal:principalId,principalName:principalName,role:roleDefinitionName,scope:scope}')

# ---- registry: ABAC mode and pull conditions ------------------------------------------------------
$RegistryId = Read-Az @('acr', 'show', '-n', $Registry, '--query', 'id')
$r.registry = Read-Az @('acr', 'show', '-n', $Registry,
                        '--query', '{sku:sku.name,publicNetworkAccess:publicNetworkAccess,roleAssignmentMode:roleAssignmentMode}')
$r.registryRoleAssignments = Read-Az @('role', 'assignment', 'list', '--scope', $RegistryId,
                                       '--query', '[].{id:name,principal:principalId,principalName:principalName,role:roleDefinitionName,condition:condition}')

# ---- identities: the five new ones must not exist yet --------------------------------------------
$r.identitiesInRuntimeRg = Read-Az @('identity', 'list', '-g', $RgRuntime, '--query', '[].{name:name,clientId:clientId,principalId:principalId}')
$r.newIdentitiesAlreadyExist = @($NewIds | Where-Object { ($r.identitiesInRuntimeRg | ForEach-Object { $_.name }) -contains $_ })

# ---- Entra: vr-ledger-writer must not exist yet ---------------------------------------------------
$r.writerAppRegistrations = Read-Az @('ad', 'app', 'list', '--display-name', $WriterApp, '--query', '[].{appId:appId,id:id}')
$r.customRoles = Read-Az @('role', 'definition', 'list', '--custom-role-only', 'true', '--scope', "/subscriptions/$SubId",
                           '--query', '[].{name:roleName,actions:permissions[0].dataActions,notData:permissions[0].notDataActions}')

# ---- summary: what P1-P3 will find ------------------------------------------------------------------
$r.summary = [ordered]@{
    newTablesAlreadyExist     = $r.newTablesAlreadyExist
    newIdentitiesAlreadyExist = $r.newIdentitiesAlreadyExist
    writerAppExists           = (@($r.writerAppRegistrations).Count -gt 0)
    readErrors                = @($r.Keys | Where-Object { $r[$_] -is [pscustomobject] -and $r[$_].PSObject.Properties.Name -contains 'error' })
}

$stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$path  = Join-Path (Get-Location) "r184-p0-receipt-$stamp.json"
$r | ConvertTo-Json -Depth 12 | Set-Content -Path $path -Encoding utf8NoBOM
$hash  = (Get-FileHash -Algorithm SHA256 -Path $path).Hash.ToLower()
"$hash  $(Split-Path $path -Leaf)" | Set-Content -Path "$path.sha256" -Encoding ascii
Write-Host "Receipt: $path"
Write-Host "SHA-256: $hash"
Write-Host ("Summary: " + ($r.summary | ConvertTo-Json -Compress -Depth 4))
