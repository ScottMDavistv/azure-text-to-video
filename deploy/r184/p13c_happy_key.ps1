<#
R184 P13c - PUT THE HAPPYWAN RENDER KEY IN THE VAULT (one new secret, one vault window; no time limit on any wait).
Scott (12-26): "I want it separate in the key vault than the existing key". New secret: teams-fal-happy-render (the same name as the
key in Fal, team dev-render). Scott pastes the key himself, ONLY into the Azure portal. The Wan 2.6 key (team-fal-render) and every
other secret stay as they are.
This is the approved p11k6_three_keys.ps1 with one target instead of three, plus two checks: the value is not the Wan 2.6 render key,
and the expiry is at most 31 days away. Same window: this PC's IP only, Scott's own sign-in, Officer role for the window only.
Check (on this PC, value in memory only, only True/False printed): exactly one new version, enabled, current, expiry set, looks like a
Fal key, not one of Scott's personal keys, not the Wan 2.6 render key the lane is
pinned to (rev 2, H4: that exact version, compared by key and by key ID). A wrong version is switched off and Scott tries again, or types STOP.
The window ALWAYS closes afterwards: IP rule removed, vault private, Officer role removed, lock unchanged, read back.
No workload gets access here (the lane is granted in P13d). No Fal call, no render, no spend.
Receipt r184-p13c-receipt-<utc>.json (+ .sha256), log r184-p13c-log-<utc>.txt.
Run:  pwsh -ExecutionPolicy Bypass -File .\p13c_happy_key.ps1            (phase 1, then asks you to type OPEN)
      pwsh -ExecutionPolicy Bypass -File .\p13c_happy_key.ps1 -CheckOnly (phase 1 only)
#>
param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rg = 'rg-video-render-prod-foundation'
$Vault = 'kv-vr-prod-41fbffdc'
$VaultId = "/subscriptions/$SubId/resourceGroups/$Rg/providers/Microsoft.KeyVault/vaults/$Vault"
$OwnerOid = 'd707e5a8-c225-40f3-a3c2-978ab90114b7'; $OwnerUpn = 'scott@smdlcc.com'
$SecretApi = '2023-07-01'
$Targets = @(
    [ordered]@{ n = 1; name = 'teams-fal-happy-render'; team = $true; what = 'the HappyWan render key ("teams-fal-happy-render" in Fal)'; expect = $null; expectEnabled = $null; word = 'HAPPY-RENDER' })
$WanName = 'team-fal-render'; $WanVersion = '5875841b00db4efbbea20e6e1b63aa1f'      # rev 2 (H4): the exact version the lane is pinned to; it must stay as it is, and must not be pasted here
$PersonalNames = @('fal-render', 'fal-billing-read', 'fal-requests-read')
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p13c-log-$Stamp.txt"
$Rp = Join-Path (Get-Location) "r184-p13c-receipt-$Stamp.json"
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
    $h = [Convert]::ToHexString([System.Security.Cryptography.SHA256]::HashData([System.Text.Encoding]::UTF8.GetBytes($t)))
    $kid = [Convert]::ToHexString([System.Security.Cryptography.SHA256]::HashData([System.Text.Encoding]::UTF8.GetBytes(($t -split ':', 2)[0]))); $t = $null    # the key ID's fingerprint
    return @{ digest = $h; keyId = $kid; looksLikeKey = $fmt }
}
function SetDisabled($name, $version) {
    # review H1 (rev 2): a wrong copy is disabled at once (a disabled version cannot be read by anyone, the collector included)
    Az-Json @('keyvault', 'secret', 'set-attributes', '--vault-name', $Vault, '--name', $name, '--version', $version, '--enabled', 'false', '--query', 'attributes.enabled') | Out-Null
}

function LanePin {
    # the lane's two render-key settings, read now (names and version only)
    $e = AzArray @('containerapp', 'job', 'show', '-g', 'rg-textvideo-r4-window', '-n', 'job-r184-lane-long', '--query', 'properties.template.containers[0].env[].{name:name,value:value}')
    $e = @($e | Where-Object { [string]$_.name -like 'STUDIO_FAL_RENDER_SECRET_*' }); $n = @($e | Where-Object { $_.name -ceq 'STUDIO_FAL_RENDER_SECRET_NAME' }); $v = @($e | Where-Object { $_.name -ceq 'STUDIO_FAL_RENDER_SECRET_VERSION' })
    if ($e.Count -ne 2 -or $n.Count -ne 1 -or $v.Count -ne 1) { throw 'the lane render-key settings are not exactly one name and one version' }
    return "$($n[0].value)@$($v[0].value)"
}
function VersionsOrNone($name) {
    # a secret that does not exist yet (team-fal-render) has no versions; the management plane says whether it exists
    if (-not (SecretMeta $name)) { return ,@() }
    return (Versions $name)
}
function PersonalDigests {
    # digests (in memory only) of the CURRENT versions of Scott's personal secrets, to refuse a personal key in a team secret
    $d = @()
    foreach ($pn in $PersonalNames) { $m = SecretMeta $pn; if ($m -and $m.enabled -eq $true) { $c = SecretCheck $pn $m.version; $d += $c.digest; $d += $c.keyId } }
    return ,$d
}

