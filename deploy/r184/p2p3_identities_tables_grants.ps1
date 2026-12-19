<#
R184 deployment P2 + P3 - identities, tables, table roles, per-table grants, ledger app roles
(draft 2026-12-19, for Scott's approval).

DEFAULT IS A DRY RUN: it reads, checks, prints every change it would make, and changes nothing.
With -Apply it makes only the changes listed below, skipping any that already exist (safe to re-run
after a partial failure), then reads everything back into a receipt.

Changes with -Apply (subscription Video Render, tenant Starving Man Design LLC):
  P3  Five user-assigned identities in rg-textvideo-r4-window:
        id-vr-prod-ledger-writer, id-vr-prod-ledger-collector, id-vr-prod-lane-long,
        id-vr-prod-ledger-settle, id-vr-prod-lv-adopter
  P2  Four tables in stvrprod41fbffdc (control plane; no data is read or written):
        LvCapF184 (Fal pilot ledger), LvCapS184 (synthetic ledger), LvShotPayloads, LvCollectorState
      Two custom data roles, assignable only on stvrprod41fbffdc:
        "Video Render Table Row Creator"  (entities: read + add; no update, no delete)
        "Video Render Table Row Remover"  (entities: read + delete; no add, no update)
      Grants, each scoped to ONE table:
        ledger writer    Storage Table Data Contributor     LvCapF184, LvCapS184   (the only ledger writer)
        collector        Video Render Production Table Entity Writer   LvCollectorState
        lane worker      Storage Table Data Reader          LvShotPayloads
        R184 settlement  Video Render Table Row Remover     LvShotPayloads   (payload cleanup)
        API (id-textvideo-v44-pilot-api)  Video Render Table Row Creator  LvShotPayloads (create-only)
      Ledger app roles on vr-ledger-writer (b84822b9-...):
        API -> Ledger.Api, lane worker -> Ledger.DispatchLong, settlement -> Ledger.Settle,
        collector -> Ledger.Collect, adopter -> Ledger.AdoptLong.  (The writer gets none; nobody gets
        Ledger.DispatchOneClip.)
NOT in this step: registry pull grants (P5, need the image paths), Key Vault secret grants (P4),
blob grants for the adopter archive (with the jobs, P7), any Container App or job, any secret.

Rollback: the receipt lists every created ID; delete role assignments by ID, then the app-role
assignments, then the identities. Tables and custom roles are removed only in a separately approved
cleanup (the tables are empty until the writer is deployed).

Run:  pwsh -File .\p2p3_identities_tables_grants.ps1            (dry run)
      pwsh -File .\p2p3_identities_tables_grants.ps1 -Apply     (only after Scott approves)
#>
param([switch]$Apply)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubPrefix = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'
$Tenant    = '773e9051-c546-4b75-9432-90f4f8242660'
$Rg        = 'rg-textvideo-r4-window'
$RgFound   = 'rg-video-render-prod-foundation'
$Storage   = 'stvrprod41fbffdc'
$WriterApp = 'b84822b9-6591-453f-ab57-3732c37f0af0'
$ApiMi     = 'id-textvideo-v44-pilot-api'
$Ids       = [ordered]@{ writer = 'id-vr-prod-ledger-writer'; collector = 'id-vr-prod-ledger-collector';
                         lane = 'id-vr-prod-lane-long'; settle = 'id-vr-prod-ledger-settle'; adopter = 'id-vr-prod-lv-adopter' }
$Tables    = @('LvCapF184', 'LvCapS184', 'LvShotPayloads', 'LvCollectorState')
$EntityNs  = 'Microsoft.Storage/storageAccounts/tableServices/tables/entities'

function Az-Json([string[]]$A, [switch]$AllowFail) {
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --output json --only-show-errors 2>$errFile; $code = $LASTEXITCODE
          $err = Get-Content -Raw -Path $errFile -ErrorAction SilentlyContinue }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { if ($AllowFail) { return $null }; throw "az $($A[0..([Math]::Min(3,$A.Count-1))] -join ' ') failed: $err" }
    $t = ($out | Out-String).Trim()
    if (-not $t) { return $null }
    return ($t | ConvertFrom-Json)
}
function Az-Body([string[]]$A, $Body) {
    # The JSON goes in a temp file. If the argument list ends with a flag that takes the JSON itself
    # (e.g. --role-definition), the file is its value; otherwise it is passed as --body.
    $f = [System.IO.Path]::GetTempFileName()
    try {
        $Body | ConvertTo-Json -Depth 10 | Set-Content -Path $f -Encoding utf8NoBOM
        if ($A[-1] -eq '--role-definition') { return Az-Json ($A + @("@$f")) }
        return Az-Json ($A + @('--body', "@$f"))
    }
    finally { Remove-Item $f -ErrorAction SilentlyContinue }
}

