<#
R184 deployment P1 - Entra app registration for the ledger writer (draft 2026-12-19, for Scott's approval).

DEFAULT IS A DRY RUN: it reads, checks, prints exactly what it would create, and changes nothing.
Only with -Apply does it write, and it then reads everything back into a receipt.

With -Apply it creates, in tenant Starving Man Design LLC (773e9051-...):
  1. App registration "vr-ledger-writer": single tenant, no secret, no certificate, no redirect URI.
     - Application ID URI api://<appId>; access tokens v2.
     - App roles (applications only): Ledger.Api, Ledger.DispatchOneClip, Ledger.DispatchLong,
       Ledger.Settle, Ledger.Collect, Ledger.AdoptLong.
     - One delegated scope, admin-consent only: Ledger.Owner.
  2. Its service principal (enterprise application), with "assignment required" ON, so only
     identities given an app role can get a token.
  3. On the Studio SPA (6d5e9e96-...): the delegated permission Ledger.Owner, and admin consent for it
     (a tenant-wide grant of that one scope; the writer still accepts only Scott's object ID).
It assigns NO role to any identity (that is after P3), touches no Azure resource, reads no secret.

Rollback (prints the exact commands at the end): delete the consent grant, remove the SPA permission,
delete the app registration (its service principal goes with it).

Run:  pwsh -File .\p1_ledger_writer_app.ps1            (dry run)
      pwsh -File .\p1_ledger_writer_app.ps1 -Apply     (only after Scott approves)
#>
param([switch]$Apply)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$Tenant     = '773e9051-c546-4b75-9432-90f4f8242660'
$AppName    = 'vr-ledger-writer'
$StudioSpa  = '6d5e9e96-8be6-445c-9176-3b67d020612c'
$Roles      = @(
    @{ v = 'Ledger.Api';             d = 'Studio API: approvals, previews, Stop, owner commands (with the owner token)' },
    @{ v = 'Ledger.DispatchOneClip'; d = 'One-clip lane worker (refused by the writer in pilot mode)' },
    @{ v = 'Ledger.DispatchLong';    d = 'Long-video lane worker: the only sender' },
    @{ v = 'Ledger.Settle';          d = 'Settlement job: terminal evidence, finality, fence release, cleanup' },
    @{ v = 'Ledger.Collect';         d = 'Collector job: Fal read-only evidence' },
    @{ v = 'Ledger.AdoptLong';       d = 'Long-video adopter: reads bind/archive; one write, record_archive' }
)
$ScopeName  = 'Ledger.Owner'

function Az-Json([string[]]$A) {
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --output json --only-show-errors 2>$errFile; $code = $LASTEXITCODE
          $err = Get-Content -Raw -Path $errFile -ErrorAction SilentlyContinue }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { throw "az $($A[0..([Math]::Min(2,$A.Count-1))] -join ' ') failed: $err" }
    $t = ($out | Out-String).Trim()
    if (-not $t) { return $null }
    return ($t | ConvertFrom-Json)
}
function Graph-Patch([string]$Url, $Body) {
    $f = [System.IO.Path]::GetTempFileName()
    try { $Body | ConvertTo-Json -Depth 10 | Set-Content -Path $f -Encoding utf8NoBOM
          Az-Json @('rest', '--method', 'patch', '--url', $Url, '--headers', 'Content-Type=application/json', '--body', "@$f") | Out-Null }
    finally { Remove-Item $f -ErrorAction SilentlyContinue }
}

# ---- preflight (reads only) ---------------------------------------------------------------------
$acct = Az-Json @('account', 'show', '--query', '{tenant:tenantId,user:user.name}')
if ($acct.tenant -ne $Tenant) { throw "Wrong tenant $($acct.tenant)." }
$existing = @(Az-Json @('ad', 'app', 'list', '--display-name', $AppName, '--query', '[].appId'))
if ($existing.Count -gt 0 -and $existing[0]) { throw "STOP: '$AppName' already exists (appId $($existing -join ', ')). Nothing changed." }
$spa = Az-Json @('ad', 'app', 'show', '--id', $StudioSpa, '--query', '{appId:appId,name:displayName,rra:requiredResourceAccess}')
if (-not $spa -or $spa.appId -ne $StudioSpa) { throw "Studio SPA $StudioSpa not found." }

$roleIds  = @{}; foreach ($r in $Roles) { $roleIds[$r.v] = [guid]::NewGuid().ToString() }
$scopeId  = [guid]::NewGuid().ToString()
$appRoles = @($Roles | ForEach-Object { [ordered]@{ allowedMemberTypes = @('Application'); id = $roleIds[$_.v];
                isEnabled = $true; value = $_.v; displayName = $_.v; description = $_.d } })
$scope    = [ordered]@{ id = $scopeId; value = $ScopeName; type = 'Admin'; isEnabled = $true
                adminConsentDisplayName = 'Confirm R184 ledger owner commands'
                adminConsentDescription = 'Lets Studio send the signed-in owner''s confirmation of a ledger owner command (approve, cancel, activation). The writer accepts only pinned owner object IDs.' }

Write-Host "Signed in as $($acct.user) in tenant $($acct.tenant)."
Write-Host "Plan: create app '$AppName' (single tenant, no credentials), api://<appId>, token v2,"
Write-Host "      app roles: $(($Roles | ForEach-Object { $_.v }) -join ', ')"
Write-Host "      delegated scope: $ScopeName (admin consent only)"
Write-Host "      service principal with assignment required"
Write-Host "      Studio SPA $($spa.name) ($StudioSpa): add $ScopeName and grant admin consent"
if (-not $Apply) { Write-Host "`nDRY RUN: nothing was changed. Re-run with -Apply after approval."; return }

# ---- apply ------------------------------------------------------------------------------------------
$app = Az-Json @('ad', 'app', 'create', '--display-name', $AppName, '--sign-in-audience', 'AzureADMyOrg',
                 '--query', '{appId:appId,id:id}')
$appId = $app.appId; $objId = $app.id
Write-Host "Created app $appId"
Graph-Patch "https://graph.microsoft.com/v1.0/applications/$objId" ([ordered]@{
    identifierUris = @("api://$appId")
    appRoles       = $appRoles
    api            = [ordered]@{ requestedAccessTokenVersion = 2; oauth2PermissionScopes = @($scope) } })
$sp = Az-Json @('ad', 'sp', 'create', '--id', $appId, '--query', '{id:id}')
Graph-Patch "https://graph.microsoft.com/v1.0/servicePrincipals/$($sp.id)" @{ appRoleAssignmentRequired = $true }
Az-Json @('ad', 'app', 'permission', 'add', '--id', $StudioSpa, '--api', $appId, '--api-permissions', "$scopeId=Scope") | Out-Null
Az-Json @('ad', 'app', 'permission', 'grant', '--id', $StudioSpa, '--api', $appId, '--scope', $ScopeName) | Out-Null

# ---- read-back ----------------------------------------------------------------------------------------
$rb = [ordered]@{}
$rb.kind = 'r184-p1-ledger-writer-app'; $rb.utc = (Get-Date).ToUniversalTime().ToString('o')
$rb.app = Az-Json @('ad', 'app', 'show', '--id', $appId, '--query',
                    '{appId:appId,id:id,audience:signInAudience,uris:identifierUris,tokenVersion:api.requestedAccessTokenVersion,roles:appRoles[].{v:value,id:id,types:allowedMemberTypes},scopes:api.oauth2PermissionScopes[].{v:value,id:id,type:type},secrets:passwordCredentials,certs:keyCredentials,redirects:web.redirectUris}')
$rb.servicePrincipal = Az-Json @('ad', 'sp', 'show', '--id', $appId, '--query', '{id:id,assignmentRequired:appRoleAssignmentRequired}')
$rb.spaPermission = Az-Json @('ad', 'app', 'show', '--id', $StudioSpa, '--query', "requiredResourceAccess[?resourceAppId=='$appId']")
$rb.consentGrant = Az-Json @('rest', '--method', 'get', '--url',
    "https://graph.microsoft.com/v1.0/oauth2PermissionGrants?`$filter=resourceId eq '$($sp.id)'")
$ok = ($rb.app.uris -contains "api://$appId") -and ($rb.app.tokenVersion -eq 2) -and (@($rb.app.roles).Count -eq 6) `
      -and (@($rb.app.scopes).Count -eq 1) -and (@($rb.app.secrets).Count -eq 0) -and (@($rb.app.certs).Count -eq 0) `
      -and ($rb.servicePrincipal.assignmentRequired -eq $true)
$rb.checks = [ordered]@{ ok = $ok }
$rb.rollback = @(
    "az rest --method delete --url https://graph.microsoft.com/v1.0/oauth2PermissionGrants/<grant id from consentGrant>",
    "az ad app permission delete --id $StudioSpa --api $appId",
    "az ad app delete --id $appId")
$stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$path = Join-Path (Get-Location) "r184-p1-receipt-$stamp.json"
$rb | ConvertTo-Json -Depth 12 | Set-Content -Path $path -Encoding utf8NoBOM
$hash = (Get-FileHash -Algorithm SHA256 -Path $path).Hash.ToLower()
"$hash  $(Split-Path $path -Leaf)" | Set-Content -Path "$path.sha256" -Encoding ascii
Write-Host "App ID: $appId"
Write-Host "Receipt: $path"
Write-Host "SHA-256: $hash"
Write-Host "Checks ok: $ok"