$PrevExposed = @()
# earlier P13c receipts fail CLOSED (as P11k6): unstamped, mismatched, unreadable, an unresolved hold or unchecked versions stop
foreach ($rf in @(Get-ChildItem -LiteralPath (Get-Location) -Filter 'r184-p13c-receipt-*.json' | Sort-Object Name)) {
    $sf = "$($rf.FullName).sha256"
    if (-not (Test-Path -LiteralPath $sf)) { Write-Host "STOP: $($rf.Name) has no .sha256 (interrupted write?) - tell Claude"; exit 2 }
    if ((Get-FileHash -LiteralPath $rf.FullName -Algorithm SHA256).Hash.ToLower() -ne ((Get-Content -LiteralPath $sf -Raw).Trim() -split '\s+')[0]) { Write-Host "STOP: $($rf.Name) does not match its .sha256 - tell Claude"; exit 2 }
    try { $rj = Get-Content -LiteralPath $rf.FullName -Raw | ConvertFrom-Json } catch { Write-Host "STOP: $($rf.Name) cannot be read - tell Claude"; exit 2 }
    if (($rj.PSObject.Properties['pending'] -and $rj.pending) -or ($rj.PSObject.Properties['uncertainVersions'] -and @($rj.uncertainVersions).Count -gt 0)) {
        Write-Host "STOP: $($rf.Name) has an unresolved try or unchecked versions - tell Claude"; exit 2 }
    if ($rj.PSObject.Properties['personalKeyInTeamSecret'] -and @($rj.personalKeyInTeamSecret).Count -gt 0) { $PrevExposed += @($rj.personalKeyInTeamSecret) }
}
if ($PrevExposed.Count) {
    # review H1 (rev 2): a personal key once placed in a team secret blocks every later run until Scott confirms rotation
    Write-Host "An earlier run found one of YOUR personal keys in $(@($PrevExposed) -join ', ')."
    $rot = Read-Host 'Type ROTATED only after that personal key was revoked/rotated in Fal (anything else stops)'
    if ($rot -cne 'ROTATED') { $rot = $null; Write-Host 'STOP: rotation not confirmed'; exit 2 }
    $rot = $null
}
$receipt = [ordered]@{ step = 'p13c-happy-key'; utc = $Stamp; secrets = @($Targets | ForEach-Object { $_.name }); rollback = @(); tries = @()
                       pending = $null; uncertainVersions = @(); personalKeyInTeamSecret = @()
                       ownerDecisions = @('window without time limit (Scott 12-23)', 'separate secret for HappyWan (Scott 12-26)') }