# ---- preflight (reads only) -------------------------------------------------------------------------
$acct = Az-Json @('account', 'show', '--query', '{sub:id,tenant:tenantId,user:user.name}')
if ($acct.sub -ne $SubPrefix -or $acct.tenant -ne $Tenant) { throw "Wrong subscription or tenant: $($acct.sub) / $($acct.tenant)" }
$Sub = $acct.sub
$StorageId = "/subscriptions/$Sub/resourceGroups/$RgFound/providers/Microsoft.Storage/storageAccounts/$Storage"
$location  = (Az-Json @('group', 'show', '-n', $Rg, '--query', 'location'))
$writerSp  = Az-Json @('ad', 'sp', 'show', '--id', $WriterApp, '--query', '{id:id,roles:appRoles[].{v:value,id:id},req:appRoleAssignmentRequired}')
if (-not $writerSp -or -not $writerSp.req) { throw "vr-ledger-writer service principal not found or assignment not required." }
$roleId = @{}; foreach ($r in $writerSp.roles) { $roleId[$r.v] = $r.id }
$apiMiObj = Az-Json @('identity', 'show', '-g', $Rg, '-n', $ApiMi, '--query', '{principalId:principalId,clientId:clientId}')
$existingIds = @{}
foreach ($k in $Ids.Keys) { $existingIds[$k] = Az-Json @('identity', 'show', '-g', $Rg, '-n', $Ids[$k], '--query', '{principalId:principalId,clientId:clientId,id:id}') -AllowFail }
$tableList = Az-Json @('rest', '--method', 'get', '--url', "https://management.azure.com$StorageId/tableServices/default/tables?api-version=2023-01-01")
$existingTables = @($tableList.value | ForEach-Object { $_.name })
$customRoles = Az-Json @('role', 'definition', 'list', '--custom-role-only', 'true', '--scope', "/subscriptions/$Sub", '--query', '[].roleName')

$ew = Az-Json @('role', 'definition', 'list', '--name', 'Video Render Production Table Entity Writer', '--custom-role-only', 'true',
                '--query', '[0].{scopes:assignableScopes,data:permissions[0].dataActions}')
$collectorScope = "$StorageId/tableServices/default/tables/LvCollectorState"
if (-not $ew -or -not (@($ew.scopes) | Where-Object { $collectorScope.ToLower().StartsWith($_.ToLower()) })) {
    throw "STOP: 'Video Render Production Table Entity Writer' is not assignable on LvCollectorState (scopes: $(@($ew.scopes) -join ', ')). Nothing changed; I'll adjust the plan."
}
Write-Host "Signed in as $($acct.user). Location: $location."
Write-Host "Entity Writer data actions: $(@($ew.data) -join ', ')"
Write-Host "P3 identities:"; foreach ($k in $Ids.Keys) { Write-Host ("  {0,-30} {1}" -f $Ids[$k], $(if ($existingIds[$k]) { 'exists (skip)' } else { 'CREATE' })) }
Write-Host "P2 tables:"; foreach ($t in $Tables) { Write-Host ("  {0,-30} {1}" -f $t, $(if ($existingTables -contains $t) { 'exists (skip)' } else { 'CREATE' })) }
foreach ($n in @('Video Render Table Row Creator', 'Video Render Table Row Remover')) {
    Write-Host ("  role {0,-35} {1}" -f $n, $(if ($customRoles -contains $n) { 'exists (skip)' } else { 'CREATE' })) }
Write-Host "Grants (per table) and ledger app roles: as listed in the header."
if (-not $Apply) { Write-Host "`nDRY RUN: nothing was changed. Re-run with -Apply after approval."; return }

# ---- P3: identities --------------------------------------------------------------------------------
$mi = @{}
foreach ($k in $Ids.Keys) {
    if (-not $existingIds[$k]) {
        Az-Json @('identity', 'create', '-g', $Rg, '-n', $Ids[$k], '-l', $location, '--tags', 'r184=ledger') | Out-Null
        Write-Host "Created $($Ids[$k])"
    }
    $mi[$k] = Az-Json @('identity', 'show', '-g', $Rg, '-n', $Ids[$k], '--query', '{principalId:principalId,clientId:clientId,id:id}')
}
$mi['api'] = $apiMiObj

# ---- P2: tables (control plane) ---------------------------------------------------------------------
foreach ($t in $Tables) {
    if ($existingTables -notcontains $t) {
        Az-Json @('rest', '--method', 'put', '--url', "https://management.azure.com$StorageId/tableServices/default/tables/$($t)?api-version=2023-01-01", '--body', '{}') | Out-Null
        Write-Host "Created table $t"
    }
}

# ---- P2: custom roles ----------------------------------------------------------------------------------
$defs = @(
    @{ Name = 'Video Render Table Row Creator'; Description = 'R184: read and add table rows; no update, no delete.';
       DataActions = @("$EntityNs/read", "$EntityNs/add/action") },
    @{ Name = 'Video Render Table Row Remover'; Description = 'R184: read and delete table rows; no add, no update.';
       DataActions = @("$EntityNs/read", "$EntityNs/delete") })
foreach ($d in $defs) {
    if ($customRoles -notcontains $d.Name) {
        Az-Body @('role', 'definition', 'create', '--role-definition') ([ordered]@{
            Name = $d.Name; IsCustom = $true; Description = $d.Description; Actions = @(); NotActions = @()
            DataActions = $d.DataActions; NotDataActions = @(); AssignableScopes = @($StorageId) }) | Out-Null
        Write-Host "Created role $($d.Name)"
    }
}
# custom role definitions can take a minute to become assignable
Start-Sleep -Seconds 30

