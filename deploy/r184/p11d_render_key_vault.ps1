<#
R184 P11d - RENDER KEY into the vault, lane-only read grant, version pin. KEEPS THE PAUSE (it touches a key).

Run it only after the baseline is set (done 12-22 18:43 MT) and while both ledger stops are latched. Creating the key and
storing it does NOT let anything render: dispatch stays stopped until activation, re-verification and Resume, each separately
confirmed by Scott in Studio.

BEFORE running (Scott, in the Fal dashboard, team dev-render) - create ONE new API key:
  - type Custom; permission ONLY models:requests:submit;
  - allowed model ONLY wan/v2.6/text-to-video;
  - IP allowlist ONLY 168.62.61.140;
  - expiry 30 days or less;
  - copy the key (shown once). Note its key ID (the part before ':'); Studio asks for the ID later, never the secret.

PHASE 1 (read-only): subscription; vault private (public Disabled, no IP rules); secret fal-render's current version (or none);
  lane job job-r184-lane-long Manual, identity id-vr-prod-lane-long (client ce476182...), no render-key version yet, no
  execution running; the lane identity has NO Key Vault role anywhere on the vault yet; no other job has a render-key version.
PHASE 2 (after you type OPEN):
  1. grants YOU "Key Vault Secrets Officer" on the vault and opens it to THIS PC's public IP only (same as P4a);
  2. PAUSES: in the Azure portal (Key vaults > kv-vr-prod-41fbffdc > Objects > Secrets) create secret fal-render (or a new
     version of it), paste the key as the value, set an EXPIRATION DATE 30 days or less from today; then type DONE here.
  3. ALWAYS (whatever happens): removes every IP rule, sets the vault private again, removes your Officer role (lock window
     if the resource-group lock blocks it, lock restored), reads the vault back.
  4. only if the vault is closed: reads fal-render's metadata (never its value): the current version must be NEW (created
     after step 1), enabled, expiring in 31 days or less. Then grants the lane identity "Key Vault Secrets User" on THAT ONE
     SECRET only, and sets STUDIO_FAL_RENDER_SECRET_VERSION=<version> on job-r184-lane-long. Reads both back.
Receipt r184-p11d-receipt-<utc>.json (+ .sha256), log r184-p11d-log-<utc>.txt. No key value is ever read, printed or stored.
Rollback (if needed): delete the lane's Secrets User assignment on secret fal-render, remove the setting from the lane job,
and disable the secret version / revoke the key in Fal.

Run:  pwsh -ExecutionPolicy Bypass -File .\p11d_render_key_vault.ps1            (phase 1, then asks you to type OPEN)
      pwsh -ExecutionPolicy Bypass -File .\p11d_render_key_vault.ps1 -CheckOnly (phase 1 only)
#>
param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rg = 'rg-video-render-prod-foundation'; $Rt = 'rg-textvideo-r4-window'
$Vault = 'kv-vr-prod-41fbffdc'
$VaultId = "/subscriptions/$SubId/resourceGroups/$Rg/providers/Microsoft.KeyVault/vaults/$Vault"
$Secret = 'fal-render'; $SecretScope = "$VaultId/secrets/$Secret"
$Lane = 'job-r184-lane-long'; $LaneClient = 'ce476182-84be-499c-a3a5-2666fd02a3f6'
$LaneIdentity = "/subscriptions/$SubId/resourcegroups/$Rt/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-vr-prod-lane-long"
$OtherJobs = @('job-r184-collector', 'job-r184-settlement', 'job-r184-adopter')
$Setting = 'STUDIO_FAL_RENDER_SECRET_VERSION'; $MaxDays = 31; $ArmApi = '2024-03-01'
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p11d-log-$Stamp.txt"
function Say($m) { $line = "[{0:u}] {1}" -f (Get-Date).ToUniversalTime(), $m; Write-Host $line; Add-Content -LiteralPath $Log -Value $line -Encoding utf8 }
function Stop-Here($m) { Say "STOP: $m"; Say "RESULT: STOPPED (nothing was changed). Tell Claude 'done'."; exit 2 }
function Az-Json([string[]]$A, [switch]$AllowFail) {
    if ($A[0] -ne 'rest' -and $A -notcontains '--subscription') { $A = @($A + @('--subscription', $SubId)) }
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --output json --only-show-errors 2>$errFile; $code = $LASTEXITCODE
          $err = Get-Content -Raw -Path $errFile -ErrorAction SilentlyContinue }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { if ($AllowFail) { return [pscustomobject]@{ failed = $true; error = "$err" } }
                       throw "az $($A[0..([Math]::Min(3,$A.Count-1))] -join ' ') failed: $err" }
    $t = ($out | Out-String).Trim(); if (-not $t) { return $null }; return ($t | ConvertFrom-Json)
}
function Failed($r) { return ($null -ne $r -and $r.PSObject.Properties.Name -contains 'failed') }
function VaultState { return (Az-Json @('keyvault', 'show', '-n', $Vault, '-g', $Rg, '--query',
    '{public:properties.publicNetworkAccess,default:properties.networkAcls.defaultAction,bypass:properties.networkAcls.bypass,ips:properties.networkAcls.ipRules[].value}')) }