# ------------------------------------------------------------------ phase 1 (read-only)
try {
Say "== P13c PHASE 1 (read-only). Log: $Log =="
if ((az account show --subscription $SubId --query id -o tsv) -ne $SubId) { Stop-Here 'cannot read the Video Render subscription' }
$me = Az-Json @('ad', 'signed-in-user', 'show', '--query', '{id:id,upn:userPrincipalName}')
if ($me.id -ne $OwnerOid -or (Lower $me.upn) -ne $OwnerUpn) { Stop-Here "signed in as $($me.upn), not the approved owner" }
$s0 = VaultState
Say "vault: public=$($s0.public) default=$($s0.default) bypass=$($s0.bypass) ipRules=$(@($s0.ips | Where-Object { $_ }).Count) rbac=$($s0.rbac)"
if (-not (IsClosed $s0)) { Stop-Here 'the vault is not private in RBAC mode with no IP rules' }
if ((OfficerCount) -ne 0) { Stop-Here 'Scott already has a Key Vault Secrets Officer assignment on the vault' }
$before = [ordered]@{}
foreach ($t in $Targets) {
    $m0 = SecretMeta $t.name
    if ($m0) { Say "$($t.name): current version $($m0.version) created $($m0.created.ToString('o')) enabled=$($m0.enabled)"; $before[$t.name] = $m0.version }
    else { Say "$($t.name): does not exist yet (it will be created)"; $before[$t.name] = $null }
    $cur = $(if ($m0) { $m0.version } else { $null }); $en = $(if ($m0) { $m0.enabled } else { $null })
    if ($cur -cne $t.expect -or $en -ne $t.expectEnabled) { Stop-Here "$($t.name) is not in the agreed starting state (expected $(if ($t.expect) { "$($t.expect.Substring(0,8)) enabled=$($t.expectEnabled)" } else { 'not to exist' })) - tell Claude" }
}
$locks0 = LockSet
if ($locks0.Count -gt 1) { Stop-Here "unexpected locks on $Rg ($($locks0.Count))" }
if ($locks0.Count -eq 1 -and (Lower $locks0[0].id) -ne (Lower "/subscriptions/$SubId/resourceGroups/$Rg/providers/Microsoft.Authorization/locks/$($locks0[0].name)")) {
    Stop-Here "the lock on $Rg is not a resource-group-level lock" }
$wan0 = SecretMeta $WanName
if (-not $wan0 -or $wan0.enabled -ne $true -or $wan0.version -cne $WanVersion) { Stop-Here "$WanName is not at the lane's exact version $($WanVersion.Substring(0,8)), enabled" }
if ((LanePin) -cne "$WanName@$WanVersion") { Stop-Here "the lane is not pinned to $WanName version $($WanVersion.Substring(0,8))" }
Say "${WanName}: exactly the lane's pinned version $WanVersion"
$receipt.before = [ordered]@{ vault = $s0; current = $before; wan = $wan0.version; locks = $locks0 }
} catch { Stop-Here "phase 1 could not complete: $($_.Exception.Message)" }
if ($CheckOnly) { Say 'PHASE 1 PASS (check only). Nothing changed.'; exit 0 }

Say 'PHASE 1 PASS.'
$answer = Read-Host 'Type OPEN to open the vault window for this PC (anything else stops, nothing changed)'
$accepted = ($answer -ceq 'OPEN'); $answer = $null
Say "operator OPEN accepted = $accepted"
if (-not $accepted) { Stop-Here 'not opened' }

