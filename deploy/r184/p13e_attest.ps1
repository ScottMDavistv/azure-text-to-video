<#
R184 P13e - ATTESTATIONS for one Studio activation check ID, for the HappyWan key. The approved p11d3_attest.ps1 with new evidence only:
the lane is pinned to teams-fal-happy-render (P13d receipt), its image is the unchanged one, the collector image comes from the P13h
receipt, and the lane's vault access is exactly the two P13d grants. The two runs and what they may do are unchanged. No render, no send.
Use: Studio > Ledger setup > "Activation check" > Preview > Confirm, copy the check ID, then within 15 minutes:
  pwsh -ExecutionPolicy Bypass -File .\p13e_attest.ps1 -ChallengeId <check ID>
The same script serves the "reverify" check before Resume.
REV 3: the lane may be Manual, or on exactly the P13i schedule if a SHA-checked PASS P13i receipt exists. Everything else must still equal the
baseline. With the schedule on, the script waits (at most 3 minutes) for a moment with no lane run; both stops are set, so a lane run sends nothing.
RUN 1: one lane execution that calls ONLY the render attestation (reads the pinned key into memory for its key ID fingerprint; no Fal call).
RUN 2: one collector execution that calls ONLY the key-policy attestation (Fal's key list through the team billing read key).
REV 2 (WorkSpace H5, H6): both jobs must equal the approved P11n baseline in full, apart from the named P13d / P13h changes; each run's own
template must be exactly what was asked for; a lane run counts as over only with proof; both ledger stops set before and after.
Nothing on either job is changed (start-time overrides only). Run 2 is skipped if run 1 did not attest.
Receipt r184-p13e-receipt-<utc>.json (+ .sha256), log r184-p13e-log-<utc>.txt.
#>
param([Parameter(Mandatory = $true)][string]$ChallengeId)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rg = 'rg-video-render-prod-foundation'; $Rt = 'rg-textvideo-r4-window'
$Vault = 'kv-vr-prod-41fbffdc'
$VaultId = "/subscriptions/$SubId/resourceGroups/$Rg/providers/Microsoft.KeyVault/vaults/$Vault"
$Secret = 'teams-fal-happy-render'; $SecretScope = "$VaultId/secrets/$Secret"; $OldScope = "$VaultId/secrets/team-fal-render"
$OwnerOid = 'd707e5a8-c225-40f3-a3c2-978ab90114b7'; $OwnerUpn = 'scott@smdlcc.com'      # LEDGER_OWNER_OIDS (P6c)
$Lane = 'job-r184-lane-long'; $LaneClient = 'ce476182-84be-499c-a3a5-2666fd02a3f6'
$LaneIdentity = "/subscriptions/$SubId/resourcegroups/$Rt/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-vr-prod-lane-long"
$LaneImage = 'acrv437adb5497afca.azurecr.io/v43/1e5950bf27ef/worker@sha256:480793dabb3445a60e1277f8a47dd994eae7dbb1495e7084c3b994ea3306c003'   # never changed since P11n
$CollectorImage = $null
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
$ShapesOld = '{"wan26-720p-10s":{"allowed":{"aspect_ratio":"string","duration":"string","enable_prompt_expansion":"boolean","enable_safety_checker":"boolean","multi_shots":"boolean","prompt":"string","resolution":"string"},"billing":{"aspect_ratio":"16:9","duration":"10","resolution":"720p"},"endpoint":"wan/v2.6/text-to-video","unit":"second","units":10},"wan26-720p-15s":{"allowed":{"aspect_ratio":"string","duration":"string","enable_prompt_expansion":"boolean","enable_safety_checker":"boolean","multi_shots":"boolean","prompt":"string","resolution":"string"},"billing":{"aspect_ratio":"16:9","duration":"15","resolution":"720p"},"endpoint":"wan/v2.6/text-to-video","unit":"second","units":15},"wan26-720p-5s":{"allowed":{"aspect_ratio":"string","duration":"string","enable_prompt_expansion":"boolean","enable_safety_checker":"boolean","multi_shots":"boolean","prompt":"string","resolution":"string"},"billing":{"aspect_ratio":"16:9","duration":"5","resolution":"720p"},"endpoint":"wan/v2.6/text-to-video","unit":"second","units":5}}'
$ShapesNew = '{"happywan-720p-10s":{"allowed":{"aspect_ratio":"string","audio":"boolean","duration":{"max":10,"min":10,"type":"integer"},"enable_safety_checker":"boolean","prompt":"string","resolution":"string"},"billing":{"aspect_ratio":"16:9","duration":10,"resolution":"720p"},"endpoint":"alibaba/happy-wan/text-to-video","unit":"second","units":10},"happywan-720p-15s":{"allowed":{"aspect_ratio":"string","audio":"boolean","duration":{"max":15,"min":15,"type":"integer"},"enable_safety_checker":"boolean","prompt":"string","resolution":"string"},"billing":{"aspect_ratio":"16:9","duration":15,"resolution":"720p"},"endpoint":"alibaba/happy-wan/text-to-video","unit":"second","units":15},"happywan-720p-5s":{"allowed":{"aspect_ratio":"string","audio":"boolean","duration":{"max":5,"min":5,"type":"integer"},"enable_safety_checker":"boolean","prompt":"string","resolution":"string"},"billing":{"aspect_ratio":"16:9","duration":5,"resolution":"720p"},"endpoint":"alibaba/happy-wan/text-to-video","unit":"second","units":5},"wan26-720p-10s":{"allowed":{"aspect_ratio":"string","duration":"string","enable_prompt_expansion":"boolean","enable_safety_checker":"boolean","multi_shots":"boolean","prompt":"string","resolution":"string"},"billing":{"aspect_ratio":"16:9","duration":"10","resolution":"720p"},"endpoint":"wan/v2.6/text-to-video","unit":"second","units":10},"wan26-720p-15s":{"allowed":{"aspect_ratio":"string","duration":"string","enable_prompt_expansion":"boolean","enable_safety_checker":"boolean","multi_shots":"boolean","prompt":"string","resolution":"string"},"billing":{"aspect_ratio":"16:9","duration":"15","resolution":"720p"},"endpoint":"wan/v2.6/text-to-video","unit":"second","units":15},"wan26-720p-5s":{"allowed":{"aspect_ratio":"string","duration":"string","enable_prompt_expansion":"boolean","enable_safety_checker":"boolean","multi_shots":"boolean","prompt":"string","resolution":"string"},"billing":{"aspect_ratio":"16:9","duration":"5","resolution":"720p"},"endpoint":"wan/v2.6/text-to-video","unit":"second","units":5}}'
$OldSecret = 'team-fal-render'; $OldVersion = '5875841b00db4efbbea20e6e1b63aa1f'
$OtherJobs = @('job-r184-collector', 'job-r184-settlement', 'job-r184-adopter')
$Setting = 'STUDIO_FAL_RENDER_SECRET_VERSION'; $NameSetting = 'STUDIO_FAL_RENDER_SECRET_NAME'; $MaxDays = 31; $ArmApi = '2024-03-01'
$Terminal = @('Succeeded', 'Failed', 'Stopped', 'Degraded')
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p13e-log-$Stamp.txt"
$Rp = Join-Path (Get-Location) "r184-p13e-receipt-$Stamp.json"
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
$StepName = 'p13e'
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
    $r = Run-Check $SettleJob $sj.properties.template.containers[0] @('python', '-c', $StateProg, 'ledger-state') 'R184P13E'; $p = $r.report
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
print("R184P13E " + json.dumps(out, sort_keys=True))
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
function Same-Workload($j, $want, $swap) {
    # rev 2 (H6): the COMPLETE template, configuration and identity equal the approved P11n baseline once exactly the named, separately
    # checked settings are turned back to their old values: no extra setting, init container, mount, volume, argument or resource can hide
    $t = Copy-Deep $j.properties.template; $c = Copy-Deep $j.properties.configuration
    $t.containers[0].image = 'x'; $t.PSObject.Properties.Remove('revisionSuffix')
    foreach ($n in $swap.Keys) {
        $e = @($t.containers[0].env | Where-Object { $_ -and $_.name -ceq $n })
        if ($e.Count -ne 1 -or [string](Prop $e[0] 'value') -cne $swap[$n][0]) { return $false }
        $e[0].value = $swap[$n][1] }
    return ((Snap @($t, $c, $j.identity)) -ceq [string]$want)
}
$LaneCron = '1-59/5 * * * *'; $P13i = $null
function LaneTriggerOk($lj) {
    $c = $lj.properties.configuration
    if ($c.triggerType -ceq 'Manual') { return ($null -eq (Prop $c 'scheduleTriggerConfig')) }
    $s = Prop $c 'scheduleTriggerConfig'
    return ($null -ne $P13i -and $c.triggerType -ceq 'Schedule' -and $s -and [string]$s.cronExpression -ceq $LaneCron -and [int]$s.parallelism -eq 1 -and [int]$s.replicaCompletionCount -eq 1 -and $null -eq (Prop $c 'manualTriggerConfig'))
}
function Lane-AsBaseline($lj) {
    # the job with only its three trigger fields (checked by LaneTriggerOk) taken from the baseline; $null if any other field is missing or extra
    if ($lj.properties.configuration.triggerType -ceq 'Manual') { return $lj }
    $x = $lj | ConvertTo-Json -Depth 40 | ConvertFrom-Json; $b = @([string]$Baseline.lane | ConvertFrom-Json -NoEnumerate)[0][1]
    $trig = @('triggerType', 'manualTriggerConfig', 'scheduleTriggerConfig'); $c = $x.properties.configuration; $o = [ordered]@{}
    $have = @($c.PSObject.Properties.Name | Where-Object { $_ -cnotin $trig } | Sort-Object -CaseSensitive) -join ','
    if ($have -cne (@($b.PSObject.Properties.Name | Where-Object { $_ -cnotin $trig } | Sort-Object -CaseSensitive) -join ',')) { return $null }
    foreach ($n in $b.PSObject.Properties.Name) { if ($n -cin $trig) { $o[$n] = $b.$n } else { $o[$n] = $c.$n } }
    $x.properties.configuration = [pscustomobject]$o
    return $x
}
function Lane-Busy($lj) {
    # $true if a lane run is not proven over; on the schedule it waits up to 3 minutes for a free moment
    $n = $(if ($lj.properties.configuration.triggerType -ceq 'Schedule') { 18 } else { 1 })
    for ($i = 1; $i -le $n; $i++) { if (@(InFlight $Lane).Count -eq 0) { return $false }; if ($i -lt $n) { Start-Sleep -Seconds 10 } }
    return $true
}
function LaneProblem($lj) {
    $c = @($lj.properties.template.containers)
    $ids = @($lj.identity.userAssignedIdentities.PSObject.Properties.Name)
    if (-not (LaneTriggerOk $lj) -or $c.Count -ne 1 -or $c[0].image -cne $LaneImage) { return 'trigger, container or image' }
    if ((@($c[0].command) -join ' ') -cne 'python ledger_worker_main.py') { return 'command' }
    if ($ids.Count -ne 1 -or (Lower $ids[0]) -ne (Lower $LaneIdentity) -or [string]$lj.identity.userAssignedIdentities.($ids[0]).clientId -ne $LaneClient) { return 'identity' }
    foreach ($n in $LanePins.Keys) { if ((EnvVal $c[0].env $n) -cne $LanePins[$n]) { return "setting $n" } }
    $base = Lane-AsBaseline $lj; if ($null -eq $base) { return 'its configuration has other fields than the baseline' }
    if (-not (Same-Workload $base $Baseline.lane @{ LEDGER_DEPLOYMENT_IMAGE_DIGEST = @($LaneDigest, 'x'); $NameSetting = @($Secret, $OldSecret); $Setting = @($RenderVersion, $OldVersion) })) { return 'it is not the P11n baseline with only the two P13d settings changed' }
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



$receipt = [ordered]@{ step = 'p13e-attest'; utc = $Stamp; challengeId = $ChallengeId; lane = $Lane; noSend = $true }
$Collector = 'job-r184-collector'; $CollectorClient = '23e30569-63c4-43d0-8bd7-c5541cace6f1'
$CollectorIdentity = "/subscriptions/$SubId/resourcegroups/$Rt/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-vr-prod-ledger-collector"
$CollectorPins = [ordered]@{ AZURE_CLIENT_ID = $CollectorClient; STUDIO_FAL_COLLECTOR_CLIENT_ID = $CollectorClient; STUDIO_FAL_VAULT_NAME = $Vault
    LEDGER_ACCOUNT_FP = 'fal-e4485d481c5bbf538b79d0fa'; LEDGER_ENVIRONMENT = 'prod'
    STUDIO_FAL_COLLECTOR_BILLING_SECRET_NAME = 'team-fal-billing-read'; STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION = '486156ca458c4e939d60b6c36820c641'
    STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_NAME = 'team-fal-requests-read'; STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_VERSION = '51c9a916a0894fb68400eab8512734d0'
    LEDGER_WRITER_URL = $LanePins['LEDGER_WRITER_URL']; LEDGER_WRITER_AUDIENCE = $LanePins['LEDGER_WRITER_AUDIENCE'] }
$AttestSetting = 'LEDGER_ATTEST_CHALLENGE'
$CollectorPins['LEDGER_INVENTORY_DIGEST'] = 'ad570deb0db39180ca647172766cb52106989b48b8e1373e32c4e07ed676e408'   # review H (rev 2)
# review H (rev 2): both runs are python -c wrappers that call ONLY the attestation function (the lane's run_lane path
# is never reachable) and print one typed, execution- and challenge-bound line with fixed words only (no raw errors)
$LaneProg = @'
import json, os, re
out = {"job": "lane-attest", "execution": os.environ.get("CONTAINER_APP_JOB_EXECUTION_NAME", ""),
       "challenge": os.environ.get("LEDGER_ATTEST_CHALLENGE", ""), "clientId": os.environ.get("AZURE_CLIENT_ID", "")}
try:
    cid = os.environ["LEDGER_ATTEST_CHALLENGE"]
    if not re.fullmatch(r"[0-9a-f]{32}", cid):
        raise ValueError("challenge")
    import ledger_worker_main as m
    from ledger_identity import connect
    from studio_vault_credentials import read_render_key
    client = connect(os.environ)
    res = m.attest_render_main(client, os.environ.get("LEDGER_LANE", ""), cid,
                               lambda: read_render_key(env=os.environ), os.environ)
    out["attest"] = res if re.fullmatch(r"[a-z_:]{1,60}", str(res)) else "unexpected"
except Exception as exc:
    out["error"] = type(exc).__name__[:40]
print("R184P11D3 " + json.dumps(out, sort_keys=True))
'@
$CollectorProg = @'
import io, json, os, re, sys
cid = sys.argv[1] if len(sys.argv) > 1 else ""
out = {"job": "collector-attest", "execution": os.environ.get("CONTAINER_APP_JOB_EXECUTION_NAME", ""),
       "challenge": cid, "clientId": os.environ.get("AZURE_CLIENT_ID", "")}
try:
    if not re.fullmatch(r"[0-9a-f]{32}", cid):
        raise ValueError("challenge")
    import ledger_jobs_main as j
    buf = io.StringIO()
    out["rc"] = int(j.collector_attest_entry(os.environ, [cid], out=buf))
    line = json.loads(buf.getvalue().strip().splitlines()[-1])
    for k in ("attest", "halted"):
        if k in line:
            out[k] = line[k] if re.fullmatch(r"[a-z_: ]{1,60}", str(line[k])) else "unexpected"
    if "refused" in line:
        out["refused"] = "yes"
except Exception as exc:
    out["error"] = type(exc).__name__[:40]
print("R184P11D3 " + json.dumps(out, sort_keys=True))
'@
function Receipt-Of($pattern, $step) {
    # newest SHA-checked receipt of that exact step with result PASS; returns @(json, name, sha) or $null
    foreach ($rf in @(Get-ChildItem -LiteralPath (Get-Location) -Filter $pattern | Sort-Object Name -Descending)) {
        $sf = "$($rf.FullName).sha256"; if (-not (Test-Path -LiteralPath $sf)) { continue }
        $h = (Get-FileHash -LiteralPath $rf.FullName -Algorithm SHA256).Hash.ToLower()
        if ($h -ne ((Get-Content -LiteralPath $sf -Raw).Trim() -split '\s+')[0]) { continue }
        try { $rj = Get-Content -LiteralPath $rf.FullName -Raw | ConvertFrom-Json } catch { continue }
        if ($rj.step -ceq $step -and $rj.result -ceq 'PASS') { return ,@($rj, $rf.Name, $h) }
    }
    return $null
}
function CollectorProblem($j) {
    $c = @($j.properties.template.containers)
    if ($j.properties.configuration.triggerType -ne 'Schedule' -or $c.Count -ne 1 -or $c[0].image -cne $CollectorImage) { return 'trigger, container or image' }
    $cfg = $j.properties.configuration
    $cron = $(if ($cfg.PSObject.Properties['scheduleTriggerConfig'] -and $cfg.scheduleTriggerConfig) { [string]$cfg.scheduleTriggerConfig.cronExpression } else { '' })
    if ($cfg.triggerType -cne 'Schedule' -or $cron -cne '* * * * *') { return 'schedule' }
    if ([string]$j.identity.type -cne 'UserAssigned') { return 'identity type' }
    $ids = @($j.identity.userAssignedIdentities.PSObject.Properties.Name)
    if ($ids.Count -ne 1 -or (Lower $ids[0]) -ne (Lower $CollectorIdentity) -or [string]$j.identity.userAssignedIdentities.($ids[0]).clientId -ne $CollectorClient) { return 'identity' }
    $names = @($c[0].env | Where-Object { $_ } | ForEach-Object { [string]$_.name })
    if (@($names | Sort-Object -Unique).Count -ne $names.Count) { return 'duplicate settings' }
    foreach ($n in $CollectorPins.Keys) { if ((EnvVal $c[0].env $n) -cne $CollectorPins[$n]) { return "setting $n" } }
    foreach ($n in @($Setting, $NameSetting, $AttestSetting)) { if (@($c[0].env | Where-Object { $_ -and $_.name -eq $n }).Count) { return "setting $n present" } }
    if (-not (Same-Workload $j $Baseline.collector @{ LEDGER_SHAPES = @($ShapesNew, $ShapesOld) })) { return 'it is not the P11n baseline with only the P13h image and the six shapes' }
    return $null
}
function EnvCopy($c, [hashtable]$add) {
    $l = @($c.env | Where-Object { $_ } | ForEach-Object { $e = [ordered]@{ name = $_.name }
          foreach ($p in @('value', 'secretRef')) { if ($_.PSObject.Properties[$p]) { $e[$p] = $_.PSObject.Properties[$p].Value } }; $e })
    foreach ($k in $add.Keys) { $l += [ordered]@{ name = $k; value = $add[$k] } }
    return ,$l
}
function Start-Run($job, $c, $command, $envList) {
    $body = @{ containers = @([ordered]@{ name = $c.name; image = $c.image; command = $command
                                          resources = [ordered]@{ cpu = [double]$c.resources.cpu; memory = [string]$c.resources.memory }; env = $envList }) }
    $bf = [System.IO.Path]::GetTempFileName()
    try { $body | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $bf -Encoding utf8NoBOM
          $ex = Az-Json @('rest', '--method', 'post', '--url', "https://management.azure.com/subscriptions/$SubId/resourceGroups/$Rt/providers/Microsoft.App/jobs/$job/start?api-version=$ArmApi", '--body', "@$bf") }
    finally { Remove-Item $bf -ErrorAction SilentlyContinue }
    $name = [string]$ex.name; if (-not $name) { throw "$job start returned no execution name" }
    return $name
}
function Wait-Line($job, $exName, $container, $pattern) {
    $status = $null
    for ($i = 1; $i -le 30; $i++) {
        Start-Sleep -Seconds 10
        $sx = Az-Json @('containerapp', 'job', 'execution', 'show', '-g', $Rt, '-n', $job, '--job-execution-name', $exName, '--query', 'properties.status') -AllowFail
        if (-not (Failed $sx)) { $status = [string]$sx; if ($status -in $Terminal) { break } }
    }
    $line = $null
    for ($i = 1; $i -le 8 -and -not $line; $i++) {
        $lt = (& az containerapp job logs show -g $Rt -n $job --subscription $SubId --execution $exName --container $container --tail 60 --format text --only-show-errors 2>$null | Out-String)
        $line = @($lt -split "`n" | Where-Object { $_ -match $pattern }) | Select-Object -Last 1
        if (-not $line) { Start-Sleep -Seconds 10 }
    }
    $obj = $null; if ($line -and $line -match 'R184P11D3\s+(\{.*\})\s*$') { try { $obj = $Matches[1] | ConvertFrom-Json } catch { $obj = $null } }
    return [ordered]@{ status = $status; report = $obj }
}

function Own-Run($job, $exName, $c, $command, $envList) {
    # rev 2 (H6): the execution's OWN template is exactly the workload this script asked for
    $own = Exec-Template $job $exName
    $want = [pscustomobject]@{ containers = @([pscustomobject]@{ name = $c.name; image = $c.image; command = $command; env = @($envList | ForEach-Object { [pscustomobject]$_ }) }) }
    return ($null -ne $own -and (TemplateKey $own) -ceq (TemplateKey $want))
}
function Typed($w, $job, $exName, $client) {
    # review H (rev 2): the run is evidence only if it SUCCEEDED and its own line names this execution, this
    # challenge and the expected identity; returns the attest word, or a fixed reason
    if ($w.status -cne 'Succeeded') { return "execution not succeeded ($($w.status))" }
    $r = $w.report
    if (-not $r) { return 'no report line' }
    foreach ($k in @('job', 'execution', 'challenge', 'clientId')) { if (-not $r.PSObject.Properties[$k]) { return "report lacks $k" } }
    if ($r.job -cne $job -or $r.challenge -cne $ChallengeId -or $r.clientId -cne $client) { return 'report is not for this job, check ID or identity' }
    if ([string]$r.execution -and $r.execution -cne $exName) { return 'report is from another execution' }
    if ($r.PSObject.Properties['error']) { return "failed ($($r.error))" }
    if (-not $r.PSObject.Properties['attest']) { return 'no attestation result' }
    return [string]$r.attest
}
function CollectorPrincipal($j) { return [string]$j.identity.userAssignedIdentities.(@($j.identity.userAssignedIdentities.PSObject.Properties.Name)[0]).principalId }
function CollectorRolesOk($principal) {
    $r = @(RolesFor $principal)
    $want = @('team-fal-billing-read', 'team-fal-requests-read' | ForEach-Object { Lower "$VaultId/secrets/$_" }) | Sort-Object
    $have = @($r | ForEach-Object { if ($_.role -ceq 'Key Vault Secrets User' -and (Lower $_.principalId) -eq (Lower $principal)) { Lower ([string]$_.scope).TrimEnd('/') } else { 'OTHER' } }) | Sort-Object
    return (($have -join ';') -ceq ($want -join ';'))
}
function LaneRolesOk($principal) {
    # exactly two vault-related assignments, both Secrets User and DIRECT: the P13d one on the HappyWan key, the older one on team-fal-render
    $r = @(RolesFor $principal)
    if ($r.Count -ne 2 -or @($r | Where-Object { $_.role -cne 'Key Vault Secrets User' -or (Lower $_.principalId) -ne (Lower $principal) }).Count) { return $false }
    $new = @($r | Where-Object { (Lower ([string]$_.scope).TrimEnd('/')) -eq (Lower $SecretScope) -and (Lower $_.name) -eq (Lower $GrantName) })
    $prev = @($r | Where-Object { (Lower ([string]$_.scope).TrimEnd('/')) -eq (Lower $OldScope) })
    return ($new.Count -eq 1 -and $prev.Count -eq 1)
}
function LaneIdentityOk($lj) {
    # the P11d8 checks: UserAssigned only, exactly the lane identity, unambiguous settings
    if ([string]$lj.identity.type -cne 'UserAssigned') { return $false }
    $names = @($lj.properties.template.containers[0].env | Where-Object { $_ } | ForEach-Object { [string]$_.name })
    return (@($names | Sort-Object -Unique).Count -eq $names.Count)
}
function CollectorSnap($j) { return (@($j.properties.template, $j.properties.configuration, $j.identity) | ConvertTo-Json -Depth 40 -Compress) }

# ------------------------------------------------------------------ phase 1 (read-only)
Say "== P13e attestations for check $ChallengeId (no render, no send). Log: $Log =="
try {
if ($ChallengeId -notmatch '^[0-9a-f]{32}$') { Stop-Here 'the check ID must be the 32-character ID Studio shows' }
if ((az account show --subscription $SubId --query id -o tsv) -ne $SubId) { Stop-Here 'cannot read the Video Render subscription' }
foreach ($b in $BaseFiles.Keys) { $bf = Join-Path (Get-Location) $b
    if (-not (Test-Path -LiteralPath $bf) -or (Get-FileHash -LiteralPath $bf -Algorithm SHA256).Hash.ToLower() -cne $BaseFiles[$b]) { Stop-Here "the approved baseline $b is missing or changed" } }
$Baseline = Get-Content -LiteralPath (Join-Path (Get-Location) 'r184-p11n-baseline-f5a1888.json') -Raw | ConvertFrom-Json
$BaseSettle = Get-Content -LiteralPath (Join-Path (Get-Location) 'r184-p11q-baseline-settlement.json') -Raw | ConvertFrom-Json
$rb = Receipt-Of 'r184-p13h-receipt-*.json' 'p13h-finish'
if (-not $rb -or [string]$rb[0].commit -cne '021906ec23f85a953596131e1bafcca27b44318f' -or [string]$rb[0].collector.image -cnotmatch '^acrv437adb5497afca\.azurecr\.io/v43/1e5950bf27ef/worker@sha256:[0-9a-f]{64}$' -or [string]$rb[0].collector.image -cne [string]$rb[0].p13g.images.worker) { Stop-Here 'no SHA-checked PASS P13h receipt that proves the collector image' }
$CollectorImage = [string]$rb[0].collector.image
Say "P13h PASS $($rb[1]): collector on $CollectorImage"
$d8 = Receipt-Of 'r184-p13d-receipt-*.json' 'p13d-happy-grant'
$k9 = Receipt-Of 'r184-p11k9-receipt-*.json' 'p11k9-isolation-check'
if (-not $d8) { Stop-Here 'no SHA-checked PASS P13d receipt' }
if (-not $k9) { Stop-Here 'no SHA-checked PASS P11k9 receipt' }
$RenderVersion = [string]$d8[0].before.secretVersion
$GrantName = ([string]$d8[0].plannedGrant.id -split '/')[-1]
if ($RenderVersion -notmatch '^[0-9a-f]{32}$' -or $GrantName -notmatch '^[0-9a-f-]{36}$') { Stop-Here 'the P13d receipt lacks the pinned version or the grant' }
$receipt.evidence = [ordered]@{ p13h = $rb[1]; p13hSha = $rb[2]; laneImage = $LaneImage; collectorImage = $CollectorImage; p13d = $d8[1]; p13dSha = $d8[2]; p11k9 = $k9[1]; p11k9Sha = $k9[2] }
Say "P13d PASS $($d8[1]) ($Secret $($RenderVersion.Substring(0,8)), grant $GrantName); P11k9 PASS $($k9[1])"
$i9 = Receipt-Of 'r184-p13i-receipt-*.json' 'p13i-lane-schedule'; if ($i9) { $P13i = $i9; $receipt.evidence.p13i = $i9[1]; $receipt.evidence.p13iSha = $i9[2] }
$lj = JobGet $Lane
$bad = LaneProblem $lj
if ($bad) { Stop-Here "the lane job is not the approved workload ($bad)" }
if (-not (LaneIdentityOk $lj)) { Stop-Here 'the lane identity type is not UserAssigned only, or its settings are ambiguous' }
$lc = $lj.properties.template.containers[0]
if ((EnvVal $lc.env $NameSetting) -cne $Secret -or (EnvVal $lc.env $Setting) -cne $RenderVersion) { Stop-Here 'the lane is not pinned to teams-fal-happy-render at the P13d version' }
if (@($lc.env | Where-Object { $_ -and $_.name -eq $AttestSetting }).Count) { Stop-Here "the lane job itself has $AttestSetting set" }
$LanePrincipal = [string]$lj.identity.userAssignedIdentities.(@($lj.identity.userAssignedIdentities.PSObject.Properties.Name)[0]).principalId
if (-not (LaneRolesOk $LanePrincipal)) { Stop-Here 'the lane''s vault access is not exactly the two P13d grants' }
if (Lane-Busy $lj) { Stop-Here 'a lane execution is in flight' }
Say "lane: approved workload, pinned to $Secret, exactly the two P13d grants, idle"
$cj = JobGet $Collector
$bad = CollectorProblem $cj
if ($bad) { Stop-Here "the collector job is not the P13h workload with the P11k8 settings ($bad)" }
$cc = $cj.properties.template.containers[0]
$CollectorPrincipalId = CollectorPrincipal $cj
if (-not (CollectorRolesOk $CollectorPrincipalId)) { Stop-Here 'the collector''s vault access is not exactly its two team grants' }
$snapC = CollectorSnap $cj
Say 'collector: P11k8 configuration (team read secrets, inventory), exactly its two team grants'
} catch { Stop-Here "phase 1 could not complete: $($_.Exception.Message)" }
Say 'PHASE 1 PASS.'

# ------------------------------------------------------------------ run 1: render attestation (lane, attest mode only)
$r1 = $null; $r2 = $null; $err = $null
try {
    $state0 = Ledger-State 'before the attestations'; $receipt.ledgerBefore = $state0        # both stops set, no plan, nothing held
    $envLane = EnvCopy $lc @{ $AttestSetting = $ChallengeId }
    if (@($envLane | Where-Object { $_.name -eq $AttestSetting -and $_.value -ceq $ChallengeId }).Count -ne 1) { throw 'the attest setting is not in the start request' }
    $lj2 = JobGet $Lane
    if ((LaneSnap $lj2) -cne (LaneSnap $lj) -or (LaneProblem $lj2) -or -not (LaneIdentityOk $lj2)) { throw 'the lane job changed since phase 1' }
    if (Lane-Busy $lj) { throw 'a lane execution is in flight' }
    if (-not (LaneRolesOk $LanePrincipal)) { throw 'the lane''s vault access changed' }
    $cmd1 = @('python', '-c', $LaneProg)
    $ex1 = Start-Run $Lane $lc $cmd1 $envLane
    Say "render attestation: lane execution $ex1 started (attestation function only)"
    $w1 = Wait-Line $Lane $ex1 $lc.name 'R184P11D3'
    if (-not (Own-Run $Lane $ex1 $lc $cmd1 $envLane)) { throw "lane execution $ex1 did not run exactly the requested workload; its attestation is not accepted (do not record the activation)" }
    $att1 = Typed $w1 'lane-attest' $ex1 $LaneClient
    $r1 = [ordered]@{ execution = $ex1; status = $w1.status; attest = $att1 }
    Say "render attestation: status=$($w1.status) attest=$att1"
    if ($att1 -cne 'attested') { throw "render attestation not recorded ($att1)" }

    # -------------------------------------------------------------- run 2: key-policy attestation (collector)
    for ($i = 1; $i -le 18 -and @(InFlight $Lane).Count; $i++) { Start-Sleep -Seconds 10 }                # run 1 must be proven over
    if (@(InFlight $Lane).Count) { throw 'the lane run is not proven to have ended' }
    $lj4 = JobGet $Lane; if ((LaneSnap $lj4) -cne (LaneSnap $lj) -or (LaneProblem $lj4)) { throw 'the lane job changed after run 1' }
    $cj2 = JobGet $Collector
    if ((CollectorProblem $cj2) -or (CollectorSnap $cj2) -cne $snapC) { throw 'the collector job changed (template, schedule/configuration or identity)' }
    if (-not (CollectorRolesOk $CollectorPrincipalId)) { throw 'the collector''s vault access changed' }
    $envColl = EnvCopy $cc @{}; $cmd2 = @('python', '-c', $CollectorProg, $ChallengeId)
    $ex2 = Start-Run $Collector $cc $cmd2 $envColl
    Say "key-policy attestation: collector execution $ex2 started (attestation function only)"
    $w2 = Wait-Line $Collector $ex2 $cc.name 'R184P11D3'
    if (-not (Own-Run $Collector $ex2 $cc $cmd2 $envColl)) { throw "collector execution $ex2 did not run exactly the requested workload; its attestation is not accepted (do not record the activation)" }
    $att2 = Typed $w2 'collector-attest' $ex2 $CollectorClient
    $r2 = [ordered]@{ execution = $ex2; status = $w2.status; attest = $att2 }
    Say "key-policy attestation: status=$($w2.status) attest=$att2"
    if ($att2 -cne 'attested') { throw "key-policy attestation not recorded ($att2)" }
    $s1 = Ledger-State 'after the attestations'; $receipt.ledgerAfter = $s1; $n = Same-State $state0 $s1; if ($n) { throw "$n changed during the attestations" }
} catch { $err = $_.Exception.Message; Say "ERROR: $err" }
$after = $null
try { $cj3 = JobGet $Collector
      $lj3 = JobGet $Lane
      $after = ((LaneSnap $lj3) -ceq (LaneSnap $lj) -and (LaneIdentityOk $lj3) -and (LaneRolesOk $LanePrincipal) -and -not (CollectorProblem $cj3) `
                -and (CollectorSnap $cj3) -ceq $snapC `
                -and (CollectorRolesOk $CollectorPrincipalId)) } catch { $after = $false }
Say "lane and collector jobs and their vault access unchanged = $after"
$receipt.render = $r1; $receipt.keyPolicy = $r2; $receipt.error = $err; $receipt.jobsUnchanged = $after
$ok = (-not $err -and $after -and $r1 -and $r2)
$rs = Save-Receipt $(if ($ok) { 'PASS' } else { 'CHECK' })
Say "receipt $(Split-Path $Rp -Leaf) sha256=$rs"
if ($ok) { Say "RESULT: PASS - both attestations recorded for check $ChallengeId. Nothing was sent. Continue in Studio (record the activation / Resume), then tell Claude 'done'." }
else { Say "RESULT: CHECK - not proven (see above); nothing was sent. In Studio the check's status shows which attestations the ledger holds; do not record the activation. Tell Claude 'done'." }