function SecretMeta {
    # Management plane: works while the vault is private and never returns a value.
    $v = Az-Json @('rest', '--method', 'get', '--url', "https://management.azure.com$SecretScope`?api-version=2023-07-01", '--query',
        '{uri:properties.secretUriWithVersion,enabled:properties.attributes.enabled,created:properties.attributes.created,expires:properties.attributes.exp}') -AllowFail
    if (Failed $v) {
        if ([string]$v.error -match 'NotFound|SecretNotFound|was not found') { return $null }
        throw "could not read $Secret metadata: $(([string]$v.error).Trim().Split("`n")[0])"
    }
    return $v
}
function EnvVal($envList, $n) { $e = @($envList | Where-Object { $_ -and $_.name -eq $n }); if ($e.Count -eq 1 -and $e[0].PSObject.Properties['value']) { return [string]$e[0].value }; return $null }
function JobGet($name) { return (Az-Json @('rest', '--method', 'get', '--url', "https://management.azure.com/subscriptions/$SubId/resourceGroups/$Rt/providers/Microsoft.App/jobs/${name}?api-version=$ArmApi")) }
function LaneVaultRoles {
    # Every role assignment of the lane principal at the vault or below it (vault, secrets).
    $all = @(Az-Json @('role', 'assignment', 'list', '--assignee', $script:LanePrincipal, '--all', '--query',
        '[].{id:id,scope:scope,role:roleDefinitionName}') | Where-Object { $_ })
    return @($all | Where-Object { ([string]$_.scope).ToLowerInvariant().StartsWith($VaultId.ToLowerInvariant()) })
}

$receipt = [ordered]@{ step = 'p11d-render-key-vault'; utc = $Stamp; secret = $Secret; lane = $Lane }
$opened = $false; $closed = $false; $officerRemoved = $false; $lockLog = $null; $errorText = $null; $newMeta = $null

# ------------------------------------------------------------------ phase 1 (read-only)
Say "== P11d PHASE 1 (read-only). Log: $Log =="
if ((az account show --subscription $SubId --query id -o tsv) -ne $SubId) { Stop-Here 'cannot read the Video Render subscription' }
$me = Az-Json @('ad', 'signed-in-user', 'show', '--query', '{id:id,upn:userPrincipalName}')
$s0 = VaultState
$closed0 = ($s0.public -eq 'Disabled' -and @($s0.ips | Where-Object { $_ }).Count -eq 0)
Say "vault: public=$($s0.public) default=$($s0.default) bypass=$($s0.bypass) ipRules=$(@($s0.ips | Where-Object { $_ }).Count)"
if (-not $closed0) { Stop-Here 'the vault is not private with no IP rules' }
$m0 = SecretMeta
$v0 = $(if ($m0) { ([string]$m0.uri -split '/')[-1] } else { $null })
Say "secret ${Secret}: $(if ($m0) { "current version $v0 enabled=$($m0.enabled)" } else { 'does not exist yet' })"
$lj = JobGet $Lane
$lc = @($lj.properties.template.containers)
$ids = @($lj.identity.userAssignedIdentities.PSObject.Properties.Name)
if ($ids.Count -ne 1 -or $ids[0] -ne $LaneIdentity) { Stop-Here "lane identity is not exactly id-vr-prod-lane-long ($($ids -join ','))" }
$script:LanePrincipal = [string]$lj.identity.userAssignedIdentities.($ids[0]).principalId
$laneClientNow = [string]$lj.identity.userAssignedIdentities.($ids[0]).clientId
$okLane = ($lj.properties.configuration.triggerType -eq 'Manual' -and $lc.Count -eq 1 -and $laneClientNow -eq $LaneClient `
           -and (EnvVal $lc[0].env 'AZURE_CLIENT_ID') -eq $LaneClient -and (EnvVal $lc[0].env 'STUDIO_FAL_RENDER_CLIENT_ID') -eq $LaneClient `
           -and (EnvVal $lc[0].env 'STUDIO_FAL_VAULT_NAME') -eq $Vault -and -not (EnvVal $lc[0].env $Setting) `
           -and -not (@($lc[0].env | Where-Object { $_ -and $_.name -eq $Setting }).Count))
Say "$Lane trigger=$($lj.properties.configuration.triggerType) client=$laneClientNow principal=$($script:LanePrincipal) render version set=$([bool](EnvVal $lc[0].env $Setting)) ok=$okLane"
if (-not $okLane) { Stop-Here 'the lane job is not Manual on its own identity without a render-key version' }
$snapLane = ($lj.properties | ConvertTo-Json -Depth 40 -Compress)
$running = @(Az-Json @('containerapp', 'job', 'execution', 'list', '-g', $Rt, '-n', $Lane, '--query', "[?properties.status=='Running'].name") | Where-Object { $_ })
if ($running.Count -ne 0) { Stop-Here 'a lane execution is running' }
$r0 = LaneVaultRoles
Say "lane Key Vault roles now: $($r0.Count)"
if ($r0.Count -ne 0) { Stop-Here 'the lane identity already has a Key Vault role' }
foreach ($jn in $OtherJobs) {
    $oj = JobGet $jn
    if (EnvVal $oj.properties.template.containers[0].env $Setting) { Stop-Here "$jn has a render-key version" }
}
Say 'other jobs: no render-key version'
$receipt.before = [ordered]@{ vault = $s0; secretVersion = $v0; lanePrincipal = $script:LanePrincipal; laneRoles = $r0 }
if ($CheckOnly) { Say 'PHASE 1 PASS (check only). Nothing changed.'; exit 0 }

Say 'PHASE 1 PASS.'
Say 'Have the render key ready (Custom, models:requests:submit only, wan/v2.6/text-to-video only, IP 168.62.61.140 only, <= 30 days).'
$answer = Read-Host 'Type OPEN to open the vault window for this PC (anything else stops, nothing changed)'
Add-Content -LiteralPath $Log -Value "operator answered: $answer" -Encoding utf8
if ($answer -cne 'OPEN') { Stop-Here 'not opened' }

# ------------------------------------------------------------------ phase 2
$openedAt = (Get-Date).ToUniversalTime()
try {
    $ip = (Invoke-RestMethod -Uri 'https://api.ipify.org' -TimeoutSec 15).Trim()
    if ($ip -notmatch '^\d{1,3}(\.\d{1,3}){3}$') { throw "could not read this PC's public IPv4 (got '$ip')" }
    # re-read right before opening: nothing changed since phase 1
    if (((JobGet $Lane).properties | ConvertTo-Json -Depth 40 -Compress) -cne $snapLane) { throw 'the lane job changed since phase 1' }
    $ra = Az-Json @('role', 'assignment', 'create', '--assignee-object-id', $me.id, '--assignee-principal-type', 'User',
                    '--role', 'Key Vault Secrets Officer', '--scope', $VaultId, '--query', 'name')
    $opened = $true
    Az-Json @('keyvault', 'update', '-n', $Vault, '-g', $Rg, '--public-network-access', 'Enabled', '--default-action', 'Deny', '--bypass', 'None') | Out-Null
    Az-Json @('keyvault', 'network-rule', 'add', '-n', $Vault, '-g', $Rg, '--ip-address', "$ip/32") | Out-Null
    Say "window OPEN for $ip/32 (Officer role for $($me.upn)); role changes can take 1-5 minutes"
    Say "NOW, in the Azure portal: Key vaults > $Vault > Objects > Secrets > $(if ($m0) { "$Secret > + New Version" } else { '+ Generate/Import, name ' + $Secret })"
    Say "  paste the render key as the Secret value; tick 'Set expiration date' and pick a date 30 days or less from today; Create."
    $done = Read-Host 'Type DONE when the secret is saved (anything else closes the window without pinning)'
    Add-Content -LiteralPath $Log -Value "operator answered: $done" -Encoding utf8
    if ($done -cne 'DONE') { throw 'operator did not confirm the secret was saved' }
} catch {
    $errorText = $_.Exception.Message
    Say "ERROR: $errorText"
} finally {
    if ($opened) {
        # ALWAYS close: IP rules, private, Officer role
        $ips = @(Az-Json @('keyvault', 'show', '-n', $Vault, '-g', $Rg, '--query', 'properties.networkAcls.ipRules[].value'))
        foreach ($x in $ips) { if ($x) { Az-Json @('keyvault', 'network-rule', 'remove', '-n', $Vault, '-g', $Rg, '--ip-address', $x) | Out-Null } }
        Az-Json @('keyvault', 'update', '-n', $Vault, '-g', $Rg, '--public-network-access', 'Disabled', '--default-action', 'Deny', '--bypass', 'None') | Out-Null
        Say 'vault closed'
        $officer = @(Az-Json @('role', 'assignment', 'list', '--scope', $VaultId, '--assignee', $me.id, '--role', 'Key Vault Secrets Officer', '--query', '[].id') | Where-Object { $_ })
        foreach ($oid in $officer) {
            $del = Az-Json @('role', 'assignment', 'delete', '--ids', $oid) -AllowFail
            if (-not (Failed $del)) { $officerRemoved = $true; Say 'Officer role removed'; continue }
            $locks = @(Az-Json @('lock', 'list', '-g', $Rg, '--query', '[].{name:name,level:level,notes:notes}') | Where-Object { $_ })
            if ($locks.Count -ne 1) { Say "WARNING: Officer removal failed and the lock situation is unexpected ($($locks.Count) locks). Vault is CLOSED; Officer role still present."; continue }
            $lk = $locks[0]
            Az-Json @('lock', 'delete', '-g', $Rg, '-n', $lk.name) | Out-Null
            try { Az-Json @('role', 'assignment', 'delete', '--ids', $oid) | Out-Null; $officerRemoved = $true }
            finally {
                $a = @('lock', 'create', '-g', $Rg, '-n', $lk.name, '--lock-type', $lk.level)
                if ($lk.notes) { $a += @('--notes', $lk.notes) }
                Az-Json $a | Out-Null
            }
            $lockLog = [ordered]@{ lock = $lk; restored = (Az-Json @('lock', 'list', '-g', $Rg, '--query', '[].{name:name,level:level,notes:notes}')) }
            Say "Officer role removed in a lock window; lock '$($lk.name)' restored"
        }
        if ($officer.Count -eq 0) { $officerRemoved = $true; Say 'no Officer assignment found (already removed)' }
    } else { $officerRemoved = $true }
}
$s1 = VaultState
$closed = ($s1.public -eq 'Disabled' -and @($s1.ips | Where-Object { $_ }).Count -eq 0)
Say "vault: public=$($s1.public) default=$($s1.default) ipRules=$(@($s1.ips | Where-Object { $_ }).Count); Officer removed=$officerRemoved"
$receipt.vault = $s1; $receipt.officerRemoved = $officerRemoved; $receipt.lockWindow = $lockLog

# ------------------------------------------------------------------ grant + pin (only on a closed vault and a new version)
$pinned = $false; $granted = $null
if ($closed -and $officerRemoved -and -not $errorText) {
    try {
        $m1 = SecretMeta
        if (-not $m1) { throw "secret $Secret was not created" }
        $ver = ([string]$m1.uri -split '/')[-1]
        $created = [DateTimeOffset]::FromUnixTimeSeconds([long]$m1.created).UtcDateTime
        $expires = $(if ($m1.expires) { [DateTimeOffset]::FromUnixTimeSeconds([long]$m1.expires).UtcDateTime } else { $null })
        Say "$Secret : current version $ver enabled=$($m1.enabled) created $($created.ToString('o')) expires $(if ($expires) { $expires.ToString('o') } else { 'NONE' })"
        if ($ver -notmatch '^[0-9a-f]{32}$' -or $ver -eq $v0) { throw 'no new version was saved' }
        if ($m1.enabled -ne $true -or $created -lt $openedAt.AddMinutes(-1)) { throw 'the current version is not a new enabled version created in this window' }
        if (-not $expires -or $expires -gt (Get-Date).ToUniversalTime().AddDays($MaxDays) -or $expires -le (Get-Date).ToUniversalTime()) {
            throw "the version has no expiry or it is more than $MaxDays days away" }
        $newMeta = [ordered]@{ version = $ver; created = $created.ToString('o'); expires = $expires.ToString('o') }
        # re-read the lane before changing it
        $lj2 = JobGet $Lane
        if (($lj2.properties | ConvertTo-Json -Depth 40 -Compress) -cne $snapLane) { throw 'the lane job changed since phase 1' }
        if ((LaneVaultRoles).Count -ne 0) { throw 'the lane identity gained a Key Vault role since phase 1' }
        $receipt.rollback = @("az role assignment delete --assignee $($script:LanePrincipal) --role 'Key Vault Secrets User' --scope $SecretScope",
                              "az containerapp job update -g $Rt -n $Lane --remove-env-vars $Setting",
                              "disable version $ver of $Secret in the portal and revoke the key in Fal")
        $g = Az-Json @('role', 'assignment', 'create', '--assignee-object-id', $script:LanePrincipal, '--assignee-principal-type', 'ServicePrincipal',
                       '--role', 'Key Vault Secrets User', '--scope', $SecretScope, '--query', 'name')
        Say "granted Key Vault Secrets User on secret $Secret (only) to the lane identity"
        Az-Json @('containerapp', 'job', 'update', '-g', $Rt, '-n', $Lane, '--set-env-vars', "$Setting=$ver", '--query', 'id') | Out-Null
        $lj3 = JobGet $Lane
        $roles = LaneVaultRoles
        $rolesOk = ($roles.Count -eq 1 -and $roles[0].role -eq 'Key Vault Secrets User' -and $roles[0].scope -ieq $SecretScope)
        $pinOk = ((EnvVal $lj3.properties.template.containers[0].env $Setting) -eq $ver -and $lj3.properties.configuration.triggerType -eq 'Manual')
        $granted = [ordered]@{ roles = $roles; rolesOk = $rolesOk; pinOk = $pinOk }
        Say "lane roles on the vault: $($roles.Count) (exactly Secrets User on $Secret = $rolesOk); lane $Setting=$ver, still Manual = $pinOk"
        $pinned = ($rolesOk -and $pinOk)
    } catch {
        $errorText = $_.Exception.Message
        Say "ERROR: $errorText"
    }
} elseif (-not $errorText) { Say 'grant and pin NOT done (vault not confirmed closed)' }
else { Say 'grant and pin NOT done' }

$receipt.newVersion = $newMeta; $receipt.grant = $granted; $receipt.error = $errorText
$receipt.result = $(if ($closed -and $officerRemoved -and $pinned -and -not $errorText) { 'PASS' } else { 'CHECK' })
$rp = Join-Path (Get-Location) "r184-p11d-receipt-$Stamp.json"
$receipt | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $rp -Encoding utf8NoBOM
$rs = (Get-FileHash -LiteralPath $rp -Algorithm SHA256).Hash.ToLower()
"$rs  $(Split-Path $rp -Leaf)" | Set-Content -LiteralPath "$rp.sha256" -Encoding ascii
Say "receipt $(Split-Path $rp -Leaf) sha256=$rs"
if (-not $closed) { Say 'RESULT: CHECK - VAULT NOT CLOSED. Tell Claude now.'; exit 1 }
Say "RESULT: $($receipt.result). Tell Claude 'done'."
