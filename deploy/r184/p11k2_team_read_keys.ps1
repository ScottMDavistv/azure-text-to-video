<#
R184 P11k2 - SEPARATE THE TEAM READ KEYS FROM SCOTT'S PERSONAL KEYS (vault window; KEEPS THE PAUSE, it touches keys).
Why (12-23): fal-billing-read and fal-requests-read hold Scott's PERSONAL Fal keys as their first versions. On Dec 19 (P4/P8c)
the team read keys were added on top as new versions, so the team keys became "current" and the R184 collector can read every
version. The P11v inventory (12-23 09:44Z, DONE) showed exactly two identities read those secrets: the R184 collector
(id-vr-prod-ledger-collector, pinned to versions 16ab6167... / d5084425...) and Scott's v5.0.1 settlement
(id-v501-prod-settlement, job-v501-prod-settlement, reads the current version).
After this step: the team keys live in NEW secrets team-fal-billing-read / team-fal-requests-read; the collector reads only
those; the collector has NO access to fal-billing-read / fal-requests-read; Scott's personal value is the current version of
fal-billing-read / fal-requests-read again (so the v5.0.1 settlement reads his personal keys again). fal-render, fal-adopter-read
and every other workload are untouched. No key value is ever read, printed or stored by this script. No Fal call, no ledger
command, no render, no spend; both ledger stops stay latched.

Requires a PASS P11k1 receipt (collector on the 3e17428 worker, which can read separately named secrets).
PHASE 1 (read-only): signed in as scott@smdlcc.com; vault private (RBAC, no IP rules), no Officer role for Scott; the new secrets
  do not exist; fal-billing-read / fal-requests-read current versions are the team versions 16ab6167... / d5084425...; the
  collector is exactly the approved workload (Schedule every minute, P11k1 image, identity, ledger settings, pinned read-key
  versions, no name settings); the collector identity's vault access (direct, inherited, via groups) is exactly Key Vault Secrets
  User on fal-billing-read and on fal-requests-read; at most one resource-group lock (recorded).
