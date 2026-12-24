<#
R184 P11q - SCHEDULES for the paid test: settlement and adopter every 5 minutes. Run it after Resume, right before the canary (P12a).
Settlement releases holds and finishes shots in the ledger; the adopter fetches a finished shot from Fal with its read-only team key
and archives it. Neither can send a render: they have no render key. This script starts no render and spends nothing.
Changes ONLY the trigger of the two jobs (Manual -> Schedule '*/5 * * * *'). Image, settings, identity, timeout and retry stay.
PHASE 1 (read-only): both jobs are exactly the approved workloads on the real ledger, idle. A job already on this schedule is kept.
PHASE 2, per job: one ordinary trial run that must finish cleanly -> rollback body saved to a file -> switch -> read back ->
  one clean scheduled run (up to 9 minutes). The first problem stops the script.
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
    LEDGER_WRITER_AUDIENCE = 'api://b84822b9-6591-453f-ab57-3732c37f0af0'; LEDGER_ENVIRONMENT = 'prod' }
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
function JobProblem($j, $images, $client, $identityName, $pins, [string]$trigger, [string]$command) {
    $c = @($j.properties.template.containers)
    if ($c.Count -ne 1) { return 'containers' }
    if ($images -cnotcontains [string]$c[0].image) { return "image $($c[0].image)" }
    $cfg = $j.properties.configuration
    if ([string]$cfg.triggerType -cne $trigger) { return "trigger $($cfg.triggerType)" }
    if ($trigger -ceq 'Schedule') {
        $cron = $(if ($cfg.PSObject.Properties['scheduleTriggerConfig'] -and $cfg.scheduleTriggerConfig) { [string]$cfg.scheduleTriggerConfig.cronExpression } else { '' })
        if ($cron -cne '* * * * *') { return "schedule '$cron'" }
    }
    if ($command -and (@($c[0].command) -join ' ') -cne $command) { return 'command' }
    if ([string]$j.identity.type -cne 'UserAssigned') { return 'identity type' }
    $ids = @($j.identity.userAssignedIdentities.PSObject.Properties.Name)
    if ($ids.Count -ne 1 -or $ids[0].ToLowerInvariant() -ne "$IdBase/$identityName".ToLowerInvariant() -or [string]$j.identity.userAssignedIdentities.($ids[0]).clientId -ne $client) { return 'identity' }
    $m = EnvMap $c[0].env
    if (@($c[0].env | Where-Object { $_ }).Count -ne $m.Count) { return 'duplicate settings' }
    foreach ($set in @($LedgerPins, $pins)) { foreach ($n in $set.Keys) { if ((EnvVal $m $n) -cne $set[$n]) { return "setting $n" } } }
    if ($m.Contains('LEDGER_ATTEST_CHALLENGE')) { return 'LEDGER_ATTEST_CHALLENGE is set' }
    return $null
}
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
    $l = AzArray @('containerapp', 'job', 'execution', 'list', '-g', $Rt, '-n', $job, '--query', '[].{name:name,status:properties.status,start:properties.startTime}')
    foreach ($x in $l) {
        if ($null -eq $x -or -not $x.PSObject.Properties['name'] -or -not $x.name -or -not $x.PSObject.Properties['status'] -or [string]$x.status -notin @('Running', 'Processing', 'Unknown', 'Succeeded', 'Failed', 'Stopped', 'Degraded')) { throw "malformed execution list for $job" }
        if (-not $x.PSObject.Properties['start'] -or -not $x.start) { if ([string]$x.status -in $Terminal) { throw "malformed execution list for $job" } }
    }
    return @($l)
}
function Exec-Container($job, $exName) {
    # the execution's OWN container (image and command), not the job's
    $x = Az-Json @('containerapp', 'job', 'execution', 'show', '-g', $Rt, '-n', $job, '--job-execution-name', $exName, '--query', 'properties.template.containers[0].{image:image,command:command}') -AllowFail
    if ((Failed $x) -or $null -eq $x -or -not $x.PSObject.Properties['image'] -or -not $x.image) { return $null }
    return $x
}
function Exec-Log($job, $exName, $container) {
    return (& az containerapp job logs show -g $Rt -n $job --subscription $SubId --execution $exName --container $container --tail 100 --format text --only-show-errors 2>$null | Out-String)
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
function Clean-Run($job, $exName, $status, $container) {
    # @(clean, report line) for one finished ordinary run; $null while its log is not there yet
    $line = @((Exec-Log $job $exName $container) -split "`n" | Where-Object { $_ -match '\{.*"job": "(settlement|adopter)".*\}' }) | Select-Object -Last 1
    if (-not $line) { return $null }
    $rep = $null; try { $rep = ($line -replace '^[^{]*', '').Trim() | ConvertFrom-Json } catch { $rep = $null }
    $bad = (-not $rep -or @('halted', 'refused', 'held', 'finalHeld' | Where-Object { $rep.PSObject.Properties[$_] }).Count -ne 0)
    return ,@(($status -ceq 'Succeeded' -and -not $bad), $line.Trim())
}
try {
Say "== P11q PHASE 1 (read-only). Log: $Log =="
if ((az account show --subscription $SubId --query id -o tsv) -ne $SubId) { Stop-Here 'cannot read the Video Render subscription' }
$before = [ordered]@{}
foreach ($k in $Jobs.Keys) {
    $d = $Jobs[$k]; $j = Get-Job $d.job
    $bad = Workload-Problem $j $d
    if ($bad) { Stop-Here "$($d.job) is not the approved workload ($bad)" }
    $before[$k] = $j
    Say "$($d.job): approved workload, trigger=$(Trigger-Of $j)"
}
if ($CheckOnly) { Say 'PHASE 1 PASS (check only). Nothing changed.'; exit 0 }
Say 'PHASE 1 PASS. Continuing (no pause: no key, no spend). About 10-20 minutes.'
$Phase2 = $true; $null = Save-Receipt 'IN_PROGRESS'
foreach ($k in $Jobs.Keys) {
    $d = $Jobs[$k]; $j = $before[$k]; $cn = $j.properties.template.containers[0].name; $cfg = $j.properties.configuration
    Say "== $($d.job) =="
    if ((Trigger-Of $j) -eq 'Manual') {
        if (@(Executions $d.job | Where-Object { $_.status -notin $Terminal }).Count) { Stop-Here "$($d.job) already has a run in flight" }
        if ((SnapOf (Get-Job $d.job)) -cne (SnapOf $j)) { Stop-Here "$($d.job) changed since phase 1" }
        $ex = Az-Json @('containerapp', 'job', 'start', '-g', $Rt, '-n', $d.job); $exName = [string]$ex.name
        if (-not $exName) { Stop-Here 'the trial run returned no execution name' }
        $status = $null; $r = $null
        for ($i = 1; $i -le 40 -and -not $r; $i++) {
            Start-Sleep -Seconds 10
            $sx = Az-Json @('containerapp', 'job', 'execution', 'show', '-g', $Rt, '-n', $d.job, '--job-execution-name', $exName, '--query', 'properties.status') -AllowFail
            if (-not (Failed $sx)) { $status = [string]$sx }
            if ($status -in $Terminal) { $r = Clean-Run $d.job $exName $status $cn }
        }
        Say "trial $exName status=$status$(if ($r) { ': ' + $r[1] })"
        if (-not $r -or -not $r[0]) { Stop-Here "$($d.job) trial run was not clean; it stays Manual" }
        if ((SnapOf (Get-Job $d.job)) -cne (SnapOf $j)) { Stop-Here "$($d.job) changed during the trial; not scheduling" }
        $rbPath = Join-Path (Get-Location) "r184-p11q-rollback-$k-$Stamp.json"
        @{ properties = @{ configuration = [ordered]@{ triggerType = 'Manual'; scheduleTriggerConfig = $null; manualTriggerConfig = [ordered]@{ parallelism = 1; replicaCompletionCount = 1 }
            replicaTimeout = $cfg.replicaTimeout; replicaRetryLimit = $cfg.replicaRetryLimit } } } | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $rbPath -Encoding utf8NoBOM
        $rb = "az rest --method patch --url `"https://management.azure.com$(JobPath $d.job)?api-version=$ArmApi`" --body `"@$rbPath`""
        $receipt.rollback += $rb; $null = Save-Receipt 'IN_PROGRESS'; Say "ROLLBACK (back to Manual): $rb"
        $null = Rest 'patch' (JobPath $d.job) @{ properties = @{ configuration = [ordered]@{ triggerType = 'Schedule'; manualTriggerConfig = $null
            scheduleTriggerConfig = [ordered]@{ cronExpression = $Cron; parallelism = 1; replicaCompletionCount = 1 }; replicaTimeout = $cfg.replicaTimeout; replicaRetryLimit = $cfg.replicaRetryLimit } } }
        for ($i = 1; $i -le 12; $i++) { Start-Sleep -Seconds 5; $a = Get-Job $d.job; if ($a.properties.provisioningState -in @('Succeeded', 'Failed')) { break } }
    } else { $exName = ''; Say 'already on the schedule; checking one run' }
    $a = Get-Job $d.job; $ac = $a.properties.configuration
    $same = ((Snap $a.properties.template) -ceq (Snap $j.properties.template) -and (Snap $a.identity) -ceq (Snap $j.identity) -and $ac.replicaTimeout -eq $cfg.replicaTimeout -and $ac.replicaRetryLimit -eq $cfg.replicaRetryLimit)
    $ok = ((Trigger-Of $a) -eq 'Schedule' -and [int]$ac.scheduleTriggerConfig.parallelism -eq 1 -and [int]$ac.scheduleTriggerConfig.replicaCompletionCount -eq 1 -and $same -and $a.properties.provisioningState -ceq 'Succeeded')
    Say "trigger=$(Trigger-Of $a) every 5 minutes; everything else unchanged=$same"
    if (-not $ok) { Stop-Here "$($d.job) read-back differs" }
    $known = @(Executions $d.job | Where-Object { $_.status -in $Terminal } | ForEach-Object { [string]$_.name })
    $r = $null; $seen = ''
    Say 'waiting for one scheduled run (up to 9 minutes)'
    for ($i = 1; $i -le 36 -and -not $r; $i++) {
        Start-Sleep -Seconds 15
        if ($i % 4 -eq 0) { Say "  ... still waiting ($($i * 15) s)" }
        foreach ($e in @(Executions $d.job | Where-Object { $_.status -in $Terminal -and $known -cnotcontains [string]$_.name })) { $r = Clean-Run $d.job $e.name $e.status $cn; $seen = [string]$e.name; if ($r) { break } }
    }
    if (-not $r) { Stop-Here "no scheduled $($d.job) run finished in 9 minutes" }
    Say "scheduled run ${seen}: clean=$($r[0]): $($r[1])"
    if (-not $r[0]) { Stop-Here "the scheduled $($d.job) run was not clean" }
    $receipt.jobs[$k] = [ordered]@{ job = $d.job; trial = $exName; scheduledRun = $seen; report = $r[1] }; $null = Save-Receipt 'IN_PROGRESS'
}
$rs = Save-Receipt 'PASS'
Say "receipt $(Split-Path $Rp -Leaf) sha256=$rs"
Say "RESULT: PASS - settlement and adopter run every 5 minutes. Nothing was rendered or spent. Tell Claude 'done'."
} catch { Say "ERROR: $($_.Exception.Message)"; if ($Phase2) { try { $null = Save-Receipt "ERROR: $($_.Exception.Message)" } catch {} }; foreach ($x in @($receipt.rollback)) { Say "  rollback available: $x" }; Say "RESULT: STOPPED at an error. Tell Claude 'done'."; exit 2 }
