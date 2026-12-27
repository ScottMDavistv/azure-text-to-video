<#
R184 P11k4 - FIX THE TWO TEAM COPIES FROM P11k2, ONE SECRET AT A TIME (vault window; KEEPS THE PAUSE, it touches keys).
Why (12-23): P11k3 (read-only, 17:08Z) proved the new versions added in P11k2 are not Fal keys: the Fal keys are 72 characters,
the copies are exactly 101/102 characters = the length of the secret's web address (https://kv-vr-prod-41fbffdc.vault.azure.net/
secrets/<name>/<version>) - the portal's copy icon next to "Secret Identifier" was used instead of the one in the value box.
Scott's personal copies (fal-billing-read / fal-requests-read current versions) are very likely the same, so his v5.0.1
settlement currently reads an address. Scott chose (12-23): one secret at a time, each checked before the next, and the check
compares values on his PC (only same / different is printed).
PHASE 1 (read-only): signed in as scott@smdlcc.com; vault private (RBAC, no IP rules), no Officer role for Scott; each of the
  two team secrets' current version is the P11k2 copy, a wrong copy disabled by an earlier P11k4 run, or a fix verified by one;
  the P11k2 copies are (team-fal-billing-read 5702478b, team-fal-requests-read 14e9f1f2); at most one resource-group lock (recorded).