# ------------------------------------------------------------------ phase 2: window (no time limit)
$openedAt = (Get-Date).ToUniversalTime()
$AssignName = [guid]::NewGuid().ToString()
$OfficerId = "$VaultId/providers/Microsoft.Authorization/roleAssignments/$AssignName"
$myIp = $null; $grantAttempted = $false; $errorText = $null; $cleanup = [ordered]@{}; $script:lockRestoreNeeded = $false
$script:KvTok = $null; $checkedAll = [ordered]@{}; $pending = $null; $uncertain = @()
try {
    if (-not (IsClosed (VaultState))) { throw 'the vault changed since phase 1' }
    if ((OfficerCount) -ne 0) { throw 'an Officer assignment appeared since phase 1' }
    $me2 = Az-Json @('ad', 'signed-in-user', 'show', '--query', '{id:id,upn:userPrincipalName}')
    if ($me2.id -ne $OwnerOid) { throw 'the signed-in user changed since phase 1' }
    foreach ($t in $Targets) { $mm = SecretMeta $t.name; if ($(if ($mm) { $mm.version } else { $null }) -cne $before[$t.name]) { throw "$($t.name) changed since phase 1" } }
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
    Say "window OPEN for $myIp/32 (Officer assignment $AssignName for $OwnerUpn); waiting for access - no time limit (usually 1-5 minutes)"
    $n = 0
    while ($true) { try { $null = Versions 'fal-billing-read'; break } catch { $n++; if ($n % 3 -eq 0) { Say "  still waiting for access ($([int]((Get-Date).ToUniversalTime() - $openedAt).TotalMinutes) min)" }; Start-Sleep -Seconds 20 } }
    Say 'access ready. Take as long as you need - the script waits for you.'
    Say 'Never paste a key here in PowerShell. Paste keys only into the portal''s "Secret value" box.'
    foreach ($t in $Targets) {
        $checked = $null; $try = 0
        while (-not $checked) {
            $try++
            if (-not $pending) {
                # a new hold is only taken once the previous try is reconciled; an unresolved hold is never replaced
                $mm = SecretMeta $t.name
                if ($try -eq 1 -and ($(if ($mm) { $mm.version } else { $null }) -cne $t.expect)) { throw "$($t.name) changed before its step (state drift)" }
                $vlB = VersionsOrNone $t.name; $beforeIds = @($vlB | ForEach-Object { $_.version })   # assign first: a function's array output must not be piped directly
                $stepStart = (Get-Date).ToUniversalTime().AddSeconds(-30)
                $pending = @{ target = $t.name; beforeIds = $beforeIds }
                $receipt.pending = [ordered]@{ target = $t.name; beforeIds = $beforeIds; since = (Get-Date).ToUniversalTime().ToString('o') }
                $null = Save-Receipt "IN_PROGRESS (key $($t.n) try $try pending)"
            }
            $exists = ($pending.beforeIds.Count -gt 0 -or $null -ne (SecretMeta $t.name))
            Say "KEY $($t.n) of 1 (try $try) - $($t.name) - $($t.what). In the Azure portal: Key vaults > $Vault > Objects > Secrets:"
            if ($exists) { Say "  1. click $($t.name) > + New Version" }
            else { Say "  1. click + Generate/Import > Upload options: Manual > Name: $($t.name)" }
            Say "  2. Secret value: paste $($t.what) (it looks like id:secret)."
            Say '  3. Tick "Set expiration date" and pick 2027-01-25, the key''s expiry date in Fal. Enabled: Yes. Create.'
            # review H2 (rev 2): for a TEAM key you confirm its role and account by typing a role word (owner attestation); the
            # account binding is then proven by the read-only collector check (P11k3) BEFORE any workload is pointed at it
            $prompt = $(if ($t.team) { "Type $($t.word) to confirm you pasted $($t.what) from the TEAM Fal account and checked its settings in the Fal dashboard, or STOP" } else { "Type DONE when $($t.name) is saved, or STOP" })
            $d = Read-Host "$prompt (no time limit)"
            $isDone = ($d -ceq $t.word); $isStop = ($d -ceq 'STOP'); $d = $null
            Say "operator answer (key $($t.n), try $try): DONE=$isDone STOP=$isStop"
            if ($isStop) {
                $vlS = VersionsOrNone $t.name; $leftovers = @($vlS | Where-Object { $_.version -notin $pending.beforeIds })
                if ($leftovers.Count -eq 0) { $pending = $null; $receipt.pending = $null; $null = Save-Receipt 'IN_PROGRESS (stopped, nothing new)' }
                throw 'operator stopped'
            }
            if (-not $isDone) { Say "  please type $($t.word) or STOP"; $try--; continue }
            $after = VersionsOrNone $t.name
            $new = @($after | Where-Object { $_.version -notin $pending.beforeIds })
            if ($new.Count -eq 0) { Say '  no new version found yet - save it in the portal, then type DONE again'; $try--; continue }
            if ($new.Count -ne 1) { throw "$($t.name): expected exactly 1 new version, found $($new.Count) (left as they are; tell Claude)" }
            $latest = @($after | Sort-Object { $_.created } -Descending)[0]
            $nv = $new[0]
            $now = (Get-Date).ToUniversalTime()
            $metaOk = ($nv.enabled -and $nv.created -ge $stepStart -and $latest.version -ceq $nv.version -and $null -ne $nv.expires -and $nv.expires -gt $now.AddDays(1) -and $nv.expires -le $now.AddDays(31))
            $chk = SecretCheck $t.name $nv.version
            $personal = $false
            if ($t.team) { $pd = PersonalDigests; $personal = ($pd -contains $chk.digest -or $pd -contains $chk.keyId); $pd = $null }
            # rev 2 (H4): against the lane's EXACT pinned version: neither the same key nor the same key ID, and that version still in place
            $wm = SecretMeta $WanName
            if (-not $wm -or $wm.version -cne $WanVersion -or $wm.enabled -ne $true -or (LanePin) -cne "$WanName@$WanVersion") { throw "$WanName or the lane's pin changed during the window; the new version was not accepted" }
            $wk = SecretCheck $WanName $WanVersion
            $isWan = ($wk.digest -ceq $chk.digest -or $wk.keyId -ceq $chk.keyId); $wk = $null
            $chk.digest = $null; $chk.keyId = $null
            if ($personal) {
                $receipt.personalKeyInTeamSecret += $t.name
                $null = Save-Receipt "IN_PROGRESS (key $($t.n) personal key in team secret recorded)"
            }
            Say "  new version $($nv.version): enabled/current/future expiry = $metaOk; looks like a Fal key = $($chk.looksLikeKey)$(if ($t.team) { "; NOT one of your personal keys = $(-not $personal)" }); NOT the Wan 2.6 key = $(-not $isWan)"
            $receipt.tries += [ordered]@{ key = $t.n; secret = $t.name; try = $try; newVersion = $nv.version; metaOk = $metaOk; looksLikeKey = $chk.looksLikeKey; personalKeyInTeam = $personal; wanKey = $isWan
                                          expires = $(if ($nv.expires) { $nv.expires.ToString('o') }) }
            if ($metaOk -and $chk.looksLikeKey -and -not $personal -and -not $isWan) {
                $checked = $nv.version; $checkedAll[$t.name] = $nv.version
                $pending = $null; $receipt.pending = $null; $receipt.checked = $checkedAll; $null = Save-Receipt "IN_PROGRESS (key $($t.n) checked)"
                Say "  KEY $($t.n) OK - $($t.name) is version $($nv.version)."
            } else {
                SetDisabled $t.name $nv.version
                $conf = $false
                for ($i = 1; $i -le 12 -and -not $conf; $i++) {      # complete re-read: rejected version disabled, no other new version
                    $all = VersionsOrNone $t.name
                    $cv = @($all | Where-Object { $_.version -ceq $nv.version })
                    $others = @($all | Where-Object { $_.version -notin $pending.beforeIds -and $_.version -cne $nv.version })
                    $conf = ($cv.Count -eq 1 -and $cv[0].enabled -eq $false -and $others.Count -eq 0); if (-not $conf) { Start-Sleep -Seconds 5 }
                }
                if (-not $conf) { throw "$($t.name): the wrong version $($nv.version) could not be confirmed switched off (tell Claude)" }
                $pending = $null; $receipt.pending = $null; $null = Save-Receipt "IN_PROGRESS (key $($t.n) try $try switched off)"
                if ($personal) {
                    Say "  WARNING: that was one of YOUR personal keys, in a TEAM secret. It is switched off, but switching off is not revoking it."
                    throw "a personal key was placed in $($t.name) (stopped; rotate that personal key in Fal, then tell Claude)"
                }
                Say "  that version is NOT right and is now switched off (confirmed). Add another version and confirm again."
            }
        }
    }
} catch {
    $errorText = $_.Exception.Message
    Say "ERROR: $errorText"
    if ($pending) {
        try { $vlC = VersionsOrNone $pending.target; foreach ($nx in @($vlC | Where-Object { $_.version -notin $pending.beforeIds })) {
                  $uncertain += [ordered]@{ secret = $pending.target; version = $nx.version; enabled = $nx.enabled }; Say "  UNCHECKED new version $($pending.target)@$($nx.version) (enabled=$($nx.enabled)) - left as is; tell Claude" } }
        catch { $uncertain += [ordered]@{ secret = $pending.target; version = 'unknown'; enabled = $null } }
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

$currentOk = $true
if ($closed -and $officerGone -and $lockOk) {
    foreach ($t in $Targets) {
        if (-not $checkedAll.Contains($t.name)) { Say "$($t.name): not updated in this run"; $currentOk = $false; continue }
        try { $m = SecretMeta $t.name; $ok1 = ($m -and $m.version -ceq $checkedAll[$t.name] -and $m.enabled -eq $true)
              Say "$($t.name): current version $(if ($m) { $m.version } else { 'unreadable' }) = checked version: $ok1"; if (-not $ok1) { $currentOk = $false } }
        catch { Say "ERROR reading $($t.name): $($_.Exception.Message)"; $currentOk = $false }
    }
    try { $wm = SecretMeta $WanName; $wk = ($wm -and $wm.version -ceq $WanVersion -and $wm.enabled -eq $true); Say "$WanName unchanged: $wk"; if (-not $wk) { $currentOk = $false } } catch { $currentOk = $false }
} else { $currentOk = $false }
$script:KvTok = $null
$receipt.checked = $checkedAll; $receipt.currentIsChecked = $currentOk; $receipt.error = $errorText
$pass = ($closed -and $officerGone -and $lockOk -and $currentOk -and -not $errorText -and @($receipt.personalKeyInTeamSecret).Count -eq 0)
$rs = Save-Receipt $(if ($pass) { 'PASS' } else { 'CHECK' })
Say "receipt $(Split-Path $Rp -Leaf) sha256=$rs"
if (-not $closed -or -not $officerGone -or -not $lockOk) { Say 'RESULT: CHECK - VAULT, OFFICER OR LOCK NOT BACK TO NORMAL. Tell Claude now; rollback commands are in the receipt.'; exit 1 }
Say "RESULT: $($receipt.result) ($($checkedAll.Count) of 1 key stored and checked). Tell Claude 'done'."
