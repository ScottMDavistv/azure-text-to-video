<#
R184 P13i rev 2 - LANE SCHEDULE FOR HAPPYWAN: the long-video render job runs every 5 minutes (minutes 1, 6, 11, ...), one minute after settlement.
Replaces p12c_lane_schedule.ps1 (never run), which was written for the Wan 2.6 key. RUN IT AFTER the HappyWan activation is recorded and BEFORE Resume.
WHY: the ledger sends shot 2 only after shot 1 is final, so a 12-shot video needs at least 12 lane runs, not one start.
NOTHING CAN BE SENT WHILE THIS RUNS: BOTH LEDGER STOPS MUST BE SET. With them set the ledger itself refuses a plan approval
  (admission_stopped) and a send (stopped), whatever anyone clicks in Studio. This script never changes a stop. Resume is a separate step, with
  Scott's own approval, after PASS and a fresh reverify check (p13e_attest.ps1 rev 3).
PROOF: every ledger read (start, right before the switch, end) needs both stops set, no plan, nothing held or unmatched, no anomaly or conflict, and
  stop version, collector epoch, posted total and the complete activation exactly as in the first read.
AFTER RESUME, with this schedule on, "Approve with owner sign-in" in Studio is the only step left before Fal is paid.
Changes ONLY the trigger of job-r184-lane-long. Image, settings, key version, identity, timeout and retry stay, so the activation stays valid.
EVIDENCE: the lane's key version comes from the P13d PASS receipt and the adopter's image from the P13h PASS receipt. Lane, settlement and
  adopter must equal their approved baselines in full. The activation must be active for this exact lane, key version and the two HappyWan
  models. A run list with a run in it twice is thrown away and read again; a run counts as over only with proof.
PHASE 1 (read-only): receipts, baselines, schedules, lane idle.
PHASE 2: ledger check -> one idle trial -> baseline and rollback saved -> ledger check -> switch -> read back -> one idle scheduled run -> ledger check.
ROLLBACK is the lane's own Manual trigger (no key or image change). Receipt r184-p13i-receipt-<utc>.json, log r184-p13i-log-<utc>.txt.
Run:  pwsh -ExecutionPolicy Bypass -File .\p13i_lane_schedule.ps1   [-CheckOnly]
#>
param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rt = 'rg-textvideo-r4-window'; $ArmApi = '2024-03-01'; $Cron = '1-59/5 * * * *'
$Image = 'acrv437adb5497afca.azurecr.io/v43/1e5950bf27ef/worker@sha256:480793dabb3445a60e1277f8a47dd994eae7dbb1495e7084c3b994ea3306c003'
$IdBase = "/subscriptions/$SubId/resourcegroups/$Rt/providers/Microsoft.ManagedIdentity/userAssignedIdentities"
$LedgerPins = [ordered]@{ LEDGER_ACCOUNT_FP = 'fal-e4485d481c5bbf538b79d0fa'; LEDGER_INVENTORY_DIGEST = 'ad570deb0db39180ca647172766cb52106989b48b8e1373e32c4e07ed676e408'
    LEDGER_WRITER_URL = 'https://ca-vr-prod-ledger-writer.internal.livelystone-efc4330f.eastus.azurecontainerapps.io'
    LEDGER_WRITER_AUDIENCE = 'api://b84822b9-6591-453f-ab57-3732c37f0af0'; LEDGER_ENVIRONMENT = 'prod'; LEDGER_PROTOCOL = '3' }
