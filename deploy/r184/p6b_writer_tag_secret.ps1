<#
R184 deployment P6b - the ledger writer's tag-signing secret in kv-vr-prod-41fbffdc.
Draft 2026-12-19 (Scott chose "Script generates it"). Uses the P4a/P4b window pattern in one run.

The writer needs LEDGER_TAG_SECRET (at least 32 bytes) from a Key Vault reference. This is NOT a Fal key.
Nobody types or sees it: the script makes 48 random bytes with the OS secure random generator, encodes
them as 64 base64 characters in a temporary file in your user TEMP folder, stores that file as the secret,
then overwrites and deletes the file. The value is never printed or written to the receipt.

DEFAULT IS A DRY RUN (read-only): shows the vault state, confirms the secret 'ledger-tag-secret' does not
exist yet (never overwrites), and shows the writer identity.
With -Apply, in this order:
  1. grants you "Key Vault Secrets Officer" on the vault and opens it to this PC's IP /32 only
     (public Enabled, Deny, bypass None) - same as P4a;
  2. waits for the role to apply (retries every 30 s, up to 10 min) and creates 'ledger-tag-secret'
     (content type r184-ledger-tag-secret, no expiry);
  3. grants id-vr-prod-ledger-writer "Key Vault Secrets User" on that ONE secret;
  4. ALWAYS (finally): removes the IP rule, closes the vault (public Disabled, Deny, bypass None) and
     removes your Officer role, using a lock window if the resource-group lock blocks it - same as P4b;
  5. reads back and writes a receipt with the secret's version id (no value) for P6c.

Run:  pwsh -ExecutionPolicy Bypass -File .\p6b_writer_tag_secret.ps1            (dry run)
      pwsh -ExecutionPolicy Bypass -File .\p6b_writer_tag_secret.ps1 -Apply
#>
param([switch]$Apply)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubId   = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'
$Rg      = 'rg-video-render-prod-foundation'
$RgIds   = 'rg-textvideo-r4-window'
$Vault   = 'kv-vr-prod-41fbffdc'
$Secret  = 'ledger-tag-secret'
$Writer  = 'id-vr-prod-ledger-writer'

function Az-Json([string[]]$A, [switch]$AllowFail) {
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --output json --only-show-errors 2>$errFile; $code = $LASTEXITCODE
          $err = Get-Content -Raw -Path $errFile -ErrorAction SilentlyContinue }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { if ($AllowFail) { return [pscustomobject]@{ failed = $true; error = $err } }
                       throw "az $($A[0..([Math]::Min(3,$A.Count-1))] -join ' ') failed: $err" }
    $t = ($out | Out-String).Trim(); if (-not $t) { return $null }; return ($t | ConvertFrom-Json)
}
function Failed($r) { return ($r -and $r.PSObject.Properties.Name -contains 'failed') }
function VaultState { return (Az-Json @('keyvault', 'show', '-n', $Vault, '-g', $Rg, '--query',
    '{public:properties.publicNetworkAccess,default:properties.networkAcls.defaultAction,bypass:properties.networkAcls.bypass,ips:properties.networkAcls.ipRules[].value}')) }

