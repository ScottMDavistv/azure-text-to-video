<#
R184 deployment P8c - after Scott adds the two replacement Fal READ keys as new versions in the portal:
record their version IDs (metadata only, never values), close the vault, remove Scott's temporary
Officer role, and point the two jobs at the new versions. Draft 2026-12-19.

Why: P8 found the requests key lacked models:requests:read and the adopter key carried
auth:tokens:create. Scott created replacements (12-19 14:56 MT) and revoked the old keys.

Order (stops at the first problem; the close ALWAYS runs):
  1. while the window is open: list versions of fal-requests-read and fal-adopter-read (id, enabled,
     created, expires - no values). Exactly ONE enabled version of each must have been created in the
     last 3 hours; that is the new pin.
  2. ALWAYS: remove every IP rule, set public access Disabled / Deny / bypass None, remove Scott's
     "Key Vault Secrets Officer" assignment on the vault (lock window if the resource-group lock blocks
     it, restored with the same level and notes), read the vault back.
  3. only if step 1 found both versions and the vault is closed:
       job-r184-collector  STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_VERSION = <new requests version>
       job-r184-adopter    STUDIO_FAL_ADOPTER_SECRET_VERSION            = <new adopter version>
     and read both jobs back. The per-secret read grants are unchanged (they cover every version).
  4. receipt r184-p8c-receipt-<utc>.json (+ .sha256) and log r184-p8c-log-<utc>.txt.
Then re-run p8_gate.ps1 (read-only) to prove the new keys.

Run:  pwsh -ExecutionPolicy Bypass -File .\p8c_vault_close_and_pin.ps1
#>
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rg = 'rg-video-render-prod-foundation'; $Rt = 'rg-textvideo-r4-window'
$Vault = 'kv-vr-prod-41fbffdc'
$VaultId = "/subscriptions/$SubId/resourceGroups/$Rg/providers/Microsoft.KeyVault/vaults/$Vault"
$Pins = [ordered]@{
    'fal-requests-read' = @{ job = 'job-r184-collector'; setting = 'STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_VERSION'; old = '3fde559579374871859666a57933a84a' }
    'fal-adopter-read'  = @{ job = 'job-r184-adopter';   setting = 'STUDIO_FAL_ADOPTER_SECRET_VERSION';           old = 'b3519687e28e410bb34a822332d74350' }
}
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p8c-log-$Stamp.txt"
function Say($m) { $line = "[{0:u}] {1}" -f (Get-Date).ToUniversalTime(), $m; Write-Host $line; Add-Content -LiteralPath $Log -Value $line -Encoding utf8 }
function Az-Json([string[]]$A, [switch]$AllowFail) {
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

$found = [ordered]@{}; $errorText = $null; $lockLog = $null; $officerRemoved = $false
Say "== P8c start. Log: $Log =="
if ((az account show --query id -o tsv) -ne $SubId) { Say 'STOP: wrong subscription. Nothing changed.'; exit 2 }
$me = Az-Json @('ad', 'signed-in-user', 'show', '--query', '{id:id,upn:userPrincipalName}')
$cutoff = (Get-Date).ToUniversalTime().AddHours(-3)
try {
    # ---- 1. versions (metadata only)
    foreach ($name in $Pins.Keys) {
        # Management plane (works while the vault is private; never returns a value): the CURRENT version.
        $v = Az-Json @('rest', '--method', 'get', '--url', "https://management.azure.com$VaultId/secrets/${name}?api-version=2023-07-01", '--query',
            '{uri:properties.secretUriWithVersion,enabled:properties.attributes.enabled,created:properties.attributes.created,expires:properties.attributes.exp}') -AllowFail
        if (Failed $v) { throw "could not read $name metadata: $(([string]$v.error).Trim().Split("`n")[0])" }
        $created = [DateTimeOffset]::FromUnixTimeSeconds([long]$v.created).UtcDateTime
        $expires = if ($v.expires) { [DateTimeOffset]::FromUnixTimeSeconds([long]$v.expires).UtcDateTime.ToString('o') } else { $null }
        $ver = ([string]$v.uri -split '/')[-1]
        Say "$name : current version $ver enabled=$($v.enabled) created $($created.ToString('o')) expires $expires"
        if ($v.enabled -ne $true -or $created -le $cutoff) { throw "the current version of $name is not a new enabled version (created in the last 3 h)" }
        if ($ver -notmatch '^[0-9a-f]{32}$' -or $ver -eq $Pins[$name].old) { throw "unexpected version for $name" }
        $found[$name] = [ordered]@{ version = $ver; created = $created.ToString('o'); expires = $expires }
    }
} catch {
    $errorText = $_.Exception.Message
    Say "ERROR: $errorText"
} finally {
    # ---- 2. always close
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
}

$s1 = VaultState
$closed = ($s1.public -eq 'Disabled' -and @($s1.ips | Where-Object { $_ }).Count -eq 0)
Say "vault: public=$($s1.public) default=$($s1.default) ipRules=$(@($s1.ips | Where-Object { $_ }).Count); Officer removed=$officerRemoved"

# ---- 3. pins
$jobs = [ordered]@{}
if ($closed -and -not $errorText -and $found.Count -eq 2) {
    foreach ($name in $Pins.Keys) {
        $p = $Pins[$name]; $ver = $found[$name].version
        Az-Json @('containerapp', 'job', 'update', '-g', $Rt, '-n', $p.job, '--set-env-vars', "$($p.setting)=$ver", '--query', 'id') | Out-Null
        $env = @(Az-Json @('containerapp', 'job', 'show', '-g', $Rt, '-n', $p.job, '--query', 'properties.template.containers[0].env'))
        $now = @($env | Where-Object { $_ -and $_.name -eq $p.setting } | ForEach-Object { $_.value })
        $ok = ($now.Count -eq 1 -and $now[0] -eq $ver)
        Say "$($p.job) $($p.setting) -> $ver ok=$ok"
        $jobs[$p.job] = [ordered]@{ setting = $p.setting; old = $p.old; new = $ver; ok = $ok }
    }
} else { Say 'job pins NOT changed (versions not confirmed or vault not closed)' }

$pass = $closed -and $officerRemoved -and -not $errorText -and $jobs.Count -eq 2 -and -not (@($jobs.Values | Where-Object { -not $_.ok }).Count)
$rb = [ordered]@{ kind = 'r184-p8c-vault-close-and-pin'; utc = $Stamp; user = $me.upn; versions = $found; vault = $s1
                  officerRemoved = $officerRemoved; lockWindow = $lockLog; jobs = $jobs; error = $errorText; result = $(if ($pass) { 'PASS' } else { 'CHECK' }) }
$rp = Join-Path (Get-Location) "r184-p8c-receipt-$Stamp.json"
$rb | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $rp -Encoding utf8NoBOM
$rs = (Get-FileHash -LiteralPath $rp -Algorithm SHA256).Hash.ToLower()
"$rs  $(Split-Path $rp -Leaf)" | Set-Content -LiteralPath "$rp.sha256" -Encoding ascii
Say "receipt $(Split-Path $rp -Leaf) sha256=$rs"
if (-not $closed) { Say 'RESULT: CHECK - VAULT NOT CLOSED. Tell Claude now.'; exit 1 }
Say "RESULT: $($rb.result). Tell Claude 'done'."
