<#
R184 P11d - TEAM RENDER KEY into the vault (new secret team-fal-render; fal-render is Scott's personal key and is never touched), lane-only read grant, version pin. KEEPS THE PAUSE (it touches a key).
Rev 7 (review of rev 6): the P11j check JSON is parsed and every field type-checked; role and group lists must be genuine
arrays (null/blank/malformed stops).
Rev 6 (review of rev 5): the P11j receipt must be the exact step, commit 82bb700, matching digests and check evidence;
group-derived role assignments (transitive Graph getMemberGroups) count as vault access, unreadable = stop; team-fal-render
re-checked absent right after OPEN.
Rev 5 (12-22 live: fal-render already holds Scott's personal key): new secret team-fal-render only (must not exist yet);
lane must be on the P11j image (from its PASS receipt); sets STUDIO_FAL_RENDER_SECRET_NAME=team-fal-render with the version.
Rev 4 (review of e641ce9): only a resource-group-scope lock may be removed/recreated; full lock signature re-compared
immediately before the delete.
Rev 3 (review of af41f5d): lock restoration owned before the delete and the whole lock set compared at the end; RBAC mode in
every closed-state proof; writer URL, audience and environment pinned on the lane.
Rev 2 (ChatGPT review of 221651c, 4 Highs): cleanup owned from before the first change and every step attempted on its own;
exact pre-chosen Officer assignment ID and exact IP rule; Scott's approved object ID pinned; vault and Officer re-checked right
before opening; the exact approved lane workload pinned (image, command, identity, ledger settings) with no other execution in
flight and no inherited vault access; only the version setting may change on the lane; operator answers never logged.

Run it only after the baseline is set (done 12-22 18:43 MT) and while both ledger stops are latched. Storing the key does NOT
let anything render: dispatch stays stopped until activation, re-verification and Resume, each confirmed by Scott in Studio.

BEFORE running (Scott, in the Fal dashboard, team dev-render) - create ONE new API key:
  - type Custom; permission ONLY models:requests:submit; allowed model ONLY wan/v2.6/text-to-video;
  - IP allowlist ONLY 168.62.61.140; expiry 30 days or less;
  - copy the key (shown once) and note its key ID (the part before ':'). Never paste the key into PowerShell or the chat.

PHASE 1 (read-only): signed in as scott@smdlcc.com (object d707e5a8-...); vault private, RBAC mode, no IP rules, no Officer
  role for Scott; secret team-fal-render must not exist yet; lane job job-r184-lane-long exactly as approved (Manual, P11j image from its
  PASS receipt, command python ledger_worker_main.py, identity id-vr-prod-lane-long, ledger settings, no render-key
  version), no lane execution in flight; the lane identity has NO role at the vault or any scope above or below it; no other job
  has a render-key version; at most one lock on the vault's resource group (recorded by ID).
PHASE 2 (after you type OPEN; re-checks the vault, Officer and lane first):
  1. writes a partial receipt with the exact rollback commands; grants YOU "Key Vault Secrets Officer" on the vault under a
     pre-chosen assignment ID and opens the vault to THIS PC's public IP /32 only;
  2. PAUSES: in the Azure portal (Key vaults > kv-vr-prod-41fbffdc > Objects > Secrets) create the NEW secret team-fal-render, paste the key as the value, set an EXPIRATION DATE 30 days or less from today; then type DONE here;
  3. ALWAYS, each step tried on its own: removes this run's IP rule, sets the vault private, removes this run's Officer
     assignment (lock window if needed, the SAME lock restored and read back), reads everything back;
  4. only if the vault is closed and this run's grant is gone: reads team-fal-render's metadata (never its value): a NEW enabled
     version created in this window, expiring in 31 days or less; re-checks the lane (unchanged, nothing in flight, no vault
     roles); grants the lane "Key Vault Secrets User" on THAT ONE SECRET; sets STUDIO_FAL_RENDER_SECRET_VERSION on the lane;
     verifies the only lane change is that one setting and the only lane vault role is that grant.
Receipt r184-p11d-receipt-<utc>.json (+ .sha256), log r184-p11d-log-<utc>.txt. No key value is ever read, printed or stored.

Run:  pwsh -ExecutionPolicy Bypass -File .\p11d_render_key_vault.ps1            (phase 1, then asks you to type OPEN)
      pwsh -ExecutionPolicy Bypass -File .\p11d_render_key_vault.ps1 -CheckOnly (phase 1 only)
#>
param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rg = 'rg-video-render-prod-foundation'; $Rt = 'rg-textvideo-r4-window'
$Vault = 'kv-vr-prod-41fbffdc'
$VaultId = "/subscriptions/$SubId/resourceGroups/$Rg/providers/Microsoft.KeyVault/vaults/$Vault"
$Secret = 'team-fal-render'; $SecretScope = "$VaultId/secrets/$Secret"     # rev 5: 'fal-render' holds Scott's personal key - never touched
$OwnerOid = 'd707e5a8-c225-40f3-a3c2-978ab90114b7'; $OwnerUpn = 'scott@smdlcc.com'      # LEDGER_OWNER_OIDS (P6c)
$Lane = 'job-r184-lane-long'; $LaneClient = 'ce476182-84be-499c-a3a5-2666fd02a3f6'
$LaneIdentity = "/subscriptions/$SubId/resourcegroups/$Rt/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-vr-prod-lane-long"
# rev 5: the lane must be on the P11j worker (render secret name setting). Its image comes from the newest PASS P11j receipt
# whose .sha256 matches; without one the script stops before anything changes.
$LaneImage = $null
foreach ($rf in @(Get-ChildItem -LiteralPath (Get-Location) -Filter 'r184-p11j-receipt-*.json' | Sort-Object Name -Descending)) {
    $sf = "$($rf.FullName).sha256"
    if (-not (Test-Path -LiteralPath $sf)) { continue }
    if ((Get-FileHash -LiteralPath $rf.FullName -Algorithm SHA256).Hash.ToLower() -ne ((Get-Content -LiteralPath $sf -Raw).Trim() -split '\s+')[0]) { continue }
    $rj = Get-Content -LiteralPath $rf.FullName -Raw | ConvertFrom-Json
    # review H: the exact P11j step, approved source, matching job/check digests and the check evidence - not just PASS
    $img = [string]$rj.newImage; $dg = $(if ($img -match '@(sha256:[0-9a-f]{64})$') { $Matches[1] } else { '' })
    $chk = $(if ($rj.PSObject.Properties['check']) { $rj.check } else { $null })
    $line = $(if ($chk -and $chk.PSObject.Properties['line']) { [string]$chk.line } else { '' })
    $pc = $null
    if ($line -match 'R184P11JCHECK\s+(\{.*\})\s*$') { try { $pc = $Matches[1] | ConvertFrom-Json } catch { $pc = $null } }
    $pcOk = ($null -ne $pc -and $pc.PSObject.Properties['pass'] -and $pc.pass -is [bool] -and $pc.pass -eq $true `
             -and $pc.PSObject.Properties['job'] -and $pc.job -ceq 'lane' `
             -and $pc.PSObject.Properties['renderNameSetting'] -and $pc.renderNameSetting -ceq 'team-fal-render' `
             -and $pc.PSObject.Properties['deploymentDigest'] -and $pc.deploymentDigest -ceq $dg `
             -and $pc.PSObject.Properties['roles'] -and $pc.roles -is [System.Array] -and $pc.roles.Count -eq 1 -and $pc.roles[0] -ceq 'Ledger.DispatchLong' `
             -and $pc.PSObject.Properties['writer'] -and $pc.writer -ceq 'protocol and inventory ok')
    if ($rj.step -ceq 'p11j-lane-render-name' -and $rj.commit -ceq '82bb70058f49322ce90983fcca5a654af66825bc' -and $rj.result -ceq 'PASS' `
        -and $img -match '^acrv437adb5497afca\.azurecr\.io/v43/1e5950bf27ef/worker@sha256:[0-9a-f]{64}$' `
        -and $rj.job.image -ceq $img -and $rj.job.deploymentDigest -ceq $dg -and $rj.job.trigger -ceq 'Manual' `
        -and $chk.ok -eq $true -and $chk.status -ceq 'Succeeded' -and $pcOk) {                     # review H: the parsed P11j report
        $LaneImage = $img; break }
}
$LaneDigest = $(if ($LaneImage) { ($LaneImage -split '@')[1] } else { '' })
$LanePins = [ordered]@{
    AZURE_CLIENT_ID = $LaneClient; STUDIO_FAL_RENDER_CLIENT_ID = $LaneClient; STUDIO_FAL_VAULT_NAME = $Vault
    LEDGER_LANE = 'long-video'; LEDGER_ACCOUNT_FP = 'fal-e4485d481c5bbf538b79d0fa'
    LEDGER_INVENTORY_DIGEST = 'ad570deb0db39180ca647172766cb52106989b48b8e1373e32c4e07ed676e408'
    LEDGER_DEPLOYMENT_IMAGE_DIGEST = $LaneDigest
    LEDGER_WRITER_URL = 'https://ca-vr-prod-ledger-writer.internal.livelystone-efc4330f.eastus.azurecontainerapps.io'
    LEDGER_WRITER_AUDIENCE = 'api://b84822b9-6591-453f-ab57-3732c37f0af0'; LEDGER_ENVIRONMENT = 'prod' }
$OtherJobs = @('job-r184-collector', 'job-r184-settlement', 'job-r184-adopter')
$Setting = 'STUDIO_FAL_RENDER_SECRET_VERSION'; $NameSetting = 'STUDIO_FAL_RENDER_SECRET_NAME'; $MaxDays = 31; $ArmApi = '2024-03-01'
$Terminal = @('Succeeded', 'Failed', 'Stopped', 'Degraded')
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p11d-log-$Stamp.txt"
$Rp = Join-Path (Get-Location) "r184-p11d-receipt-$Stamp.json"
function Say($m) { $line = "[{0:u}] {1}" -f (Get-Date).ToUniversalTime(), $m; Write-Host $line; Add-Content -LiteralPath $Log -Value $line -Encoding utf8 }
function Stop-Here($m) { Say "STOP: $m"; Say "RESULT: STOPPED (nothing was changed). Tell Claude 'done'."; exit 2 }
function Az-Json([string[]]$A, [switch]$AllowFail) {
    if ($A[0] -notin @('rest', 'ad') -and $A -notcontains '--subscription') { $A = @($A + @('--subscription', $SubId)) }   # 'az ad' takes no --subscription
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
    '{public:properties.publicNetworkAccess,default:properties.networkAcls.defaultAction,bypass:properties.networkAcls.bypass,ips:properties.networkAcls.ipRules[].value,rbac:properties.enableRbacAuthorization}')) }