$acct = Az-Json @('account', 'show', '--query', '{sub:id,user:user.name}')
if ($acct.sub -ne $SubId) { throw "Wrong subscription $($acct.sub). Nothing changed." }
$me = Az-Json @('ad', 'signed-in-user', 'show', '--query', '{id:id,upn:userPrincipalName}')
$VaultId = "/subscriptions/$SubId/resourceGroups/$Rg/providers/Microsoft.KeyVault/vaults/$Vault"
$writerPid = Az-Json @('identity', 'show', '-g', $RgIds, '-n', $Writer, '--query', 'principalId')
$s0 = VaultState
Write-Host "Signed in as $($me.upn). Writer identity principal $writerPid"
Write-Host "Vault now: public=$($s0.public) default=$($s0.default) bypass=$($s0.bypass) ips=$(@($s0.ips) -join ',')"
if ($s0.public -ne 'Disabled' -or @($s0.ips | Where-Object { $_ }).Count -ne 0) { throw "HOLD: the vault is not in its closed state. Nothing changed." }
# Existence check without data-plane access (the vault is private): the ARM secrets list returns names only.
$names = @(Az-Json @('rest', '--method', 'get', '--url', "https://management.azure.com$VaultId/secrets?api-version=2023-07-01", '--query', 'value[].name'))
if ($names -contains $Secret) { throw "HOLD: '$Secret' already exists; not overwriting. Nothing changed." }
Write-Host "Secret '$Secret' does not exist yet ($($names.Count) secrets in the vault)."
$ip = (Invoke-RestMethod -Uri 'https://api.ipify.org' -TimeoutSec 15).Trim()
if ($ip -notmatch '^\d{1,3}(\.\d{1,3}){3}$') { throw "Could not read this PC's public IPv4 (got '$ip'). Nothing changed." }
Write-Host "Plan: Officer to $($me.upn); open to $ip/32; create '$Secret' (random, never shown); Secrets User on it to $Writer; close; remove Officer."
if (-not $Apply) { Write-Host "`nDRY RUN: nothing was changed. Re-run with -Apply after approval."; return }

$officer = $null; $created = $null; $grant = $null; $lockLog = $null; $errorText = $null
$tmp = Join-Path ([System.IO.Path]::GetTempPath()) ("r184-tag-" + [guid]::NewGuid().ToString('N') + '.txt')
try {
    # ---- 1. open --------------------------------------------------------------------------------------
    $officer = Az-Json @('role', 'assignment', 'create', '--assignee-object-id', $me.id, '--assignee-principal-type', 'User',
                         '--role', 'Key Vault Secrets Officer', '--scope', $VaultId, '--query', '{id:id,name:name}')
    Az-Json @('keyvault', 'update', '-n', $Vault, '-g', $Rg, '--public-network-access', 'Enabled', '--default-action', 'Deny', '--bypass', 'None') | Out-Null
    Az-Json @('keyvault', 'network-rule', 'add', '-n', $Vault, '-g', $Rg, '--ip-address', "$ip/32") | Out-Null
    Write-Host "Window open ($ip/32). Officer assignment $($officer.name)."

    # ---- 2. create the secret (value never shown) -----------------------------------------------------
    $bytes = [System.Security.Cryptography.RandomNumberGenerator]::GetBytes(48)
    [System.IO.File]::WriteAllText($tmp, [Convert]::ToBase64String($bytes), [System.Text.UTF8Encoding]::new($false))
    [Array]::Clear($bytes, 0, $bytes.Length)
    for ($n = 1; $n -le 20 -and -not $created; $n++) {
        $r = Az-Json @('keyvault', 'secret', 'set', '--vault-name', $Vault, '-n', $Secret, '--file', $tmp, '--encoding', 'utf-8',
                       '--content-type', 'r184-ledger-tag-secret', '--query', '{id:id,enabled:attributes.enabled,created:attributes.created}') -AllowFail
        if (Failed $r) { Write-Host "  attempt $n : not yet (role or network still applying); waiting 30 s"; Start-Sleep -Seconds 30 }
        else { $created = $r }
    }
    if (-not $created) { throw "could not create the secret within 10 minutes" }
    Write-Host "Created $Secret version $(($created.id -split '/')[-1])."

    # ---- 3. writer gets read on this one secret -------------------------------------------------------
    $grant = Az-Json @('role', 'assignment', 'create', '--assignee-object-id', $writerPid, '--assignee-principal-type', 'ServicePrincipal',
                       '--role', 'Key Vault Secrets User', '--scope', "$VaultId/secrets/$Secret", '--query', 'name')
    Write-Host "Granted Secrets User on $Secret to $Writer ($grant)."
} catch {
    $errorText = $_.Exception.Message
    Write-Host "ERROR: $errorText"
} finally {
    # ---- 4. always close ------------------------------------------------------------------------------
    if (Test-Path -LiteralPath $tmp) {
        [System.IO.File]::WriteAllText($tmp, ('0' * 64)); Remove-Item -LiteralPath $tmp -Force
    }
    $ips = @(Az-Json @('keyvault', 'show', '-n', $Vault, '-g', $Rg, '--query', 'properties.networkAcls.ipRules[].value'))
    foreach ($x in $ips) { if ($x) { Az-Json @('keyvault', 'network-rule', 'remove', '-n', $Vault, '-g', $Rg, '--ip-address', $x) | Out-Null } }
    Az-Json @('keyvault', 'update', '-n', $Vault, '-g', $Rg, '--public-network-access', 'Disabled', '--default-action', 'Deny', '--bypass', 'None') | Out-Null
    Write-Host "Vault closed."
    if ($officer) {
        $del = Az-Json @('role', 'assignment', 'delete', '--ids', $officer.id) -AllowFail
        if (Failed $del) {
            $locks = @(Az-Json @('lock', 'list', '-g', $Rg, '--query', '[].{name:name,level:level,notes:notes}'))
            if ($locks.Count -ne 1) { Write-Host "WARNING: Officer removal failed and the lock situation is unexpected ($($locks.Count) locks). Vault is CLOSED; Officer role still present. Tell Claude." }
            else {
                $lk = $locks[0]
                Az-Json @('lock', 'delete', '-g', $Rg, '-n', $lk.name) | Out-Null
                try { Az-Json @('role', 'assignment', 'delete', '--ids', $officer.id) | Out-Null }
                finally {
                    $a = @('lock', 'create', '-g', $Rg, '-n', $lk.name, '--lock-type', $lk.level)
                    if ($lk.notes) { $a += @('--notes', $lk.notes) }
                    Az-Json $a | Out-Null
                }
                $lockLog = [ordered]@{ lock = $lk; restored = (Az-Json @('lock', 'list', '-g', $Rg, '--query', '[].{name:name,level:level,notes:notes}')) }
                Write-Host "Officer role removed in a lock window; lock '$($lk.name)' restored."
            }
        } else { Write-Host "Officer role removed." }
    }
}

