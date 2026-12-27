<#
R184 deployment P6a - registry pull access for the R184 identities, each limited to its one image path.
Draft 2026-12-19 (Scott chose "All now, exact paths").

The Production registry acrv437adb5497afca uses ABAC repository permissions. Today's grants are
"Container Registry Repository Reader" at registry scope with a condition naming exact repositories.
This script uses the same form:
  NEW (one assignment each, one repository):
    id-vr-prod-ledger-writer    -> v43/1e5950bf27ef/ledger-writer
    id-vr-prod-ledger-collector -> v43/1e5950bf27ef/worker
    id-vr-prod-lane-long        -> v43/1e5950bf27ef/worker
    id-vr-prod-ledger-settle    -> v43/1e5950bf27ef/worker
    id-vr-prod-lv-adopter       -> v43/1e5950bf27ef/worker
  UPDATE (existing assignment, one repository ADDED, nothing removed):
    id-textvideo-v44-pilot-api  -> + v43/1e5950bf27ef/api
No push or delete rights. No other identity, role or resource changes. The old API condition is kept
in the receipt for rollback.

DEFAULT IS A DRY RUN (read-only): shows each current grant and exactly what would change.
Holds if an identity already has a different Repository Reader grant, or if the API condition is
not in the expected form.

Run:  pwsh -ExecutionPolicy Bypass -File .\p6a_registry_pull_grants.ps1            (dry run)
      pwsh -ExecutionPolicy Bypass -File .\p6a_registry_pull_grants.ps1 -Apply
#>
param([switch]$Apply)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubId    = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'
$RgIds    = 'rg-textvideo-r4-window'
$Registry = 'acrv437adb5497afca'
$Role     = 'Container Registry Repository Reader'
$Path     = 'v43/1e5950bf27ef'
$New      = [ordered]@{
    'id-vr-prod-ledger-writer'    = "$Path/ledger-writer"
    'id-vr-prod-ledger-collector' = "$Path/worker"
    'id-vr-prod-lane-long'        = "$Path/worker"
    'id-vr-prod-ledger-settle'    = "$Path/worker"
    'id-vr-prod-lv-adopter'       = "$Path/worker"
}
$ApiIdentity = 'id-textvideo-v44-pilot-api'
$ApiRepo     = "$Path/api"
$Prefix = "((!(ActionMatches{'Microsoft.ContainerRegistry/registries/repositories/content/read'}) AND !(ActionMatches{'Microsoft.ContainerRegistry/registries/repositories/metadata/read'})) OR "
function Repo-Clause($repo) { return "@Request[Microsoft.ContainerRegistry/registries/repositories:name] StringEqualsIgnoreCase '$repo'" }
function One-Repo($repo) { return "$Prefix(" + (Repo-Clause $repo) + "))" }

function Az-Json([string[]]$A) {
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --output json --only-show-errors 2>$errFile; $code = $LASTEXITCODE
          $err = Get-Content -Raw -Path $errFile -ErrorAction SilentlyContinue }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { throw "az $($A[0..([Math]::Min(3,$A.Count-1))] -join ' ') failed: $err" }
    $t = ($out | Out-String).Trim(); if (-not $t) { return $null }; return ($t | ConvertFrom-Json)
}
function Put-Assignment($name, $principalId, $condition) {
    # Direct ARM PUT with the body in a file: the condition never passes through az.cmd's argument parsing.
    $body = @{ properties = [ordered]@{ roleDefinitionId = $RoleDefId; principalId = $principalId; principalType = 'ServicePrincipal'
                                        condition = $condition; conditionVersion = '2.0' } }
    $f = [System.IO.Path]::GetTempFileName()
    try { $body | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $f -Encoding utf8NoBOM
          return (Az-Json @('rest', '--method', 'put', '--url',
                            "https://management.azure.com$RegId/providers/Microsoft.Authorization/roleAssignments/${name}?api-version=2022-04-01",
                            '--body', "@$f", '--query', 'name')) }
    finally { Remove-Item $f -ErrorAction SilentlyContinue }
}
function Grants($principalId) {
    return @(Az-Json @('role', 'assignment', 'list', '--scope', $RegId, '--assignee', $principalId, '--role', $Role,
                       '--query', '[].{id:id,name:name,condition:condition,conditionVersion:conditionVersion,principalId:principalId,roleDefinitionId:roleDefinitionId,scope:scope}'))
}

$acct = Az-Json @('account', 'show', '--query', '{sub:id,user:user.name}')
if ($acct.sub -ne $SubId) { throw "Wrong subscription $($acct.sub). Nothing changed." }
$RegId = Az-Json @('acr', 'show', '-n', $Registry, '--query', 'id')
$mode = Az-Json @('acr', 'show', '-n', $Registry, '--query', 'roleAssignmentMode')
$RoleDefId = Az-Json @('role', 'definition', 'list', '--name', $Role, '--scope', $RegId, '--query', '[0].id')
Write-Host "Registry $RegId mode=$mode role=$RoleDefId"
if ($mode -ne 'AbacRepositoryPermissions') { throw "HOLD: registry is not in ABAC repository mode. Nothing changed." }