function IsClosed($s) { return ($null -ne $s -and $s.public -eq 'Disabled' -and $s.default -eq 'Deny' -and $s.bypass -eq 'None' -and $s.rbac -eq $true -and @($s.ips | Where-Object { $_ }).Count -eq 0) }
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
function Lower($x) { return ([string]$x).ToLowerInvariant() }
function VaultRelated($scope) {
    # a scope that contains the vault (subscription, resource group, the vault itself) or lies inside it (secrets)
    $raw = Lower $scope
    if ($raw -eq '/' -or $raw.StartsWith('/providers/microsoft.management/managementgroups')) { return $true }   # tenant root / management group
    $s = $raw.TrimEnd('/'); $v = Lower $VaultId
    if (-not $s) { return $false }
    return ($s -eq '/' -or $v -eq $s -or $v.StartsWith("$s/") -or $s.StartsWith("$v/"))
}
function AzArray([string[]]$A) {
    # review H: the CLI output must be a genuine JSON array ("[]" is valid); null, blank or malformed output throws
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --output json --only-show-errors 2>$errFile; $code = $LASTEXITCODE
          $err = Get-Content -Raw -Path $errFile -ErrorAction SilentlyContinue }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { throw "az $($A[0..([Math]::Min(3,$A.Count-1))] -join ' ') failed: $err" }
    $t = ($out | Out-String).Trim()
    if (-not $t.StartsWith('[')) { throw "az $($A[0..([Math]::Min(3,$A.Count-1))] -join ' ') did not return a JSON array" }
    $arr = ConvertFrom-Json -InputObject $t -NoEnumerate
    if ($arr -isnot [System.Array]) { throw 'role list is not an array' }
    return ,$arr
}
function RoleList($assignee) {
    $arr = AzArray @('role', 'assignment', 'list', '--assignee', $assignee, '--all', '--include-inherited', '--subscription', $SubId,
                     '--query', '[].{id:id,name:name,scope:scope,role:roleDefinitionName}')
    foreach ($x in $arr) { if ($null -eq $x -or -not $x.PSObject.Properties['scope'] -or -not $x.scope) { throw 'malformed role assignment' } }
    return ,$arr
}
function RolesFor($principal) {
    # direct and ancestor-scope assignments of the principal, plus those of EVERY group it belongs to (transitively).
    # Fails closed: unreadable, null or malformed membership or role lists throw; the caller treats that as a stop.
    $all = [System.Collections.Generic.List[object]]::new()
    foreach ($x in (RoleList $principal)) { $all.Add($x) }
    $g = Az-Json @('rest', '--method', 'post', '--url', "https://graph.microsoft.com/v1.0/servicePrincipals/$principal/getMemberGroups",
                   '--headers', 'Content-Type=application/json', '--body', '{"securityEnabledOnly":false}')
    if ($null -eq $g -or -not $g.PSObject.Properties['value'] -or $g.value -isnot [System.Array]) {
        throw 'could not read the identity''s group memberships as an array' }        # {"value":[]} is an empty array; null is not
    $groups = @($g.value)
    foreach ($id in $groups) {
        if ($id -isnot [string] -or $id -notmatch '^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$') { throw 'malformed group membership' }
        foreach ($x in (RoleList $id)) { $all.Add($x) }
    }
    $script:LaneGroups = $groups
    return @($all | Where-Object { VaultRelated $_.scope })
}
function OfficerCount { return @(Az-Json @('role', 'assignment', 'list', '--scope', $VaultId, '--assignee', $OwnerOid, '--role', 'Key Vault Secrets Officer', '--query', '[].id') | Where-Object { $_ }).Count }
function InFlight($job) {
    return @(Az-Json @('containerapp', 'job', 'execution', 'list', '-g', $Rt, '-n', $job, '--query', '[].{name:name,status:properties.status}') |
             Where-Object { $_ -and $_.status -notin $Terminal })
}
function LaneProblem($lj) {
    $c = @($lj.properties.template.containers)
    $ids = @($lj.identity.userAssignedIdentities.PSObject.Properties.Name)
    if ($lj.properties.configuration.triggerType -ne 'Manual' -or $c.Count -ne 1 -or $c[0].image -cne $LaneImage) { return 'trigger, container or image' }
    if ((@($c[0].command) -join ' ') -cne 'python ledger_worker_main.py') { return 'command' }
    if ($ids.Count -ne 1 -or (Lower $ids[0]) -ne (Lower $LaneIdentity) -or [string]$lj.identity.userAssignedIdentities.($ids[0]).clientId -ne $LaneClient) { return 'identity' }
    foreach ($n in $LanePins.Keys) { if ((EnvVal $c[0].env $n) -cne $LanePins[$n]) { return "setting $n" } }
    return $null
}
function LaneSnap($lj, [switch]$WithoutSetting) {
    $copy = [ordered]@{ template = $lj.properties.template; configuration = $lj.properties.configuration; identity = $lj.identity }
    $p = $copy | ConvertTo-Json -Depth 40 | ConvertFrom-Json
    if ($WithoutSetting) { $p.template.containers[0].env = @($p.template.containers[0].env | Where-Object { $_.name -notin @($Setting, $NameSetting) }) }
    return ($p | ConvertTo-Json -Depth 40 -Compress)
}
function LockSet { return @(Az-Json @('lock', 'list', '-g', $Rg, '--query', '[].{id:id,name:name,level:level,notes:notes}') | Where-Object { $_ }) }
function LockSig($set) { return (@($set | Sort-Object id | ForEach-Object { "$(Lower $_.id)|$($_.level)|$($_.notes)" }) -join ';') }
function Save-Receipt($result) {
    $receipt.result = $result
    $receipt | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $Rp -Encoding utf8NoBOM
    $rs = (Get-FileHash -LiteralPath $Rp -Algorithm SHA256).Hash.ToLower()
    "$rs  $(Split-Path $Rp -Leaf)" | Set-Content -LiteralPath "$Rp.sha256" -Encoding ascii
    return $rs
}

