<#
R184 P11d8 - GRANT THE R184 RENDERING JOB (lane) READ ACCESS TO team-fal-render AND PIN ITS VERSION. No vault window and no key
handling: the team render key is already in the vault (P11k6, 12-23 19:01Z: team-fal-render version 5875841b, checked enabled,
current, future expiry, Fal key format, not any personal key). Replaces the grant-and-pin half of approved P11d rev 7 (whose
create-in-window half is no longer needed). No pause (Scott 12-23: autonomous; nothing here touches a key value).
PHASE 1 (read-only): subscription; vault private (RBAC, no IP rules); team-fal-render current version = the version P11k6
  checked (from its SHA-stamped receipt), enabled, expiry in the future (more than 31 days away is reported as a WARNING: rotate
  the Fal key before its own expiry); the lane job job-r184-lane-long exactly as approved (Manual, P11j image from its PASS
  receipt, command, identity id-vr-prod-lane-long, all ledger/writer settings, NO render-key version or name); no lane
  execution in flight; the lane identity has NO vault-related role (direct, inherited, via groups); no other R184 job has a
  render-key version.
PHASE 2 (each change preceded by a fresh re-check of lane, in-flight list, vault and secret): FIRST pin
  STUDIO_FAL_RENDER_SECRET_NAME=team-fal-render and STUDIO_FAL_RENDER_SECRET_VERSION=<that version> (gives no access on its own),
  read back; THEN grant the lane "Key Vault Secrets User" on team-fal-render ONLY under a pre-chosen assignment name recorded in
  the receipt first; read back: the lane's only vault role is exactly that direct assignment. If anything fails and no grant
  exists, the pin is removed and the lane proven back to its phase-1 state; a grant that exists is left and reported (CHECK).
Nothing is started. The lane is a Manual job. No send is possible even if it were started: the ledger has no activation
(record_activation not done), so mark_sending refuses; both ledger stops are latched until Resume in Studio.
No Fal call, no ledger command, no render, no spend.
Receipt r184-p11d8-receipt-<utc>.json (+ .sha256), log r184-p11d8-log-<utc>.txt.
Run:  pwsh -ExecutionPolicy Bypass -File .\p11d8_render_grant.ps1   [-CheckOnly]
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
$Log = Join-Path (Get-Location) "r184-p11d8-log-$Stamp.txt"
$Rp = Join-Path (Get-Location) "r184-p11d8-receipt-$Stamp.json"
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
    if ($A[0] -notin @('rest', 'ad') -and $A -notcontains '--subscription') { $A = @($A + @('--subscription', $SubId)) }   # P11d8 review H: Production subscription pin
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
                     '--query', '[].{id:id,name:name,scope:scope,role:roleDefinitionName,principalId:principalId}')
    foreach ($x in $arr) { if ($null -eq $x -or -not $x.PSObject.Properties['scope'] -or -not $x.scope -or -not $x.id -or -not $x.principalId) { throw 'malformed role assignment' } }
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
    # review H (P11d8): an unreadable or malformed execution list throws - it is never treated as "no executions"
    $l = AzArray @('containerapp', 'job', 'execution', 'list', '-g', $Rt, '-n', $job, '--query', '[].{name:name,status:properties.status}')
    foreach ($x in $l) { if ($null -eq $x -or -not $x.PSObject.Properties['status'] -or -not $x.status -or -not $x.name) { throw 'malformed execution list' } }
    $busy = [System.Collections.Generic.List[object]]::new()
    foreach ($x in $l) { if ([string]$x.status -notin $Terminal) { $busy.Add($x) } }
    return $busy.ToArray()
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


