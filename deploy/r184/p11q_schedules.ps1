<#
R184 P11q - SCHEDULES for the paid test: settlement and adopter every 5 minutes. Run it after Resume, right before the canary (P12a).
Settlement releases holds and finishes shots in the ledger; the adopter fetches a finished shot from Fal with its read-only team key
and archives it. Neither can send a render: they have no render key. This script starts no render and spends nothing.
Changes ONLY the trigger of the two jobs (Manual -> Schedule '*/5 * * * *'). Image, settings, identity, timeout and retry stay.
PHASE 1 (read-only): both jobs are exactly the approved workloads on the real ledger, idle. A job already on this schedule is kept.
PHASE 2, per job: one ordinary trial run -> the exact original configuration saved as baseline and rollback body -> switch -> read back
  -> one scheduled run (up to 9 minutes) -> read back again. Both runs must carry the job's exact image, command and settings and
  print the complete idle report of this worker (nothing expired, released, recorded or finalized). The first problem stops the script.
Receipt r184-p11q-receipt-<utc>.json (+ .sha256). Run:  pwsh -ExecutionPolicy Bypass -File .\p11q_schedules.ps1   [-CheckOnly]
#>
param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rt = 'rg-textvideo-r4-window'; $ArmApi = '2024-03-01'; $Cron = '*/5 * * * *'
$Image = 'acrv437adb5497afca.azurecr.io/v43/1e5950bf27ef/worker@sha256:ca8ed7b55e76583a07a94c0105d5ca7398296d5b4670f78186bc480d58d9b39c'
$IdBase = "/subscriptions/$SubId/resourcegroups/$Rt/providers/Microsoft.ManagedIdentity/userAssignedIdentities"
$LedgerPins = [ordered]@{ LEDGER_ACCOUNT_FP = 'fal-e4485d481c5bbf538b79d0fa'; LEDGER_INVENTORY_DIGEST = 'ad570deb0db39180ca647172766cb52106989b48b8e1373e32c4e07ed676e408'
    LEDGER_WRITER_URL = 'https://ca-vr-prod-ledger-writer.internal.livelystone-efc4330f.eastus.azurecontainerapps.io'
    LEDGER_WRITER_AUDIENCE = 'api://b84822b9-6591-453f-ab57-3732c37f0af0'; LEDGER_ENVIRONMENT = 'prod'; LEDGER_PROTOCOL = '3' }
$Jobs = [ordered]@{
    settlement = @{ job = 'job-r184-settlement'; client = '950483f7-b61d-411c-96a9-4a57c4a293b2'; identity = 'id-vr-prod-ledger-settle'; command = 'python ledger_jobs_main.py settlement'
        pins = [ordered]@{ AZURE_CLIENT_ID = '950483f7-b61d-411c-96a9-4a57c4a293b2'; LEDGER_PAYLOAD_STORAGE_ACCOUNT = 'stvrprod41fbffdc'; LEDGER_PAYLOAD_TABLE = 'LvShotPayloads' } }
    adopter = @{ job = 'job-r184-adopter'; client = '1dcba9f4-416b-4229-be7b-f3831791233f'; identity = 'id-vr-prod-lv-adopter'; command = 'python ledger_adopter_main.py'
        pins = [ordered]@{ AZURE_CLIENT_ID = '1dcba9f4-416b-4229-be7b-f3831791233f'; STUDIO_FAL_ADOPTER_CLIENT_ID = '1dcba9f4-416b-4229-be7b-f3831791233f'; STUDIO_FAL_VAULT_NAME = 'kv-vr-prod-41fbffdc'
            STUDIO_FAL_ADOPTER_SECRET_VERSION = '7498680f0b2f4b7f9494fdf1260f30c2'; LV_QUOTE_TABLE = 'LvLedgerS522'; LV_ARCHIVE_CONTAINER = 'long-video-pilot' } }
}
$Terminal = @('Succeeded', 'Failed', 'Stopped', 'Degraded')
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p11q-log-$Stamp.txt"; $Rp = Join-Path (Get-Location) "r184-p11q-receipt-$Stamp.json"
$receipt = [ordered]@{ step = 'p11q-schedules'; utc = $Stamp; cron = $Cron; rollback = @(); jobs = [ordered]@{} }
$Phase2 = $false
function Say($m) { $line = "[{0:u}] {1}" -f (Get-Date).ToUniversalTime(), $m; Write-Host $line; Add-Content -LiteralPath $Log -Value $line -Encoding utf8 }
function Save-Receipt($result) {
    $receipt.result = $result; $receipt | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $Rp -Encoding utf8NoBOM
    $rs = (Get-FileHash -LiteralPath $Rp -Algorithm SHA256).Hash.ToLower(); "$rs  $(Split-Path $Rp -Leaf)" | Set-Content -LiteralPath "$Rp.sha256" -Encoding ascii; return $rs }