PHASE 2 (after you type OPEN): opens the window (your Officer role under a pre-chosen ID + this PC's IP /32), PAUSES for the
  portal steps, then ALWAYS closes it (IP rule removed, vault private, Officer removed with the same lock handling as P11d,
  everything read back). Only on a closed vault:
  1. reads metadata (never values) of the two new secrets: new, enabled, created in this window; and of the two personal
     secrets: their current version must now be a new version created in this window (your personal value restored);
  2. grants the collector Key Vault Secrets User on the two NEW secrets only;
  3. sets on the collector: STUDIO_FAL_COLLECTOR_BILLING_SECRET_NAME=team-fal-billing-read,
     STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_NAME=team-fal-requests-read and the two versions; verifies only those 4 changed;
  4. watches the collector's next scheduled runs: at least 2 runs Succeeded with a report that recorded rows and made Fal calls
     (falCalls > 0) on the new secrets. If not, it puts the 4 settings back automatically, keeps the old grants, result CHECK;
  5. only then removes the collector's two grants on fal-billing-read / fal-requests-read and verifies its vault access is
     exactly the two new grants.
Receipt r184-p11k2-receipt-<utc>.json (+ .sha256), log r184-p11k2-log-<utc>.txt.
Run:  pwsh -ExecutionPolicy Bypass -File .\p11k2_team_read_keys.ps1            (phase 1, then asks you to type OPEN)
      pwsh -ExecutionPolicy Bypass -File .\p11k2_team_read_keys.ps1 -CheckOnly (phase 1 only)
#>
param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rg = 'rg-video-render-prod-foundation'; $Rt = 'rg-textvideo-r4-window'
$Vault = 'kv-vr-prod-41fbffdc'
$VaultId = "/subscriptions/$SubId/resourceGroups/$Rg/providers/Microsoft.KeyVault/vaults/$Vault"
$OwnerOid = 'd707e5a8-c225-40f3-a3c2-978ab90114b7'; $OwnerUpn = 'scott@smdlcc.com'
# pair: personal secret (never re-granted), team secret (new), the collector's version and name settings, the approved team version
$Pairs = @(
    [ordered]@{ personal = 'fal-billing-read'; team = 'team-fal-billing-read'; teamVersion = '16ab6167a64645f28a0c0d98bb09bcd7'
                versionSetting = 'STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION'; nameSetting = 'STUDIO_FAL_COLLECTOR_BILLING_SECRET_NAME' },
    [ordered]@{ personal = 'fal-requests-read'; team = 'team-fal-requests-read'; teamVersion = 'd5084425260a4511abcbbef84f679d6f'
                versionSetting = 'STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_VERSION'; nameSetting = 'STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_NAME' })
$Job = 'job-r184-collector'; $CollectorClient = '23e30569-63c4-43d0-8bd7-c5541cace6f1'
$CollectorIdentity = "/subscriptions/$SubId/resourcegroups/$Rt/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-vr-prod-ledger-collector"
$Cron = '* * * * *'; $ArmApi = '2024-03-01'; $SecretApi = '2023-07-01'
$Terminal = @('Succeeded', 'Failed', 'Stopped', 'Degraded')
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p11k2-log-$Stamp.txt"
$Rp = Join-Path (Get-Location) "r184-p11k2-receipt-$Stamp.json"
function Say($m) { $line = "[{0:u}] {1}" -f (Get-Date).ToUniversalTime(), $m; Write-Host $line; Add-Content -LiteralPath $Log -Value $line -Encoding utf8 }
function Stop-Here($m) { Say "STOP: $m"; Say "RESULT: STOPPED (nothing was changed). Tell Claude 'done'."; exit 2 }

# the collector image comes from the newest P11k1 receipt that is PASS, SHA-checked, the exact step and commit, with its check
$CollectorImage = $null
foreach ($rf in @(Get-ChildItem -LiteralPath (Get-Location) -Filter 'r184-p11k1-receipt-*.json' | Sort-Object Name -Descending)) {
    $sf = "$($rf.FullName).sha256"
    if (-not (Test-Path -LiteralPath $sf)) { continue }
    if ((Get-FileHash -LiteralPath $rf.FullName -Algorithm SHA256).Hash.ToLower() -ne ((Get-Content -LiteralPath $sf -Raw).Trim() -split '\s+')[0]) { continue }
    try { $rj = Get-Content -LiteralPath $rf.FullName -Raw | ConvertFrom-Json } catch { continue }
    $img = $(if ($rj.PSObject.Properties['newImage']) { [string]$rj.newImage } else { '' })
    $chk = $(if ($rj.PSObject.Properties['check']) { $rj.check } else { $null })
    $line = $(if ($chk -and $chk.PSObject.Properties['line'] -and $chk.line) { [string]$chk.line } else { '' })
    $pc = $null
    if ($line -match 'R184P11KCHECK\s+(\{.*\})\s*$') { try { $pc = $Matches[1] | ConvertFrom-Json } catch { $pc = $null } }
    $pcOk = ($null -ne $pc -and $pc.PSObject.Properties['pass'] -and $pc.pass -is [bool] -and $pc.pass -eq $true `
             -and $pc.PSObject.Properties['job'] -and $pc.job -ceq 'collector' `
             -and $pc.PSObject.Properties['readNames'] -and (@($pc.readNames) -join ',') -ceq 'team-fal-billing-read,team-fal-requests-read' `
             -and $pc.PSObject.Properties['readNamesNow'] -and (@($pc.readNamesNow) -join ',') -ceq 'fal-billing-read,fal-requests-read' `
             -and $pc.PSObject.Properties['roles'] -and $pc.roles -is [System.Array] -and $pc.roles.Count -eq 1 -and $pc.roles[0] -ceq 'Ledger.Collect' `
             -and $pc.PSObject.Properties['writer'] -and $pc.writer -ceq 'protocol and inventory ok')
    if ($rj.step -ceq 'p11k1-collector-image' -and $rj.commit -ceq '3e1742850430cb2fc83aa85ab71d3a0acd4664e7' -and $rj.result -ceq 'PASS' `
        -and $img -match '^acrv437adb5497afca\.azurecr\.io/v43/1e5950bf27ef/worker@sha256:[0-9a-f]{64}$' `
        -and $rj.job.image -ceq $img -and $chk.ok -eq $true -and $chk.status -ceq 'Succeeded' -and $pcOk) { $CollectorImage = $img; break }
}
$Pins = [ordered]@{
    AZURE_CLIENT_ID = $CollectorClient; STUDIO_FAL_COLLECTOR_CLIENT_ID = $CollectorClient; STUDIO_FAL_VAULT_NAME = $Vault
    LEDGER_ACCOUNT_FP = 'fal-e4485d481c5bbf538b79d0fa'
    LEDGER_INVENTORY_DIGEST = 'ad570deb0db39180ca647172766cb52106989b48b8e1373e32c4e07ed676e408'
    STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION = $Pairs[0].teamVersion; STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_VERSION = $Pairs[1].teamVersion }
$ChangeSettings = @($Pairs | ForEach-Object { $_.versionSetting; $_.nameSetting })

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
                       created = [DateTimeOffset]::FromUnixTimeSeconds([long]$v.created).UtcDateTime }
}
function EnvVal($envList, $n) { $e = @($envList | Where-Object { $_ -and $_.name -eq $n }); if ($e.Count -eq 1 -and $e[0].PSObject.Properties['value']) { return [string]$e[0].value }; return $null }
function EnvHas($envList, $n) { return (@($envList | Where-Object { $_ -and $_.name -eq $n }).Count -gt 0) }
$JobPath = "/subscriptions/$SubId/resourceGroups/$Rt/providers/Microsoft.App/jobs/$Job"
function JobGet { return (Az-Json @('rest', '--method', 'get', '--url', "https://management.azure.com$JobPath`?api-version=$ArmApi")) }
function JobProblem($j, [hashtable]$Expect) {
    # $Expect: setting -> value for the read-key settings (versions and, after the pin, names); absent names must be absent
    $cfg = $j.properties.configuration; $c = @($j.properties.template.containers)
    $liveCron = $(if ($cfg.PSObject.Properties['scheduleTriggerConfig'] -and $cfg.scheduleTriggerConfig) { [string]$cfg.scheduleTriggerConfig.cronExpression } else { '' })
    if ($cfg.triggerType -ne 'Schedule' -or $liveCron -cne $Cron) { return 'schedule' }
    if ($c.Count -ne 1 -or $c[0].image -cne $CollectorImage) { return 'container or image' }
    $ids = @($j.identity.userAssignedIdentities.PSObject.Properties.Name)
    if ($ids.Count -ne 1 -or (Lower $ids[0]) -ne (Lower $CollectorIdentity) -or [string]$j.identity.userAssignedIdentities.($ids[0]).clientId -ne $CollectorClient) { return 'identity' }
    foreach ($n in $Pins.Keys) { if ($n -notin $ChangeSettings -and (EnvVal $c[0].env $n) -cne $Pins[$n]) { return "setting $n" } }
    foreach ($n in $ChangeSettings) {
        if ($Expect.ContainsKey($n)) { if ((EnvVal $c[0].env $n) -cne $Expect[$n]) { return "setting $n" } }
        elseif (EnvHas $c[0].env $n) { return "setting $n present" }
    }
    foreach ($n in @('STUDIO_FAL_RENDER_SECRET_VERSION', 'STUDIO_FAL_RENDER_SECRET_NAME')) { if (EnvHas $c[0].env $n) { return "render setting $n" } }
    return $null
}
function JobSnap($j, [switch]$WithoutChange) {
    $copy = [ordered]@{ template = $j.properties.template; configuration = $j.properties.configuration; identity = $j.identity }
    $p = $copy | ConvertTo-Json -Depth 40 | ConvertFrom-Json
    if ($WithoutChange) { $p.template.containers[0].env = @($p.template.containers[0].env | Where-Object { $_.name -notin $ChangeSettings }) }
    return ($p | ConvertTo-Json -Depth 40 -Compress)
}
function VaultRelated($scope) {
    $raw = Lower $scope
    if ($raw -eq '/' -or $raw.StartsWith('/providers/microsoft.management/managementgroups')) { return $true }
    $s = $raw.TrimEnd('/'); $v = Lower $VaultId
    if (-not $s) { return $false }
    return ($v -eq $s -or $v.StartsWith("$s/") -or $s.StartsWith("$v/"))
}
function RoleList($assignee) {
    $arr = AzArray @('role', 'assignment', 'list', '--assignee', $assignee, '--all', '--include-inherited', '--query',
                     '[].{id:id,name:name,scope:scope,role:roleDefinitionName}')
    foreach ($x in $arr) { if ($null -eq $x -or -not $x.PSObject.Properties['scope'] -or -not $x.scope -or -not $x.id) { throw 'malformed role assignment' } }
    return ,$arr
}
function RolesFor($sp) {
    # direct, inherited and group-derived (transitive) vault-related assignments; fails closed
    $all = [System.Collections.Generic.List[object]]::new()
    foreach ($x in (RoleList $sp)) { $all.Add($x) }
    $g = Az-Json @('rest', '--method', 'post', '--url', "https://graph.microsoft.com/v1.0/servicePrincipals/$sp/getMemberGroups",
                   '--headers', 'Content-Type=application/json', '--body', '{"securityEnabledOnly":false}')
    if ($null -eq $g -or -not $g.PSObject.Properties['value'] -or $g.value -isnot [System.Array]) { throw 'could not read the identity''s group memberships as an array' }
    foreach ($id in @($g.value)) {
        if ($id -isnot [string] -or $id -notmatch '^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$') { throw 'malformed group membership' }
        foreach ($x in (RoleList $id)) { $all.Add($x) }
    }
    $script:GroupCount = @($g.value).Count
    return @($all | Where-Object { VaultRelated $_.scope })
}
function RoleSig($roles) { return (@($roles | ForEach-Object { "$($_.role)@$(Lower ([string]$_.scope).TrimEnd('/'))" } | Sort-Object) -join ';') }
function ExpectSig([string[]]$secrets) { return (@($secrets | ForEach-Object { "Key Vault Secrets User@$(Lower "$VaultId/secrets/$_")" } | Sort-Object) -join ';') }
function OfficerCount { return @(AzArray @('role', 'assignment', 'list', '--scope', $VaultId, '--assignee', $OwnerOid, '--role', 'Key Vault Secrets Officer', '--query', '[].id')).Count }
function LockSet { return @(AzArray @('lock', 'list', '-g', $Rg, '--query', '[].{id:id,name:name,level:level,notes:notes}')) }
function LockSig($set) { return (@($set | Sort-Object id | ForEach-Object { "$(Lower $_.id)|$($_.level)|$($_.notes)" }) -join ';') }
function Save-Receipt($result) {
    $receipt.result = $result
    $receipt | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath $Rp -Encoding utf8NoBOM
    $rs = (Get-FileHash -LiteralPath $Rp -Algorithm SHA256).Hash.ToLower()
    "$rs  $(Split-Path $Rp -Leaf)" | Set-Content -LiteralPath "$Rp.sha256" -Encoding ascii
    return $rs
}
function SetEnv([string[]]$kv) { Az-Json (@('containerapp', 'job', 'update', '-g', $Rt, '-n', $Job, '--set-env-vars') + $kv + @('--query', 'id')) | Out-Null }
function Report($name, $ctr) {
    for ($i = 1; $i -le 4; $i++) {
        $lt = (& az containerapp job logs show -g $Rt -n $Job --subscription $SubId --execution $name --container $ctr --tail 40 --format text --only-show-errors 2>$null | Out-String)
        $line = @($lt -split "`n" | Where-Object { $_ -match '"job":\s*"collector"' }) | Select-Object -Last 1
        if ($line) { $t = $line.Trim(); try { return @{ line = $t; doc = (($t -replace '^[^{]*', '') | ConvertFrom-Json) } } catch { return @{ line = $t; doc = $null } } }
        Start-Sleep -Seconds 15
    }
    return @{ line = $null; doc = $null }
}
function GoodRun($doc) {
    if (-not $doc) { return $false }
    $names = @($doc.PSObject.Properties.Name)
    if ($names -notcontains 'recorded' -or ($names | Where-Object { $_ -in @('halted', 'refused', 'skipped') })) { return $false }
    if ($names -notcontains 'source' -or -not $doc.source -or -not $doc.source.PSObject.Properties['falCalls']) { return $false }
    return ([int]$doc.source.falCalls -gt 0)
}
function Watch($since, $ctr) {
    # the collector's scheduled runs that START after $since; up to 5 minutes; needs 2 good runs (Fal calls made on the new secrets)
    $done = @{}; $runs = @(); $good = 0; $t0 = Get-Date
    while (((Get-Date) - $t0).TotalSeconds -lt 300 -and $good -lt 2) {
        Start-Sleep -Seconds 5
        $list = Az-Json @('containerapp', 'job', 'execution', 'list', '-g', $Rt, '-n', $Job, '--query',
            '[].{name:name,status:properties.status,start:properties.startTime,end:properties.endTime}') -AllowFail
        if (Failed $list) { continue }
        $new = @(@($list) | Where-Object { $_ -and $_.start -and [datetime]::Parse($_.start).ToUniversalTime() -gt $since -and -not $done.ContainsKey($_.name) `
                         -and $_.status -in $Terminal -and $_.end } | Sort-Object { [datetime]::Parse($_.start) })
        foreach ($e in $new) {
            $done[$e.name] = $true
            $rep = $(if ($e.status -eq 'Succeeded') { Report $e.name $ctr } else { @{ line = $null; doc = $null } })
            $ok = ($e.status -eq 'Succeeded' -and (GoodRun $rep.doc))
            if ($ok) { $good++ }
            Say "run $($e.name) status=$($e.status) start=$($e.start) good=$ok"
            if ($rep.line) { Say "    $($rep.line)" }
            $runs += [ordered]@{ execution = $e.name; status = $e.status; start = $e.start; report = $rep.line; good = $ok }
            if (-not $ok) { return @{ good = $good; runs = $runs; failed = $true } }      # one bad run on the new secrets is enough to roll back
        }
    }
    return @{ good = $good; runs = $runs; failed = $false }
}

$receipt = [ordered]@{ step = 'p11k2-team-read-keys'; utc = $Stamp; job = $Job; rollback = @() }

# ------------------------------------------------------------------ phase 1 (read-only)
try {
Say "== P11k2 PHASE 1 (read-only). Log: $Log =="
if ((az account show --subscription $SubId --query id -o tsv) -ne $SubId) { Stop-Here 'cannot read the Video Render subscription' }
if (-not $CollectorImage) { Stop-Here 'no PASS P11k1 receipt in this folder (run p11k1_collector_image.ps1 first)' }
$me = Az-Json @('ad', 'signed-in-user', 'show', '--query', '{id:id,upn:userPrincipalName}')
if ($me.id -ne $OwnerOid -or (Lower $me.upn) -ne $OwnerUpn) { Stop-Here "signed in as $($me.upn), not the approved owner" }
$s0 = VaultState
Say "vault: public=$($s0.public) default=$($s0.default) bypass=$($s0.bypass) ipRules=$(@($s0.ips | Where-Object { $_ }).Count) rbac=$($s0.rbac)"
if (-not (IsClosed $s0)) { Stop-Here 'the vault is not private in RBAC mode with no IP rules' }
if ((OfficerCount) -ne 0) { Stop-Here 'Scott already has a Key Vault Secrets Officer assignment on the vault' }
$before = [ordered]@{}
foreach ($p in $Pairs) {
    if (SecretMeta $p.team) { Stop-Here "secret $($p.team) already exists; this script only creates it" }
    $m = SecretMeta $p.personal
    if (-not $m) { Stop-Here "secret $($p.personal) not found" }
    Say "$($p.personal): current version $($m.version) created $($m.created.ToString('o')); $($p.team): does not exist yet"
    if ($m.version -cne $p.teamVersion) { Stop-Here "$($p.personal) current version is not the team version $($p.teamVersion)" }
    $before[$p.personal] = $m.version
}
$j0 = JobGet
$expect0 = @{}; foreach ($p in $Pairs) { $expect0[$p.versionSetting] = $p.teamVersion }
$bad = JobProblem $j0 $expect0
if ($bad) { Stop-Here "the collector job is not the approved workload ($bad)" }
$Principal = [string]$j0.identity.userAssignedIdentities.(@($j0.identity.userAssignedIdentities.PSObject.Properties.Name)[0]).principalId
$Container = [string]$j0.properties.template.containers[0].name
$snap0 = JobSnap $j0
Say "$Job approved workload verified (Schedule every minute, P11k1 image $(($CollectorImage -split '@')[1].Substring(7,12))..., identity principal $Principal, pinned team versions, no name settings)"
$r0 = @(RolesFor $Principal)
Say "collector vault access (direct, inherited and via $($script:GroupCount) groups): $(RoleSig $r0)"
if ((RoleSig $r0) -cne (ExpectSig @($Pairs | ForEach-Object { $_.personal }))) { Stop-Here 'the collector''s vault access is not exactly Secrets User on fal-billing-read and fal-requests-read' }
$OldGrants = @($r0 | ForEach-Object { [string]$_.id })
$locks0 = @(LockSet)
if ($locks0.Count -gt 1) { Stop-Here "unexpected locks on $Rg ($($locks0.Count))" }
if ($locks0.Count -eq 1 -and (Lower $locks0[0].id) -ne (Lower "/subscriptions/$SubId/resourceGroups/$Rg/providers/Microsoft.Authorization/locks/$($locks0[0].name)")) {
    Stop-Here "the lock on $Rg is not a resource-group-level lock" }
$receipt.before = [ordered]@{ vault = $s0; personalCurrent = $before; collectorImage = $CollectorImage; collectorPrincipal = $Principal
                              collectorRoles = $r0; locks = $locks0 }
} catch { Stop-Here "phase 1 could not complete: $($_.Exception.Message)" }
if ($CheckOnly) { Say 'PHASE 1 PASS (check only). Nothing changed.'; exit 0 }

Say 'PHASE 1 PASS.'
$answer = Read-Host 'Type OPEN to open the vault window for this PC (anything else stops, nothing changed)'
$accepted = ($answer -ceq 'OPEN'); $answer = $null                       # the answer itself is never logged
Say "operator OPEN accepted = $accepted"
if (-not $accepted) { Stop-Here 'not opened' }

# ------------------------------------------------------------------ phase 2: window
$openedAt = (Get-Date).ToUniversalTime()
$AssignName = [guid]::NewGuid().ToString()
$OfficerId = "$VaultId/providers/Microsoft.Authorization/roleAssignments/$AssignName"
$myIp = $null; $grantAttempted = $false; $errorText = $null; $cleanup = [ordered]@{}; $script:lockRestoreNeeded = $false
try {
    if (-not (IsClosed (VaultState))) { throw 'the vault changed since phase 1' }
    if ((OfficerCount) -ne 0) { throw 'an Officer assignment appeared since phase 1' }
    foreach ($p in $Pairs) { if (SecretMeta $p.team) { throw "secret $($p.team) appeared since phase 1" } }
    if ((JobSnap (JobGet)) -cne $snap0) { throw 'the collector job changed since phase 1' }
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
    Say "window OPEN for $myIp/32 (Officer assignment $AssignName for $OwnerUpn); role changes can take 1-5 minutes"
    Say "NOW, in the Azure portal: Key vaults > $Vault > Objects > Secrets (follow Claude's numbered steps):"
    Say "  A. fal-billing-read > version $($Pairs[0].teamVersion) > Show Secret Value > copy; Generate/Import NEW secret team-fal-billing-read, paste, Create."
    Say "  B. fal-requests-read > version $($Pairs[1].teamVersion) > Show Secret Value > copy; Generate/Import NEW secret team-fal-requests-read, paste, Create."
    Say "  C. fal-billing-read > the OLDEST version (created before Dec 19 = your personal key) > copy; back to fal-billing-read > + New Version, paste, Create."
    Say "  D. fal-requests-read > the OLDEST version (created before Dec 19 = your personal key) > copy; back to fal-requests-read > + New Version, paste, Create."
    Say '  Do NOT disable or delete any version yet. Never paste a key here in PowerShell.'
    $done = Read-Host 'Type DONE when all four are saved (anything else closes the window and changes nothing else)'
    $ok = ($done -ceq 'DONE'); $done = $null
    Say "operator DONE accepted = $ok"
    if (-not $ok) { throw 'operator did not confirm the secrets were saved' }
} catch {
    $errorText = $_.Exception.Message
    Say "ERROR: $errorText"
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
            $exists = @(AzArray @('role', 'assignment', 'list', '--scope', $VaultId, '--query', "[?name=='$AssignName'].id"))
            if ($exists.Count -eq 0) { $cleanup.officer = 'not present' }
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
                            if (@(LockSet | Where-Object { $_.id -eq $lk.id }).Count -eq 0) {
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
    $officerGone = (@(AzArray @('role', 'assignment', 'list', '--scope', $VaultId, '--query', "[?name=='$AssignName'].id")).Count -eq 0)
    $locksNow = @(LockSet)
    $lockOk = ((LockSig $locksNow) -ceq (LockSig $locks0))
    Say "vault: public=$($s1.public) default=$($s1.default) bypass=$($s1.bypass) ipRules=$(@($s1.ips | Where-Object { $_ }).Count); this run's Officer gone=$officerGone; lock ok=$lockOk"
    $receipt.vault = $s1; $receipt.locks = [ordered]@{ before = $locks0; after = $locksNow; same = $lockOk; windowUsed = $script:lockRestoreNeeded }
} catch { Say "ERROR reading back the vault: $($_.Exception.Message)"; $closed = $false }
$receipt.cleanup = $cleanup; $receipt.officerGone = $officerGone
$null = Save-Receipt 'IN_PROGRESS (window closed)'

# ------------------------------------------------------------------ move the collector (only on a closed vault with this run's grant gone)
$moved = $false; $oldRemoved = $false; $personalRestored = $false; $watch = $null; $rolledBack = $null
if ($closed -and $officerGone -and $lockOk -and -not $errorText) {
    try {
        $team = [ordered]@{}; $restored = [ordered]@{}
        foreach ($p in $Pairs) {
            $t = SecretMeta $p.team
            if (-not $t) { throw "secret $($p.team) was not created" }
            if ($t.enabled -ne $true -or $t.created -lt $openedAt.AddMinutes(-1)) { throw "$($p.team) is not a new enabled secret created in this window" }
            $team[$p.team] = $t.version
            $m = SecretMeta $p.personal
            $restored[$p.personal] = ($m -and $m.version -cne $p.teamVersion -and $m.enabled -eq $true -and $m.created -ge $openedAt.AddMinutes(-1))
            Say "$($p.team): version $($t.version) created $($t.created.ToString('o')); $($p.personal): current $($m.version) (personal restored as a new version = $($restored[$p.personal]))"
        }
        $personalRestored = (@($restored.Values | Where-Object { -not $_ }).Count -eq 0)
        $receipt.teamSecrets = $team; $receipt.personalRestored = $restored
        # re-check the exact collector and its access right before the grant
        $j1 = JobGet
        if ((JobSnap $j1) -cne $snap0) { throw 'the collector job changed since phase 1' }
        if ((RoleSig (RolesFor $Principal)) -cne (RoleSig $r0)) { throw 'the collector''s vault access changed since phase 1' }
        if (-not (IsClosed (VaultState))) { throw 'the vault is not private right before the grant' }
        $settingsNew = @(); $settingsOld = @()
        foreach ($p in $Pairs) { $settingsNew += @("$($p.nameSetting)=$($p.team)", "$($p.versionSetting)=$($team[$p.team])"); $settingsOld += "$($p.versionSetting)=$($p.teamVersion)" }
        $receipt.rollback += @(@($Pairs | ForEach-Object { "az role assignment delete --assignee $Principal --role 'Key Vault Secrets User' --scope $VaultId/secrets/$($_.team)" }) +
                               @("az containerapp job update -g $Rt -n $Job --remove-env-vars $(@($Pairs | ForEach-Object { $_.nameSetting }) -join ' ') --set-env-vars $($settingsOld -join ' ')"))
        $null = Save-Receipt 'IN_PROGRESS (grant and pin)'
        foreach ($p in $Pairs) {
            Az-Json @('role', 'assignment', 'create', '--assignee-object-id', $Principal, '--assignee-principal-type', 'ServicePrincipal',
                      '--role', 'Key Vault Secrets User', '--scope', "$VaultId/secrets/$($p.team)", '--query', 'id') | Out-Null
        }
        Say 'granted Key Vault Secrets User on team-fal-billing-read and team-fal-requests-read (only) to the collector identity'
        Say 'waiting 120 s for the role to reach Key Vault'
        Start-Sleep -Seconds 120
        SetEnv $settingsNew
        $pinAt = (Get-Date).ToUniversalTime()
        $j2 = JobGet
        $expect2 = @{}; foreach ($p in $Pairs) { $expect2[$p.nameSetting] = $p.team; $expect2[$p.versionSetting] = $team[$p.team] }
        $bad2 = JobProblem $j2 $expect2
        $only = ((JobSnap $j2 -WithoutChange) -ceq (JobSnap $j1 -WithoutChange))
        Say "collector settings: names and new versions set and workload unchanged = $(-not $bad2) $(if ($bad2) { "($bad2)" }); only those 4 settings changed = $only"
        if ($bad2 -or -not $only) { throw 'the collector read-back differs after the settings change' }
        $receipt.pin = [ordered]@{ at = $pinAt.ToString('o'); settings = $settingsNew }
        $null = Save-Receipt 'IN_PROGRESS (watching the collector on the new secrets)'
        # watch: runs that start at least 20 s after the change
        $watch = Watch ($pinAt.AddSeconds(20)) $Container
        $receipt.watch = $watch
        Say "watch: good runs on the new secrets = $($watch.good) (need 2)"
        if ($watch.good -lt 2) {
            Say 'the collector did not read the new secrets cleanly: putting the 4 settings back (old grants kept)'
            try {
                Az-Json (@('containerapp', 'job', 'update', '-g', $Rt, '-n', $Job, '--remove-env-vars') + @($Pairs | ForEach-Object { $_.nameSetting }) + @('--set-env-vars') + $settingsOld + @('--query', 'id')) | Out-Null
                $rolledBack = (-not (JobProblem (JobGet) $expect0))
            } catch { $rolledBack = $false }
            Say "settings put back = $rolledBack"
            throw 'collector watch failed on the new secrets'
        }
        $moved = $true
        # remove the collector's grants on the personal secrets (exact assignment IDs from phase 1)
        foreach ($id in $OldGrants) { Az-Json @('role', 'assignment', 'delete', '--ids', $id) | Out-Null }
        $r3 = @(RolesFor $Principal)
        $oldRemoved = ((RoleSig $r3) -ceq (ExpectSig @($Pairs | ForEach-Object { $_.team })))
        Say "collector vault access now: $(RoleSig $r3); exactly the two team secrets = $oldRemoved"
        $receipt.collectorRolesAfter = $r3
    } catch {
        $errorText = $_.Exception.Message
        Say "ERROR: $errorText"
    }
} elseif (-not $errorText) { Say 'collector NOT moved (vault, Officer or lock not confirmed)' }
else { Say 'collector NOT moved' }

$receipt.error = $errorText; $receipt.moved = $moved; $receipt.oldGrantsRemoved = $oldRemoved; $receipt.settingsRolledBack = $rolledBack
$pass = ($closed -and $officerGone -and $lockOk -and $moved -and $oldRemoved -and $personalRestored -and -not $errorText)
$rs = Save-Receipt $(if ($pass) { 'PASS' } else { 'CHECK' })
Say "receipt $(Split-Path $Rp -Leaf) sha256=$rs"
if (-not $closed -or -not $officerGone -or -not $lockOk) { Say 'RESULT: CHECK - VAULT, OFFICER OR LOCK NOT BACK TO NORMAL. Tell Claude now; rollback commands are in the receipt.'; exit 1 }
if ($moved -and $oldRemoved -and -not $personalRestored) { Say 'RESULT: CHECK - collector moved, but a personal secret was not restored as a new current version. Tell Claude.'; exit 1 }
Say "RESULT: $($receipt.result). Tell Claude 'done'."