$plan = [ordered]@{}
foreach ($name in $New.Keys) {
    $pid_ = Az-Json @('identity', 'show', '-g', $RgIds, '-n', $name, '--query', 'principalId')
    $have = @(Grants $pid_)
    $want = One-Repo $New[$name]
    if ($have.Count -gt 1 -or ($have.Count -eq 1 -and $have[0].condition -ne $want)) { throw "HOLD: $name already has a different '$Role' grant. Nothing changed." }
    $state = if ($have.Count -eq 1) { 'exists' } else { 'create' }
    Write-Host ("{0,-28} {1,-7} -> {2}" -f $name, $state, $New[$name])
    $plan[$name] = [ordered]@{ principalId = $pid_; repo = $New[$name]; condition = $want; state = $state }
}
$apiPid = Az-Json @('identity', 'show', '-g', $RgIds, '-n', $ApiIdentity, '--query', 'principalId')
$apiHave = @(Grants $apiPid)
if ($apiHave.Count -ne 1) { throw "HOLD: expected exactly one '$Role' grant for $ApiIdentity, found $($apiHave.Count). Nothing changed." }
$old = [string]$apiHave[0].condition
if (-not $old.StartsWith($Prefix) -or -not $old.EndsWith('))')) { throw "HOLD: the API condition is not in the expected form. Nothing changed." }
$apiState = 'update'
if ($old.ToLower().Contains("'$($ApiRepo.ToLower())'")) { $apiState = 'exists'; $newCond = $old }
else {
    $inner = $old.Substring($Prefix.Length, $old.Length - $Prefix.Length - 1)      # "( ... )": the repository list
    if (-not ($inner.StartsWith('(') -and $inner.EndsWith(')'))) { throw "HOLD: the API repository list is not parenthesized. Nothing changed." }
    $newCond = "$Prefix(" + $inner + ' OR ' + (Repo-Clause $ApiRepo) + '))'
}
$oldRepos = ([regex]::Matches($old, "StringEqualsIgnoreCase '([^']+)'") | ForEach-Object { $_.Groups[1].Value })
$newRepos = ([regex]::Matches($newCond, "StringEqualsIgnoreCase '([^']+)'") | ForEach-Object { $_.Groups[1].Value })
Write-Host ("{0,-28} {1,-7} -> + {2}  (repositories {3} -> {4})" -f $ApiIdentity, $apiState, $ApiRepo, @($oldRepos).Count, @($newRepos).Count)
$removed = @($oldRepos | Where-Object { $newRepos -notcontains $_ })
if ($removed.Count -gt 0) { throw "HOLD: the update would remove a repository ($($removed -join ', ')). Nothing changed." }
if (-not $Apply) { Write-Host "`nDRY RUN: nothing was changed. Re-run with -Apply after approval."; return }

# ---- apply -----------------------------------------------------------------------------------------
$made = [ordered]@{}
foreach ($name in $plan.Keys) {
    $p = $plan[$name]
    if ($p.state -eq 'create') {
        $g = Put-Assignment ([guid]::NewGuid().ToString()) $p.principalId $p.condition
        Write-Host "granted $name -> $($p.repo) ($g)"
        $made[$name] = $g
    }
}
if ($apiState -eq 'update') {
    if ($apiHave[0].roleDefinitionId -ne $RoleDefId) { throw "HOLD: the API grant's role definition differs. Nothing more changed." }
    Put-Assignment $apiHave[0].name $apiPid $newCond | Out-Null                    # same assignment, condition replaced
    Write-Host "updated ${ApiIdentity}: + ${ApiRepo}"
}

# ---- read-back and receipt -------------------------------------------------------------------------
$rb = [ordered]@{ kind = 'r184-p6a-registry-pull'; utc = (Get-Date).ToUniversalTime().ToString('o'); registry = $RegId; role = $Role }
$rb.identities = [ordered]@{}
foreach ($name in $plan.Keys) {
    $g = @(Grants $plan[$name].principalId)
    $ok = ($g.Count -eq 1 -and $g[0].condition -eq $plan[$name].condition)
    $rb.identities[$name] = [ordered]@{ principalId = $plan[$name].principalId; repo = $plan[$name].repo; assignment = $(if ($g.Count) { $g[0].name }); ok = $ok }
    Write-Host ("readback {0,-28} ok={1}" -f $name, $ok)
}
$ag = @(Grants $apiPid)
$apiOk = ($ag.Count -eq 1 -and $ag[0].condition -eq $newCond)
$rb.api = [ordered]@{ identity = $ApiIdentity; assignment = $apiHave[0].name; added = $ApiRepo; ok = $apiOk
                      oldCondition = $old; newCondition = $newCond }
Write-Host ("readback {0,-28} ok={1}" -f $ApiIdentity, $apiOk)
$rb.rollback = @("az role assignment delete --ids <each new assignment id>",
                 "restore the API condition: PUT the same assignment with oldCondition from this receipt")
$stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$path = Join-Path (Get-Location) "r184-p6a-receipt-$stamp.json"
$rb | ConvertTo-Json -Depth 8 | Set-Content -Path $path -Encoding utf8NoBOM
$hash = (Get-FileHash -Algorithm SHA256 -Path $path).Hash.ToLower()
"$hash  $(Split-Path $path -Leaf)" | Set-Content -Path "$path.sha256" -Encoding ascii
$all = $apiOk -and -not (@($rb.identities.Values | Where-Object { -not $_.ok }).Count)
Write-Host "Receipt: $path"
Write-Host "SHA-256: $hash"
if ($all) { Write-Host 'RESULT: PASS - pull access granted, one image path per identity; API path added.' } else { Write-Host 'RESULT: CHECK - a read-back did not match. Send me this output.' }