$Jobs = [ordered]@{
    lane = @{ job = 'job-r184-lane-long'; client = 'ce476182-84be-499c-a3a5-2666fd02a3f6'; identity = 'id-vr-prod-lane-long'; command = 'python ledger_worker_main.py'
        pins = [ordered]@{ AZURE_CLIENT_ID = 'ce476182-84be-499c-a3a5-2666fd02a3f6'; STUDIO_FAL_RENDER_CLIENT_ID = 'ce476182-84be-499c-a3a5-2666fd02a3f6'; STUDIO_FAL_VAULT_NAME = 'kv-vr-prod-41fbffdc'; LEDGER_LANE = 'long-video'
            STUDIO_FAL_RENDER_SECRET_NAME = 'teams-fal-happy-render'; STUDIO_FAL_RENDER_SECRET_VERSION = ''; LEDGER_PAYLOAD_STORAGE_ACCOUNT = 'stvrprod41fbffdc'; LEDGER_PAYLOAD_TABLE = 'LvShotPayloads'
            LEDGER_DEPLOYMENT_IMAGE_DIGEST = 'sha256:480793dabb3445a60e1277f8a47dd994eae7dbb1495e7084c3b994ea3306c003'; LEDGER_DEPLOYMENT_REVISION = 'job-r184-lane-long' } }
}
$OtherImage = 'acrv437adb5497afca.azurecr.io/v43/1e5950bf27ef/worker@sha256:ca8ed7b55e76583a07a94c0105d5ca7398296d5b4670f78186bc480d58d9b39c'
$Others = [ordered]@{
    settlement = @{ job = 'job-r184-settlement'; client = '950483f7-b61d-411c-96a9-4a57c4a293b2'; identity = 'id-vr-prod-ledger-settle'; command = 'python ledger_jobs_main.py settlement'; pins = [ordered]@{ AZURE_CLIENT_ID = '950483f7-b61d-411c-96a9-4a57c4a293b2' } }
    adopter = @{ job = 'job-r184-adopter'; client = '1dcba9f4-416b-4229-be7b-f3831791233f'; identity = 'id-vr-prod-lv-adopter'; command = 'python ledger_adopter_main.py'; pins = [ordered]@{ AZURE_CLIENT_ID = '1dcba9f4-416b-4229-be7b-f3831791233f' } }
}
$SettleImage = $OtherImage; $AdopterImage = ''; $LaneDigest = $Jobs['lane'].pins.LEDGER_DEPLOYMENT_IMAGE_DIGEST
$Models = 'alibaba/happy-wan/reference-to-video,alibaba/happy-wan/text-to-video'
$BaseFiles = [ordered]@{ 'r184-p11n-baseline-f5a1888.json' = 'ce710aa920f5e50d8ab36c1b86cd1654f9c6099259056db9bfdc9d5540441776'
    'r184-p11q-baseline-settlement.json' = '88f32f336f942a21868326630b45ba071e971432f5037410c4b3eb9d08065dee'; 'r184-p11q-baseline-adopter.json' = '77b172149e6b401bfdec1c394aa61c828afa21b21bb5036e3d56650620335044' }
$ReadLedger = @'
import json, os, sys, time
out = {"job": sys.argv[1], "execution": os.environ.get("CONTAINER_APP_JOB_EXECUTION_NAME", ""), "clientId": os.environ.get("AZURE_CLIENT_ID", "")}
try:
    import ledger_client
    from ledger_identity import connect
    ledger_client.REQUEST_TIMEOUT_SECONDS = 60.0
    client = None
    for n in range(5):                 # a dropped connection at start is retried; every call here only reads
        try:
            client = connect(os.environ); break
        except Exception:
            time.sleep(3)
    def read(kind):
        for n in range(5):
            o = client.read(kind)
            if o.kind == "committed":
                return o.result
            time.sleep(3)
        raise RuntimeError("read")
    a, act, fence = read("account"), read("activation"), read("fence")
    out["account"] = client.account
    out["plan"] = "none" if fence is None else str(fence.get("approvalId"))
    out["activation"] = None if act is None else {"id": act["activationId"], "keyIdFp": act["keyIdFp"], "baselineId": act["baselineId"], "state": act["state"], "expiresAt": act["expiresAt"], "vaultVersion": act["vaultVersion"], "deployment": act["deployment"], "models": (act.get("dashboard") or {}).get("endpoints")}
    for k in ("admissionStopped", "dispatchStopped", "baselineSet", "collectorEpoch", "stopVersion", "exposureNano", "unmatchedNano", "postedNano", "openBillAnomalies", "openConflicts"):
        out[k] = a[k]
    out["pass"] = True
except Exception as exc:
    out["pass"], out["error"] = False, type(exc).__name__[:40]
