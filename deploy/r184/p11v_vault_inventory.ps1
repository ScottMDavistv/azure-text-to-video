<#
R184 P11v - READ-ONLY inventory of the production Key Vault and who uses it. Changes nothing. Never reads a secret value.
Why (12-23): the team read keys were added on Dec 19 as new versions of fal-billing-read / fal-requests-read, which also hold
Scott's personal keys as older versions. Before separating them (P11k) we need the facts:
  1. vault network/RBAC state;
  2. every secret's CURRENT version id, created/updated, expiry, enabled (management plane; values are never returned);
  3. every role assignment at the vault, each secret, and every scope above the vault (who can read what), with names;
  4. every Container App and Container Apps job in the subscription that names a vault, a secret version or a secret name in
     its settings: app/job name, setting NAME and VALUE (version ids and names only; the script refuses to print any setting
     whose name looks like a key and never prints secretRef values).
(Older versions are not listed: listing versions needs the data plane, which stays private. P11k lists them inside its window.)
Rev 6 (run 3 HOLD): each app's identities come from the resource list; an app whose definition cannot be read is
listed (exception type only) and gives RESULT: CHECK instead of stopping the run.
Rev 5 (run 2 HOLD): a container with no env no longer stops the run; Key Vault secret references in each app's
secret list are shown (vault/secret@version via identity); service principals show their display name.
Rev 4 (run 1 HOLD): ARM reads (secret list pages, app definitions) via Invoke-RestMethod with an Azure management token;
'az rest' through az.cmd broke on the '&' in the secret list's nextLink.
Rev 3 (review): role and resource lists via a strict JSON-array reader (blank/null/malformed -> HOLD); inherited ancestor
assignments (root, management groups) kept and shown; fixed error labels for parse failures.
Rev 2 (review): values withheld unless they match their metadata format; error bodies never printed; secret list pages
followed; every role assignment at the relevant scopes kept (custom roles too, scopes compared case-insensitively); any
unreadable or incomplete read ends as HOLD.
Writes r184-p11v-inventory-<utc>.json (+ .sha256) and a log. Run:  pwsh -ExecutionPolicy Bypass -File .\p11v_vault_inventory.ps1
#>
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rg = 'rg-video-render-prod-foundation'; $Vault = 'kv-vr-prod-41fbffdc'
$VaultId = "/subscriptions/$SubId/resourceGroups/$Rg/providers/Microsoft.KeyVault/vaults/$Vault"
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p11v-log-$Stamp.txt"
$InvPath = Join-Path (Get-Location) "r184-p11v-inventory-$Stamp.json"
function Say($m) { $line = "[{0:u}] {1}" -f (Get-Date).ToUniversalTime(), $m; Write-Host $line; Add-Content -LiteralPath $Log -Value $line -Encoding utf8 }
function Az-Json([string[]]$A) {
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --output json --only-show-errors 2>$errFile; $code = $LASTEXITCODE
          $err = Get-Content -Raw -Path $errFile -ErrorAction SilentlyContinue }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { throw "az $($A[0..([Math]::Min(2,$A.Count-1))] -join ' ') failed (exit $code; error text not printed)" }
    $t = ($out | Out-String).Trim(); if (-not $t) { return $null }
    try { return ($t | ConvertFrom-Json) } catch { throw 'output could not be parsed' }      # fixed label, no raw text
}
function AzArray([string[]]$A) {
    # review H2 (as in P11d rev 7): only a genuine JSON array is accepted ("[]" valid); blank, null, malformed -> HOLD
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --output json --only-show-errors 2>$errFile; $code = $LASTEXITCODE }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { throw "az $($A[0..([Math]::Min(2,$A.Count-1))] -join ' ') failed (exit $code; error text not printed)" }
    $t = ($out | Out-String).Trim()
    if (-not $t.StartsWith('[')) { throw "az $($A[0..([Math]::Min(2,$A.Count-1))] -join ' ') did not return a JSON array" }
    try { $arr = ConvertFrom-Json -InputObject $t -NoEnumerate } catch { throw 'list output could not be parsed' }
    if ($arr -isnot [System.Array]) { throw 'list output is not an array' }
    return ,$arr
}
function ArmGet([string]$u) {
    # rev 4: ARM pages are read with Invoke-RestMethod, not 'az rest'. On Windows az is az.cmd, and the '&' in an
    # ARM nextLink ($skiptoken) breaks cmd argument parsing (run 1 stopped on the secret list's second page).
    if (-not $u.StartsWith('https://management.azure.com/')) { throw 'unexpected ARM URL' }
    if (-not $script:ArmTok) {
        $tk = & az account get-access-token --subscription $SubId --resource 'https://management.azure.com/' --query accessToken -o tsv --only-show-errors 2>$null
        if ($LASTEXITCODE -ne 0 -or -not $tk) { throw 'could not get a management token' }
        $script:ArmTok = ([string]$tk).Trim()      # an Azure sign-in token for this run only; never printed or logged
    }
    try { return (Invoke-RestMethod -Method Get -Uri $u -Headers @{ Authorization = "Bearer $($script:ArmTok)" } -ErrorAction Stop) }
    catch { $sc = 'none'; try { $sc = [string][int]$_.Exception.Response.StatusCode } catch { }
            throw "management API read failed (HTTP $sc; error text not printed)" }
}
function Iso($unix) { if ($null -eq $unix) { return $null }; return [DateTimeOffset]::FromUnixTimeSeconds([long]$unix).UtcDateTime.ToString('o') }
function SafeValue($name, $value) {
    # review H1: a whitelisted NAME is not enough; the VALUE must match its expected metadata format, else it is withheld
    $v = [string]$value
    $ok = switch -Regex ($name) {
        'SECRET_VERSION$' { $v -match '^[0-9a-f]{32}$' }
        'SECRET_NAME$'    { $v -match '^[a-z][a-z0-9-]{0,62}[a-z0-9]$' }
        'VAULT_NAME$'     { $v -match '^[a-z][a-z0-9-]{1,22}[a-z0-9]$' }
        'CLIENT_ID$'      { $v -match '^[0-9a-f]{8}-([0-9a-f]{4}-){3}[0-9a-f]{12}$' }
        '^LEDGER_LANE$'   { $v -match '^[a-z-]{1,32}$' }
        '^LEDGER_ACCOUNT_FP$' { $v -match '^fal-[0-9a-f]{24}$' }
        default { $false } }
    if ($ok) { return $v }; return '(unexpected format - withheld)'
}
function Norm($scope) { return ([string]$scope).TrimEnd('/').ToLowerInvariant() }
$script:ArmTok = $null
$SafeName = '^(STUDIO_FAL_[A-Z_]*(SECRET_VERSION|SECRET_NAME|VAULT_NAME|CLIENT_ID)|AZURE_CLIENT_ID|LEDGER_LANE|LEDGER_ACCOUNT_FP)$'
$KeyLike = 'KEY|TOKEN|PASSWORD|CONNECTION'

