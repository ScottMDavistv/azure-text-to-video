<#
R184 P13d - POINT THE RENDERING JOB (lane) AT THE HAPPYWAN KEY AND LET IT READ THAT ONE SECRET. The approved p11d8_render_grant.ps1 with
these differences: the secret is teams-fal-happy-render (its version comes from the P13c PASS receipt); the lane image is the one it runs
today; the two settings are CHANGED from team-fal-render / 5875841b instead of added; and the lane keeps its existing read access to
team-fal-render, so Scott can go back to Wan 2.6 later (12-26: "in case we need to do more testing"). It reads only the pinned one.
PHASE 1 (read-only): vault private; the new secret is the P13c-checked version, enabled, expiry 1 to 31 days away; the lane is exactly the
  approved workload (Manual, idle, equal to the P11n baseline); its ONLY vault role is the P11d8 one on team-fal-render; no other R184
  job has a render-key version.
PHASE 2: the ledger must have BOTH STOPS SET, no plan in progress, nothing held (read before the pin, before the grant and at the end; stop
  version and activation must not change). A lane run counts as over only with proof (rev 2, H5: end time, or an aged failure with an exact
  read and no replica left); that is checked again before each change. Then: change the two settings, read back that nothing else changed; then grant "Key Vault Secrets User" on teams-fal-happy-render ONLY;
  read back exactly those two direct roles. If anything fails after the settings changed, the script HOLDS (rev 3): it
  never puts the old key back by itself; the receipt has the manual rollback and what must be proven first.
EFFECT: the current Wan 2.6 activation no longer matches the lane, so the ledger refuses every send until Scott activates the new key.
Nothing is started. No key value is read. No Fal call, no ledger command that writes, no render, no spend.
Receipt r184-p13d-receipt-<utc>.json (+ .sha256), log r184-p13d-log-<utc>.txt.
Run:  pwsh -ExecutionPolicy Bypass -File .\p13d_happy_grant.ps1   [-CheckOnly]
#>
param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rg = 'rg-video-render-prod-foundation'; $Rt = 'rg-textvideo-r4-window'
$Vault = 'kv-vr-prod-41fbffdc'
$VaultId = "/subscriptions/$SubId/resourceGroups/$Rg/providers/Microsoft.KeyVault/vaults/$Vault"
$Secret = 'teams-fal-happy-render'; $SecretScope = "$VaultId/secrets/$Secret"
$OldSecret = 'team-fal-render'; $OldVersion = '5875841b00db4efbbea20e6e1b63aa1f'; $OldScope = "$VaultId/secrets/$OldSecret"
$OwnerOid = 'd707e5a8-c225-40f3-a3c2-978ab90114b7'; $OwnerUpn = 'scott@smdlcc.com'      # LEDGER_OWNER_OIDS (P6c)
$Lane = 'job-r184-lane-long'; $LaneClient = 'ce476182-84be-499c-a3a5-2666fd02a3f6'
$LaneIdentity = "/subscriptions/$SubId/resourcegroups/$Rt/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-vr-prod-lane-long"
$LaneImage = 'acrv437adb5497afca.azurecr.io/v43/1e5950bf27ef/worker@sha256:480793dabb3445a60e1277f8a47dd994eae7dbb1495e7084c3b994ea3306c003'
$LaneDigest = $(if ($LaneImage) { ($LaneImage -split '@')[1] } else { '' })
$LanePins = [ordered]@{
    AZURE_CLIENT_ID = $LaneClient; STUDIO_FAL_RENDER_CLIENT_ID = $LaneClient; STUDIO_FAL_VAULT_NAME = $Vault
    LEDGER_LANE = 'long-video'; LEDGER_ACCOUNT_FP = 'fal-e4485d481c5bbf538b79d0fa'
    LEDGER_INVENTORY_DIGEST = 'ad570deb0db39180ca647172766cb52106989b48b8e1373e32c4e07ed676e408'
    LEDGER_DEPLOYMENT_IMAGE_DIGEST = $LaneDigest
    LEDGER_WRITER_URL = 'https://ca-vr-prod-ledger-writer.internal.livelystone-efc4330f.eastus.azurecontainerapps.io'
    LEDGER_WRITER_AUDIENCE = 'api://b84822b9-6591-453f-ab57-3732c37f0af0'; LEDGER_ENVIRONMENT = 'prod' }