print("R184P13I " + json.dumps(out, sort_keys=True))
sys.exit(0 if out["pass"] else 1)
'@
$Terminal = @('Succeeded', 'Failed', 'Stopped', 'Degraded')
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p13i-log-$Stamp.txt"; $Rp = Join-Path (Get-Location) "r184-p13i-receipt-$Stamp.json"
$receipt = [ordered]@{ step = 'p13i-lane-schedule'; utc = $Stamp; cron = $Cron; rollback = @(); jobs = [ordered]@{}; ledger = [ordered]@{} }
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
function Bound($r, $jobWord, $client) {
    # evidence only if the run succeeded and its own line names this execution, job and identity
    $p = $r.report
    return ($r.status -ceq 'Succeeded' -and $p -and (Prop $p 'pass') -is [bool] -and (Prop $p 'pass') -and (Prop $p 'job') -ceq $jobWord `
            -and (Prop $p 'execution') -ceq $r.execution -and (Prop $p 'clientId') -ceq $client)
}
function Same-Workload($j, $want, $swap) {
    # the COMPLETE template, configuration and identity equal the approved P11n baseline once exactly the named, separately
    # checked settings are turned back to their old values: no extra setting, init container, mount, volume, argument or resource can hide
    $t = Copy-Deep $j.properties.template; $c = Copy-Deep $j.properties.configuration
    $t.containers[0].image = 'x'; $t.PSObject.Properties.Remove('revisionSuffix')
    foreach ($n in $swap.Keys) {
        $e = @($t.containers[0].env | Where-Object { $_ -and $_.name -ceq $n })
        if ($e.Count -ne 1 -or [string](Prop $e[0] 'value') -cne $swap[$n][0]) { return $false }
        $e[0].value = $swap[$n][1] }
    return ((Snap @($t, $c, $j.identity)) -ceq [string]$want)
}
function Every5($j) {
    $c = $j.properties.configuration; $s = Prop $c 'scheduleTriggerConfig'
    return ($c.triggerType -ceq 'Schedule' -and $s -and $s.cronExpression -ceq '*/5 * * * *' -and [int]$s.parallelism -eq 1 -and [int]$s.replicaCompletionCount -eq 1)
}
function Lane-Full($j) {
    # everything except the trigger equals the P11n baseline with only the two P13d settings changed
    $x = Copy-Deep $j; $b = @([string]$Baseline.lane | ConvertFrom-Json -NoEnumerate)[0][1]
    # only the three trigger fields are taken from the baseline; a missing or extra configuration field is refused (field order does not matter)
    $trig = @('triggerType', 'manualTriggerConfig', 'scheduleTriggerConfig'); $c = $x.properties.configuration; $o = [ordered]@{}
    $have = @($c.PSObject.Properties.Name | Where-Object { $_ -cnotin $trig } | Sort-Object -CaseSensitive) -join ','
    if ($have -cne (@($b.PSObject.Properties.Name | Where-Object { $_ -cnotin $trig } | Sort-Object -CaseSensitive) -join ',')) { return $false }
    foreach ($n in $b.PSObject.Properties.Name) { if ($n -cin $trig) { $o[$n] = $b.$n } else { $o[$n] = $c.$n } }
    $x.properties.configuration = [pscustomobject]$o
    $l = $Jobs['lane'].pins
    return (Same-Workload $x $Baseline.lane @{ LEDGER_DEPLOYMENT_IMAGE_DIGEST = @($LaneDigest, 'x'); STUDIO_FAL_RENDER_SECRET_NAME = @($l.STUDIO_FAL_RENDER_SECRET_NAME, 'team-fal-render')
        STUDIO_FAL_RENDER_SECRET_VERSION = @($l.STUDIO_FAL_RENDER_SECRET_VERSION, '5875841b00db4efbbea20e6e1b63aa1f') })
}
function Other-Problem($d) {
    # settlement and adopter: their exact image, the every-5-minutes schedule, and the complete P11q baseline (the adopter with its P13h image)
    $j = Get-Job $d.job; $ad = ($d.job -ceq 'job-r184-adopter'); $want = $(if ($ad) { $AdopterImage } else { $SettleImage })
    if (-not (Every5 $j)) { return "$($d.job) is not on its 5-minute schedule" }
    if ([string]$j.properties.template.containers[0].image -cne $want) { return "$($d.job) is not on its approved image" }
    $x = Copy-Deep $j; $x.properties.template.containers[0].image = $SettleImage                     # both baselines were saved with this image
    if ((NonTrigger $x) -cne [string]$(if ($ad) { $BaseAdopter.nonTrigger } else { $BaseSettle.nonTrigger })) { return "$($d.job) is not the approved workload" }
    return $null
}
$script:FirstLedger = $null
function Ledger-Clear($why) {
    # read-only, as settlement: both stops set, no plan in progress, nothing held or unexplained, and the activation is this exact lane
    $s = $Others['settlement']; $b = Other-Problem $s; if ($b) { Stop-Here $b }
    $r = Run-Check $s.job (Get-Job $s.job).properties.template.containers[0] @('python', '-c', $ReadLedger, 'ledger-clear') 'R184P13I'
    $p = $r.report; Say "ledger ($why) $($r.execution) status=$($r.status): $(if ($p) { $p | ConvertTo-Json -Compress -Depth 5 } else { 'no report line' })"
    if (-not (Bound $r 'ledger-clear' $s.client) -or (Prop $p 'account') -cne $LedgerPins.LEDGER_ACCOUNT_FP) { Stop-Here "the ledger could not be read ($why)" }
    if ((Prop $p 'plan') -cne 'none') { Stop-Here "a plan is in progress ($(Prop $p 'plan')); nothing is started or scheduled now" }
    foreach ($n in @('admissionStopped', 'dispatchStopped')) { if ((Prop $p $n) -isnot [bool] -or -not $p.$n) { Stop-Here "the ledger is not stopped ($n is not true). This change is made only while both stops are set; this script never changes a stop" } }
    foreach ($n in @('stopVersion', 'collectorEpoch')) { if (-not (IsInt (Prop $p $n))) { Stop-Here "$n is unreadable" } }
    if ((Prop $p 'postedNano') -isnot [string] -or $p.postedNano -cnotmatch '^\d+$') { Stop-Here 'the posted total is unreadable' }
    foreach ($n in @('exposureNano', 'unmatchedNano')) { if ((Prop $p $n) -isnot [string]) { Stop-Here "$n is unreadable" } }
    if ((Prop $p 'baselineSet') -isnot [bool] -or -not $p.baselineSet) { Stop-Here 'the baseline is not set' }
    if ([string](Prop $p 'exposureNano') -cne '0' -or [string](Prop $p 'unmatchedNano') -cne '0') { Stop-Here "money is held or unmatched (held $(Prop $p 'exposureNano'), unmatched $(Prop $p 'unmatchedNano'))" }
    foreach ($n in @('openBillAnomalies', 'openConflicts')) { if (-not (IsInt (Prop $p $n)) -or $p.$n -ne 0) { Stop-Here "$n is $(Prop $p $n)" } }
    $a = Prop $p 'activation'; $l = $Jobs['lane'].pins; $dep = Prop $a 'deployment'
    if ((Prop $a 'state') -cne 'active' -or (Prop $a 'vaultVersion') -cne $l.STUDIO_FAL_RENDER_SECRET_VERSION -or (Prop $dep 'imageDigest') -cne $l.LEDGER_DEPLOYMENT_IMAGE_DIGEST `
        -or (Prop $dep 'revision') -cne $l.LEDGER_DEPLOYMENT_REVISION -or (Prop $dep 'clientId') -cne $l.AZURE_CLIENT_ID) { Stop-Here 'the activation is not active for this exact lane' }
    if ((@(Prop $a 'models' | Where-Object { $_ } | Sort-Object -CaseSensitive) -join ',') -cne $Models) { Stop-Here "the activation is not for exactly the two HappyWan models ($(@(Prop $a 'models') -join ','))" }
    $e = When (Prop $a 'expiresAt'); if ($null -eq $e -or $e -lt (Get-Date).ToUniversalTime().AddDays(1)) { Stop-Here 'the activation ends within a day' }
    $sig = [ordered]@{ stopVersion = [string]$p.stopVersion; collectorEpoch = [string]$p.collectorEpoch; postedNano = [string]$p.postedNano; activation = (Snap $a) }
    if ($null -eq $script:FirstLedger) { $script:FirstLedger = $sig }
    foreach ($n in $sig.Keys) { if ($sig[$n] -cne $script:FirstLedger[$n]) { Stop-Here "$n changed while this script ran ($($script:FirstLedger[$n]) -> $($sig[$n]))" } }
    $receipt.ledger[$why] = [ordered]@{ execution = $r.execution; report = $p }
}
function One-Receipt($pattern, $step) {
    # the ONE PASS receipt of that step, matching its hash file: @(json, name, sha), else $null
    $l = @(Get-ChildItem -LiteralPath (Get-Location) -Filter $pattern | Where-Object { try { $x = Get-Content -LiteralPath $_.FullName -Raw | ConvertFrom-Json; $x.step -ceq $step -and $x.result -ceq 'PASS' } catch { $false } })
    if ($l.Count -ne 1 -or -not (Test-Path -LiteralPath "$($l[0].FullName).sha256")) { return $null }
    $h = (Get-FileHash -LiteralPath $l[0].FullName -Algorithm SHA256).Hash.ToLower()
    if ($h -cne ((Get-Content -LiteralPath "$($l[0].FullName).sha256" -Raw).Trim() -split '\s+')[0]) { return $null }
    return ,@((Get-Content -LiteralPath $l[0].FullName -Raw | ConvertFrom-Json), $l[0].Name, $h)
}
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
    $b = JobProblem $x @($Image) $d.client $d.identity $d.pins 'Manual' $d.command; if ($b) { return $b }
    if (-not (Lane-Full $j)) { return 'it differs from the P11n baseline in more than the two P13d settings and the trigger' }
    return $null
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
    # the exact report of the lane when nothing is approved (the same with the stops set: its work list is empty, so it never asks to send): it took and released its lock and looked at zero shots
    if (-not (Only $rep @('counts', 'lane', 'lane_release', 'lane_released', 'shots', 'stopped_because')) -or $rep.lane -cne 'long-video' -or $rep.lane_release -cne 'released') { return $false }
    if ($rep.lane_released -isnot [bool] -or -not $rep.lane_released -or $null -ne $rep.stopped_because -or $rep.shots -isnot [System.Array] -or $rep.shots.Count -ne 0) { return $false }
    if (-not (Only $rep.counts @('sent', 'not_sent', 'unknown'))) { return $false }
    foreach ($n in @('sent', 'not_sent', 'unknown')) { if (-not (IsInt $rep.counts.$n) -or $rep.counts.$n -ne 0) { return $false } }
    return $true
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
    $lines = @((Exec-Log $job ([string]$x.name) @($template.containers)[0].name) -split "`n" | Where-Object { $_ -match '\{\s*"(counts|lane|refused)":' })
    if ($lines.Count -eq 0) { return $null }
    if ($lines.Count -ne 1) { return ,@($false, 'more than one report line', '') }
    $rep = $null; try { $rep = ($lines[0] -replace '^[^{]*', '').Trim() | ConvertFrom-Json } catch { $rep = $null }
    if (-not (Idle-Report $k $rep)) { return ,@($false, 'not the complete idle report of this worker', $lines[0].Trim()) }
    return ,@($true, 'complete idle report', $lines[0].Trim())
}
try {
Say "== P13i PHASE 1 (read-only). Log: $Log =="
if ((az account show --subscription $SubId --query id -o tsv) -ne $SubId) { Stop-Here 'cannot read the Video Render subscription' }
foreach ($b in $BaseFiles.Keys) { $bf = Join-Path (Get-Location) $b
    if (-not (Test-Path -LiteralPath $bf) -or (Get-FileHash -LiteralPath $bf -Algorithm SHA256).Hash.ToLower() -cne $BaseFiles[$b]) { Stop-Here "the approved baseline $b is missing or changed" } }
$Baseline = Get-Content -LiteralPath (Join-Path (Get-Location) 'r184-p11n-baseline-f5a1888.json') -Raw | ConvertFrom-Json
$BaseSettle = Get-Content -LiteralPath (Join-Path (Get-Location) 'r184-p11q-baseline-settlement.json') -Raw | ConvertFrom-Json
$BaseAdopter = Get-Content -LiteralPath (Join-Path (Get-Location) 'r184-p11q-baseline-adopter.json') -Raw | ConvertFrom-Json
$g = One-Receipt 'r184-p13d-receipt-*.json' 'p13d-happy-grant'; $f = One-Receipt 'r184-p13h-receipt-*.json' 'p13h-finish'
if (-not $g -or [string]$g[0].before.secretVersion -cnotmatch '^[0-9a-f]{32}$' -or [string]$g[0].secret -cne 'teams-fal-happy-render') { Stop-Here 'there must be exactly one PASS P13d receipt with the key version' }
if (-not $f -or [string]$f[0].adopter.image -cnotmatch '^acrv437adb5497afca\.azurecr\.io/v43/1e5950bf27ef/worker@sha256:[0-9a-f]{64}$') { Stop-Here 'there must be exactly one PASS P13h receipt with the adopter image' }
$Jobs['lane'].pins.STUDIO_FAL_RENDER_SECRET_VERSION = [string]$g[0].before.secretVersion; $AdopterImage = [string]$f[0].adopter.image
$receipt.evidence = [ordered]@{ p13d = $g[1]; p13dSha = $g[2]; p13h = $f[1]; p13hSha = $f[2] }
Say "P13d $($g[1]) and P13h $($f[1]): PASS, hashes match"
$before = [ordered]@{}
foreach ($k in $Jobs.Keys) {
    $d = $Jobs[$k]; $j = Get-Job $d.job
    $bad = Workload-Problem $j $d
    if ($bad) { Stop-Here "$($d.job) is not the approved workload ($bad)" }
    if (@(Prop $j.properties.configuration 'secrets' | Where-Object { $_ }).Count) { Stop-Here "$($d.job) has job secrets; not expected" }
    $o = @(Open-Runs $d.job)
    if ((Trigger-Of $j) -eq 'Manual' -and $o.Count) { Stop-Here "$($d.job) run $($o[0].name) is $($o[0].status) without a confirmed end" }
    # the original configuration, saved once before the first change; every later run compares with it
    $bf = Join-Path (Get-Location) "r184-p13i-baseline-$k.json"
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
foreach ($k in $Others.Keys) { $b = Other-Problem $Others[$k]; if ($b) { Stop-Here $b }; Say "$($Others[$k].job): approved workload, every 5 minutes" }
if ($CheckOnly) { Say 'PHASE 1 PASS (check only). Nothing changed.'; exit 0 }
Say 'PHASE 1 PASS. Continuing (no pause: no key, no spend). About 10-20 minutes.'
$Phase2 = $true; $null = Save-Receipt 'IN_PROGRESS'
foreach ($k in $Jobs.Keys) {
    $d = $Jobs[$k]; $j = $before[$k]; $ct = $j.properties.template; $cfg = $j.properties.configuration; $keep = NonTrigger $j
    Say "== $($d.job) =="
    $exName = ''
    Ledger-Clear 'start'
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
        $bf = Join-Path (Get-Location) "r184-p13i-baseline-$k.json"
        if (-not (Test-Path -LiteralPath $bf)) {
            [ordered]@{ job = $d.job; nonTrigger = $keep; manual = (Snap $cfg.manualTriggerConfig) } | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $bf -Encoding utf8NoBOM
            "$((Get-FileHash -LiteralPath $bf -Algorithm SHA256).Hash.ToLower())  $(Split-Path $bf -Leaf)" | Set-Content -LiteralPath "$bf.sha256" -Encoding ascii }
        Ledger-Clear 'right before the switch'
        # rollback = the exact original configuration; the change = the same configuration with only the trigger fields replaced
        $back = Copy-Deep $cfg; $back | Add-Member -Force -NotePropertyName scheduleTriggerConfig -NotePropertyValue $null
        $rbPath = Join-Path (Get-Location) "r184-p13i-rollback-$k-$Stamp.json"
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
    Say 'trigger=Schedule every 5 minutes (minute 1, 6, 11, ...); every other field unchanged'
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
Ledger-Clear 'end'
foreach ($k in $Jobs.Keys) { if (-not (Sched-Ok $Jobs[$k] (NonTrigger $before[$k]))) { Stop-Here "$($Jobs[$k].job) changed before the end" } }
$rs = Save-Receipt 'PASS'
Say "receipt $(Split-Path $Rp -Leaf) sha256=$rs"
Say "RESULT: PASS - the render lane runs every 5 minutes and is idle; both stops are still set. Nothing was rendered or spent. Tell Claude 'done'."
} catch { Say "ERROR: $($_.Exception.Message)"; if ($Phase2) { try { $null = Save-Receipt "ERROR: $($_.Exception.Message)" } catch {} }; foreach ($x in @($receipt.rollback)) { Say "  rollback available: $x" }; Say "RESULT: STOPPED at an error. Tell Claude 'done'."; exit 2 }