try {
Say "== P11v vault inventory (read-only). Log: $Log =="
if ((az account show --subscription $SubId --query id -o tsv) -ne $SubId) { throw 'cannot read the Video Render subscription' }
$inv = [ordered]@{ step = 'p11v-vault-inventory'; utc = $Stamp; readOnly = $true }

$v = Az-Json @('keyvault', 'show', '-n', $Vault, '-g', $Rg, '--subscription', $SubId, '--query',
    '{public:properties.publicNetworkAccess,default:properties.networkAcls.defaultAction,ips:properties.networkAcls.ipRules[].value,rbac:properties.enableRbacAuthorization,softDelete:properties.enableSoftDelete,purgeProtection:properties.enablePurgeProtection}')
$inv.vault = $v
Say "vault: public=$($v.public) default=$($v.default) ipRules=$(@($v.ips | Where-Object { $_ }).Count) rbac=$($v.rbac) softDelete=$($v.softDelete) purgeProtection=$($v.purgeProtection)"

$all = @(); $url = "https://management.azure.com$VaultId/secrets?api-version=2023-07-01"; $pages = 0
while ($url) {
    $page = ArmGet $url
    if ($null -eq $page -or -not $page.PSObject.Properties['value'] -or $page.value -isnot [System.Array]) { throw 'secret list page unreadable' }
    $all += @($page.value)
    $url = $(if ($page.PSObject.Properties['nextLink'] -and $page.nextLink) { [string]$page.nextLink } else { $null })
    if (++$pages -gt 50) { throw 'secret list did not end' }
}
$list = @()
foreach ($s in $all) {
    $attr = $s.properties.attributes
    $ver = ([string]$s.properties.secretUriWithVersion -split '/')[-1]
    $row = [ordered]@{ name = $s.name; currentVersion = $ver; enabled = $attr.enabled; created = (Iso $attr.created); updated = (Iso $attr.updated)
                       expires = (Iso $(if ($attr.PSObject.Properties['exp']) { $attr.exp } else { $null })) }
    $list += $row
    Say "secret $($row.name): current $ver enabled=$($row.enabled) created $($row.created) updated $($row.updated) expires $($row.expires)"
}
$inv.secrets = $list

$scopes = @("/subscriptions/$SubId", "/subscriptions/$SubId/resourceGroups/$Rg", $VaultId) + @($list | ForEach-Object { "$VaultId/secrets/$($_.name)" })
$assign = @()
$vaultScope = Norm $VaultId
foreach ($sc in $scopes) {
    $r = AzArray @('role', 'assignment', 'list', '--scope', $sc, '--subscription', $SubId, '--include-inherited', '--query',
        '[].{scope:scope,role:roleDefinitionName,roleId:roleDefinitionId,principalId:principalId,principalType:principalType,principalName:principalName}')
    foreach ($x in $r) {
        if ($null -eq $x -or -not $x.PSObject.Properties['scope'] -or -not $x.scope) { throw 'malformed role assignment' }
        $n = Norm $x.scope
        # keep the scopes asked for, everything inside the vault, and every inherited ancestor (root, management groups)
        $keep = ($n -eq '' -or $n -eq '/' -or $n.StartsWith('/providers/microsoft.management/') -or $vaultScope.StartsWith("$n/") -or $n -eq $vaultScope -or $n.StartsWith("$vaultScope/"))
        if (-not $keep) { continue }
        if (@($assign | Where-Object { (Norm $_.scope) -eq $n -and $_.roleId -eq $x.roleId -and $_.principalId -eq $x.principalId }).Count) { continue }
        $dn = ''
        if ($x.principalType -eq 'ServicePrincipal' -and ([string]$x.principalId) -match '^[0-9a-f]{8}-([0-9a-f]{4}-){3}[0-9a-f]{12}$') {
            # rev 5: show which identity this is; a failed lookup only leaves the name blank (az ad takes no --subscription)
            $d = & az ad sp show --id $x.principalId --query displayName -o tsv --only-show-errors 2>$null
            if ($LASTEXITCODE -eq 0 -and $d -and ([string]$d).Trim() -match '^[A-Za-z0-9._ -]{1,120}$') { $dn = " [$(([string]$d).Trim())]" } else { $dn = ' [name not found]' }
        }
        $x | Add-Member -NotePropertyName displayName -NotePropertyValue $dn.Trim(' []') -Force
        $assign += $x
        Say "role $($x.role) @ $(($n -replace [regex]::Escape($vaultScope), '<vault>')) -> $($x.principalType) $($x.principalName)$dn ($($x.principalId))"
    }
}
$inv.roleAssignments = $assign

$users = @(); $unreadable = @()
foreach ($type in @('Microsoft.App/containerApps', 'Microsoft.App/jobs')) {
    foreach ($ri in (AzArray @('resource', 'list', '--subscription', $SubId, '--resource-type', $type, '--query', '[].{id:id,uai:identity.userAssignedIdentities}'))) {
        if ($null -eq $ri -or -not $ri.PSObject.Properties['id'] -or $ri.id -isnot [string] -or -not $ri.id) { throw 'malformed resource id' }
        $res = $ri.id
        $hits = [ordered]@{}
        # rev 6: the identities each app runs as come from the list itself, so they are known even if its definition cannot be read
        $idNames = @()
        if ($ri.PSObject.Properties['uai'] -and $ri.uai) { $idNames = @($ri.uai.PSObject.Properties.Name | ForEach-Object { ([string]$_ -split '/')[-1] } | Where-Object { $_ -match '^[A-Za-z0-9_-]{1,128}$' }) }
        if ($idNames.Count) { $hits['identities'] = ($idNames -join ', ') }
        # rev 6: one app whose definition cannot be read no longer stops the run; it is listed and the result is CHECK
        try { $obj = ArmGet "https://management.azure.com$res`?api-version=2024-03-01" }
        catch { $unreadable += $res; Say "$type $(($res -split '/')[-1]) (rg $(($res -split '/')[4])): definition could not be read ($($_.Exception.GetType().Name)); identities: $(if ($idNames.Count) { $idNames -join ', ' } else { 'none' })"; continue }
        $props = $(if ($obj -and $obj.PSObject.Properties['properties']) { $obj.properties } else { $null })
        if ($null -eq $props) { $unreadable += $res; Say "$type $(($res -split '/')[-1]): definition has no properties"; continue }
        # rev 5: Key Vault references in the app's secret list (name, secret and version only; a URL holds no value)
        $cfg = $(if ($props.PSObject.Properties['configuration']) { $props.configuration } else { $null })
        if ($cfg -and $cfg.PSObject.Properties['secrets']) {
            foreach ($sr in @($cfg.secrets | Where-Object { $_ })) {
                if ($sr.PSObject.Properties['keyVaultUrl'] -and $sr.keyVaultUrl) {
                    $m = [regex]::Match([string]$sr.keyVaultUrl, '^https://([a-z0-9-]+)\.vault\.azure\.net/secrets/([A-Za-z0-9-]+)(?:/([0-9a-f]{32}))?/?$')
                    $ref = $(if ($m.Success) { "$($m.Groups[1].Value)/$($m.Groups[2].Value)@$(if ($m.Groups[3].Success) { $m.Groups[3].Value } else { 'latest' })" } else { '(unexpected format - withheld)' })
                    $idn = $(if ($sr.PSObject.Properties['identity'] -and ([string]$sr.identity) -match '/userAssignedIdentities/([A-Za-z0-9_-]+)$') { $Matches[1] } elseif ($sr.PSObject.Properties['identity'] -and $sr.identity -eq 'system') { 'system' } else { '?' })
                    $hits["secretref/$($sr.name)"] = "$ref via $idn"
                }
            }
        }
        $tpl = $(if ($props.PSObject.Properties['template']) { $props.template } else { $null })
        $ctrs = $(if ($tpl -and $tpl.PSObject.Properties['containers']) { @($tpl.containers | Where-Object { $_ }) } else { @() })
        foreach ($c in $ctrs) {
            $envs = $(if ($c.PSObject.Properties['env']) { @($c.env | Where-Object { $_ }) } else { @() })   # rev 5: a container may have no env
            foreach ($e in $envs) {
                if ($e.name -match $SafeName -and $e.name -notmatch $KeyLike -and $e.PSObject.Properties['value']) { $hits["$($c.name)/$($e.name)"] = (SafeValue $e.name $e.value) }
                elseif ($e.name -match 'SECRET|VAULT' -and $e.name -notmatch $KeyLike) { $hits["$($c.name)/$($e.name)"] = '(not printed)' }
            }
        }
        if ($hits.Count) {
            $users += [ordered]@{ resource = $res; kind = $type; settings = $hits }
            Say "$type $(($res -split '/')[-1]) (rg $(($res -split '/')[4])):"
            foreach ($k in $hits.Keys) { Say "    $k = $($hits[$k])" }
        }
    }
}
$inv.vaultUsers = $users; $inv.unreadableApps = $unreadable
$inv | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $InvPath -Encoding utf8NoBOM
$h = (Get-FileHash -LiteralPath $InvPath -Algorithm SHA256).Hash.ToLower()
"$h  $(Split-Path $InvPath -Leaf)" | Set-Content -LiteralPath "$InvPath.sha256" -Encoding ascii
Say "inventory $(Split-Path $InvPath -Leaf) sha256=$h"
if ($unreadable.Count) { Say "RESULT: CHECK - $($unreadable.Count) app definition(s) could not be read; everything else is complete (nothing was changed). Tell Claude 'done'."; exit 1 }
Say "RESULT: DONE (nothing was changed). Tell Claude 'done'."
} catch { Say "ERROR: $($_.Exception.Message)"; Say "RESULT: HOLD - the inventory is incomplete (nothing was changed). Tell Claude 'done'."; exit 2 }
