<#
R184 P11c - collector trial, then a 1-minute schedule. Needed because the baseline freeze requires collector
readings no more than 2 minutes apart for at least 60 minutes (one reading per run; the old plan said 5 minutes).

Run it AFTER P11b and after Scott has recorded the cutover and the pilot scope in Studio (Ledger setup steps 1-2),
and BEFORE the freeze. Read-only toward Fal (the collector's two read-only keys); it records readings in the real
ledger. No render, no spend, no render key, no other job schedule.

PHASE 1 (read-only): subscription; job-r184-collector is Manual, on the P11h worker (from its PASS receipt), on the real ledger account
  and inventory digest, no render-key version; no collector execution is running.
NO PAUSE (Scott 12-22): a phase-1 PASS continues straight to phase 2; any difference stops before anything changes.
PHASE 2:
  A. TRIAL: three ordinary collector runs (the job's own command, nothing overridden), started at least 60 s apart.
     For each: status, start/end time, and the collector's own report line. The trial passes only if every run
     Succeeded, its report has "recorded" and no "halted"/"refused"/"skipped", and every run took <= 45 s.
     If the trial fails, the job stays Manual and the script stops (Claude reads the report lines).
  B. SCHEDULE: writes the rollback body to r184-p11c-rollback-manual-<utc>.json FIRST, then switches the job to
     Schedule, cron '* * * * *' (every minute, UTC), parallelism 1, completion count 1 (timeout, retry, image and
     settings unchanged). Overlapping runs are safe: a second run finds the collector claim held and exits
     "skipped" without any writer call.
  C. WATCH 5 minutes: at least 4 scheduled executions, each Succeeded with a report that recorded readings;
     largest gap between successful run starts <= 120 s.
Receipt r184-p11c-receipt-<utc>.json (+ .sha256). Rollback (back to Manual):
  az rest --method patch --url https://management.azure.com<job id>?api-version=2024-03-01 --body @r184-p11c-rollback-manual-<utc>.json

Run:  pwsh -ExecutionPolicy Bypass -File .\p11c_collector_schedule.ps1            (no pause: phase 2 follows a phase-1 PASS)
      pwsh -ExecutionPolicy Bypass -File .\p11c_collector_schedule.ps1 -CheckOnly  (phase 1 only)
#>
param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rt = 'rg-textvideo-r4-window'
$Job = 'job-r184-collector'
# 12-22 P11h: the collector must be on the rate-limit worker. Its image is taken from the newest P11h receipt whose result
# is PASS and whose .sha256 matches; without one the script stops before anything changes.
$WorkerImage = $null
$p11h = @(Get-ChildItem -LiteralPath (Get-Location) -Filter 'r184-p11h-receipt-*.json' | Sort-Object Name -Descending)
foreach ($rf in $p11h) {
    $sf = "$($rf.FullName).sha256"
    if (-not (Test-Path -LiteralPath $sf)) { continue }
    $want = ((Get-Content -LiteralPath $sf -Raw).Trim() -split '\s+')[0]
    if ((Get-FileHash -LiteralPath $rf.FullName -Algorithm SHA256).Hash.ToLower() -ne $want) { continue }
    $rj = Get-Content -LiteralPath $rf.FullName -Raw | ConvertFrom-Json
    if ($rj.result -eq 'PASS' -and $rj.newImage -match '^acrv437adb5497afca\.azurecr\.io/v43/1e5950bf27ef/worker@sha256:[0-9a-f]{64}$') {
        $WorkerImage = [string]$rj.newImage; break }
}
$NewAccount = 'fal-e4485d481c5bbf538b79d0fa'
$NewDigest = 'ad570deb0db39180ca647172766cb52106989b48b8e1373e32c4e07ed676e408'
$Cron = '* * * * *'; $MaxRunSeconds = 45; $MaxGapSeconds = 120
$ArmApi = '2024-03-01'
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p11c-log-$Stamp.txt"
function Say($m) { $line = "[{0:u}] {1}" -f (Get-Date).ToUniversalTime(), $m; Write-Host $line; Add-Content -LiteralPath $Log -Value $line -Encoding utf8 }
function Stop-Here($m) { Say "STOP: $m"; Say "RESULT: STOPPED. Tell Claude 'done'."; exit 2 }
function Pin([string[]]$A) { if ($A[0] -ne 'rest' -and $A -notcontains '--subscription') { return @($A + @('--subscription', $SubId)) }; return $A }
function Az-Json([string[]]$A, [switch]$AllowFail) {
    $A = Pin $A
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --output json --only-show-errors 2>$errFile; $code = $LASTEXITCODE
          $err = Get-Content -Raw -Path $errFile -ErrorAction SilentlyContinue }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { if ($AllowFail) { return [pscustomobject]@{ failed = $true; error = "$err" } }
                       throw "az $($A[0..([Math]::Min(3,$A.Count-1))] -join ' ') failed: $err" }
    $t = ($out | Out-String).Trim(); if (-not $t) { return $null }; return ($t | ConvertFrom-Json)
}
function Az-Text([string[]]$A) {
    $A = Pin $A
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --only-show-errors 2>$errFile; $code = $LASTEXITCODE
          $err = Get-Content -Raw -Path $errFile -ErrorAction SilentlyContinue }
    catch { $out = $null; $code = 1; $err = $_.Exception.Message }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { return "(logs unavailable: $(([string]$err).Trim().Split("`n")[0]))" }
    return (($out | Out-String).Trim())
}
function Failed($r) { return ($null -ne $r -and $r.PSObject.Properties.Name -contains 'failed') }
function EnvMap($list) { $m = [ordered]@{}; foreach ($e in @($list | Where-Object { $_ })) { $m[$e.name] = $e }; return $m }
function EnvVal($map, $n) { if ($map.Contains($n) -and $map[$n].PSObject.Properties['value']) { return [string]$map[$n].value }; return $null }
$JobPath = "/subscriptions/$SubId/resourceGroups/$Rt/providers/Microsoft.App/jobs/$Job"
function JobGet { return (Az-Json @('rest', '--method', 'get', '--url', "https://management.azure.com$JobPath`?api-version=$ArmApi")) }
function JobSnap { $p = (JobGet).properties; return (@($p.template, $p.configuration) | ConvertTo-Json -Depth 40 -Compress) }
function Exec-Info($name) {
    return (Az-Json @('containerapp', 'job', 'execution', 'show', '-g', $Rt, '-n', $Job, '--job-execution-name', $name, '--query',
        '{status:properties.status,start:properties.startTime,end:properties.endTime}') -AllowFail)
}
function Report($name, $container) {
    for ($i = 1; $i -le 4; $i++) {
        $lt = Az-Text @('containerapp', 'job', 'logs', 'show', '-g', $Rt, '-n', $Job, '--execution', $name, '--container', $container, '--tail', '40', '--format', 'text')
        $line = @($lt -split "`n" | Where-Object { $_ -match '"job":\s*"collector"' }) | Select-Object -Last 1
        if ($line) { $t = $line.Trim(); try { return @{ line = $t; doc = (($t -replace '^[^{]*', '') | ConvertFrom-Json) } } catch { return @{ line = $t; doc = $null } } }
        Start-Sleep -Seconds 15
    }
    return @{ line = $null; doc = $null }
}
function Good($doc) {
    if (-not $doc) { return $false }
    $names = @($doc.PSObject.Properties.Name)
    return ($names -contains 'recorded' -and -not ($names | Where-Object { $_ -in @('halted', 'refused', 'skipped') }))
}
function Seconds($info) { try { return [int]([datetime]::Parse($info.end).ToUniversalTime() - [datetime]::Parse($info.start).ToUniversalTime()).TotalSeconds } catch { return $null } }

$receipt = [ordered]@{ step = 'p11c-collector-schedule'; utc = $Stamp; cron = $Cron }
try {
Say "== P11c PHASE 1 (read-only). Log: $Log =="
if ((az account show --subscription $SubId --query id -o tsv) -ne $SubId) { Stop-Here 'cannot read the Video Render subscription' }
$j = JobGet
$snap0 = (@($j.properties.template, $j.properties.configuration) | ConvertTo-Json -Depth 40 -Compress)
$c = @($j.properties.template.containers)
$je = EnvMap $c[0].env
$cfg = $j.properties.configuration
if (-not $WorkerImage) { Stop-Here 'no PASS P11h receipt in this folder (run p11h_collector_rate_limit.ps1 first)' }
Say "$Job trigger=$($cfg.triggerType) timeout=$($cfg.replicaTimeout) retry=$($cfg.replicaRetryLimit) image ok=$($c[0].image -eq $WorkerImage) account=$(EnvVal $je 'LEDGER_ACCOUNT_FP') digest=$(EnvVal $je 'LEDGER_INVENTORY_DIGEST')"
if ($cfg.triggerType -ne 'Manual' -or $c.Count -ne 1 -or $c[0].image -ne $WorkerImage) { Stop-Here 'collector job is not Manual on the expected worker image' }
if ((EnvVal $je 'LEDGER_ACCOUNT_FP') -cne $NewAccount -or (EnvVal $je 'LEDGER_INVENTORY_DIGEST') -ne $NewDigest) { Stop-Here 'collector is not on the real ledger (run P11b first)' }
if ($je.Contains('STUDIO_FAL_RENDER_SECRET_VERSION')) { Stop-Here 'collector has a render-key version' }
$running = @(Az-Json @('containerapp', 'job', 'execution', 'list', '-g', $Rt, '-n', $Job, '--query', "[?properties.status=='Running'].name") | Where-Object { $_ })
if ($running.Count -ne 0) { Stop-Here "a collector execution is running: $($running -join ',')" }
$receipt.before = [ordered]@{ trigger = $cfg.triggerType; timeout = $cfg.replicaTimeout; retry = $cfg.replicaRetryLimit }
Say "PLAN: 3 trial runs (each <= $MaxRunSeconds s, readings recorded), then schedule '$Cron', then watch 5 minutes."
# Scott 12-22: lighter flow for this low-risk step - no ready/APPLY pause. Phase 1 passing IS the go-ahead;
# any phase-1 difference has already stopped the script above. -CheckOnly runs phase 1 alone.
if ($CheckOnly) { Say 'PHASE 1 PASS (check only). Nothing changed.'; exit 0 }
Say 'PHASE 1 PASS. Continuing straight to the trial (no pause, per Scott 12-22).'

# A. trial (ChatGPT P11 kit H3: re-read what was approved first)
if (((JobSnap) -cne $snap0)) { Stop-Here 'the collector job changed after phase 1; nothing changed by this script' }
Say '== PHASE 2A trial =='
$trial = @(); $trialOk = $true
for ($n = 1; $n -le 3; $n++) {
    $t0 = Get-Date
    # H3 r2: re-read the approved job right before EACH start (still Manual, same template and configuration)
    if (((JobSnap) -cne $snap0)) { Stop-Here "the collector job changed before trial run $n; not starting it" }
    $ex = Az-Json @('containerapp', 'job', 'start', '-g', $Rt, '-n', $Job)
    $name = [string]$ex.name; $info = $null
    for ($i = 1; $i -le 30; $i++) { Start-Sleep -Seconds 5; $info = Exec-Info $name; if (-not (Failed $info) -and $info.status -in @('Succeeded', 'Failed', 'Stopped', 'Degraded') -and $info.end) { break } }   # 12-22: wait for endTime too (it lags the status)
    $rep = Report $name $c[0].name
    $secs = Seconds $info
    $ok = ($info.status -eq 'Succeeded' -and (Good $rep.doc) -and $null -ne $secs -and $secs -le $MaxRunSeconds)
    Say "trial $n $name status=$($info.status) seconds=$secs ok=$ok"
    Say "    $($rep.line)"
    $trial += [ordered]@{ execution = $name; status = $info.status; seconds = $secs; report = $rep.line; ok = $ok }
    if (-not $ok) { $trialOk = $false; break }
    $wait = 60 - [int]((Get-Date) - $t0).TotalSeconds
    if ($n -lt 3 -and $wait -gt 0) { Start-Sleep -Seconds $wait }
}
$receipt.trial = $trial
if (-not $trialOk) { Stop-Here 'the trial did not pass; the collector stays Manual. Send Claude the log.' }

# B. schedule (re-read: the job must still be Manual with the approved template)
$jb = JobGet
if ($jb.properties.configuration.triggerType -ne 'Manual' -or (($jb.properties.template | ConvertTo-Json -Depth 40 -Compress) -cne ($j.properties.template | ConvertTo-Json -Depth 40 -Compress))) {
    Stop-Here 'the collector job changed during the trial; not scheduling' }
$rb = @{ properties = @{ configuration = [ordered]@{ triggerType = 'Manual'; scheduleTriggerConfig = $null
                                                     manualTriggerConfig = [ordered]@{ parallelism = 1; replicaCompletionCount = 1 }
                                                     replicaTimeout = $cfg.replicaTimeout; replicaRetryLimit = $cfg.replicaRetryLimit } } }
$rbPath = Join-Path (Get-Location) "r184-p11c-rollback-manual-$Stamp.json"
$rb | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $rbPath -Encoding utf8NoBOM
$rbCmd = "az rest --method patch --url `"https://management.azure.com$JobPath`?api-version=$ArmApi`" --body `"@$rbPath`""
Say "ROLLBACK (back to Manual): $rbCmd"
$body = @{ properties = @{ configuration = [ordered]@{ triggerType = 'Schedule'; manualTriggerConfig = $null
                                                       scheduleTriggerConfig = [ordered]@{ cronExpression = $Cron; parallelism = 1; replicaCompletionCount = 1 }
                                                       replicaTimeout = $cfg.replicaTimeout; replicaRetryLimit = $cfg.replicaRetryLimit } } }
$bf = [System.IO.Path]::GetTempFileName()
try { $body | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $bf -Encoding utf8NoBOM
      $null = Az-Json @('rest', '--method', 'patch', '--url', "https://management.azure.com$JobPath`?api-version=$ArmApi", '--body', "@$bf") }
finally { Remove-Item $bf -ErrorAction SilentlyContinue }
$since = (Get-Date).ToUniversalTime()
$j2 = JobGet
$c2 = $j2.properties.configuration
$sameTpl = (($j.properties.template | ConvertTo-Json -Depth 20 -Compress) -ceq ($j2.properties.template | ConvertTo-Json -Depth 20 -Compress))
Say "now trigger=$($c2.triggerType) cron=$($c2.scheduleTriggerConfig.cronExpression) parallelism=$($c2.scheduleTriggerConfig.parallelism) timeout=$($c2.replicaTimeout) retry=$($c2.replicaRetryLimit) template unchanged=$sameTpl"
if ($c2.triggerType -ne 'Schedule' -or $c2.scheduleTriggerConfig.cronExpression -ne $Cron -or $c2.scheduleTriggerConfig.parallelism -ne 1 -or -not $sameTpl) {
    Stop-Here "schedule read-back differs. Roll back: $rbCmd" }

# C. watch
Say '== PHASE 2C watching 5 minutes =='
Start-Sleep -Seconds 330
$list = @(Az-Json @('containerapp', 'job', 'execution', 'list', '-g', $Rt, '-n', $Job, '--query', '[].{name:name,status:properties.status,start:properties.startTime,end:properties.endTime}'))
$sched = @($list | Where-Object { $_.start -and [datetime]::Parse($_.start).ToUniversalTime() -gt $since -and $_.name -notin @($trial | ForEach-Object { $_.execution }) } | Sort-Object { [datetime]::Parse($_.start) })
$watched = @(); $okStarts = @()
foreach ($e in $sched) {
    $rep = $(if ($e.status -eq 'Succeeded') { Report $e.name $c[0].name } else { @{ line = $null; doc = $null } })
    $good = ($e.status -eq 'Succeeded' -and (Good $rep.doc))
    if ($good) { $okStarts += [datetime]::Parse($e.start).ToUniversalTime() }
    Say "scheduled $($e.name) status=$($e.status) start=$($e.start) good=$good"
    if ($rep.line) { Say "    $($rep.line)" }
    $watched += [ordered]@{ execution = $e.name; status = $e.status; start = $e.start; end = $e.end; report = $rep.line; good = $good }
}
$gap = 0
for ($i = 1; $i -lt $okStarts.Count; $i++) { $g = [int]($okStarts[$i] - $okStarts[$i - 1]).TotalSeconds; if ($g -gt $gap) { $gap = $g } }
Say "scheduled runs=$($sched.Count) good=$($okStarts.Count) largest gap=$gap s (limit $MaxGapSeconds)"
$ok = ($okStarts.Count -ge 4 -and $gap -le $MaxGapSeconds)
$receipt.watch = [ordered]@{ runs = $watched; good = $okStarts.Count; largestGapSeconds = $gap }
$receipt.rollback = $rbCmd
$receipt.result = $(if ($ok) { 'PASS' } else { 'CHECK' })
$rp = Join-Path (Get-Location) "r184-p11c-receipt-$Stamp.json"
$receipt | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $rp -Encoding utf8NoBOM
$rs = (Get-FileHash -LiteralPath $rp -Algorithm SHA256).Hash.ToLower()
"$rs  $(Split-Path $rp -Leaf)" | Set-Content -LiteralPath "$rp.sha256" -Encoding ascii
Say "receipt $(Split-Path $rp -Leaf) sha256=$rs"
if (-not $ok) { Say "The collector is SCHEDULED but did not meet the watch bar. Tell Claude now; roll back with: $rbCmd" }
Say "RESULT: $($receipt.result). Tell Claude 'done'."
} catch { Say "ERROR: $($_.Exception.Message)"; Say "RESULT: STOPPED at an error. Tell Claude 'done'."; exit 2 }