$receipt = [ordered]@{ step = 'p11d8-render-grant'; utc = $Stamp; secret = $Secret; lane = $Lane; rollback = @() }
# the team render version P11k6 checked (SHA-stamped receipt)
$RenderVersion = $null
foreach ($rf in @(Get-ChildItem -LiteralPath (Get-Location) -Filter 'r184-p11k6-receipt-*.json' | Sort-Object Name -Descending)) {
    $sf = "$($rf.FullName).sha256"; if (-not (Test-Path -LiteralPath $sf)) { continue }
    if ((Get-FileHash -LiteralPath $rf.FullName -Algorithm SHA256).Hash.ToLower() -ne ((Get-Content -LiteralPath $sf -Raw).Trim() -split '\s+')[0]) { continue }
    $rj = Get-Content -LiteralPath $rf.FullName -Raw | ConvertFrom-Json
    if ($rj.step -ceq 'p11k6-three-keys' -and $rj.PSObject.Properties['checked'] -and $rj.checked -and $rj.checked.PSObject.Properties[$Secret] `
        -and [string]$rj.checked.$Secret -match '^[0-9a-f]{32}$') { $RenderVersion = [string]$rj.checked.$Secret; break }
}

# ------------------------------------------------------------------ phase 1 (read-only)
Say "== P11d8 PHASE 1 (read-only). Log: $Log =="
try {
if ((az account show --subscription $SubId --query id -o tsv) -ne $SubId) { Stop-Here 'cannot read the Video Render subscription' }
if (-not $LaneImage) { Stop-Here 'no PASS P11j receipt in this folder' }
if (-not $RenderVersion) { Stop-Here 'no P11k6 receipt with a checked team-fal-render version' }
$s0 = VaultState
if (-not (IsClosed $s0)) { Stop-Here 'the vault is not private in RBAC mode with no IP rules' }
$m0 = SecretMeta
if (-not $m0) { Stop-Here "secret $Secret not found" }
$v0 = ([string]$m0.uri -split '/')[-1]
$exp0 = $(if ($m0.expires) { [DateTimeOffset]::FromUnixTimeSeconds([long]$m0.expires).UtcDateTime } else { $null })
Say "secret ${Secret}: current $v0 enabled=$($m0.enabled) expires $(if ($exp0) { $exp0.ToString('yyyy-MM-dd') } else { 'NONE' })"
if ($v0 -cne $RenderVersion -or $m0.enabled -ne $true -or -not $exp0 -or $exp0 -le (Get-Date).ToUniversalTime().AddDays(1)) {
    Stop-Here "$Secret is not the P11k6-checked version $($RenderVersion.Substring(0,8)) (enabled, future expiry)" }
$expiryWarning = ($exp0 -gt (Get-Date).ToUniversalTime().AddDays($MaxDays))
if ($expiryWarning) { Say "WARNING: the secret expiry is more than $MaxDays days away; the Fal key itself expires sooner - rotate it in Fal before then" }
$lj = JobGet $Lane
$bad = LaneProblem $lj
if ($bad) { Stop-Here "the lane job is not the approved workload ($bad)" }
if ($null -ne (EnvVal $lj.properties.template.containers[0].env $Setting) -or @($lj.properties.template.containers[0].env | Where-Object { $_ -and $_.name -eq $NameSetting }).Count) { Stop-Here 'the lane already has a render-key version or name' }
$envNames = @($lj.properties.template.containers[0].env | Where-Object { $_ } | ForEach-Object { [string]$_.name })
if (@($envNames | Sort-Object -Unique).Count -ne $envNames.Count) { Stop-Here 'the lane has duplicate settings' }
if ([string]$lj.identity.type -cne 'UserAssigned') { Stop-Here 'the lane identity type is not UserAssigned only' }
$LanePrincipal = [string]$lj.identity.userAssignedIdentities.(@($lj.identity.userAssignedIdentities.PSObject.Properties.Name)[0]).principalId
$snapLane = LaneSnap $lj
Say "$Lane approved workload verified (Manual, P11j image $($LaneDigest.Substring(7,12))..., command, identity principal $LanePrincipal, ledger settings)"
$fl = @(InFlight $Lane)
if ($fl.Count) { Stop-Here "a lane execution is in flight ($($fl[0].name) $($fl[0].status))" }
$r0 = @(RolesFor $LanePrincipal)
Say "lane roles at, above or below the vault (direct, inherited and via $(@($script:LaneGroups).Count) groups): $($r0.Count)"
if ($r0.Count) { Stop-Here "the lane identity already has vault access ($(@($r0 | ForEach-Object { "$($_.role)@$($_.scope)" }) -join '; '))" }
foreach ($jn in $OtherJobs) { if ($null -ne (EnvVal (JobGet $jn).properties.template.containers[0].env $Setting)) { Stop-Here "$jn has a render-key version" } }
Say 'other jobs: no render-key version'
$receipt.before = [ordered]@{ vault = $s0; secretVersion = $v0; secretExpires = $exp0.ToString('o'); expiryWarning = $expiryWarning; lanePrincipal = $LanePrincipal; laneRoles = $r0 }
} catch { Stop-Here "phase 1 could not complete: $($_.Exception.Message)" }
if ($CheckOnly) { Say 'PHASE 1 PASS (check only). Nothing changed.'; exit 0 }
Say 'PHASE 1 PASS.'

# ------------------------------------------------------------------ phase 2: pin, then grant (pin first: without the grant it gives no access)
$pinned = $false; $granted = $null; $errorText = $null; $pinSet = $false; $grantMade = $false; $lj3 = $null; $pinVerified = $false
$GrantName = [guid]::NewGuid().ToString()
$GrantId = "$SecretScope/providers/Microsoft.Authorization/roleAssignments/$GrantName"
$receipt.plannedGrant = [ordered]@{ id = $GrantId; principal = $LanePrincipal; role = 'Key Vault Secrets User'; scope = $SecretScope }
function Recheck($what) {
    # immediately before each change: exact lane, nothing in flight, no other vault access, vault closed, same secret version
    $lj = JobGet $Lane
    $p = LaneProblem $lj
    if ($p) { throw "before ${what}: the lane job is not the approved workload ($p)" }
    if (@(InFlight $Lane).Count) { throw "before ${what}: a lane execution is in flight" }
    if (-not (IsClosed (VaultState))) { throw "before ${what}: the vault is not private in RBAC mode" }
    $m = SecretMeta
    if (-not $m -or ([string]$m.uri -split '/')[-1] -cne $v0 -or $m.enabled -ne $true) { throw "before ${what}: $Secret changed since phase 1" }
    return $lj
}
try {
    $lj2 = Recheck 'the pin'
    if ((LaneSnap $lj2) -cne $snapLane) { throw 'the lane job changed since phase 1' }
    if (@(RolesFor $LanePrincipal).Count) { throw 'the lane identity gained vault access since phase 1' }
    $receipt.rollback = @("az containerapp job update -g $Rt -n $Lane --remove-env-vars $Setting $NameSetting",
                          "az role assignment delete --ids $GrantId   (only if it exists; needs the lock window on $Rg)")
    $null = Save-Receipt 'IN_PROGRESS (pin)'
    $pinSet = $true
    Az-Json @('containerapp', 'job', 'update', '-g', $Rt, '-n', $Lane, '--set-env-vars', "$NameSetting=$Secret", "$Setting=$v0", '--query', 'id') | Out-Null
    $lj3 = JobGet $Lane
    $pinOk = ((EnvVal $lj3.properties.template.containers[0].env $Setting) -ceq $v0 -and (EnvVal $lj3.properties.template.containers[0].env $NameSetting) -ceq $Secret -and -not (LaneProblem $lj3))
    $onlySetting = ((LaneSnap $lj3 -WithoutSetting) -ceq (LaneSnap $lj2 -WithoutSetting))
    if (-not ($pinOk -and $onlySetting)) { throw 'the pin did not read back exactly (only the two settings, workload unchanged)' }
    $pinVerified = $true
    Say "pinned $NameSetting=$Secret and $Setting=$v0 on the lane (no access yet)"
    $ljg = Recheck 'the grant'
    if ((LaneSnap $ljg) -cne (LaneSnap $lj3)) { throw 'the lane job changed since the verified pin' }       # review H: exact pinned snapshot
    if (@(RolesFor $LanePrincipal).Count) { throw 'the lane identity gained vault access before the grant' }
    $null = Save-Receipt 'IN_PROGRESS (grant)'
    $grantMade = $true
    Az-Json @('role', 'assignment', 'create', '--name', $GrantName, '--assignee-object-id', $LanePrincipal, '--assignee-principal-type', 'ServicePrincipal',
              '--role', 'Key Vault Secrets User', '--scope', $SecretScope, '--query', 'id') | Out-Null
    Say "granted Key Vault Secrets User on secret $Secret (only) to the lane identity (assignment $GrantName)"
    $roles = @(RolesFor $LanePrincipal)
    $rolesOk = ($roles.Count -eq 1 -and $roles[0].role -ceq 'Key Vault Secrets User' -and (Lower ([string]$roles[0].scope).TrimEnd('/')) -eq (Lower $SecretScope) `
                -and (Lower $roles[0].principalId) -eq (Lower $LanePrincipal) -and (Lower $roles[0].name) -eq (Lower $GrantName))
    $lj4 = JobGet $Lane
    $stillOk = ((LaneSnap $lj4) -ceq (LaneSnap $lj3) -and -not (LaneProblem $lj4) -and @(InFlight $Lane).Count -eq 0)
    $granted = [ordered]@{ roles = $roles; rolesOk = $rolesOk; pinOk = $pinOk; onlySettingChanged = $onlySetting; laneUnchangedAfterGrant = $stillOk }
    Say "lane vault roles: $($roles.Count) (exactly this run's direct Secrets User on $Secret = $rolesOk); lane unchanged and idle after the grant = $stillOk"
    $pinned = ($rolesOk -and $pinOk -and $onlySetting -and $stillOk)
    # review H (rev 5): a negative final read-back after the grant attempt goes through the same recovery HOLD as an exception
    if (-not $pinned) { throw 'the final read-back after the grant did not verify (roles, pin or lane)' }
} catch {
    $errorText = $_.Exception.Message
    Say "ERROR: $errorText"
}
# recovery of a partial change (never touches anything this run did not create)
$recovery = $null
if ($errorText -and $pinSet) {
    $recovery = [ordered]@{}
    try {
        $ga = AzArray @('role', 'assignment', 'list', '--scope', $SecretScope, '--query', "[?name=='$GrantName'].id")
        $recovery.grantExists = ($ga.Count -gt 0)
    } catch { $recovery.grantExists = "UNKNOWN: $($_.Exception.Message)" }
    $recovery.pending = [ordered]@{ grantId = $GrantId; grantAttempted = $grantMade; pinSettings = @($NameSetting, $Setting) }
    $laneNow = $null; try { $laneNow = JobGet $Lane } catch { $laneNow = $null }
    $isPhase1 = ($laneNow -and (LaneSnap $laneNow) -ceq $snapLane)
    $isOurPin = ($pinVerified -and $laneNow -and $null -ne $lj3 -and (LaneSnap $laneNow) -ceq (LaneSnap $lj3))
    if ($grantMade) {
        # review H: a grant was attempted - its outcome is never inferred from a later empty list; nothing is touched
        $recovery.hold = "grant $GrantName was attempted (listed now: $($recovery.grantExists)); pin left as is; reconcile explicitly"
        Say "recovery: HOLD - a grant was attempted; nothing touched. Tell Claude (pending operation in the receipt)"
    } elseif ($recovery.grantExists -eq $false -and $isPhase1) {
        $recovery.pinRemoved = 'not needed (the lane is exactly its phase-1 state)'
        Say 'recovery: no grant exists and the lane is unchanged from phase 1'
    } elseif ($recovery.grantExists -eq $false -and $isOurPin) {
        # no grant, and the lane is exactly this run's verified pinned state: remove only this run's two settings and prove phase 1
        try {
            Az-Json @('containerapp', 'job', 'update', '-g', $Rt, '-n', $Lane, '--remove-env-vars', $Setting, $NameSetting, '--query', 'id') | Out-Null
            $recovery.pinRemoved = ((LaneSnap (JobGet $Lane)) -ceq $snapLane)
        } catch { $recovery.pinRemoved = "FAILED: $($_.Exception.Message)" }
        Say "recovery: no grant was made; pin removed and lane back to phase 1 = $($recovery.pinRemoved)"
        if ($recovery.pinRemoved -ne $true) { $recovery.hold = 'pin removal not proven; reconcile explicitly' }
    } elseif ($recovery.grantExists -eq $false) {
        $recovery.hold = 'the pin was not verified or the lane is neither its phase-1 nor this run''s verified pinned state; nothing removed'
        Say 'recovery: HOLD - pin unverified or lane drifted; nothing removed. Tell Claude (pending operation in the receipt)'
    } else {
        $recovery.hold = "grant $GrantName listed or unknown ($($recovery.grantExists)); nothing touched"
        Say "recovery: this run's grant $GrantName exists or is unknown ($($recovery.grantExists)) - left in place with the pin; tell Claude (exact rollback in the receipt)"
    }
}
$receipt.grant = $granted; $receipt.error = $errorText; $receipt.recovery = $recovery
$rs = Save-Receipt $(if ($pinned -and -not $errorText) { 'PASS' } elseif ($recovery -and $recovery.Contains('hold')) { 'HOLD' } else { 'CHECK' })
Say "receipt $(Split-Path $Rp -Leaf) sha256=$rs"
Say "RESULT: $($receipt.result)$(if ($pinned) { ' - the rendering job can read team-fal-render only; nothing was started' }). Tell Claude 'done'."