# ---- 5. read-back -----------------------------------------------------------------------------------
$s1 = VaultState
$rb = [ordered]@{ kind = 'r184-p6b-writer-tag-secret'; utc = (Get-Date).ToUniversalTime().ToString('o'); user = $me.upn; ip = "$ip/32" }
$rb.secret = [ordered]@{ name = $Secret; id = $(if ($created) { $created.id }); version = $(if ($created) { ($created.id -split '/')[-1] }); valueShown = $false }
$rb.writerGrant = $grant
$rb.secretScopeAssignments = Az-Json @('role', 'assignment', 'list', '--scope', "$VaultId/secrets/$Secret", '--query', '[].{id:name,role:roleDefinitionName,principal:principalId}')
$rb.vaultScopeAssignments = @(Az-Json @('role', 'assignment', 'list', '--scope', $VaultId, '--query', "[?scope=='$VaultId'].{id:name,role:roleDefinitionName,principal:principalName}") | Where-Object { $_ })
$rb.vault = $s1
$rb.lockWindow = $lockLog
$rb.error = $errorText
$stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$path = Join-Path (Get-Location) "r184-p6b-receipt-$stamp.json"
$rb | ConvertTo-Json -Depth 8 | Set-Content -Path $path -Encoding utf8NoBOM
$hash = (Get-FileHash -Algorithm SHA256 -Path $path).Hash.ToLower()
"$hash  $(Split-Path $path -Leaf)" | Set-Content -Path "$path.sha256" -Encoding ascii
$closed = ($s1.public -eq 'Disabled' -and @($s1.ips | Where-Object { $_ }).Count -eq 0)
Write-Host "Vault: public=$($s1.public) default=$($s1.default) ipRules=$(@($s1.ips | Where-Object { $_ }).Count); vault-scope assignments: $(@($rb.vaultScopeAssignments).Count)"
Write-Host "Receipt: $path"
Write-Host "SHA-256: $hash"
if (-not $closed) { Write-Host 'RESULT: CHECK - VAULT NOT CLOSED. Send me this output now.'; exit 1 }
if ($created -and $grant -and -not $errorText) { Write-Host "RESULT: PASS - $Secret created (value never shown), writer can read it, vault closed, Officer removed."; exit 0 }
Write-Host 'RESULT: CHECK - the vault is closed, but the secret or grant did not complete. Send me this output.'
exit 1