$SettleJob = 'job-r184-settlement'; $SettleImage = 'acrv437adb5497afca.azurecr.io/v43/1e5950bf27ef/worker@sha256:ca8ed7b55e76583a07a94c0105d5ca7398296d5b4670f78186bc480d58d9b39c'
$SettleClient = '950483f7-b61d-411c-96a9-4a57c4a293b2'; $Account = 'fal-e4485d481c5bbf538b79d0fa'
$BaseFiles = [ordered]@{ 'r184-p11n-baseline-f5a1888.json' = 'ce710aa920f5e50d8ab36c1b86cd1654f9c6099259056db9bfdc9d5540441776'
    'r184-p11q-baseline-settlement.json' = '88f32f336f942a21868326630b45ba071e971432f5037410c4b3eb9d08065dee' }
$OtherJobs = @('job-r184-collector', 'job-r184-settlement', 'job-r184-adopter')
$Setting = 'STUDIO_FAL_RENDER_SECRET_VERSION'; $NameSetting = 'STUDIO_FAL_RENDER_SECRET_NAME'; $MaxDays = 31; $ArmApi = '2024-03-01'
$Terminal = @('Succeeded', 'Failed', 'Stopped', 'Degraded')
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p13d-log-$Stamp.txt"
$Rp = Join-Path (Get-Location) "r184-p13d-receipt-$Stamp.json"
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
# ---- approved evidence helpers, copied unchanged from p13h_finish.ps1 (which has them from P11n rev 5 / P12b); only the ledger check throws here
$StepName = 'p13d'
function Rest([string]$Method, [string]$Path, $Body) {
    $a = @('rest', '--method', $Method, '--url', "https://management.azure.com$Path`?api-version=$ArmApi")
    if ($null -eq $Body) { return (Az-Json $a) }
    $bf = [System.IO.Path]::GetTempFileName()
    try { $Body | ConvertTo-Json -Depth 30 | Set-Content -LiteralPath $bf -Encoding utf8NoBOM
          return (Az-Json ($a + @('--body', "@$bf"))) }
    finally { Remove-Item $bf -ErrorAction SilentlyContinue }
}
function Copy-Deep($o) { if ($null -eq $o) { return $null }; return ($o | ConvertTo-Json -Depth 40 | ConvertFrom-Json) }
function Snap($o) { return ($o | ConvertTo-Json -Depth 40 -Compress) }
function JobPath($job) { return "/subscriptions/$SubId/resourceGroups/$Rt/providers/Microsoft.App/jobs/$job" }
function Get-Job($job) { return (Rest 'get' (JobPath $job) $null) }
function Executions-Once($job) {
    # every row needs a name, a known status and a start time; anything else throws
    $l = AzArray @('containerapp', 'job', 'execution', 'list', '-g', $Rt, '-n', $job, '--query', '[].{name:name,status:properties.status,start:properties.startTime,end:properties.endTime}')
    $names = @{}
    foreach ($x in $l) {
        if ($null -eq $x -or -not $x.PSObject.Properties['name'] -or -not $x.name -or -not $x.PSObject.Properties['status'] -or [string]$x.status -notin @('Running', 'Processing', 'Unknown', 'Succeeded', 'Failed', 'Stopped', 'Degraded')) { throw "malformed execution list for $job" }
        if ($names.ContainsKey([string]$x.name)) { throw [System.Data.DuplicateNameException]::new("execution $($x.name) is listed twice for $job") }; $names[[string]$x.name] = 1
        if (-not $x.PSObject.Properties['start'] -or -not $x.start) { if ([string]$x.status -in $Terminal) { throw "malformed execution list for $job" } }
    }
    return @($l)
}
function Executions($job) {
    # a list with a run in it twice was read across a page change: thrown away whole and read again, never merged or repaired
    for ($n = 1; ; $n++) {
        try { return @(Executions-Once $job) }
        catch [System.Data.DuplicateNameException] {
            if ($n -ge 5) { throw "$($_.Exception.Message) in $n reads in a row" }
            Say "  $($_.Exception.Message); that list is discarded and read again ($n)"
            Start-Sleep -Seconds 5
        }
    }
}
function When($v) { if ($null -eq $v -or "$v" -eq '') { return $null }; try { return ([datetime]$v).ToUniversalTime() } catch { return $null } }
function Settled($x) {
    # positively finished: Succeeded, Failed or Stopped WITH a valid end time. Degraded, Unknown, Running, Processing or no end time is not.
    if ([string]$x.status -notin @('Succeeded', 'Failed', 'Stopped')) { return $false }
    $s = When $x.start; $e = When (Prop $x 'end')
    return ($null -ne $s -and $null -ne $e -and $e -ge $s)
}
function Fail-Limit($job) {
    # minutes after which this job's run can no longer be alive: twice its own time limit (all tries), at least 15
    $c = (Get-Job $job).properties.configuration; $t = Prop $c 'replicaTimeout'; $n = Prop $c 'replicaRetryLimit'
    if (-not (IsInt $t) -or -not (IsInt $n) -or $t -lt 1 -or $n -lt 0) { throw "the time limit of $job cannot be read" }
    return [Math]::Max(15, [Math]::Ceiling(2 * $t * ($n + 1) / 60))
}
function Ended-Failure($job, $x, $limit) {
    # Azure never gives a Failed run an end time (12-24: all 12 Failed runs of the four jobs, back to 12-19). Such a run counts as ended only
    # with proof: exactly Failed with no end time, started longer ago than the job's limit, the same on an exact read, and no replica left.
    if ([string]$x.status -cne 'Failed' -or $null -eq (When $x.start) -or "$(Prop $x 'end')" -ne '') { return $false }
    if ((When $x.start) -gt (Get-Date).ToUniversalTime().AddMinutes(-1 * $limit)) { return $false }
    $y = Az-Json @('containerapp', 'job', 'execution', 'show', '-g', $Rt, '-n', $job, '--job-execution-name', [string]$x.name, '--query', '{name:name,status:properties.status,start:properties.startTime,end:properties.endTime}')
    if ([string](Prop $y 'name') -cne [string]$x.name -or [string](Prop $y 'status') -cne 'Failed' -or "$(Prop $y 'end')" -ne '' -or (When (Prop $y 'start')) -ne (When $x.start)) { return $false }
    return ((AzArray @('containerapp', 'job', 'replica', 'list', '-g', $Rt, '-n', $job, '--execution', [string]$x.name)).Count -eq 0)
}
function Open-Runs($job) {
    # every run that is not proven to have ended
    $open = @(Executions $job | Where-Object { -not (Settled $_) })
    if (-not $open.Count) { return @() }
    $limit = Fail-Limit $job
    return @($open | Where-Object { -not (Ended-Failure $job $_ $limit) })
}
function Exec-Template($job, $exName) {
    # the execution's OWN template, whole (not the job's); $null while it cannot be read
    $x = Az-Json @('containerapp', 'job', 'execution', 'show', '-g', $Rt, '-n', $job, '--job-execution-name', $exName, '--query', 'properties.template') -AllowFail
    if ((Failed $x) -or $null -eq $x -or @(Prop $x 'containers' | Where-Object { $_ }).Count -eq 0) { return $null }
    return $x
}
function TemplateKey($t) {
    # exact workload: every container and init container (name, image, command, args, every setting, mounts) and every volume
    $out = @()
    foreach ($set in @('initContainers', 'containers')) { foreach ($c in @(Prop $t $set | Where-Object { $_ })) {
        $envs = @(Prop $c 'env' | Where-Object { $_ } | ForEach-Object { "$($_.name)=$(Prop $_ 'value')|$(Prop $_ 'secretRef')" } | Sort-Object -CaseSensitive)
        $out += (@($set, [string](Prop $c 'name'), [string](Prop $c 'image'), (@(Prop $c 'command' | Where-Object { $null -ne $_ }) -join "`t"), (@(Prop $c 'args' | Where-Object { $null -ne $_ }) -join "`t"),
            ($envs -join "`n"), (@(Prop $c 'volumeMounts' | Where-Object { $_ } | ForEach-Object { Snap $_ }) -join "`n")) -join "`n--`n") } }
    $out += (@(Prop $t 'volumes' | Where-Object { $_ } | ForEach-Object { Snap $_ }) -join "`n")
    return ($out -join "`n==`n")
}
function IsInt($v) { return ($v -is [int] -or $v -is [long]) }
function Exec-Log($job, $exName, $container) {
    # empty unless the read itself succeeded
    $t = (& az containerapp job logs show -g $Rt -n $job --subscription $SubId --execution $exName --container $container --tail 100 --format text --only-show-errors 2>$null | Out-String)
    if ($LASTEXITCODE -ne 0) { return '' }
    return $t
}
function Run-Check($job, $container, [string[]]$command, $marker) {
    # one execution with a command override (own image, identity and settings); the job itself is not changed
    $envList = @($container.env | Where-Object { $_ } | ForEach-Object { $e = [ordered]@{ name = $_.name }
                 foreach ($p in @('value', 'secretRef')) { if ($_.PSObject.Properties[$p]) { $e[$p] = $_.PSObject.Properties[$p].Value } }; $e })
    $body = @{ containers = @([ordered]@{ name = $container.name; image = $container.image; command = $command
                                          resources = [ordered]@{ cpu = 0.5; memory = '1Gi' }; env = $envList }) }
    $bf = [System.IO.Path]::GetTempFileName()
    try { $body | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $bf -Encoding utf8NoBOM
          $ex = Az-Json @('rest', '--method', 'post', '--url', "https://management.azure.com$(JobPath $job)/start?api-version=$ArmApi", '--body', "@$bf") }
    finally { Remove-Item $bf -ErrorAction SilentlyContinue }
    $exName = [string]$ex.name; if (-not $exName) { throw "$job start returned no execution name" }
    $status = $null
    for ($i = 1; $i -le 30; $i++) {
        Start-Sleep -Seconds 10
        $sx = Az-Json @('containerapp', 'job', 'execution', 'show', '-g', $Rt, '-n', $job, '--job-execution-name', $exName, '--query', 'properties.status') -AllowFail
        if (-not (Failed $sx)) { $status = [string]$sx; if ($status -in $Terminal) { break } }
    }
    $line = $null
    for ($i = 1; $i -le 6 -and -not $line; $i++) {
        $line = @((Exec-Log $job $exName $container.name) -split "`n" | Where-Object { $_ -match "$marker\s+\{" }) | Select-Object -Last 1
        if (-not $line) { Start-Sleep -Seconds 10 }
    }
    $obj = $null
    if ($line -and $line -match "$marker\s+(\{.*\})\s*$") { try { $obj = $Matches[1] | ConvertFrom-Json } catch { $obj = $null } }
    return [ordered]@{ execution = $exName; status = $status; line = $(if ($line) { $line.Trim() }); report = $obj }
}
function Prop($o, $n) { if ($o -and $o.PSObject.Properties[$n]) { return $o.$n }; return $null }
function Bound($r, $jobWord, $client) {
    # evidence only if the run succeeded and its own line names this execution, job and identity
    $p = $r.report
    return ($r.status -ceq 'Succeeded' -and $p -and (Prop $p 'pass') -is [bool] -and (Prop $p 'pass') -and (Prop $p 'job') -ceq $jobWord `
            -and (Prop $p 'execution') -ceq $r.execution -and (Prop $p 'clientId') -ceq $client)
}

function NonTrigger($j) {
    $c = Copy-Deep $j.properties.configuration
    foreach ($n in @('triggerType', 'manualTriggerConfig', 'scheduleTriggerConfig')) { $c.PSObject.Properties.Remove($n) }
    return (Snap @($j.properties.template, $c, $j.identity))
}
function Every5($j) {
    $c = $j.properties.configuration; $s = Prop $c 'scheduleTriggerConfig'
    return ($c.triggerType -ceq 'Schedule' -and $s -and $s.cronExpression -ceq '*/5 * * * *' -and [int]$s.parallelism -eq 1 -and [int]$s.replicaCompletionCount -eq 1)
}
function Settle-Problem($j) {
    if ([string]$j.properties.template.containers[0].image -cne $SettleImage -or -not (Every5 $j) -or (NonTrigger $j) -cne [string]$BaseSettle.nonTrigger) { return 'the settlement job is not the approved workload' }
    return $null
}
function Ledger-State($why) {
    # read-only, as settlement: no plan in progress, nothing held, unmatched or in conflict
    $sj = Get-Job $SettleJob; $b = Settle-Problem $sj; if ($b) { throw $b }
    $r = Run-Check $SettleJob $sj.properties.template.containers[0] @('python', '-c', $StateProg, 'ledger-state') 'R184P13D'; $p = $r.report
    Say "ledger ($why) $($r.execution) status=$($r.status): $(if ($p) { $p | ConvertTo-Json -Compress } else { 'no report line' })"
    if (-not (Bound $r 'ledger-state' $SettleClient) -or (Prop $p 'account') -cne $Account) { throw "the ledger could not be read ($why)" }
    if ((Prop $p 'plan') -cne 'none') { throw "a plan is in progress ($(Prop $p 'plan')); nothing is changed now" }
    foreach ($n in @('admissionStopped', 'dispatchStopped')) { if ((Prop $p $n) -isnot [bool] -or -not $p.$n) { throw "the ledger is not stopped (${why}: $n is not true). Scott presses 'Stop the ledger' in Studio > Ledger setup first; this script never changes a stop" } }
    if ((Prop $p 'baselineSet') -isnot [bool] -or -not $p.baselineSet) { throw 'the baseline is not set' }
    if ([string](Prop $p 'exposureNano') -cne '0' -or [string](Prop $p 'unmatchedNano') -cne '0') { throw "money is held or unmatched (held $(Prop $p 'exposureNano'), unmatched $(Prop $p 'unmatchedNano'))" }
    foreach ($n in @('openBillAnomalies', 'openConflicts')) { if (-not (IsInt (Prop $p $n)) -or $p.$n -ne 0) { throw "$n is $(Prop $p $n)" } }
    foreach ($n in @('stopVersion', 'collectorEpoch')) { if (-not (IsInt (Prop $p $n))) { throw "$n is unreadable" } }
    return [ordered]@{ execution = $r.execution; stopVersion = [int]$p.stopVersion; epoch = [int]$p.collectorEpoch; activation = [string]$p.activation; admissionStopped = $p.admissionStopped; dispatchStopped = $p.dispatchStopped; postedNano = [string]$p.postedNano }
}
function Same-State($a, $b) { foreach ($n in @('stopVersion', 'epoch', 'activation', 'admissionStopped', 'dispatchStopped', 'postedNano')) { if ($a[$n] -cne $b[$n]) { return $n } }; return $null }
$head = @'
import base64, json, os, sys
out = {"job": sys.argv[1], "execution": os.environ.get("CONTAINER_APP_JOB_EXECUTION_NAME", ""), "clientId": os.environ.get("AZURE_CLIENT_ID", "")}
try:
    from ledger_identity import LedgerSettings, connect, managed_identity_credential, require_managed_identity_backend
    require_managed_identity_backend(os.environ)
    s = LedgerSettings(os.environ)
    tok = managed_identity_credential(s.client_id, os.environ).get_token(s.audience + "/.default").token
    out["roles"] = json.loads(base64.urlsafe_b64decode(tok.split(".")[1] + "==")).get("roles")
    client = connect(os.environ)
    out["writer"] = "protocol and inventory ok"

'@
$tail = @'

    out["pass"] = True
except Exception as exc:
    out["pass"], out["error"] = False, type(exc).__name__[:40]
print("R184P13D " + json.dumps(out, sort_keys=True))
sys.exit(0 if out["pass"] else 1)
'@
$StateProg = $head.Replace("    client = connect(os.environ)`n", "    import ledger_client, time`n    ledger_client.REQUEST_TIMEOUT_SECONDS = 60.0`n    client = connect(os.environ)`n") + @'
    def read(kind):
        # read-only; waits longer than usual and tries up to 5 times
        for n in range(5):
            o = client.read(kind)
            if o.kind == "committed":
                return o.result
            time.sleep(3)
        raise RuntimeError("read")
    a, act, fence = read("account"), read("activation"), read("fence")
    out["plan"] = "none" if fence is None else str(fence.get("approvalId"))
    out["account"] = client.account
    out["activation"] = "none" if act is None else str(act.get("state")) + " " + str(act.get("vaultVersion"))
    for k in ("admissionStopped", "dispatchStopped", "baselineSet", "collectorEpoch", "stopVersion", "exposureNano", "unmatchedNano", "postedNano",
              "openBillAnomalies", "openConflicts"):
        out[k] = a[k]
'@ + $tail
function InFlight($job) { return @(Open-Runs $job) }          # every run that is not PROVEN to have ended (status alone proves nothing)
# ---- end of the copied helpers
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


$receipt = [ordered]@{ step = 'p13d-happy-grant'; utc = $Stamp; secret = $Secret; lane = $Lane; rollback = @() }
# the one HappyWan key version P13c checked (SHA-stamped PASS receipt)
$RenderVersion = $null
$pr = @(Get-ChildItem -LiteralPath (Get-Location) -Filter 'r184-p13c-receipt-*.json' | Where-Object { try { (Get-Content -LiteralPath $_.FullName -Raw | ConvertFrom-Json).result -ceq 'PASS' } catch { $false } })
if ($pr.Count -eq 1 -and (Test-Path -LiteralPath "$($pr[0].FullName).sha256") -and (Get-FileHash -LiteralPath $pr[0].FullName -Algorithm SHA256).Hash.ToLower() -ceq ((Get-Content -LiteralPath "$($pr[0].FullName).sha256" -Raw).Trim() -split '\s+')[0]) {
    $rj = Get-Content -LiteralPath $pr[0].FullName -Raw | ConvertFrom-Json
    if ($rj.step -ceq 'p13c-happy-key' -and $rj.currentIsChecked -eq $true -and [string]$rj.checked.$Secret -match '^[0-9a-f]{32}$') { $RenderVersion = [string]$rj.checked.$Secret }
}
function Mask-Lane($lj) {
    # the shape the P11n baseline was saved in: image, revision name and deployment digest masked
    $t = $lj.properties.template | ConvertTo-Json -Depth 40 | ConvertFrom-Json; $c = $lj.properties.configuration | ConvertTo-Json -Depth 40 | ConvertFrom-Json
    $t.containers[0].image = 'x'; $t.PSObject.Properties.Remove('revisionSuffix')
    foreach ($e in @($t.containers[0].env | Where-Object { $_ -and $_.name -ceq 'LEDGER_DEPLOYMENT_IMAGE_DIGEST' })) { $e.value = 'x' }
    return (@($t, $c, $lj.identity) | ConvertTo-Json -Depth 40 -Compress)
}
function RolesAre($roles, $want) {
    # exactly these direct Secrets User assignments on these secrets, all to the lane identity
    $have = @($roles | ForEach-Object { "$($_.role)|$((Lower $_.scope).TrimEnd('/'))|$(Lower $_.principalId)" } | Sort-Object)
    return (($have -join ';') -ceq (@($want | ForEach-Object { "Key Vault Secrets User|$(Lower $_)|$(Lower $LanePrincipal)" } | Sort-Object) -join ';'))
}

# ------------------------------------------------------------------ phase 1 (read-only)
Say "== P13d PHASE 1 (read-only). Log: $Log =="
try {
if ((az account show --subscription $SubId --query id -o tsv) -ne $SubId) { Stop-Here 'cannot read the Video Render subscription' }
foreach ($b in $BaseFiles.Keys) { $bf = Join-Path (Get-Location) $b
    if (-not (Test-Path -LiteralPath $bf) -or (Get-FileHash -LiteralPath $bf -Algorithm SHA256).Hash.ToLower() -cne $BaseFiles[$b]) { Stop-Here "the approved baseline $b is missing or changed" } }
$Baseline = Get-Content -LiteralPath (Join-Path (Get-Location) 'r184-p11n-baseline-f5a1888.json') -Raw | ConvertFrom-Json
$BaseSettle = Get-Content -LiteralPath (Join-Path (Get-Location) 'r184-p11q-baseline-settlement.json') -Raw | ConvertFrom-Json
if (-not $RenderVersion) { Stop-Here 'there must be exactly one P13c PASS receipt with the checked key version' }
$s0 = VaultState
if (-not (IsClosed $s0)) { Stop-Here 'the vault is not private in RBAC mode with no IP rules' }
$m0 = SecretMeta
if (-not $m0) { Stop-Here "secret $Secret not found" }
$v0 = ([string]$m0.uri -split '/')[-1]
$exp0 = $(if ($m0.expires) { [DateTimeOffset]::FromUnixTimeSeconds([long]$m0.expires).UtcDateTime } else { $null })
Say "secret ${Secret}: current $v0 enabled=$($m0.enabled) expires $(if ($exp0) { $exp0.ToString('yyyy-MM-dd') } else { 'NONE' })"
if ($v0 -cne $RenderVersion -or $m0.enabled -ne $true -or -not $exp0 -or $exp0 -le (Get-Date).ToUniversalTime().AddDays(1)) {
    Stop-Here "$Secret is not the P13c-checked version $($RenderVersion.Substring(0,8)) (enabled, future expiry)" }
if ($exp0 -gt (Get-Date).ToUniversalTime().AddDays($MaxDays)) { Stop-Here "the secret expiry is more than $MaxDays days away" }
$lj = JobGet $Lane
$bad = LaneProblem $lj
if ($bad) { Stop-Here "the lane job is not the approved workload ($bad)" }
if ((EnvVal $lj.properties.template.containers[0].env $NameSetting) -cne $OldSecret -or (EnvVal $lj.properties.template.containers[0].env $Setting) -cne $OldVersion) { Stop-Here 'the lane is not pinned to team-fal-render version 5875841b' }
if ((Mask-Lane $lj) -cne [string]$Baseline.lane) { Stop-Here 'the lane differs from the approved P11n baseline' }
$envNames = @($lj.properties.template.containers[0].env | Where-Object { $_ } | ForEach-Object { [string]$_.name })
if (@($envNames | Sort-Object -Unique).Count -ne $envNames.Count) { Stop-Here 'the lane has duplicate settings' }
if ([string]$lj.identity.type -cne 'UserAssigned') { Stop-Here 'the lane identity type is not UserAssigned only' }
$LanePrincipal = [string]$lj.identity.userAssignedIdentities.(@($lj.identity.userAssignedIdentities.PSObject.Properties.Name)[0]).principalId
$snapLane = LaneSnap $lj
Say "$Lane approved workload verified (Manual, equal to the P11n baseline, image $($LaneDigest.Substring(7,12))..., command, identity principal $LanePrincipal, ledger settings)"
$fl = @(InFlight $Lane)
if ($fl.Count) { Stop-Here "a lane execution is in flight ($($fl[0].name) $($fl[0].status))" }
$r0 = @(RolesFor $LanePrincipal)
Say "lane roles at, above or below the vault (direct, inherited and via $(@($script:LaneGroups).Count) groups): $($r0.Count)"
if (-not (RolesAre $r0 @($OldScope))) { Stop-Here "the lane identity's vault access is not exactly Secrets User on team-fal-render ($(@($r0 | ForEach-Object { "$($_.role)@$($_.scope)" }) -join '; '))" }
foreach ($jn in $OtherJobs) { if ($null -ne (EnvVal (JobGet $jn).properties.template.containers[0].env $Setting)) { Stop-Here "$jn has a render-key version" } }
Say 'other jobs: no render-key version'
$receipt.before = [ordered]@{ vault = $s0; secretVersion = $v0; secretExpires = $exp0.ToString('o'); lanePrincipal = $LanePrincipal; laneRoles = $r0 }
} catch { Stop-Here "phase 1 could not complete: $($_.Exception.Message)" }
if ($CheckOnly) { Say 'PHASE 1 PASS (check only). Nothing changed.'; exit 0 }
Say 'PHASE 1 PASS.'

# ------------------------------------------------------------------ phase 2: pin, then grant (pin first: without the grant the lane cannot read the new secret)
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
    $state0 = Ledger-State 'before the pin'; $receipt.ledgerBefore = $state0              # rev 2 (H5): both stops set, no plan, nothing held
    $lj2 = Recheck 'the pin'
    if ((LaneSnap $lj2) -cne $snapLane) { throw 'the lane job changed since phase 1' }
    if (-not (RolesAre @(RolesFor $LanePrincipal) @($OldScope))) { throw 'the lane identity''s vault access changed since phase 1' }
    $receipt.rollback = @("ONLY with Scott's separate approval, both ledger stops set, no plan and every lane run proven ended: az containerapp job update -g $Rt -n $Lane --subscription $SubId --set-env-vars $NameSetting=$OldSecret $Setting=$OldVersion",
                          "az role assignment delete --ids $GrantId   (only if it exists; needs the lock window on $Rg)")
    $null = Save-Receipt 'IN_PROGRESS (pin)'
    $pinSet = $true
    Az-Json @('containerapp', 'job', 'update', '-g', $Rt, '-n', $Lane, '--set-env-vars', "$NameSetting=$Secret", "$Setting=$v0", '--query', 'id') | Out-Null
    $lj3 = JobGet $Lane
    $pinOk = ((EnvVal $lj3.properties.template.containers[0].env $Setting) -ceq $v0 -and (EnvVal $lj3.properties.template.containers[0].env $NameSetting) -ceq $Secret -and -not (LaneProblem $lj3))
    $onlySetting = ((LaneSnap $lj3 -WithoutSetting) -ceq (LaneSnap $lj2 -WithoutSetting))
    if (-not ($pinOk -and $onlySetting)) { throw 'the pin did not read back exactly (only the two settings, workload unchanged)' }
    $pinVerified = $true
    Say "pinned $NameSetting=$Secret and $Setting=$v0 on the lane (it cannot read it yet)"
    $s1 = Ledger-State 'before the grant'; $n = Same-State $state0 $s1; if ($n) { throw "$n changed before the grant" }
    $ljg = Recheck 'the grant'
    if ((LaneSnap $ljg) -cne (LaneSnap $lj3)) { throw 'the lane job changed since the verified pin' }       # review H: exact pinned snapshot
    if (-not (RolesAre @(RolesFor $LanePrincipal) @($OldScope))) { throw 'the lane identity''s vault access changed before the grant' }
    $null = Save-Receipt 'IN_PROGRESS (grant)'
    $grantMade = $true
    Az-Json @('role', 'assignment', 'create', '--name', $GrantName, '--assignee-object-id', $LanePrincipal, '--assignee-principal-type', 'ServicePrincipal',
              '--role', 'Key Vault Secrets User', '--scope', $SecretScope, '--query', 'id') | Out-Null
    Say "granted Key Vault Secrets User on secret $Secret (only) to the lane identity (assignment $GrantName)"
    $roles = @(RolesFor $LanePrincipal)
    for ($i = 1; $i -le 12 -and -not (RolesAre $roles @($OldScope, $SecretScope)); $i++) { Start-Sleep -Seconds 5; $roles = @(RolesFor $LanePrincipal) }      # the role list can lag
    $rolesOk = ((RolesAre $roles @($OldScope, $SecretScope)) -and @($roles | Where-Object { (Lower $_.name) -eq (Lower $GrantName) }).Count -eq 1)
    $lj4 = JobGet $Lane
    $stillOk = ((LaneSnap $lj4) -ceq (LaneSnap $lj3) -and -not (LaneProblem $lj4) -and @(InFlight $Lane).Count -eq 0)
    $granted = [ordered]@{ roles = $roles; rolesOk = $rolesOk; pinOk = $pinOk; onlySettingChanged = $onlySetting; laneUnchangedAfterGrant = $stillOk }
    Say "lane vault roles: $($roles.Count) (exactly the old one plus this run's on $Secret = $rolesOk); lane unchanged and idle after the grant = $stillOk"
    $pinned = ($rolesOk -and $pinOk -and $onlySetting -and $stillOk)
    # review H (rev 5): a negative final read-back after the grant attempt goes through the same recovery HOLD as an exception
    if (-not $pinned) { throw 'the final read-back after the grant did not verify (roles, pin or lane)' }
    $s2 = Ledger-State 'after the grant'; $receipt.ledgerAfter = $s2; $n = Same-State $state0 $s2; if ($n) { $pinned = $false; throw "$n changed during this run" }
} catch {
    $errorText = $_.Exception.Message; $pinned = $false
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
        # rev 3 (WorkSpace): NEVER put the old key back automatically. The old pin matches the active Wan 2.6 activation, so restoring it while a
        # stop is open, a plan exists or a run is unproven could make sending possible again. Without the grant the lane can read no pinned key.
        $recovery.hold = 'the new pin is in place and verified, no grant was made; nothing was put back'
        $recovery.manualRollback = @('ONLY after a separate approval by Scott, and only with fresh proof, in this order:',
            '1. both ledger stops are set, no plan is in progress and nothing is held', '2. every lane run is proven to have ended, and the lane is Manual',
            '3. no grant from this run exists', "4. az containerapp job update -g $Rt -n $Lane --subscription $SubId --set-env-vars $NameSetting=$OldSecret $Setting=$OldVersion",
            '5. read back: the lane is exactly its phase-1 state')
        Say 'recovery: HOLD - the new pin stays, no grant was made, nothing was put back. The lane cannot read the new key and does not match the activation, so it cannot send.'
        foreach ($x in $recovery.manualRollback) { Say "  rollback, not run: $x" }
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
Say "RESULT: $($receipt.result)$(if ($pinned) { ' - the rendering job is pinned to the HappyWan key and can read it; nothing was started' }). Tell Claude 'done'."
