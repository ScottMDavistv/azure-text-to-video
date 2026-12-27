<#
R184 P11o - VERIFY (read-only). Reads logs and states only: starts nothing, changes nothing, prints no log content beyond fixed fields.
First, in Studio > Ledger setup, click "Refresh status" once and wait for the status lines. Within 10 minutes run this script.
Checks: writer, API and Studio revisions of the P11n receipt are live; an r184.startup or request event from each of the three;
  at least one status read whose request ID appears in Studio, API and writer logs; slowest ledger answer; then it WATCHES the next
  scheduled collector runs until three complete cycles in a row are proven (same account, epoch, generation and claim in all three
  lines, reconciliation read, 0 requests, 0 bills). A failed run stops it; an incomplete or unreadable one restarts the count.
Run:  pwsh -ExecutionPolicy Bypass -File .\p11o_verify.ps1
#>
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rt = 'rg-textvideo-r4-window'
$Commit = 'f5a188809ffe03e8523f6fba08d390b5d2ac31eb'
$Account = 'fal-e4485d481c5bbf538b79d0fa'; $InvDigest = 'ad570deb0db39180ca647172766cb52106989b48b8e1373e32c4e07ed676e408'; $Vault = 'kv-vr-prod-41fbffdc'
$WriterUrl = 'https://ca-vr-prod-ledger-writer.internal.livelystone-efc4330f.eastus.azurecontainerapps.io'; $WriterAud = 'api://b84822b9-6591-453f-ab57-3732c37f0af0'
$Terminal = @('Succeeded', 'Failed', 'Stopped', 'Degraded')
$Prod = 'acrv437adb5497afca'; $ProdReg = "$Prod.azurecr.io"
$P11mImages = [ordered]@{
    writer = 'acrv437adb5497afca.azurecr.io/v43/1e5950bf27ef/ledger-writer@sha256:9fa9c4cba5dd9af24a3e864d1b9d0e506c008b96abb234ce2a6496f3f6051aef'
    api = 'acrv437adb5497afca.azurecr.io/v43/1e5950bf27ef/api@sha256:5606dfa109d823316c55654d107cc874fea20b0d9ff23e1d455250da2b0f5673'
    worker = 'acrv437adb5497afca.azurecr.io/v43/1e5950bf27ef/worker@sha256:480793dabb3445a60e1277f8a47dd994eae7dbb1495e7084c3b994ea3306c003'
    studio = 'acrv437adb5497afca.azurecr.io/v43/bc54864a6f2a/studio@sha256:f29720e5300317ac53a11a01e8316b1af1a8013edeed6d409ef6465d45819641' }
$WriterApp = 'ca-vr-prod-ledger-writer'; $ApiApp = 'ca-textvideo-api-v44-pilot'; $StudioApp = 'ca-textvideo-studio-v44-pilot'
$CollectorJob = 'job-r184-collector'; $CollectorContainer = 'r184'; $LaneJob = 'job-r184-lane-long'; $SettleJob = 'job-r184-settlement'
$Suffix = 'r184-f5a1888'
$WriterOld = "$ProdReg/v43/1e5950bf27ef/ledger-writer@sha256:81a261a05f80290b8ae6f0928d74a22e250ca3af36bd83d7e8616b0a1e21188a"; $WriterOldRev = "$WriterApp--r184-f1087d9"
$ApiOld = "$ProdReg/v43/1e5950bf27ef/api@sha256:032d19be689eb544df6377febcd788656cca0ce8397229dcebe1cd1524aae292"; $ApiOldRev = "$ApiApp--r184-eec3557-b"
$StudioOld = "$ProdReg/v43/bc54864a6f2a/studio@sha256:a63b44d9ecc7ddcb8fe87e36d995c5c2a372d54937ed4e0cde965e146f66b40c"
$CollectorOld = "$ProdReg/v43/1e5950bf27ef/worker@sha256:179aa1440e9b22e8bcb184ee32464f1ec5f4065c772be09103ea87dfeb27b540"
$LaneOld = "$ProdReg/v43/1e5950bf27ef/worker@sha256:450565fe8aabeeb7276ebbbfb00dcfc83ef27786917f3d8cf8401225e335af02"
$IdBase = "/subscriptions/$SubId/resourcegroups/$Rt/providers/Microsoft.ManagedIdentity/userAssignedIdentities"
$CollectorClient = '23e30569-63c4-43d0-8bd7-c5541cace6f1'; $LaneClient = 'ce476182-84be-499c-a3a5-2666fd02a3f6'; $SettleClient = '950483f7-b61d-411c-96a9-4a57c4a293b2'
$WriterClient = '8b81bbc9-0802-46e1-a419-7745137a75c2'   # the inventory's writer identity is checked by the writer itself at start
$LedgerPins = [ordered]@{ LEDGER_ACCOUNT_FP = $Account; LEDGER_INVENTORY_DIGEST = $InvDigest; LEDGER_WRITER_URL = $WriterUrl
    LEDGER_WRITER_AUDIENCE = $WriterAud; LEDGER_PROTOCOL = '3'; LEDGER_ENVIRONMENT = 'prod' }