$receipt = [ordered]@{ step = 'p11d-render-key-vault'; utc = $Stamp; secret = $Secret; lane = $Lane; rollback = @() }

# ------------------------------------------------------------------ phase 1 (read-only)
Say "== P11d PHASE 1 (read-only). Log: $Log =="
if ((az account show --subscription $SubId --query id -o tsv) -ne $SubId) { Stop-Here 'cannot read the Video Render subscription' }
if (-not $LaneImage) { Stop-Here 'no PASS P11j receipt in this folder (run p11j_lane_render_name.ps1 first)' }
$me = Az-Json @('ad', 'signed-in-user', 'show', '--query', '{id:id,upn:userPrincipalName}')
if ($me.id -ne $OwnerOid -or (Lower $me.upn) -ne $OwnerUpn) { Stop-Here "signed in as $($me.upn), not the approved owner" }
$s0 = VaultState
Say "vault: public=$($s0.public) default=$($s0.default) bypass=$($s0.bypass) ipRules=$(@($s0.ips | Where-Object { $_ }).Count) rbac=$($s0.rbac)"
if (-not (IsClosed $s0)) { Stop-Here 'the vault is not private in RBAC mode with no IP rules' }
if ((OfficerCount) -ne 0) { Stop-Here 'Scott already has a Key Vault Secrets Officer assignment on the vault' }
$m0 = SecretMeta
$v0 = $(if ($m0) { ([string]$m0.uri -split '/')[-1] } else { $null })
Say "secret ${Secret}: $(if ($m0) { "EXISTS (version $v0)" } else { 'does not exist yet' })"
if ($m0) { Stop-Here "secret $Secret already exists; this script only creates it" }
$lj = JobGet $Lane
$bad = LaneProblem $lj
if ($bad) { Stop-Here "the lane job is not the approved workload ($bad)" }
if ((EnvVal $lj.properties.template.containers[0].env $Setting) -or @($lj.properties.template.containers[0].env | Where-Object { $_ -and $_.name -eq $NameSetting }).Count) { Stop-Here 'the lane already has a render-key version or name' }
$LanePrincipal = [string]$lj.identity.userAssignedIdentities.(@($lj.identity.userAssignedIdentities.PSObject.Properties.Name)[0]).principalId
$snapLane = LaneSnap $lj
Say "$Lane approved workload verified (Manual, P11j image $($LaneDigest.Substring(7,12))..., command, identity principal $LanePrincipal, ledger settings)"
$fl = @(InFlight $Lane)
if ($fl.Count) { Stop-Here "a lane execution is in flight ($($fl[0].name) $($fl[0].status))" }
$r0 = @(RolesFor $LanePrincipal)
Say "lane roles at, above or below the vault (direct, inherited and via $(@($script:LaneGroups).Count) groups): $($r0.Count)"
if ($r0.Count) { Stop-Here "the lane identity already has vault access ($(@($r0 | ForEach-Object { "$($_.role)@$($_.scope)" }) -join '; '))" }
foreach ($jn in $OtherJobs) { if (EnvVal (JobGet $jn).properties.template.containers[0].env $Setting) { Stop-Here "$jn has a render-key version" } }
Say 'other jobs: no render-key version'
$locks0 = @(LockSet)
if ($locks0.Count -gt 1) { Stop-Here "unexpected locks on $Rg ($($locks0.Count))" }
if ($locks0.Count -eq 1 -and (Lower $locks0[0].id) -ne (Lower "/subscriptions/$SubId/resourceGroups/$Rg/providers/Microsoft.Authorization/locks/$($locks0[0].name)")) {
    Stop-Here "the lock on $Rg is not a resource-group-level lock ($($locks0[0].id))" }      # rev 4: only an RG-scope lock may be removed and recreated
