<#
R184 P11c2 - READ-ONLY watch of the scheduled collector. Changes nothing in Azure, calls nothing at Fal.
Why: P11c (12-22 23:29Z) switched job-r184-collector to every minute; all 6 scheduled runs Succeeded, but the watch read each
run's log minutes after it ended and got no log back, so it could not grade them (good=0, CHECK). The trial runs, read seconds
after ending, all had their report line. This script reads each new run's log as soon as it ends.
Checks: the job is on Schedule '* * * * *' and on the newest SHA-checked PASS P11i (else P11h) worker. Then for up to 8 minutes,
each new execution: status, start/end, seconds, and the collector's own report line read right after it ends.
PASS: >= 4 runs Succeeded with a report that has "recorded" and no halted/refused/skipped, each <= 45 s, largest gap between their
starts <= 120 s. Also reports falCalls, fal429Retries and unpriced per run. Receipt r184-p11c2-receipt-<utc>.json (+ .sha256).
Run:  pwsh -ExecutionPolicy Bypass -File .\p11c2_collector_watch.ps1
#>
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rt = 'rg-textvideo-r4-window'
$Job = 'job-r184-collector'
# 12-22 P11h: the collector must be on the rate-limit worker. Its image is taken from the newest P11h receipt whose result
# is PASS and whose .sha256 matches; without one the script stops before anything changes.
$WorkerImage = $null
# 12-22 P11i: the newest PASS P11i receipt wins (collector list-price image); otherwise the newest PASS P11h receipt.
$p11h = @(@(Get-ChildItem -LiteralPath (Get-Location) -Filter 'r184-p11i-receipt-*.json' | Sort-Object Name -Descending) +
          @(Get-ChildItem -LiteralPath (Get-Location) -Filter 'r184-p11h-receipt-*.json' | Sort-Object Name -Descending))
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
$Log = Join-Path (Get-Location) "r184-p11c2-log-$Stamp.txt"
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

$receipt = [ordered]@{ step = 'p11c2-collector-watch'; utc = $Stamp; readOnly = $true }
try {
Say "== P11c2 read-only watch. Log: $Log =="
if ((az account show --subscription $SubId --query id -o tsv) -ne $SubId) { Stop-Here 'cannot read the Video Render subscription' }
if (-not $WorkerImage) { Stop-Here 'no PASS P11i or P11h receipt in this folder' }
$j = JobGet
$cfg = $j.properties.configuration; $c = @($j.properties.template.containers); $je = EnvMap $c[0].env
$liveCron = $(if ($cfg.PSObject.Properties['scheduleTriggerConfig'] -and $cfg.scheduleTriggerConfig) { [string]$cfg.scheduleTriggerConfig.cronExpression } else { '' })
Say "$Job trigger=$($cfg.triggerType) cron='$liveCron' image ok=$($c[0].image -eq $WorkerImage) account=$(EnvVal $je 'LEDGER_ACCOUNT_FP') digest=$(EnvVal $je 'LEDGER_INVENTORY_DIGEST')"
if ($cfg.triggerType -ne 'Schedule' -or $liveCron -ne $Cron -or $c.Count -ne 1 -or $c[0].image -ne $WorkerImage `
    -or (EnvVal $je 'LEDGER_ACCOUNT_FP') -ne $NewAccount -or (EnvVal $je 'LEDGER_INVENTORY_DIGEST') -ne $NewDigest) {
    Stop-Here 'the collector job is not on the expected schedule, image or ledger' }
$since = (Get-Date).ToUniversalTime()
$done = @{}; $runs = @(); $okStarts = @(); $t0 = Get-Date
while (((Get-Date) - $t0).TotalSeconds -lt 480 -and $runs.Count -lt 6) {
    Start-Sleep -Seconds 5
    $list = @(Az-Json @('containerapp', 'job', 'execution', 'list', '-g', $Rt, '-n', $Job, '--query',
        '[].{name:name,status:properties.status,start:properties.startTime,end:properties.endTime}') -AllowFail)
    if ($list.Count -eq 1 -and (Failed $list[0])) { continue }
    $new = @($list | Where-Object { $_ -and $_.start -and [datetime]::Parse($_.start).ToUniversalTime() -gt $since -and -not $done.ContainsKey($_.name) `
                     -and $_.status -in @('Succeeded', 'Failed', 'Stopped', 'Degraded') -and $_.end } | Sort-Object { [datetime]::Parse($_.start) })
    foreach ($e in $new) {
        $done[$e.name] = $true
        $rep = $(if ($e.status -eq 'Succeeded') { Report $e.name $c[0].name } else { @{ line = $null; doc = $null } })
        $secs = Seconds $e
        $good = ($e.status -eq 'Succeeded' -and (Good $rep.doc) -and $null -ne $secs -and $secs -le $MaxRunSeconds)
        if ($good) { $okStarts += [datetime]::Parse($e.start).ToUniversalTime() }
        Say "run $($e.name) status=$($e.status) start=$($e.start) seconds=$secs good=$good"
        if ($rep.line) { Say "    $($rep.line)" }
        $runs += [ordered]@{ execution = $e.name; status = $e.status; start = $e.start; end = $e.end; seconds = $secs; report = $rep.line; good = $good }
    }
}
$okStarts = @($okStarts | Sort-Object)
$gap = 0
for ($i = 1; $i -lt $okStarts.Count; $i++) { $g = [int]($okStarts[$i] - $okStarts[$i - 1]).TotalSeconds; if ($g -gt $gap) { $gap = $g } }
$ok = ($okStarts.Count -ge 4 -and $gap -le $MaxGapSeconds)
Say "runs=$($runs.Count) good=$($okStarts.Count) largest gap=$gap s (limit $MaxGapSeconds)"
$receipt.runs = $runs; $receipt.good = $okStarts.Count; $receipt.largestGapSeconds = $gap
$receipt.result = $(if ($ok) { 'PASS' } else { 'CHECK' })
$rp = Join-Path (Get-Location) "r184-p11c2-receipt-$Stamp.json"
$receipt | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $rp -Encoding utf8NoBOM
$rs = (Get-FileHash -LiteralPath $rp -Algorithm SHA256).Hash.ToLower()
"$rs  $(Split-Path $rp -Leaf)" | Set-Content -LiteralPath "$rp.sha256" -Encoding ascii
Say "receipt $(Split-Path $rp -Leaf) sha256=$rs"
Say "RESULT: $($receipt.result). Nothing was changed. Tell Claude 'done'."
} catch { Say "ERROR: $($_.Exception.Message)"; Say "RESULT: STOPPED at an error (nothing was changed). Tell Claude 'done'."; exit 2 }