$CollectorPins = [ordered]@{ AZURE_CLIENT_ID = $CollectorClient; STUDIO_FAL_COLLECTOR_CLIENT_ID = $CollectorClient; STUDIO_FAL_VAULT_NAME = $Vault
    STUDIO_FAL_COLLECTOR_BILLING_SECRET_NAME = 'team-fal-billing-read'; STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION = '486156ca458c4e939d60b6c36820c641'
    STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_NAME = 'team-fal-requests-read'; STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_VERSION = '51c9a916a0894fb68400eab8512734d0' }
$LanePins = [ordered]@{ AZURE_CLIENT_ID = $LaneClient; STUDIO_FAL_RENDER_CLIENT_ID = $LaneClient; STUDIO_FAL_VAULT_NAME = $Vault; LEDGER_LANE = 'long-video'
    STUDIO_FAL_RENDER_SECRET_NAME = 'team-fal-render'; STUDIO_FAL_RENDER_SECRET_VERSION = '5875841b00db4efbbea20e6e1b63aa1f' }
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p11o-log-$Stamp.txt"; $Rp = Join-Path (Get-Location) "r184-p11o-receipt-$Stamp.json"
$receipt = [ordered]@{ step = 'p11o-verify'; utc = $Stamp; commit = $Commit; readOnly = $true }
function Say($m) { $line = "[{0:u}] {1}" -f (Get-Date).ToUniversalTime(), $m; Write-Host $line; Add-Content -LiteralPath $Log -Value $line -Encoding utf8 }
function Stop-Here($m) { Say "STOP: $m"; Say "RESULT: STOPPED (read-only, nothing was changed). Tell Claude 'done'."; exit 2 }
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
function Copy-Deep($o) { if ($null -eq $o) { return $null }; return ($o | ConvertTo-Json -Depth 40 | ConvertFrom-Json) }
function Snap($o) { return ($o | ConvertTo-Json -Depth 40 -Compress) }
function EnvMap($list) { $m = [ordered]@{}; foreach ($e in @($list | Where-Object { $_ })) { $m[$e.name] = $e }; return $m }
function EnvVal($map, $n) { if ($map.Contains($n) -and $map[$n].PSObject.Properties['value']) { return [string]$map[$n].value }; return $null }
function AppPath($app) { return "/subscriptions/$SubId/resourceGroups/$Rt/providers/Microsoft.App/containerApps/$app" }
function JobPath($job) { return "/subscriptions/$SubId/resourceGroups/$Rt/providers/Microsoft.App/jobs/$job" }
function Get-App($app) { return (Az-Json @('rest', '--method', 'get', '--url', "https://management.azure.com$(AppPath $app)?api-version=2024-03-01")) }
function Get-Job($job) { return (Az-Json @('rest', '--method', 'get', '--url', "https://management.azure.com$(JobPath $job)?api-version=2024-03-01")) }
function As-Approved($k, $o) { return ((Mask $o @($(if ($k -eq 'lane') { 'LEDGER_DEPLOYMENT_IMAGE_DIGEST' }))) -ceq [string]$Approved.$k) }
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
function Mask($o, [string[]]$AlsoEnv = @()) {
    # template (image, revision suffix and named settings masked), configuration (traffic list removed: checked by Api-State) and identity
    $t = Copy-Deep $o.properties.template; $c = Copy-Deep $o.properties.configuration
    $t.containers[0].image = 'x'
    $t.PSObject.Properties.Remove('revisionSuffix')
    foreach ($e in @($t.containers[0].env | Where-Object { $_ -and $AlsoEnv -contains $_.name })) { $e.value = 'x' }
    if ($c.PSObject.Properties['ingress'] -and $c.ingress) { $c.ingress.PSObject.Properties.Remove('traffic') }
    return (Snap @($t, $c, $o.identity))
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
function IsInt($v) { return ($v -is [int] -or $v -is [long]) }
function Collector-Evidence([string]$text) {
    # one finished run's log -> @{ kind = none | halted | skipped | incomplete | clean; why; epoch; generation; claim }
    $ln = @($text -split "`n" | Where-Object { $_ -match '\{.*"job": "collector".*\}' }) | Select-Object -Last 1
    if (-not $ln) { return @{ kind = 'none'; why = 'no report line' } }
    $rep = $null; try { $rep = ($ln -replace '^[^{]*', '').Trim() | ConvertFrom-Json } catch { $rep = $null }
    if (-not $rep) { return @{ kind = 'none'; why = 'unreadable report line' } }
    if (@('halted', 'refused' | Where-Object { $rep.PSObject.Properties[$_] }).Count) { return @{ kind = 'halted'; why = 'the run halted or was refused' } }
    if ($rep.PSObject.Properties['skipped']) { return @{ kind = 'skipped'; why = 'another run held the claim' } }
    if (-not (IsInt (Prop $rep 'recorded')) -or -not (IsInt (Prop $rep 'rows')) -or $rep.rows -lt 4 -or $rep.recorded -ne $rep.rows) { return @{ kind = 'incomplete'; why = 'not every row was recorded' } }
    $ev = [System.Collections.Generic.List[object]]::new()
    foreach ($l in ($text -split "`n")) { if ($l -match '(\{"event":"r184\.collector_tick".*\})\s*$') { try { $ev.Add(($Matches[1] | ConvertFrom-Json)) } catch { return @{ kind = 'incomplete'; why = 'unreadable diagnostic line' } } } }
    $byStage = @{}
    foreach ($stage in @('observation', 'reconciliation', 'completed_tick')) {
        $m = @($ev | Where-Object { (Prop $_ 'stage') -ceq $stage })
        if ($m.Count -ne 1) { return @{ kind = 'incomplete'; why = "$($m.Count) $stage lines" } }
        $byStage[$stage] = $m[0]
    }
    $ob = $byStage['observation']; $rc = $byStage['reconciliation']; $tk = $byStage['completed_tick']
    foreach ($e in @($ob, $rc, $tk)) {
        foreach ($n in @('epoch', 'generation', 'claim')) { if (-not (IsInt (Prop $e $n)) -or (Prop $e $n) -lt 1 -or (Prop $e $n) -ne (Prop $tk $n)) { return @{ kind = 'incomplete'; why = "$n missing or not the same in all three lines" } } }
        if ((Prop $e 'account_fp') -cne $LedgerPins['LEDGER_ACCOUNT_FP'] -or (Prop $e 'environment') -cne 'prod') { return @{ kind = 'incomplete'; why = 'another account or environment' } }
    }
    $yes = { param($v) $v -is [bool] -and $v }
    if (-not (& $yes (Prop $ob 'observation_ok')) -or -not (& $yes (Prop $tk 'tick_committed')) -or -not (& $yes (Prop $tk 'tags_read'))) { return @{ kind = 'incomplete'; why = 'observation, tags or final tick not good' } }
    if ((Prop $rc 'read_status') -cne 'read' -or -not (IsInt (Prop $rc 'requests')) -or -not (IsInt (Prop $rc 'bills')) -or $rc.requests -ne 0 -or $rc.bills -ne 0) { return @{ kind = 'incomplete'; why = "reconciliation $(Prop $rc 'read_status') with $(Prop $rc 'requests') requests and $(Prop $rc 'bills') bills" } }
    return @{ kind = 'clean'; why = ''; epoch = [long]$tk.epoch; generation = [long]$tk.generation; claim = [long]$tk.claim }
}
function Watch-Collector([int]$Need, [int]$Minutes, $WantTemplate, [int]$WantEpoch, [string[]]$CheckIds = @()) {
    # Watches forward, because finished runs' logs disappear within minutes. Every run that starts from now on is graded in start order;
    # an unfinished earlier run holds the later ones. Only a scheduled run (by name and time) with exactly the approved template counts, and generations must follow one by one.
    # A failed or halted run throws. Any other run, or incomplete evidence, starts the count again. When the count is reached, the time is
    # fixed as the boundary: everything that started up to then must be graded on a list read at least 90 seconds later. Every run ever seen
    # is remembered; while one of them is missing from a list, nothing is counted and the watch cannot pass.
    $since = (Get-Date).ToUniversalTime(); $want = TemplateKey $WantTemplate
    # failures from before this watch are history, once each is proven ended; anything else unfinished from before still holds the count
    $limit = Fail-Limit $CollectorJob; $history = @{}
    foreach ($x in @(Executions $CollectorJob | Where-Object { $CheckIds -cnotcontains [string]$_.name -and [string]$_.status -ceq 'Failed' -and -not (Settled $_) -and (When $_.start) -le $since })) {
        if (-not (Ended-Failure $CollectorJob $x $limit)) { throw "collector run $($x.name) failed shortly before this watch and is not yet proven ended; a re-run in $limit minutes is safe" }
        $history[[string]$x.name] = 1 }
    if ($history.Count) { Say "  $($history.Count) old failed runs are proven ended and are not part of this watch" }
    $tries = @{}; $graded = @{}; $streak = [ordered]@{}; $lastGen = [long]0; $bound = $null; $known = @{}
    for ($i = 1; $i -le ($Minutes * 6); $i++) {
        Start-Sleep -Seconds 10
        if ($i % 6 -eq 0) { Say "  ... watching the collector ($([int]($i / 6)) min, $($streak.Count) clean in a row, $Need needed)" }
        $asOf = (Get-Date).ToUniversalTime()
        $all = @(Executions $CollectorJob | Where-Object { $CheckIds -cnotcontains [string]$_.name -and -not $history.ContainsKey([string]$_.name) })
        foreach ($x in $all) { $s = When $x.start; if ($null -eq $s -or $s -gt $since -or -not (Settled $x)) { $known[[string]$x.name] = 1 } }
        $here = @($all | ForEach-Object { [string]$_.name }); $gone = @($known.Keys | Where-Object { $here -cnotcontains $_ })
        if ($gone.Count) { Say "  run $($gone[0]) is missing from Azure's list; waiting for a complete list"; $bound = $null; continue }
        $rows = @($all | Where-Object { -not $graded.ContainsKey([string]$_.name) })
        foreach ($x in $rows) {                                                                    # a failure that is already visible ends the watch at once
            if ([string]$x.status -in @('Failed', 'Stopped', 'Degraded')) { $s = When $x.start; $e = When (Prop $x 'end')
                if ($null -eq $s -or $s -gt $since -or ($null -ne $e -and $e -gt $since)) { throw "collector run $($x.name) ended as $($x.status)" } } }
        $rows = @($rows | Where-Object { $s = When $_.start; $null -eq $s -or $s -gt $since -or -not (Settled $_) } | Sort-Object { $s = When $_.start; if ($null -eq $s) { [datetime]::MinValue } else { $s } }, { [string]$_.name })
        $held = $false
        foreach ($x in $rows) {
            $id = [string]$x.name
            if (-not (Settled $x)) { $held = $true; break }
            $own = Exec-Template $CollectorJob $id
            $v = $(if (-not $own) { @{ kind = 'none'; why = 'its own template could not be read' } }
                   elseif (-not (Is-Scheduled $CollectorJob $x)) { @{ kind = 'other'; why = 'not a scheduled run and not one of this script''s checks' } }
                   elseif ((TemplateKey $own) -cne $want) { @{ kind = 'other'; why = 'its image, command or settings are not the approved ones' } }
                   else { Collector-Evidence (Exec-Log $CollectorJob $id $CollectorContainer) })
            if ($v.kind -eq 'none') { $tries[$id] = 1 + [int]$tries[$id]; if ($tries[$id] -lt 5) { $held = $true; break } }    # the log can lag the status; later runs wait
            $graded[$id] = 1
            if ($v.kind -eq 'halted') { throw "scheduled collector run $id failed ($($v.why))" }
            if ($v.kind -ne 'clean') { Say "  ${id}: not counted ($($v.why)); starting the count again"; $streak = [ordered]@{}; $bound = $null; continue }
            if ($v.epoch -ne $WantEpoch) { throw "the collector epoch is $($v.epoch), not $WantEpoch" }
            if ($v.generation -le $lastGen) { throw "generation $($v.generation) does not follow $lastGen" }
            if ($streak.Count -and $v.generation -ne $lastGen + 1) { Say "  ${id}: generation $($v.generation) does not directly follow $lastGen; the count starts here"; $streak = [ordered]@{}; $bound = $null }
            $lastGen = $v.generation
            $streak[$id] = [ordered]@{ epoch = $v.epoch; generation = $v.generation; claim = $v.claim; image = [string]@($own.containers)[0].image; start = (When $x.start).ToString('u') }
            Say "  ${id}: complete cycle, generation $($v.generation), reconciliation read, 0 requests, 0 bills ($($streak.Count))"
        }
        if ($streak.Count -lt $Need) { continue }
        if ($null -eq $bound) { $bound = $asOf; continue }
        if ($asOf -lt $bound.AddSeconds(90)) { continue }
        $left = @($rows | Where-Object { $s = When $_.start; -not $graded.ContainsKey([string]$_.name) -and ($null -eq $s -or $s -le $bound) })
        if ($left.Count -eq 0) { return $streak }
    }
    throw "$Need complete collector cycles in a row, with every run up to that point accounted for, were not seen in $Minutes minutes"
}
function Exec-Log($job, $exName, $container) {
    # empty unless the read itself succeeded
    $t = (& az containerapp job logs show -g $Rt -n $job --subscription $SubId --execution $exName --container $container --tail 100 --format text --only-show-errors 2>$null | Out-String)
    if ($LASTEXITCODE -ne 0) { return '' }
    return $t
}
function Prop($o, $n) { if ($o -and $o.PSObject.Properties[$n]) { return $o.$n }; return $null }

function Events([string]$text) {
    $o = [System.Collections.Generic.List[object]]::new()
    foreach ($l in ($text -split "`n")) {
        if ($l -match '(\{"event":"r184\..*\})\s*$') { try { $o.Add(($Matches[1] | ConvertFrom-Json)) } catch {} } }
    return ,$o.ToArray()
}
function P($o, $n) { if ($null -ne $o -and $o.PSObject.Properties[$n]) { return $o.$n }; return $null }
function App-Events($app, $rev) {       # only the live revision's own lines
    $t = (& az containerapp logs show -g $Rt -n $app --revision $rev --subscription $SubId --type console --tail 300 --format text --only-show-errors 2>$null | Out-String)
    if ($LASTEXITCODE -ne 0) { Stop-Here "could not read the $app log" }
    return ,(Events $t)
}
try {
Say "== P11o verify (read-only). Log: $Log =="
if ((az account show --subscription $SubId --query id -o tsv) -ne $SubId) { Stop-Here 'cannot read the Video Render subscription' }
$ro = $null
foreach ($rf in @(Get-ChildItem -LiteralPath (Get-Location) -Filter 'r184-p11n-receipt-*.json' | Sort-Object Name -Descending)) {
    if (-not (Test-Path -LiteralPath "$($rf.FullName).sha256")) { continue }
    $h = (Get-FileHash -LiteralPath $rf.FullName -Algorithm SHA256).Hash.ToLower()
    if ($h -ne ((Get-Content -LiteralPath "$($rf.FullName).sha256" -Raw).Trim() -split '\s+')[0]) { continue }
    $x = Get-Content -LiteralPath $rf.FullName -Raw | ConvertFrom-Json
    if ($x.step -ceq 'p11n-rollout' -and $x.commit -ceq $Commit -and $x.result -ceq 'PASS') { $ro = $x; $receipt.p11n = $rf.Name; $receipt.p11nSha = $h; break }
}
if (-not $ro) { Stop-Here 'no SHA-checked PASS P11n receipt in this folder' }
$BaseFile = Join-Path (Get-Location) 'r184-p11n-baseline-f5a1888.json'
if (-not (Test-Path -LiteralPath $BaseFile) -or (Get-FileHash -LiteralPath $BaseFile -Algorithm SHA256).Hash.ToLower() -cne [string]$ro.baselineSha256) { Stop-Here 'the baseline file of the P11n receipt is missing or changed' }
$Approved = Get-Content -LiteralPath $BaseFile -Raw | ConvertFrom-Json
$img = $P11mImages
$WriterNew = [string]$img.writer; $ApiNew = [string]$img.api; $WorkerNew = [string]$img.worker; $StudioNew = [string]$img.studio
$WorkerDigest = ($WorkerNew -split '@')[1]; $LaneOldDigest = ($LaneOld -split '@')[1]
$WriterNewRev = "$WriterApp--$Suffix"; $ApiNewRev = "$ApiApp--$Suffix"
function Api-State($a) {
    $t = @($a.properties.configuration.ingress.traffic)
    if (@($t | Where-Object { $_.PSObject.Properties['latestRevision'] -and $_.latestRevision }).Count -ne 0) { return 'traffic follows latestRevision' }
    $live = @($t | Where-Object { $_.weight -gt 0 })
    if ($a.properties.configuration.activeRevisionsMode -cne 'Multiple' -or $live.Count -ne 1 -or $live[0].weight -ne 100) { return 'mode or traffic' }
    $latest = [string]$a.properties.latestRevisionName; $im = [string]$a.properties.template.containers[0].image
    if ($live[0].revisionName -ceq $ApiOldRev -and $latest -ceq $ApiOldRev -and $im -ceq $ApiOld) { return 'old' }
    if ($live[0].revisionName -ceq $ApiOldRev -and $latest -ceq $ApiNewRev -and $im -ceq $ApiNew) { return 'staged' }
    if ($live[0].revisionName -ceq $ApiNewRev -and $latest -ceq $ApiNewRev -and $im -ceq $ApiNew) { return 'new' }
    return "unexpected revision ($latest) or image"
}
function Lane-Problem($j) {
    $b = JobProblem $j @($LaneOld, $WorkerNew) $LaneClient 'id-vr-prod-lane-long' $LanePins 'Manual' 'python ledger_worker_main.py'
    if ($b) { return $b }
    $c = $j.properties.template.containers[0]
    if ((EnvVal (EnvMap $c.env) 'LEDGER_DEPLOYMENT_IMAGE_DIGEST') -cne ([string]$c.image -split '@')[1]) { return 'its deployment digest is not its image' }
    return $null
}
function Rollout-Problem {
    # all five, re-read now: exact image, live revision and traffic, health, approved workload, and nothing but the image changed
    $w = Get-App $WriterApp
    if ([string]$w.properties.template.containers[0].image -cne $WriterNew -or $w.properties.latestRevisionName -cne $WriterNewRev -or $w.properties.configuration.activeRevisionsMode -cne 'Single' -or -not (As-Approved 'writer' $w)) { return 'the writer is not the rolled-out one' }
    $x = Get-App $ApiApp
    if ((Api-State $x) -cne 'new' -or -not (As-Approved 'api' $x)) { return "the API is not the rolled-out one ($(Api-State $x))" }
    $x = Get-App $StudioApp
    if ([string]$x.properties.template.containers[0].image -cne $StudioNew -or $x.properties.latestRevisionName -cne "$StudioApp--$Suffix" -or $x.properties.configuration.activeRevisionsMode -cne 'Single' -or -not (As-Approved 'studio' $x)) { return 'Studio is not the rolled-out one' }
    foreach ($p in @(@($WriterApp, $WriterNewRev), @($ApiApp, $ApiNewRev), @($StudioApp, "$StudioApp--$Suffix"))) {
        $v = Az-Json @('containerapp', 'revision', 'show', '-g', $Rt, '-n', $p[0], '--revision', $p[1], '--query', '{health:properties.healthState,provisioning:properties.provisioningState}')
        if ((Prop $v 'health') -cne 'Healthy' -or (Prop $v 'provisioning') -cne 'Provisioned') { return "revision $($p[1]) is not healthy" } }
    $x = Get-Job $CollectorJob
    $b = JobProblem $x @($WorkerNew) $CollectorClient 'id-vr-prod-ledger-collector' $CollectorPins 'Schedule' 'python ledger_jobs_main.py collector'
    if ($b -or -not (As-Approved 'collector' $x) -or $x.properties.provisioningState -cne 'Succeeded') { return "the collector is not the rolled-out one ($b)" }
    $x = Get-Job $LaneJob; $b = Lane-Problem $x
    if ($b -or [string]$x.properties.template.containers[0].image -cne $WorkerNew -or -not (As-Approved 'lane' $x) -or $x.properties.provisioningState -cne 'Succeeded') { return "the lane is not the rolled-out one ($b)" }
    return $null
}
foreach ($q in @(@('writer', $WriterNew), @('api', $ApiNew), @('studio', $StudioNew), @('collector', $WorkerNew), @('lane', $WorkerNew))) { if ([string]$ro.($q[0]).image -cne $q[1]) { Stop-Here "the P11n receipt names another $($q[0]) image" } }
$ok = [ordered]@{}
$fp = Rollout-Problem
$ok['all five as rolled out, before'] = (-not $fp)
Say "all five exactly as rolled out: $(if ($fp) { "NO - $fp" } else { 'yes' })"
$apps = [ordered]@{ writer = 'ca-vr-prod-ledger-writer'; api = 'ca-textvideo-api-v44-pilot'; studio = 'ca-textvideo-studio-v44-pilot' }
$ev = @{}
foreach ($k in $apps.Keys) {
    $rv = AzArray @('containerapp', 'revision', 'list', '-g', $Rt, '-n', $apps[$k], '--query', '[].{name:name,health:properties.healthState,weight:properties.trafficWeight,image:properties.template.containers[0].image}')
    $live = @($rv | Where-Object { $_ -and $_.weight -gt 0 })
    $ok["$k live"] = ($live.Count -eq 1 -and $live[0].name -ceq $ro.$k.revision -and $live[0].image -ceq $ro.$k.image -and $live[0].health -ceq 'Healthy' -and $live[0].weight -eq 100)
    $ev[$k] = App-Events $apps[$k] ([string]$ro.$k.revision)
    $ok["$k diagnostics"] = ($ev[$k].Count -gt 0)
    Say "${k}: live=$($ok["$k live"]); r184 events in the last 300 log lines=$($ev[$k].Count)"
}
$gw = @($ev['studio'] | Where-Object { (P $_ 'event') -ceq 'r184.gateway_request' -and (P $_ 'status') -eq 200 } | ForEach-Object { [string](P $_ 'correlation_id') })
$ap = @($ev['api'] | Where-Object { (P $_ 'event') -ceq 'r184.api_request' -and (P $_ 'status') -eq 200 } | ForEach-Object { [string](P $_ 'correlation_id') })
$wr = @($ev['writer'] | Where-Object { (P $_ 'event') -ceq 'r184.writer_command' } | ForEach-Object { [string](P $_ 'correlation_id') })
$joined = @($gw | Where-Object { $_ -and $ap -ccontains $_ -and $wr -ccontains $_ } | Select-Object -Unique)
$ok['one request ID in all three logs'] = ($joined.Count -gt 0)
Say "request IDs found in Studio, API and writer logs: $($joined.Count)"
$slow = @($ev['writer'] | Where-Object { (P $_ 'event') -ceq 'r184.writer_command' -and $null -ne (P $_ 'elapsed_ms') } | Sort-Object { [int](P $_ 'elapsed_ms') } -Descending | Select-Object -First 1)
if ($slow.Count) { Say "slowest ledger answer seen: $(P $slow[0] 'command') $(P $slow[0] 'elapsed_ms') ms (the API waits 10000 ms)"; $receipt.slowestMs = [int](P $slow[0] 'elapsed_ms'); $receipt.slowest = P $slow[0] 'command' }
$cj = Get-Job $CollectorJob
Say 'watching the next collector runs (4-15 minutes)'
$runs = [ordered]@{}; $why = $null
try { $runs = Watch-Collector 3 18 $cj.properties.template ([int]$ro.stateAfter.epoch) } catch { $why = $_.Exception.Message; Say "collector: $why" }
$ok['three complete collector cycles in a row'] = ($null -eq $why -and $runs.Count -ge 3)
$fp2 = Rollout-Problem
$ok['all five as rolled out, after'] = (-not $fp2)
Say "all five exactly as rolled out, after the watch: $(if ($fp2) { "NO - $fp2" } else { 'yes' })"
$receipt.checks = $ok; $receipt.collectorRuns = $runs; $receipt.collectorProblem = $why
$miss = @($ok.Keys | Where-Object { -not $ok[$_] })
$receipt.result = $(if ($miss.Count) { 'CHECK' } else { 'PASS' })
$receipt | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $Rp -Encoding utf8NoBOM
$rs = (Get-FileHash -LiteralPath $Rp -Algorithm SHA256).Hash.ToLower(); "$rs  $(Split-Path $Rp -Leaf)" | Set-Content -LiteralPath "$Rp.sha256" -Encoding ascii
Say "receipt $(Split-Path $Rp -Leaf) sha256=$rs"
Say "RESULT: $($receipt.result)$(if ($miss.Count) { ' - not proven: ' + ($miss -join '; ') }). Tell Claude 'done'."
} catch { Say "ERROR: $($_.Exception.Message)"; Say "RESULT: STOPPED at an error (read-only). Tell Claude 'done'."; exit 2 }