$receipt.before = [ordered]@{ vault = $s0; secretVersion = $v0; lanePrincipal = $LanePrincipal; laneRoles = $r0; locks = $locks0 }
if ($CheckOnly) { Say 'PHASE 1 PASS (check only). Nothing changed.'; exit 0 }

Say 'PHASE 1 PASS.'
Say 'Have the render key ready (Custom, models:requests:submit only, wan/v2.6/text-to-video only, IP 168.62.61.140 only, <= 30 days).'
$answer = Read-Host 'Type OPEN to open the vault window for this PC (anything else stops, nothing changed)'
$accepted = ($answer -ceq 'OPEN'); $answer = $null                       # H4: the answer itself is never logged
Say "operator OPEN accepted = $accepted"
if (-not $accepted) { Stop-Here 'not opened' }

# ------------------------------------------------------------------ phase 2
$openedAt = (Get-Date).ToUniversalTime()
$AssignName = [guid]::NewGuid().ToString()
$OfficerId = "$VaultId/providers/Microsoft.Authorization/roleAssignments/$AssignName"
$myIp = $null; $grantAttempted = $false; $errorText = $null; $cleanup = [ordered]@{}; $script:lockRestoreNeeded = $false
try {
    # H2: re-check right before opening: vault, Officer, lane unchanged
    if (-not (IsClosed (VaultState))) { throw 'the vault changed since phase 1' }
    if ((OfficerCount) -ne 0) { throw 'an Officer assignment appeared since phase 1' }
    if (SecretMeta) { throw "secret $Secret appeared since phase 1" }
    if ((LaneSnap (JobGet $Lane)) -cne $snapLane) { throw 'the lane job changed since phase 1' }
    $myIp = (Invoke-RestMethod -Uri 'https://api.ipify.org' -TimeoutSec 15).Trim()
    if ($myIp -notmatch '^\d{1,3}(\.\d{1,3}){3}$') { $myIp = $null; throw "could not read this PC's public IPv4" }
    $receipt.window = [ordered]@{ officerAssignment = $OfficerId; ipRule = "$myIp/32"; openedAt = $openedAt.ToString('o') }
    $receipt.rollback = @("az role assignment delete --ids $OfficerId",
                          "az keyvault network-rule remove -n $Vault -g $Rg --ip-address $myIp/32",
                          "az keyvault update -n $Vault -g $Rg --public-network-access Disabled --default-action Deny --bypass None")
    $null = Save-Receipt 'IN_PROGRESS (window opening)'
    $grantAttempted = $true                                    # H1: cleanup is owned from here on, even if the create fails
    Az-Json @('role', 'assignment', 'create', '--name', $AssignName, '--assignee-object-id', $OwnerOid, '--assignee-principal-type', 'User',
              '--role', 'Key Vault Secrets Officer', '--scope', $VaultId, '--query', 'id') | Out-Null
    Az-Json @('keyvault', 'update', '-n', $Vault, '-g', $Rg, '--public-network-access', 'Enabled', '--default-action', 'Deny', '--bypass', 'None') | Out-Null
    Az-Json @('keyvault', 'network-rule', 'add', '-n', $Vault, '-g', $Rg, '--ip-address', "$myIp/32") | Out-Null
    Say "window OPEN for $myIp/32 (Officer assignment $AssignName for $OwnerUpn); role changes can take 1-5 minutes"
    Say "NOW, in the Azure portal: Key vaults > $Vault > Objects > Secrets > + Generate/Import, Name: $Secret (do NOT touch fal-render)"
    Say "  paste the render key as the Secret value; tick 'Set expiration date' and pick a date 30 days or less from today; Create."
    Say '  Never paste the key here in PowerShell.'
    $done = Read-Host 'Type DONE when the secret is saved (anything else closes the window without pinning)'
    $ok = ($done -ceq 'DONE'); $done = $null
    Say "operator DONE accepted = $ok"
    if (-not $ok) { throw 'operator did not confirm the secret was saved' }
} catch {
    $errorText = $_.Exception.Message
    Say "ERROR: $errorText"
} finally {
    if ($grantAttempted) {
        # H1: each cleanup step on its own, so one failure never skips the others
        if ($myIp) {
            try { $have = @(Az-Json @('keyvault', 'show', '-n', $Vault, '-g', $Rg, '--query', 'properties.networkAcls.ipRules[].value') | Where-Object { $_ })
                  if ($have -contains "$myIp/32" -or $have -contains $myIp) { Az-Json @('keyvault', 'network-rule', 'remove', '-n', $Vault, '-g', $Rg, '--ip-address', "$myIp/32") | Out-Null }
                  $cleanup.ipRule = 'removed' } catch { $cleanup.ipRule = "FAILED: $($_.Exception.Message)" }
        }
        try { Az-Json @('keyvault', 'update', '-n', $Vault, '-g', $Rg, '--public-network-access', 'Disabled', '--default-action', 'Deny', '--bypass', 'None') | Out-Null
              $cleanup.private = 'set' } catch { $cleanup.private = "FAILED: $($_.Exception.Message)" }
        try {
            $exists = @(Az-Json @('role', 'assignment', 'list', '--scope', $VaultId, '--query', "[?name=='$AssignName'].id") | Where-Object { $_ })
            if ($exists.Count -eq 0) { $cleanup.officer = 'not present' }
            else {
                $del = Az-Json @('role', 'assignment', 'delete', '--ids', $OfficerId) -AllowFail
                if (-not (Failed $del)) { $cleanup.officer = 'removed' }
                elseif ($locks0.Count -eq 1) {
                    $lk = $locks0[0]
                    if ((LockSig (LockSet)) -cne (LockSig $locks0)) { throw 'the resource-group lock is not exactly the one recorded in phase 1' }   # rev 4: full signature
                    $restoreCmd = "az lock create -g $Rg -n $($lk.name) --lock-type $($lk.level)"
                    if ($lk.notes) { $restoreCmd += ' --notes "' + [string]$lk.notes + '"' }
                    $receipt.rollback += @($restoreCmd)
                    $script:lockRestoreNeeded = $true                       # H1 rev 2: owned before the delete is attempted
                    $null = Save-Receipt 'IN_PROGRESS (lock window)'
                    try {
                        Az-Json @('lock', 'delete', '--ids', $lk.id) -AllowFail | Out-Null
                        Az-Json @('role', 'assignment', 'delete', '--ids', $OfficerId) | Out-Null
                        $cleanup.officer = 'removed (lock window)'
                    } catch { $cleanup.officer = "FAILED in lock window: $($_.Exception.Message)" }
                    finally {
                        try {
                            if (@(LockSet | Where-Object { $_.id -eq $lk.id }).Count -eq 0) {
                                $a = @('lock', 'create', '-g', $Rg, '-n', $lk.name, '--lock-type', $lk.level)
                                if ($lk.notes) { $a += @('--notes', $lk.notes) }
                                Az-Json $a | Out-Null
                            }
                            $cleanup.lock = 'restore attempted'
                        } catch { $cleanup.lock = "RESTORE FAILED: $($_.Exception.Message)" }
                    }
                } else { $cleanup.officer = "FAILED: $(([string]$del.error).Trim().Split("`n")[0])" }
            }
        } catch { $cleanup.officer = "FAILED: $($_.Exception.Message)" }
        Say "cleanup: $(($cleanup.Keys | ForEach-Object { "$_=$($cleanup[$_])" }) -join '; ')"
    }
}
$s1 = VaultState
$closed = IsClosed $s1
$officerGone = (@(Az-Json @('role', 'assignment', 'list', '--scope', $VaultId, '--query', "[?name=='$AssignName'].id") | Where-Object { $_ }).Count -eq 0)
$locksNow = @(LockSet)
$lockOk = ((LockSig $locksNow) -ceq (LockSig $locks0))                     # H1 rev 2: always, whole lock set
Say "vault: public=$($s1.public) default=$($s1.default) bypass=$($s1.bypass) ipRules=$(@($s1.ips | Where-Object { $_ }).Count); this run's Officer gone=$officerGone; lock ok=$lockOk"
$receipt.cleanup = $cleanup; $receipt.vault = $s1; $receipt.officerGone = $officerGone; $receipt.locks = [ordered]@{ before = $locks0; after = $locksNow; same = $lockOk; windowUsed = $script:lockRestoreNeeded }
$null = Save-Receipt 'IN_PROGRESS (window closed)'

# ------------------------------------------------------------------ grant + pin (only on a closed vault with this run's grant gone)
$pinned = $false; $newMeta = $null; $granted = $null
if ($closed -and $officerGone -and $lockOk -and -not $errorText) {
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
        # H3: re-check the exact approved lane right before the grant and the pin
        $lj2 = JobGet $Lane
        $bad = LaneProblem $lj2
        if ($bad) { throw "the lane job is no longer the approved workload ($bad)" }
        if ((LaneSnap $lj2) -cne $snapLane) { throw 'the lane job changed since phase 1' }
        if (@(InFlight $Lane).Count) { throw 'a lane execution is in flight' }
        if (@(RolesFor $LanePrincipal).Count) { throw 'the lane identity gained vault access since phase 1' }
        if (-not (IsClosed (VaultState))) { throw 'the vault is not private in RBAC mode right before the grant' }
        if ((LockSig (LockSet)) -cne (LockSig $locks0)) { throw 'the lock set changed' }
        $receipt.rollback += @("az role assignment delete --assignee $LanePrincipal --role 'Key Vault Secrets User' --scope $SecretScope",
                               "az containerapp job update -g $Rt -n $Lane --remove-env-vars $Setting $NameSetting",
                               "disable version $ver of $Secret in the portal and revoke the key in Fal")
        $null = Save-Receipt 'IN_PROGRESS (grant and pin)'
        Az-Json @('role', 'assignment', 'create', '--assignee-object-id', $LanePrincipal, '--assignee-principal-type', 'ServicePrincipal',
                  '--role', 'Key Vault Secrets User', '--scope', $SecretScope, '--query', 'id') | Out-Null
        Say "granted Key Vault Secrets User on secret $Secret (only) to the lane identity"
        Az-Json @('containerapp', 'job', 'update', '-g', $Rt, '-n', $Lane, '--set-env-vars', "$NameSetting=$Secret", "$Setting=$ver", '--query', 'id') | Out-Null
        $lj3 = JobGet $Lane
        $roles = @(RolesFor $LanePrincipal)
        $rolesOk = ($roles.Count -eq 1 -and $roles[0].role -eq 'Key Vault Secrets User' -and (Lower $roles[0].scope) -eq (Lower $SecretScope))
        $pinOk = ((EnvVal $lj3.properties.template.containers[0].env $Setting) -ceq $ver -and (EnvVal $lj3.properties.template.containers[0].env $NameSetting) -ceq $Secret -and -not (LaneProblem $lj3))
        $onlySetting = ((LaneSnap $lj3 -WithoutSetting) -ceq (LaneSnap $lj2 -WithoutSetting))
        $granted = [ordered]@{ roles = $roles; rolesOk = $rolesOk; pinOk = $pinOk; onlySettingChanged = $onlySetting }
        Say "lane vault roles: $($roles.Count) (exactly Secrets User on $Secret = $rolesOk); $NameSetting=$Secret, $Setting=$ver and workload unchanged = $pinOk; only those two settings changed = $onlySetting"
        $pinned = ($rolesOk -and $pinOk -and $onlySetting)
    } catch {
        $errorText = $_.Exception.Message
        Say "ERROR: $errorText"
    }
} elseif (-not $errorText) { Say 'grant and pin NOT done (vault, Officer or lock not confirmed)' }
else { Say 'grant and pin NOT done' }

$receipt.newVersion = $newMeta; $receipt.grant = $granted; $receipt.error = $errorText
$rs = Save-Receipt $(if ($closed -and $officerGone -and $lockOk -and $pinned -and -not $errorText) { 'PASS' } else { 'CHECK' })
Say "receipt $(Split-Path $Rp -Leaf) sha256=$rs"
if (-not $closed -or -not $officerGone -or -not $lockOk) { Say 'RESULT: CHECK - VAULT, OFFICER OR LOCK NOT BACK TO NORMAL. Tell Claude now; rollback commands are in the receipt.'; exit 1 }
Say "RESULT: $($receipt.result). Tell Claude 'done'."