# ---- P2: per-table grants ------------------------------------------------------------------------------
$grants = @(
    @('writer', 'Storage Table Data Contributor', 'LvCapF184'),
    @('writer', 'Storage Table Data Contributor', 'LvCapS184'),
    @('collector', 'Video Render Production Table Entity Writer', 'LvCollectorState'),
    @('lane', 'Storage Table Data Reader', 'LvShotPayloads'),
    @('settle', 'Video Render Table Row Remover', 'LvShotPayloads'),
    @('api', 'Video Render Table Row Creator', 'LvShotPayloads'))
foreach ($g in $grants) {
    $scope = "$StorageId/tableServices/default/tables/$($g[2])"
    $have = Az-Json @('role', 'assignment', 'list', '--scope', $scope, '--assignee', $mi[$g[0]].principalId, '--role', $g[1], '--query', '[].id')
    if (-not $have) {
        for ($try = 1; $try -le 4; $try++) {
            $res = Az-Json @('role', 'assignment', 'create', '--assignee-object-id', $mi[$g[0]].principalId,
                             '--assignee-principal-type', 'ServicePrincipal', '--role', $g[1], '--scope', $scope) -AllowFail
            if ($res) { break }
            Start-Sleep -Seconds 20                                   # new identity or role still propagating
        }
        if (-not $res) { throw "Grant failed after retries: $($g -join ' / '). Nothing later was attempted; re-run -Apply to resume." }
        Write-Host "Granted $($g[1]) on $($g[2]) to $($g[0])"
    }
}

# ---- ledger app roles on vr-ledger-writer ----------------------------------------------------------------
$appRoleMap = @(@('api', 'Ledger.Api'), @('lane', 'Ledger.DispatchLong'), @('settle', 'Ledger.Settle'),
                @('collector', 'Ledger.Collect'), @('adopter', 'Ledger.AdoptLong'))
foreach ($m in $appRoleMap) {
    $pid_ = $mi[$m[0]].principalId
    $have = Az-Json @('rest', '--method', 'get', '--url', "https://graph.microsoft.com/v1.0/servicePrincipals/$pid_/appRoleAssignments")
    if (-not (@($have.value) | Where-Object { $_.resourceId -eq $writerSp.id -and $_.appRoleId -eq $roleId[$m[1]] })) {
        Az-Body @('rest', '--method', 'post', '--url', "https://graph.microsoft.com/v1.0/servicePrincipals/$pid_/appRoleAssignments",
                  '--headers', 'Content-Type=application/json') ([ordered]@{ principalId = $pid_; resourceId = $writerSp.id; appRoleId = $roleId[$m[1]] }) | Out-Null
        Write-Host "Assigned $($m[1]) to $($m[0])"
    }
}

# ---- read-back --------------------------------------------------------------------------------------------
$rb = [ordered]@{ kind = 'r184-p2p3'; utc = (Get-Date).ToUniversalTime().ToString('o') }
$rb.identities = $mi
$rb.tables = @((Az-Json @('rest', '--method', 'get', '--url', "https://management.azure.com$StorageId/tableServices/default/tables?api-version=2023-01-01")).value | ForEach-Object { $_.name })
$rb.customRoles = Az-Json @('role', 'definition', 'list', '--custom-role-only', 'true', '--scope', $StorageId,
                            '--query', "[?starts_with(roleName,'Video Render Table Row')].{name:roleName,data:permissions[0].dataActions,scopes:assignableScopes}")
$rb.tableGrants = [ordered]@{}
foreach ($t in $Tables) {
    $rb.tableGrants[$t] = Az-Json @('role', 'assignment', 'list', '--scope', "$StorageId/tableServices/default/tables/$t",
                                    '--query', '[].{id:name,principal:principalId,role:roleDefinitionName,scope:scope}')
}
$rb.appRoleAssignments = [ordered]@{}
foreach ($k in @('api', 'writer', 'collector', 'lane', 'settle', 'adopter')) {
    $v = Az-Json @('rest', '--method', 'get', '--url', "https://graph.microsoft.com/v1.0/servicePrincipals/$($mi[$k].principalId)/appRoleAssignments")
    $rb.appRoleAssignments[$k] = @($v.value | Where-Object { $_.resourceId -eq $writerSp.id } | ForEach-Object {
        $rid = $_.appRoleId; [ordered]@{ id = $_.id; role = ($writerSp.roles | Where-Object { $_.id -eq $rid }).v } })
}
$stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$path = Join-Path (Get-Location) "r184-p2p3-receipt-$stamp.json"
$rb | ConvertTo-Json -Depth 12 | Set-Content -Path $path -Encoding utf8NoBOM
$hash = (Get-FileHash -Algorithm SHA256 -Path $path).Hash.ToLower()
"$hash  $(Split-Path $path -Leaf)" | Set-Content -Path "$path.sha256" -Encoding ascii
Write-Host "Receipt: $path"
Write-Host "SHA-256: $hash"