function Stop-Here($m) { Say "STOP: $m"; if ($Phase2) { try { $null = Save-Receipt "STOPPED: $m" } catch {} }; foreach ($x in @($receipt.rollback)) { Say "  rollback available: $x" }; Say "RESULT: STOPPED. Tell Claude 'done'."; exit 2 }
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
function EnvMap($list) { $m = [ordered]@{}; foreach ($e in @($list | Where-Object { $_ })) { $m[$e.name] = $e }; return $m }
function EnvVal($map, $n) { if ($map.Contains($n) -and $map[$n].PSObject.Properties['value']) { return [string]$map[$n].value }; return $null }
function JobPath($job) { return "/subscriptions/$SubId/resourceGroups/$Rt/providers/Microsoft.App/jobs/$job" }
function Get-Job($job) { return (Rest 'get' (JobPath $job) $null) }
function SnapOf($o) { return (Snap @($o.properties.template, $o.properties.configuration, $o.identity)) }
function TemplateProblem($t, [string]$command = '') {
    # one container, no init container, volume, mount or extra argument, and exactly this start command (none = the image's own)
    if (@(Prop $t 'containers' | Where-Object { $_ }).Count -ne 1) { return 'containers' }
    foreach ($n in @('initContainers', 'volumes', 'serviceBinds')) { if (@(Prop $t $n | Where-Object { $_ }).Count) { return "unexpected $n" } }
    $c = @($t.containers)[0]
    if (@(Prop $c 'volumeMounts' | Where-Object { $_ }).Count) { return 'unexpected volumeMounts' }
    if (@(Prop $c 'args' | Where-Object { $null -ne $_ }).Count) { return "unexpected arguments: $(@($c.args) -join ' ')" }
    if ((@(Prop $c 'command' | Where-Object { $null -ne $_ }) -join ' ') -cne $command) { return "start command: $(@(Prop $c 'command') -join ' ')" }
    return $null
}
function JobProblem($j, $images, $client, $identityName, $pins, [string]$trigger, [string]$command) {
    $c = @($j.properties.template.containers)
    $tp = TemplateProblem $j.properties.template $command; if ($tp) { return $tp }
    if ($images -cnotcontains [string]$c[0].image) { return "image $($c[0].image)" }
    $cfg = $j.properties.configuration
    if ([string]$cfg.triggerType -cne $trigger) { return "trigger $($cfg.triggerType)" }
    if ($trigger -ceq 'Schedule') {
        $cron = $(if ($cfg.PSObject.Properties['scheduleTriggerConfig'] -and $cfg.scheduleTriggerConfig) { [string]$cfg.scheduleTriggerConfig.cronExpression } else { '' })
        if ($cron -cne '* * * * *') { return "schedule '$cron'" }
    }
    if ([string]$j.identity.type -cne 'UserAssigned') { return 'identity type' }
    $ids = @($j.identity.userAssignedIdentities.PSObject.Properties.Name)
    if ($ids.Count -ne 1 -or $ids[0].ToLowerInvariant() -ne "$IdBase/$identityName".ToLowerInvariant() -or [string]$j.identity.userAssignedIdentities.($ids[0]).clientId -ne $client) { return 'identity' }
    $m = EnvMap $c[0].env
    if (@($c[0].env | Where-Object { $_ }).Count -ne $m.Count) { return 'duplicate settings' }
    foreach ($set in @($LedgerPins, $pins)) { foreach ($n in $set.Keys) { if ((EnvVal $m $n) -cne $set[$n]) { return "setting $n" } } }
    if ($m.Contains('LEDGER_ATTEST_CHALLENGE')) { return 'LEDGER_ATTEST_CHALLENGE is set' }
    return $null
}
function IsInt($v) { return ($v -is [int] -or $v -is [long]) }
function AzArray([string[]]$A) {
    # the CLI output must be a genuine JSON array ("[]" is valid); null, blank or malformed output throws, it never means "none"
    if ($A -notcontains '--subscription') { $A = @($A + @('--subscription', $SubId)) }
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --output json --only-show-errors 2>$errFile; $code = $LASTEXITCODE
          $err = Get-Content -Raw -Path $errFile -ErrorAction SilentlyContinue }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { throw "az $($A[0..3] -join ' ') failed: $err" }
    $t = ($out | Out-String).Trim()
    if (-not $t.StartsWith('[')) { throw "az $($A[0..3] -join ' ') did not return a JSON array" }
    $arr = ConvertFrom-Json -InputObject $t -NoEnumerate
    if ($arr -isnot [System.Array]) { throw 'the list is not an array' }
    return ,$arr
}
function Executions($job) {
    # every row needs a name, a known status and a start time; anything else throws
    $l = AzArray @('containerapp', 'job', 'execution', 'list', '-g', $Rt, '-n', $job, '--query', '[].{name:name,status:properties.status,start:properties.startTime,end:properties.endTime}')
    $names = @{}
    foreach ($x in $l) {
        if ($null -eq $x -or -not $x.PSObject.Properties['name'] -or -not $x.name -or -not $x.PSObject.Properties['status'] -or [string]$x.status -notin @('Running', 'Processing', 'Unknown', 'Succeeded', 'Failed', 'Stopped', 'Degraded')) { throw "malformed execution list for $job" }
        if ($names.ContainsKey([string]$x.name)) { throw "execution $($x.name) is listed twice for $job" }; $names[[string]$x.name] = 1
        if (-not $x.PSObject.Properties['start'] -or -not $x.start) { if ([string]$x.status -in $Terminal) { throw "malformed execution list for $job" } }
    }
    return @($l)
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
function Is-Scheduled($job, $x) {
    # Azure names a scheduled run <job>-<minutes since 1970>; a run started by hand gets a random ending
    if ([string]$x.name -cnotmatch "^$([regex]::Escape($job))-(\d{8,9})$") { return $false }
    $at = [DateTimeOffset]::FromUnixTimeSeconds(60 * [long]$Matches[1]).UtcDateTime; $s = When $x.start
    return ($null -ne $s -and $s -ge $at.AddMinutes(-1) -and $s -le $at.AddMinutes(10))
}
function Exec-Log($job, $exName, $container) {
    # empty unless the read itself succeeded
    $t = (& az containerapp job logs show -g $Rt -n $job --subscription $SubId --execution $exName --container $container --tail 100 --format text --only-show-errors 2>$null | Out-String)
    if ($LASTEXITCODE -ne 0) { return '' }
    return $t
}
function Prop($o, $n) { if ($o -and $o.PSObject.Properties[$n]) { return $o.$n }; return $null }

function Trigger-Of($j) {
    $cfg = $j.properties.configuration
    if ($cfg.triggerType -ceq 'Manual') { return 'Manual' }
    if ($cfg.triggerType -ceq 'Schedule' -and $cfg.PSObject.Properties['scheduleTriggerConfig'] -and $cfg.scheduleTriggerConfig -and $cfg.scheduleTriggerConfig.cronExpression -ceq $Cron) { return 'Schedule' }
    return 'unexpected'
}
function Workload-Problem($j, $d) {
    # the shared check wants one exact trigger; the every-5-minutes schedule is checked by Trigger-Of
    $t = Trigger-Of $j; if ($t -eq 'unexpected') { return 'trigger' }
    $x = Copy-Deep $j; $x.properties.configuration.triggerType = 'Manual'
    return (JobProblem $x @($Image) $d.client $d.identity $d.pins 'Manual' $d.command)
}
function NonTrigger($j) {
    # template, identity and every configuration field except the three trigger fields
    $c = Copy-Deep $j.properties.configuration
    foreach ($n in @('triggerType', 'manualTriggerConfig', 'scheduleTriggerConfig')) { $c.PSObject.Properties.Remove($n) }
    return (Snap @($j.properties.template, $c, $j.identity))
}
function EmptyObj($o, $n) { return ($o -and $o.PSObject.Properties[$n] -and $o.$n -is [System.Management.Automation.PSCustomObject] -and @($o.$n.PSObject.Properties).Count -eq 0) }
function Only($o, [string[]]$names) { return ($o -is [System.Management.Automation.PSCustomObject] -and ((@($o.PSObject.Properties | ForEach-Object { $_.Name }) | Sort-Object) -join ',') -ceq (($names | Sort-Object) -join ',')) }
function Idle-Report($k, $rep) {
    # the exact report of this worker when there is nothing to do
    if ($k -ceq 'adopter') { return ((Only $rep @('job', 'idle')) -and $rep.job -ceq 'adopter' -and $rep.idle -is [bool] -and $rep.idle) }
    if (-not (Only $rep @('job', 'report')) -or $rep.job -cne 'settlement' -or -not (Only $rep.report @('expired', 'payloadCleanup', 'releases', 'v3'))) { return $false }
    $pc = $rep.report.payloadCleanup                                  # this worker (source 9a86342) always reports its payload-row cleanup
    if (-not (Only $pc @('deleted', 'kept', 'raced', 'unknown'))) { return $false }
    foreach ($n in @('deleted', 'kept', 'raced', 'unknown')) { if (-not (IsInt $pc.$n) -or $pc.$n -ne 0) { return $false } }
    if (-not (EmptyObj $rep.report 'expired') -or -not (EmptyObj $rep.report 'releases')) { return $false }
    $v = $rep.report.v3
    if (-not (Only $v @('terminal', 'finalized', 'fence')) -or -not (EmptyObj $v 'terminal') -or -not (EmptyObj $v 'finalized')) { return $false }
    return ($v.fence -is [System.Management.Automation.PSCustomObject] -and (Prop $v.fence 'released') -is [bool] -and -not $v.fence.released)
}
function Sched-Ok($d, $keep) {
    $a = Get-Job $d.job; $ac = $a.properties.configuration
    return ((Trigger-Of $a) -eq 'Schedule' -and [int]$ac.scheduleTriggerConfig.parallelism -eq 1 -and [int]$ac.scheduleTriggerConfig.replicaCompletionCount -eq 1 -and $null -eq (Prop $ac 'manualTriggerConfig') `
            -and (NonTrigger $a) -ceq $keep -and $a.properties.provisioningState -ceq 'Succeeded' -and -not (Workload-Problem $a $d))
}
function Proven-Run($k, $job, $x, $template) {
    # @(ok, reason, report line) for one finished run; $null while its template or log is not there yet
    if ([string]$x.status -cne 'Succeeded') { return ,@($false, "it ended as $($x.status)", '') }
    $own = Exec-Template $job ([string]$x.name)
    if (-not $own) { return $null }
    if ((TemplateKey $own) -cne (TemplateKey $template)) { return ,@($false, 'its image, command or settings are not the approved ones', '') }
    $lines = @((Exec-Log $job ([string]$x.name) @($template.containers)[0].name) -split "`n" | Where-Object { $_ -match '\{\s*"(job|report|idle|halted|refused)":' })
    if ($lines.Count -eq 0) { return $null }
    if ($lines.Count -ne 1) { return ,@($false, 'more than one report line', '') }
    $rep = $null; try { $rep = ($lines[0] -replace '^[^{]*', '').Trim() | ConvertFrom-Json } catch { $rep = $null }
    if (-not (Idle-Report $k $rep)) { return ,@($false, 'not the complete idle report of this worker', $lines[0].Trim()) }
    return ,@($true, 'complete idle report', $lines[0].Trim())
}
try {
Say "== P11q PHASE 1 (read-only). Log: $Log =="
if ((az account show --subscription $SubId --query id -o tsv) -ne $SubId) { Stop-Here 'cannot read the Video Render subscription' }
$before = [ordered]@{}
foreach ($k in $Jobs.Keys) {
    $d = $Jobs[$k]; $j = Get-Job $d.job
    $bad = Workload-Problem $j $d
    if ($bad) { Stop-Here "$($d.job) is not the approved workload ($bad)" }
    if (@(Prop $j.properties.configuration 'secrets' | Where-Object { $_ }).Count) { Stop-Here "$($d.job) has job secrets; not expected" }
    $o = @(Open-Runs $d.job)
    if ((Trigger-Of $j) -eq 'Manual' -and $o.Count) { Stop-Here "$($d.job) run $($o[0].name) is $($o[0].status) without a confirmed end" }
    # the original configuration, saved once before the first change; every later run compares with it
    $bf = Join-Path (Get-Location) "r184-p11q-baseline-$k.json"
    if ((Test-Path -LiteralPath $bf) -or (Test-Path -LiteralPath "$bf.sha256")) {
        if (-not (Test-Path -LiteralPath $bf) -or -not (Test-Path -LiteralPath "$bf.sha256") -or (Get-FileHash -LiteralPath $bf -Algorithm SHA256).Hash.ToLower() -cne ((Get-Content -LiteralPath "$bf.sha256" -Raw).Trim() -split '\s+')[0]) { Stop-Here "the saved baseline of $($d.job) is incomplete or changed" }
        $sb = Get-Content -LiteralPath $bf -Raw | ConvertFrom-Json
        if ($sb.job -cne $d.job -or (NonTrigger $j) -cne [string]$sb.nonTrigger) { Stop-Here "$($d.job) differs from its saved baseline in more than the trigger" }
        if ((Trigger-Of $j) -eq 'Manual' -and (Snap $j.properties.configuration.manualTriggerConfig) -cne [string]$sb.manual) { Stop-Here "$($d.job) manual settings differ from the saved baseline" }
    } elseif ((Trigger-Of $j) -ne 'Manual') { Stop-Here "$($d.job) is already scheduled but there is no saved baseline" }
    elseif (-not (Prop $j.properties.configuration 'manualTriggerConfig')) { Stop-Here "$($d.job) has no manual settings to save" }
    $before[$k] = $j
    Say "$($d.job): approved workload, trigger=$(Trigger-Of $j)"
}
if ($CheckOnly) { Say 'PHASE 1 PASS (check only). Nothing changed.'; exit 0 }
Say 'PHASE 1 PASS. Continuing (no pause: no key, no spend). About 10-20 minutes.'
$Phase2 = $true; $null = Save-Receipt 'IN_PROGRESS'
foreach ($k in $Jobs.Keys) {
    $d = $Jobs[$k]; $j = $before[$k]; $ct = $j.properties.template; $cfg = $j.properties.configuration; $keep = NonTrigger $j
    Say "== $($d.job) =="
    $exName = ''
    if ((Trigger-Of $j) -eq 'Manual') {
        if (@(Open-Runs $d.job).Count) { Stop-Here "$($d.job) already has a run in flight" }
        if ((SnapOf (Get-Job $d.job)) -cne (SnapOf $j)) { Stop-Here "$($d.job) changed since phase 1" }
        $ex = Az-Json @('containerapp', 'job', 'start', '-g', $Rt, '-n', $d.job); $exName = [string](Prop $ex 'name')
        if (-not $exName) { Stop-Here 'the trial run returned no execution name' }
        $r = $null
        for ($i = 1; $i -le 40 -and -not $r; $i++) {
            Start-Sleep -Seconds 10
            $x = @(Executions $d.job | Where-Object { [string]$_.name -ceq $exName -and ((Settled $_) -or [string]$_.status -in @('Failed', 'Stopped', 'Degraded')) })
            if ($x.Count -eq 1) { $r = Proven-Run $k $d.job $x[0] $ct }
        }
        Say "trial ${exName}: $(if ($r) { "ok=$($r[0]), $($r[1]) $($r[2])" } else { 'no result' })"
        if (-not $r -or -not $r[0]) { Stop-Here "$($d.job) trial run was not proven; it stays Manual" }
        $bf = Join-Path (Get-Location) "r184-p11q-baseline-$k.json"
        if (-not (Test-Path -LiteralPath $bf)) {
            [ordered]@{ job = $d.job; nonTrigger = $keep; manual = (Snap $cfg.manualTriggerConfig) } | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $bf -Encoding utf8NoBOM
            "$((Get-FileHash -LiteralPath $bf -Algorithm SHA256).Hash.ToLower())  $(Split-Path $bf -Leaf)" | Set-Content -LiteralPath "$bf.sha256" -Encoding ascii }
        # rollback = the exact original configuration; the change = the same configuration with only the trigger fields replaced
        $back = Copy-Deep $cfg; $back | Add-Member -Force -NotePropertyName scheduleTriggerConfig -NotePropertyValue $null
        $rbPath = Join-Path (Get-Location) "r184-p11q-rollback-$k-$Stamp.json"
        @{ properties = @{ configuration = $back } } | ConvertTo-Json -Depth 30 | Set-Content -LiteralPath $rbPath -Encoding utf8NoBOM
        $rb = "az rest --method patch --url `"https://management.azure.com$(JobPath $d.job)?api-version=$ArmApi`" --body `"@$rbPath`""
        $receipt.rollback += $rb; $null = Save-Receipt 'IN_PROGRESS'; Say "ROLLBACK (back to Manual): $rb"
        $new = Copy-Deep $cfg; $new.triggerType = 'Schedule'
        $new | Add-Member -Force -NotePropertyName scheduleTriggerConfig -NotePropertyValue ([ordered]@{ cronExpression = $Cron; parallelism = 1; replicaCompletionCount = 1 })
        $new | Add-Member -Force -NotePropertyName manualTriggerConfig -NotePropertyValue $null
        if (@(Open-Runs $d.job).Count) { Stop-Here "$($d.job) has a run in flight; not scheduling" }
        if ((SnapOf (Get-Job $d.job)) -cne (SnapOf $j)) { Stop-Here "$($d.job) changed during the trial; not scheduling" }
        $null = Rest 'patch' (JobPath $d.job) @{ properties = @{ configuration = $new } }
        for ($i = 1; $i -le 12; $i++) { Start-Sleep -Seconds 5; $a = Get-Job $d.job; if ($a.properties.provisioningState -in @('Succeeded', 'Failed')) { break } }
    } else { Say 'already on the schedule; checking one run' }
    if (-not (Sched-Ok $d $keep)) { Stop-Here "$($d.job) read-back differs" }
    Say 'trigger=Schedule every 5 minutes; every other field unchanged'
    $from = (Get-Date).ToUniversalTime(); $r = $null; $seen = ''
    Say 'waiting for one scheduled run (up to 9 minutes)'
    for ($i = 1; $i -le 36 -and -not $r; $i++) {
        Start-Sleep -Seconds 15
        if ($i % 4 -eq 0) { Say "  ... still waiting ($($i * 15) s)" }
        # the first scheduled run (by name and time) that started after the read-back; a run started by hand never counts
        $x = @(Executions $d.job | Where-Object { (Is-Scheduled $d.job $_) -and (When $_.start) -gt $from } | Sort-Object { When $_.start } | Select-Object -First 1)
        if ($x.Count -eq 1 -and ((Settled $x[0]) -or [string]$x[0].status -in @('Failed', 'Stopped', 'Degraded'))) { $seen = [string]$x[0].name; $r = Proven-Run $k $d.job $x[0] $ct }
    }
    if (-not $r) { Stop-Here "no scheduled $($d.job) run was proven in 9 minutes" }
    Say "scheduled run ${seen}: ok=$($r[0]), $($r[1]) $($r[2])"
    if (-not $r[0]) { Stop-Here "the scheduled $($d.job) run was not proven" }
    if (-not (Sched-Ok $d $keep)) { Stop-Here "$($d.job) changed while it was watched" }
    $receipt.jobs[$k] = [ordered]@{ job = $d.job; trial = $exName; scheduledRun = $seen; report = $r[2] }; $null = Save-Receipt 'IN_PROGRESS'
}
foreach ($k in $Jobs.Keys) { if (-not (Sched-Ok $Jobs[$k] (NonTrigger $before[$k]))) { Stop-Here "$($Jobs[$k].job) changed before the end" } }
$rs = Save-Receipt 'PASS'
Say "receipt $(Split-Path $Rp -Leaf) sha256=$rs"
Say "RESULT: PASS - settlement and adopter run every 5 minutes. Nothing was rendered or spent. Tell Claude 'done'."
} catch { Say "ERROR: $($_.Exception.Message)"; if ($Phase2) { try { $null = Save-Receipt "ERROR: $($_.Exception.Message)" } catch {} }; foreach ($x in @($receipt.rollback)) { Say "  rollback available: $x" }; Say "RESULT: STOPPED at an error. Tell Claude 'done'."; exit 2 }