PHASE 2 (after you type OPEN): opens the window (your Officer role under a pre-chosen ID + this PC's IP /32) and ALWAYS closes it
  afterwards exactly as P11d/P11k2 (IP rule removed, vault private, Officer removed with the same lock handling, read back).
  Steps, in order; each must pass before the next is shown (one try each; a mismatch disables the wrong copy and stops):
    1. team-fal-billing-read  <- fal-billing-read  version 16ab6167... (team billing key)
    2. team-fal-requests-read <- fal-requests-read version d5084425... (team requests key)
    (Scott's personal copies are NOT touched here; see rev 4.)
  Check after each step (on this PC, inside the window): exactly one new version, enabled, created during the step, now the
  current version, with the source version's expiry (same day); then the new value and the source value are read with your
  own sign-in, compared by SHA-256 in memory and discarded - only "matches source = True/False" and "looks like a Fal key =
  True/False" are printed. No value, digest or length of a value is printed, logged or stored.
After closing: the two team secrets' current versions (management plane) must be exactly the verified ones.
The collector, its access and every other workload are NOT changed here (moving the collector is the next, separate step).
No Fal call, no ledger command, no render, no spend.
Rev 5 (review of 54cc0f7/8e1cab1): an unreadable, unstamped or mismatched earlier P11k4 receipt stops the run (fail closed);
a personal-key exposure is saved to the receipt before anything else happens in that step.
Rev 4 (review of 10e8d19): this run fixes only the two TEAM copies (personal restore is a later separate step, after the
collector's access to the personal secrets is proven removed); the pending hold is saved to the receipt before each step and
cleared only after a verified copy or a re-read-confirmed disable; any receipt with a hold blocks later runs.
Rev 3 (review of 9d4a5bd): exact answer identity, no redirects; a step interrupted before its check leaves its new versions
UNVERIFIED (recorded, not disabled) and later runs stop on them; a possibly exposed personal key blocks resuming until Scott
types ROTATED.
Rev 2 (review of 7f1a4d0): values read exactly via the Key Vault REST API (no CLI text conversion); one try per step - a
wrong copy is disabled at once and the run stops (a personal key found in a team secret is flagged for rotation); owner and
the four current versions re-checked before the window opens and before each step. Steps already done are kept: a later
run continues from the first secret whose current version is still the P11k2 copy.
Receipt r184-p11k4-receipt-<utc>.json (+ .sha256), log r184-p11k4-log-<utc>.txt.
Run:  pwsh -ExecutionPolicy Bypass -File .\p11k4_fix_copies.ps1            (phase 1, then asks you to type OPEN)
      pwsh -ExecutionPolicy Bypass -File .\p11k4_fix_copies.ps1 -CheckOnly (phase 1 only)
#>
param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rg = 'rg-video-render-prod-foundation'
$Vault = 'kv-vr-prod-41fbffdc'
$VaultId = "/subscriptions/$SubId/resourceGroups/$Rg/providers/Microsoft.KeyVault/vaults/$Vault"
$OwnerOid = 'd707e5a8-c225-40f3-a3c2-978ab90114b7'; $OwnerUpn = 'scott@smdlcc.com'
$SecretApi = '2023-07-01'
# review H3 (rev 4): THIS run fixes only the two TEAM copies. Scott's personal copies are restored later, in a separate step that
# runs only after the collector has been moved to the team secrets and its access to the personal secrets is proven removed.
$Bad = [ordered]@{ 'team-fal-billing-read' = '5702478b341342a49266468e29244ca1'; 'team-fal-requests-read' = '14e9f1f2fcbc428cbc7f38a586fcb192' }
$PersonalSources = @(@{ name = 'fal-billing-read'; version = '182f48ca2f634eefa7663eea50e9bcd6' }, @{ name = 'fal-requests-read'; version = 'ef76c73c1153497f8e7b459e3b236c18' })
$Steps = @(
    [ordered]@{ n = 1; target = 'team-fal-billing-read'; srcName = 'fal-billing-read'; srcVer = '16ab6167a64645f28a0c0d98bb09bcd7'; what = 'the TEAM billing key'; how = 'open team-fal-billing-read > + New Version' },
    [ordered]@{ n = 2; target = 'team-fal-requests-read'; srcName = 'fal-requests-read'; srcVer = 'd5084425260a4511abcbbef84f679d6f'; what = 'the TEAM requests key'; how = 'open team-fal-requests-read > + New Version' })
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p11k4-log-$Stamp.txt"
$Rp = Join-Path (Get-Location) "r184-p11k4-receipt-$Stamp.json"
function Say($m) { $line = "[{0:u}] {1}" -f (Get-Date).ToUniversalTime(), $m; Write-Host $line; Add-Content -LiteralPath $Log -Value $line -Encoding utf8 }
function Stop-Here($m) { Say "STOP: $m"; Say "RESULT: STOPPED (nothing was changed). Tell Claude 'done'."; exit 2 }
function Az-Json([string[]]$A, [switch]$AllowFail) {
    if ($A[0] -notin @('rest', 'ad') -and $A -notcontains '--subscription') { $A = @($A + @('--subscription', $SubId)) }   # 'az ad' takes no --subscription
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --output json --only-show-errors 2>$errFile; $code = $LASTEXITCODE
          $err = Get-Content -Raw -Path $errFile -ErrorAction SilentlyContinue }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { if ($AllowFail) { return [pscustomobject]@{ failed = $true; error = "$err" } }
                       throw "az $($A[0..([Math]::Min(3,$A.Count-1))] -join ' ') failed: $(([string]$err).Trim().Split("`n")[0])" }
    $t = ($out | Out-String).Trim(); if (-not $t) { return $null }; return ($t | ConvertFrom-Json)
}
function Failed($r) { return ($null -ne $r -and $r.PSObject.Properties.Name -contains 'failed') }
function AzArray([string[]]$A) {
    # a genuine JSON array ("[]" valid); null, blank or malformed output throws
    if ($A[0] -notin @('rest', 'ad') -and $A -notcontains '--subscription') { $A = @($A + @('--subscription', $SubId)) }
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --output json --only-show-errors 2>$errFile; $code = $LASTEXITCODE }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { throw "az $($A[0..([Math]::Min(3,$A.Count-1))] -join ' ') failed" }
    $t = ($out | Out-String).Trim()
    if (-not $t.StartsWith('[')) { throw "az $($A[0..([Math]::Min(3,$A.Count-1))] -join ' ') did not return a JSON array" }
    $arr = ConvertFrom-Json -InputObject $t -NoEnumerate
    if ($arr -isnot [System.Array]) { throw 'list output is not an array' }
    return ,$arr
}
function Lower($x) { return ([string]$x).ToLowerInvariant() }
function VaultState { return (Az-Json @('keyvault', 'show', '-n', $Vault, '-g', $Rg, '--query',
    '{public:properties.publicNetworkAccess,default:properties.networkAcls.defaultAction,bypass:properties.networkAcls.bypass,ips:properties.networkAcls.ipRules[].value,rbac:properties.enableRbacAuthorization}')) }
function IsClosed($s) { return ($null -ne $s -and $s.public -eq 'Disabled' -and $s.default -eq 'Deny' -and $s.bypass -eq 'None' -and $s.rbac -eq $true -and @($s.ips | Where-Object { $_ }).Count -eq 0) }
function SecretMeta($name) {
    # management plane: works while the vault is private and never returns a value. No '&' in this URL (az.cmd safe).
    $v = Az-Json @('rest', '--method', 'get', '--url', "https://management.azure.com$VaultId/secrets/${name}?api-version=$SecretApi", '--query',
        '{uri:properties.secretUriWithVersion,enabled:properties.attributes.enabled,created:properties.attributes.created,expires:properties.attributes.exp}') -AllowFail
    if (Failed $v) {
        if ([string]$v.error -match 'NotFound|SecretNotFound|was not found') { return $null }
        throw "could not read the metadata of $name"
    }
    if ($null -eq $v -or ([string]$v.uri -split '/')[-1] -notmatch '^[0-9a-f]{32}$') { throw "unexpected metadata for $name" }
    return [ordered]@{ version = ([string]$v.uri -split '/')[-1]; enabled = $v.enabled
                       created = [DateTimeOffset]::FromUnixTimeSeconds([long]$v.created).UtcDateTime
                       expires = $(if ($null -ne $v.expires) { [DateTimeOffset]::FromUnixTimeSeconds([long]$v.expires).UtcDateTime } else { $null }) }
}
function Versions($name) {
    # DATA plane, only inside the window (Officer role + this PC's IP): version metadata only, never a value
    $l = AzArray @('keyvault', 'secret', 'list-versions', '--vault-name', $Vault, '--name', $name, '--query',
                   '[].{id:id,created:attributes.created,expires:attributes.expires,enabled:attributes.enabled}')
    $out = @()
    foreach ($x in $l) {
        $vid = ([string]$x.id -split '/')[-1]
        if ($vid -notmatch '^[0-9a-f]{32}$' -or -not $x.created) { throw "unexpected version metadata for $name" }
        $out += [ordered]@{ version = $vid; created = ([datetime]$x.created).ToUniversalTime(); enabled = ($x.enabled -eq $true)
                            expires = $(if ($x.expires) { ([datetime]$x.expires).ToUniversalTime() } else { $null }) }
    }
    return ,$out
}
function SameExpiry($a, $b) {
    # review H3: the copy carries the source version's expiry (portal date picker: same day is enough); none <-> none
    if ($null -eq $a -or $null -eq $b) { return ($null -eq $a -and $null -eq $b) }
    return ([math]::Abs(($a - $b).TotalHours) -le 24)
}
function OfficerCount { $l = AzArray @('role', 'assignment', 'list', '--scope', $VaultId, '--assignee', $OwnerOid, '--role', 'Key Vault Secrets Officer', '--query', '[].id'); return $l.Count }
function LockSet { $l = AzArray @('lock', 'list', '-g', $Rg, '--query', '[].{id:id,name:name,level:level,notes:notes}'); return ,$l }
function AssignCount($name) { $l = AzArray @('role', 'assignment', 'list', '--scope', $VaultId, '--query', "[?name=='$name'].id"); return $l.Count }
function LockSig($set) { return (@($set | Sort-Object id | ForEach-Object { "$(Lower $_.id)|$($_.level)|$($_.notes)" }) -join ';') }
function Save-Receipt($result) {
    $receipt.result = $result
    $receipt | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath $Rp -Encoding utf8NoBOM
    $rs = (Get-FileHash -LiteralPath $Rp -Algorithm SHA256).Hash.ToLower()
    "$rs  $(Split-Path $Rp -Leaf)" | Set-Content -LiteralPath "$Rp.sha256" -Encoding ascii
    return $rs
}
function KvToken {
    if (-not $script:KvTok) {
        $tk = & az account get-access-token --subscription $SubId --resource 'https://vault.azure.net' --query accessToken -o tsv --only-show-errors 2>$null
        if ($LASTEXITCODE -ne 0 -or -not $tk) { throw 'could not get a Key Vault token for your sign-in' }
        $script:KvTok = ([string]$tk).Trim()                   # your own sign-in token, this run only; never printed or logged
    }
    return $script:KvTok
}
function SecretCheck($name, $version) {
    # review H2 (rev 2): the exact stored value via the Key Vault REST API (JSON string, no CLI text conversion), with Scott's
    # own sign-in, inside the window only. The value lives only inside this function: hashed (SHA-256 of its UTF-8 bytes) and
    # format-checked, then discarded. Only the digest (in memory, never printed or stored) and a boolean leave.
    if ($name -notmatch '^[a-z][a-z0-9-]{1,126}$' -or $version -notmatch '^[0-9a-f]{32}$') { throw 'bad secret reference' }
    try { $r = Invoke-RestMethod -Method Get -Uri "https://$Vault.vault.azure.net/secrets/$name/$version`?api-version=7.4" `
                   -Headers @{ Authorization = "Bearer $(KvToken)" } -MaximumRedirection 0 -ErrorAction Stop }      # no redirects
    catch { throw "could not read $name version $($version.Substring(0,8)) (error text not printed)" }
    # review H2 (rev 3): the answer's full identity must be exactly this vault, secret and version
    if ($null -eq $r -or -not $r.PSObject.Properties['value'] -or $r.value -isnot [string] -or -not $r.PSObject.Properties['id'] `
        -or [string]$r.id -cne "https://$Vault.vault.azure.net/secrets/$name/$version") { $r = $null; throw "unexpected answer for $name $($version.Substring(0,8))" }
    $t = $r.value; $r = $null
    $fmt = ($t -cmatch '^[!-9;-~]+:[!-9;-~]+$' -and $t.Length -le 512 -and -not $t.StartsWith('https:'))
    $h = [Convert]::ToHexString([System.Security.Cryptography.SHA256]::HashData([System.Text.Encoding]::UTF8.GetBytes($t))); $t = $null
    return @{ digest = $h; looksLikeKey = $fmt }
}
function SetDisabled($name, $version) {
    # review H1 (rev 2): a wrong copy is disabled at once (a disabled version cannot be read by anyone, the collector included)
    Az-Json @('keyvault', 'secret', 'set-attributes', '--vault-name', $Vault, '--name', $name, '--version', $version, '--enabled', 'false', '--query', 'attributes.enabled') | Out-Null
}

$receipt = [ordered]@{ step = 'p11k4-fix-copies'; utc = $Stamp; rollback = @(); steps = @(); pending = $null; personalKeyExposedIn = @() }
# a later run continues: versions verified by an earlier SHA-checked P11k4 receipt are kept; its wrong (disabled) copies are allowed
$PrevVerified = @{}; $PrevWrong = @{}; $PrevExposed = @(); $PrevUncertain = @()
foreach ($rf in @(Get-ChildItem -LiteralPath (Get-Location) -Filter 'r184-p11k4-receipt-*.json' | Sort-Object Name)) {
    # review H1 (rev 5): recovery evidence fails CLOSED - an unreadable, unstamped or mismatched P11k4 receipt stops the run
    $sf = "$($rf.FullName).sha256"
    if (-not (Test-Path -LiteralPath $sf)) { Write-Host "STOP: $($rf.Name) has no .sha256 (interrupted write?) - tell Claude"; exit 2 }
    if ((Get-FileHash -LiteralPath $rf.FullName -Algorithm SHA256).Hash.ToLower() -ne ((Get-Content -LiteralPath $sf -Raw).Trim() -split '\s+')[0]) { Write-Host "STOP: $($rf.Name) does not match its .sha256 - tell Claude"; exit 2 }
    try { $rj = Get-Content -LiteralPath $rf.FullName -Raw | ConvertFrom-Json } catch { Write-Host "STOP: $($rf.Name) cannot be read - tell Claude"; exit 2 }
    if ($rj.step -cne 'p11k4-fix-copies') { Write-Host "STOP: $($rf.Name) is not a P11k4 receipt - tell Claude"; exit 2 }
    if ($rj.PSObject.Properties['verified'] -and $rj.verified) { foreach ($pp in $rj.verified.PSObject.Properties) { if ($pp.Value -match '^[0-9a-f]{32}$') { $PrevVerified[$pp.Name] = [string]$pp.Value } } }
    if ($rj.PSObject.Properties['personalKeyExposedIn'] -and $rj.personalKeyExposedIn) { $PrevExposed += @($rj.personalKeyExposedIn) }
    if ($rj.PSObject.Properties['uncertainVersions'] -and $rj.uncertainVersions) { $PrevUncertain += @($rj.uncertainVersions) }
    if ($rj.PSObject.Properties['pending'] -and $rj.pending) { $PrevUncertain += @([ordered]@{ target = [string]$rj.pending.target; version = 'step interrupted (hold in receipt)' }) }
    if ($rj.PSObject.Properties['steps']) { foreach ($sx in @($rj.steps)) { if ($sx -and $sx.PSObject.Properties['matchesSource'] -and $sx.matchesSource -eq $false -and $sx.newVersion -match '^[0-9a-f]{32}$') {
        if (-not $PrevWrong.ContainsKey($sx.target)) { $PrevWrong[$sx.target] = @() }; $PrevWrong[$sx.target] += [string]$sx.newVersion } } }
}
function StartState($target, $version, $enabled) {
    # 'fix' = still needs this step; 'done' = verified by an earlier run; $null = unexpected (stop)
    if ($PrevVerified.ContainsKey($target) -and $version -ceq $PrevVerified[$target] -and $enabled -eq $true) { return 'done' }
    if ($version -ceq $Bad[$target] -and $enabled -eq $true) { return 'fix' }
    if ($PrevWrong.ContainsKey($target) -and $PrevWrong[$target] -contains $version -and $enabled -eq $false) { return 'fix' }
    return $null
}
$State = [ordered]@{}

# ------------------------------------------------------------------ phase 1 (read-only)
try {
Say "== P11k4 PHASE 1 (read-only). Log: $Log =="
if ((az account show --subscription $SubId --query id -o tsv) -ne $SubId) { Stop-Here 'cannot read the Video Render subscription' }
# review H1/H3 (rev 3): no automatic resume past an unverified version or a possibly exposed personal key
if ($PrevUncertain.Count) { Stop-Here "an earlier run left UNVERIFIED new version(s) or an interrupted step ($(@($PrevUncertain | ForEach-Object { "$($_.target): $([string]$_.version)" }) -join '; ')) - tell Claude; explicit check first" }
if ($PrevExposed.Count) {
    Say "An earlier run found one of YOUR personal keys in $(@($PrevExposed) -join ', ') (a secret the R184 collector can read)."
    $rot = Read-Host 'Type ROTATED only after that personal key was revoked/rotated in Fal (anything else stops)'
    $rotOk = ($rot -ceq 'ROTATED'); $rot = $null
    Say "operator ROTATED accepted = $rotOk"
    if (-not $rotOk) { Stop-Here 'the possibly exposed personal key has not been confirmed rotated' }
}
$me = Az-Json @('ad', 'signed-in-user', 'show', '--query', '{id:id,upn:userPrincipalName}')
if ($me.id -ne $OwnerOid -or (Lower $me.upn) -ne $OwnerUpn) { Stop-Here "signed in as $($me.upn), not the approved owner" }
$s0 = VaultState
Say "vault: public=$($s0.public) default=$($s0.default) bypass=$($s0.bypass) ipRules=$(@($s0.ips | Where-Object { $_ }).Count) rbac=$($s0.rbac)"
if (-not (IsClosed $s0)) { Stop-Here 'the vault is not private in RBAC mode with no IP rules' }
if ((OfficerCount) -ne 0) { Stop-Here 'Scott already has a Key Vault Secrets Officer assignment on the vault' }
foreach ($n in $Bad.Keys) {
    $m = SecretMeta $n
    if (-not $m) { Stop-Here "secret $n not found" }
    $stt = StartState $n $m.version $m.enabled
    Say "${n}: current version $($m.version) created $($m.created.ToString('o')) enabled=$($m.enabled) -> $(if ($stt) { $stt } else { 'UNEXPECTED' })"
    if (-not $stt) { Stop-Here "$n current version is not the P11k2 copy, a recorded wrong copy, or a verified fix - something changed; tell Claude" }
    $State[$n] = [ordered]@{ state = $stt; version = $m.version }
}
$locks0 = LockSet
if ($locks0.Count -gt 1) { Stop-Here "unexpected locks on $Rg ($($locks0.Count))" }
if ($locks0.Count -eq 1 -and (Lower $locks0[0].id) -ne (Lower "/subscriptions/$SubId/resourceGroups/$Rg/providers/Microsoft.Authorization/locks/$($locks0[0].name)")) {
    Stop-Here "the lock on $Rg is not a resource-group-level lock" }
$receipt.before = [ordered]@{ vault = $s0; current = $State; locks = $locks0 }
} catch { Stop-Here "phase 1 could not complete: $($_.Exception.Message)" }
if ($CheckOnly) { Say 'PHASE 1 PASS (check only). Nothing changed.'; exit 0 }

Say 'PHASE 1 PASS.'
$answer = Read-Host 'Type OPEN to open the vault window for this PC (anything else stops, nothing changed)'
$accepted = ($answer -ceq 'OPEN'); $answer = $null
Say "operator OPEN accepted = $accepted"
if (-not $accepted) { Stop-Here 'not opened' }

# ------------------------------------------------------------------ phase 2: window
$openedAt = (Get-Date).ToUniversalTime()
$AssignName = [guid]::NewGuid().ToString()
$OfficerId = "$VaultId/providers/Microsoft.Authorization/roleAssignments/$AssignName"
$myIp = $null; $grantAttempted = $false; $errorText = $null; $cleanup = [ordered]@{}; $script:lockRestoreNeeded = $false
$verified = [ordered]@{}; $script:KvTok = $null; $exposure = @(); $pending = $null; $uncertain = @()
try {
    if (-not (IsClosed (VaultState))) { throw 'the vault changed since phase 1' }
    if ((OfficerCount) -ne 0) { throw 'an Officer assignment appeared since phase 1' }
    # review H3 (rev 2): signed-in owner and the four current versions re-checked right before the window opens
    $me2 = Az-Json @('ad', 'signed-in-user', 'show', '--query', '{id:id,upn:userPrincipalName}')
    if ($me2.id -ne $OwnerOid) { throw 'the signed-in user changed since phase 1' }
    foreach ($n in $Bad.Keys) { $m = SecretMeta $n; if (-not $m -or $m.version -cne $State[$n].version) { throw "$n current version changed since phase 1" } }
    $myIp = (Invoke-RestMethod -Uri 'https://api.ipify.org' -TimeoutSec 15).Trim()
    if ($myIp -notmatch '^\d{1,3}(\.\d{1,3}){3}$') { $myIp = $null; throw "could not read this PC's public IPv4" }
    $receipt.window = [ordered]@{ officerAssignment = $OfficerId; ipRule = "$myIp/32"; openedAt = $openedAt.ToString('o') }
    $receipt.rollback = @("az role assignment delete --ids $OfficerId",
                          "az keyvault network-rule remove -n $Vault -g $Rg --ip-address $myIp/32",
                          "az keyvault update -n $Vault -g $Rg --public-network-access Disabled --default-action Deny --bypass None")
    $null = Save-Receipt 'IN_PROGRESS (window opening)'
    $grantAttempted = $true                                    # cleanup is owned from here on
    Az-Json @('role', 'assignment', 'create', '--name', $AssignName, '--assignee-object-id', $OwnerOid, '--assignee-principal-type', 'User',
              '--role', 'Key Vault Secrets Officer', '--scope', $VaultId, '--query', 'id') | Out-Null
    Az-Json @('keyvault', 'update', '-n', $Vault, '-g', $Rg, '--public-network-access', 'Enabled', '--default-action', 'Deny', '--bypass', 'None') | Out-Null
    Az-Json @('keyvault', 'network-rule', 'add', '-n', $Vault, '-g', $Rg, '--ip-address', "$myIp/32") | Out-Null
    Say "window OPEN for $myIp/32 (Officer assignment $AssignName for $OwnerUpn); waiting for access (role changes can take 1-5 minutes)"
    $ready = $false
    for ($i = 1; $i -le 24 -and -not $ready; $i++) { try { $null = Versions 'fal-billing-read'; $ready = $true } catch { Start-Sleep -Seconds 20 } }
    if (-not $ready) { throw 'could not reach the vault within 8 minutes (closing the window)' }
    Say 'access ready.'
    $personalDigests = @(); foreach ($pst in $PersonalSources) { $personalDigests += (SecretCheck $pst.name $pst.version).digest }   # only to detect a personal key pasted into a team secret
    Say 'HOW TO COPY A VALUE (the mistake last time): open the version > click "Show Secret Value" > use the copy icon INSIDE the'
    Say '  "Secret value" box. NOT the copy icon next to "Secret Identifier" (that copies an https:// web address).'
    foreach ($st in $Steps) {
        if ($State[$st.target].state -eq 'done') { $verified[$st.target] = $State[$st.target].version; Say "STEP $($st.n) of 2 already verified by an earlier run (version $($State[$st.target].version))."; continue }
        # the source version must exist, be enabled, and give the expiry to copy
        $srcList = Versions $st.srcName
        $src = @($srcList | Where-Object { $_.version -ceq $st.srcVer })
        if ($src.Count -ne 1 -or -not $src[0].enabled) { throw "step $($st.n): source $($st.srcName) $($st.srcVer.Substring(0,8)) is not listed as enabled" }
        $srcCheck = SecretCheck $st.srcName $st.srcVer
        if (-not $srcCheck.looksLikeKey) { throw "step $($st.n): the source version does not look like a Fal key - stopping" }
        $expTxt = $(if ($src[0].expires) { "set Expiration date $($src[0].expires.ToString('yyyy-MM-dd'))" } else { 'leave Expiration date unset' })
        # review H3 (rev 2): right before the step, the target's latest version must still be the P11k2 copy
        $beforeList = Versions $st.target
        $latestBefore = @($beforeList | Sort-Object { $_.created } -Descending)[0]
        if ($latestBefore.version -cne $State[$st.target].version) { throw "step $($st.n): $($st.target) changed before the step" }
        $beforeIds = @($beforeList | ForEach-Object { $_.version })
        $stepStart = (Get-Date).ToUniversalTime().AddSeconds(-30)
        $pending = @{ target = $st.target; beforeIds = $beforeIds }          # any new version is UNVERIFIED until this step decides
        # review H1 (rev 4): the recovery hold is written to the receipt BEFORE the operator starts; a crash keeps it
        $receipt.pending = [ordered]@{ target = $st.target; beforeIds = $beforeIds; since = (Get-Date).ToUniversalTime().ToString('o') }
        $null = Save-Receipt "IN_PROGRESS (step $($st.n) pending)"
        Say "STEP $($st.n) of 2 - $($st.what):"
        Say "  a. Secrets > $($st.srcName) > version $($st.srcVer) > Show Secret Value > copy icon INSIDE the value box."
        Say "  b. Secrets > $($st.how), paste, $expTxt, Create."
        $d = Read-Host "Type DONE when step $($st.n) is saved (anything else closes the window)"
        $okIn = ($d -ceq 'DONE'); $d = $null
        Say "operator DONE (step $($st.n)) accepted = $okIn"
        if (-not $okIn) { throw "operator stopped at step $($st.n)" }
        $after = Versions $st.target
        $new = @($after | Where-Object { $_.version -notin $beforeIds })
        $latest = @($after | Sort-Object { $_.created } -Descending)[0]
        if ($new.Count -ne 1) { throw "step $($st.n): expected exactly 1 new version of $($st.target), found $($new.Count)" }   # left UNVERIFIED (catch records them)
        $nv = $new[0]
        $metaOk = ($nv.enabled -and $nv.created -ge $stepStart -and $latest.version -ceq $nv.version -and (SameExpiry $nv.expires $src[0].expires))
        $chk = SecretCheck $st.target $nv.version
        $match = ($chk.digest -ceq $srcCheck.digest)
        $personalInTeam = ($st.target -like 'team-*' -and $personalDigests -contains $chk.digest)
        $chk.digest = $null
        if ($personalInTeam) {
            # review H1 (rev 5): an exposure is written durably FIRST, before anything else happens in this step
            $exposure += $st.target; $receipt.personalKeyExposedIn = $exposure
            $null = Save-Receipt "IN_PROGRESS (step $($st.n) EXPOSURE recorded)"
        }
        Say "  step $($st.n): new version $($nv.version) enabled/current/expiry ok = $metaOk; looks like a Fal key = $($chk.looksLikeKey); matches source = $match"
        $receipt.steps += [ordered]@{ step = $st.n; target = $st.target; newVersion = $nv.version; metaOk = $metaOk; looksLikeKey = $chk.looksLikeKey; matchesSource = $match; personalKeyInTeamSecret = $personalInTeam }
        $null = Save-Receipt "IN_PROGRESS (step $($st.n))"
        if (-not ($metaOk -and $match -and $chk.looksLikeKey)) {
            # review H1 (rev 2): stop on a mismatch; the wrong version is disabled at once
            try {
                SetDisabled $st.target $nv.version
                # review H1 (rev 4): containment is confirmed independently (re-read) before the hold is cleared
                $conf = @(Versions $st.target | Where-Object { $_.version -ceq $nv.version })
                $others = @(Versions $st.target | Where-Object { $_.version -notin $beforeIds -and $_.version -cne $nv.version })
                if ($conf.Count -eq 1 -and $conf[0].enabled -eq $false -and $others.Count -eq 0) {
                    $pending = $null; $receipt.pending = $null; $null = Save-Receipt "IN_PROGRESS (step $($st.n) wrong copy contained)"
                    Say "  the wrong version $($nv.version) is DISABLED (confirmed by re-reading it)"
                } else { Say "  the wrong version could not be CONFIRMED disabled - it stays UNVERIFIED; tell Claude" }
            } catch { Say "  COULD NOT disable the wrong version $($nv.version) - it stays UNVERIFIED; tell Claude" }
            if ($personalInTeam) {
                Say "  WARNING: that copy was one of YOUR personal keys, in a secret the R184 collector can read. Treat that personal key as exposed: rotate it in Fal (Claude will give the steps)."
            }
            throw "step $($st.n) did not match its source (stopped; run again to continue)"
        }
        $pending = $null; $receipt.pending = $null; $null = Save-Receipt "IN_PROGRESS (step $($st.n) verified)"
        $verified[$st.target] = $nv.version; Say "  STEP $($st.n) OK."
        $srcCheck.digest = $null
    }
} catch {
    $errorText = $_.Exception.Message
    Say "ERROR: $errorText"
    # review H1 (rev 3): new versions whose step did not finish its check are UNVERIFIED - recorded, NOT disabled automatically;
    # the next run stops until they are dealt with explicitly
    if ($pending) {
        try {
            $nowList = Versions $pending.target
            foreach ($nx in @($nowList | Where-Object { $_.version -notin $pending.beforeIds })) {
                $uncertain += [ordered]@{ target = $pending.target; version = $nx.version; enabled = $nx.enabled }
                Say "  UNVERIFIED new version $($pending.target)@$($nx.version) (enabled=$($nx.enabled)) - left as is; tell Claude"
            }
        } catch { $uncertain += [ordered]@{ target = $pending.target; version = 'unknown'; enabled = $null }; Say "  could not list $($pending.target) - its new versions are UNVERIFIED; tell Claude" }
    }
    $receipt.uncertainVersions = $uncertain
} finally {
    if ($grantAttempted) {
        if ($myIp) {
            try { $have = @(Az-Json @('keyvault', 'show', '-n', $Vault, '-g', $Rg, '--query', 'properties.networkAcls.ipRules[].value') | Where-Object { $_ })
                  if ($have -contains "$myIp/32" -or $have -contains $myIp) { Az-Json @('keyvault', 'network-rule', 'remove', '-n', $Vault, '-g', $Rg, '--ip-address', "$myIp/32") | Out-Null }
                  $cleanup.ipRule = 'removed' } catch { $cleanup.ipRule = "FAILED: $($_.Exception.Message)" }
        }
        try { Az-Json @('keyvault', 'update', '-n', $Vault, '-g', $Rg, '--public-network-access', 'Disabled', '--default-action', 'Deny', '--bypass', 'None') | Out-Null
              $cleanup.private = 'set' } catch { $cleanup.private = "FAILED: $($_.Exception.Message)" }
        try {
            if ((AssignCount $AssignName) -eq 0) { $cleanup.officer = 'not present' }
            else {
                $del = Az-Json @('role', 'assignment', 'delete', '--ids', $OfficerId) -AllowFail
                if (-not (Failed $del)) { $cleanup.officer = 'removed' }
                elseif ($locks0.Count -eq 1) {
                    $lk = $locks0[0]
                    if ((LockSig (LockSet)) -cne (LockSig $locks0)) { throw 'the resource-group lock is not exactly the one recorded in phase 1' }
                    $restoreCmd = "az lock create -g $Rg -n $($lk.name) --lock-type $($lk.level)"
                    if ($lk.notes) { $restoreCmd += ' --notes "' + [string]$lk.notes + '"' }
                    $receipt.rollback += @($restoreCmd)
                    $script:lockRestoreNeeded = $true
                    $null = Save-Receipt 'IN_PROGRESS (lock window)'
                    try {
                        Az-Json @('lock', 'delete', '--ids', $lk.id) -AllowFail | Out-Null
                        Az-Json @('role', 'assignment', 'delete', '--ids', $OfficerId) | Out-Null
                        $cleanup.officer = 'removed (lock window)'
                    } catch { $cleanup.officer = "FAILED in lock window: $($_.Exception.Message)" }
                    finally {
                        try {
                            $lsNow = LockSet
                            if (@($lsNow | Where-Object { $_.id -eq $lk.id }).Count -eq 0) {
                                $a = @('lock', 'create', '-g', $Rg, '-n', $lk.name, '--lock-type', $lk.level)
                                if ($lk.notes) { $a += @('--notes', $lk.notes) }
                                Az-Json $a | Out-Null
                            }
                            $cleanup.lock = 'restore attempted'
                        } catch { $cleanup.lock = "RESTORE FAILED: $($_.Exception.Message)" }
                    }
                } else { $cleanup.officer = 'FAILED: delete refused' }
            }
        } catch { $cleanup.officer = "FAILED: $($_.Exception.Message)" }
        Say "cleanup: $(($cleanup.Keys | ForEach-Object { "$_=$($cleanup[$_])" }) -join '; ')"
    }
}
$closed = $false; $officerGone = $false; $lockOk = $false
try {
    $s1 = VaultState
    $closed = IsClosed $s1
    $officerGone = ((AssignCount $AssignName) -eq 0)
    $locksNow = LockSet
    $lockOk = ((LockSig $locksNow) -ceq (LockSig $locks0))
    Say "vault: public=$($s1.public) default=$($s1.default) bypass=$($s1.bypass) ipRules=$(@($s1.ips | Where-Object { $_ }).Count); this run's Officer gone=$officerGone; lock ok=$lockOk"
    $receipt.vault = $s1; $receipt.locks = [ordered]@{ before = $locks0; after = $locksNow; same = $lockOk; windowUsed = $script:lockRestoreNeeded }
} catch { Say "ERROR reading back the vault: $($_.Exception.Message)"; $closed = $false }
$receipt.cleanup = $cleanup; $receipt.officerGone = $officerGone
$null = Save-Receipt 'IN_PROGRESS (window closed)'

$currentOk = $false
if ($closed -and $officerGone -and $lockOk -and $verified.Count -eq 2) {
    try {
        $currentOk = $true
        foreach ($n in $verified.Keys) {
            $m = SecretMeta $n
            $same = ($m -and $m.version -ceq $verified[$n] -and $m.enabled -eq $true)
            Say "${n}: current version $(if ($m) { $m.version } else { 'unreadable' }) = verified copy: $same"
            if (-not $same) { $currentOk = $false }
        }
    } catch { Say "ERROR reading the current versions: $($_.Exception.Message)"; $currentOk = $false }
}
$receipt.verified = $verified; $receipt.currentIsVerified = $currentOk; $receipt.error = $errorText; $receipt.personalKeyExposedIn = $exposure; $script:KvTok = $null
$pass = ($closed -and $officerGone -and $lockOk -and $currentOk -and $verified.Count -eq 2 -and -not $errorText)
$rs = Save-Receipt $(if ($pass) { 'PASS' } else { 'CHECK' })
Say "receipt $(Split-Path $Rp -Leaf) sha256=$rs"
if (-not $closed -or -not $officerGone -or -not $lockOk) { Say 'RESULT: CHECK - VAULT, OFFICER OR LOCK NOT BACK TO NORMAL. Tell Claude now; rollback commands are in the receipt.'; exit 1 }
Say "RESULT: $($receipt.result) ($($verified.Count) of 2 team secrets fixed and verified). Tell Claude 'done'."
