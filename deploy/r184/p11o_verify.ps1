<#
R184 P11o - VERIFY (read-only). Reads logs and states only: starts nothing, changes nothing, prints no log content beyond fixed fields.
First, in Studio > Ledger setup, click "Refresh status" once and wait for the status lines. Within 10 minutes run this script.
Checks: writer, API and Studio revisions of the P11n receipt are live; an r184.startup or request event from each of the three;
  at least one status read whose request ID appears in Studio, API and writer logs; the last three finished scheduled collector
  runs with a clean report and observation, reconciliation (read) and completed-tick events of one epoch; slowest ledger answer.
Run:  pwsh -ExecutionPolicy Bypass -File .\p11o_verify.ps1
#>
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rt = 'rg-textvideo-r4-window'
$Commit = 'f5a188809ffe03e8523f6fba08d390b5d2ac31eb'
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

function Events([string]$text) {
    $o = [System.Collections.Generic.List[object]]::new()
    foreach ($l in ($text -split "`n")) {
        if ($l -match '(\{"event":"r184\..*\})\s*$') { try { $o.Add(($Matches[1] | ConvertFrom-Json)) } catch {} } }
    return ,$o.ToArray()
}
function P($o, $n) { if ($null -ne $o -and $o.PSObject.Properties[$n]) { return $o.$n }; return $null }
function App-Events($app) {
    $t = (& az containerapp logs show -g $Rt -n $app --subscription $SubId --type console --tail 300 --format text --only-show-errors 2>$null | Out-String)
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
$ok = [ordered]@{}
$apps = [ordered]@{ writer = 'ca-vr-prod-ledger-writer'; api = 'ca-textvideo-api-v44-pilot'; studio = 'ca-textvideo-studio-v44-pilot' }
$ev = @{}
foreach ($k in $apps.Keys) {
    $rv = Az-Json @('containerapp', 'revision', 'list', '-g', $Rt, '-n', $apps[$k], '--query', '[?properties.trafficWeight>`0`].{name:name,health:properties.healthState,weight:properties.trafficWeight,image:properties.template.containers[0].image}')
    $live = @($rv | Where-Object { $_ })
    $ok["$k live"] = ($live.Count -eq 1 -and $live[0].name -ceq $ro.$k.revision -and $live[0].image -ceq $ro.$k.image -and $live[0].health -ceq 'Healthy' -and $live[0].weight -eq 100)
    $ev[$k] = App-Events $apps[$k]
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
$ex = @(Az-Json @('containerapp', 'job', 'execution', 'list', '-g', $Rt, '-n', 'job-r184-collector', '--query', '[].{name:name,status:properties.status,start:properties.startTime}') | Where-Object { $_ })
$recent = @($ex | Where-Object { $_.status -in @('Succeeded', 'Failed', 'Stopped', 'Degraded') } | Sort-Object { ([datetime]$_.start).ToUniversalTime() } -Descending | Select-Object -First 8)
$runs = [ordered]@{}; $epochs = @()
$cname = Az-Json @('containerapp', 'job', 'show', '-g', $Rt, '-n', 'job-r184-collector', '--query', 'properties.template.containers[0].name')
foreach ($e in $recent) {
    if ($runs.Count -ge 3) { break }
    $t = (& az containerapp job logs show -g $Rt -n 'job-r184-collector' --subscription $SubId --execution $e.name --container $cname --tail 100 --format text --only-show-errors 2>$null | Out-String)
    if ($t -notmatch '"job": "collector"' -or $t -match '"skipped"') { continue }                      # a check, a probe, or a run that found another one active
    $c = Events $t
    $tick = @($c | Where-Object { (P $_ 'stage') -ceq 'completed_tick' })
    $rec = @($c | Where-Object { (P $_ 'stage') -ceq 'reconciliation' })
    $obs = @($c | Where-Object { (P $_ 'stage') -ceq 'observation' })
    $good = ($e.status -ceq 'Succeeded' -and $t -notmatch '"halted"' -and $tick.Count -eq 1 -and (P $tick[0] 'tags_read') -eq $true -and (P $tick[0] 'tick_committed') -eq $true `
             -and $rec.Count -eq 1 -and (P $rec[0] 'read_status') -ceq 'read' -and (P $rec[0] 'requests') -eq 0 -and (P $rec[0] 'bills') -eq 0 -and $obs.Count -eq 1 -and (P $obs[0] 'observation_ok') -eq $true)
    if ($tick.Count -eq 1) { $epochs += [int](P $tick[0] 'epoch') }
    $runs[$e.name] = $good
    Say "collector $($e.name): generation $(if ($tick.Count) { P $tick[0] 'generation' } else { '-' }), reconciliation $(if ($rec.Count) { P $rec[0] 'read_status' } else { '-' }), clean and complete=$good"
}
$ok['three clean completed collector runs'] = ($runs.Count -eq 3 -and @($runs.Values | Where-Object { -not $_ }).Count -eq 0)
$ok['collector epoch unchanged'] = ($epochs.Count -eq 3 -and @($epochs | Select-Object -Unique).Count -eq 1 -and $epochs[0] -eq [int]$ro.stateAfter.epoch)
$receipt.checks = $ok; $receipt.collectorRuns = $runs
$miss = @($ok.Keys | Where-Object { -not $ok[$_] })
$receipt.result = $(if ($miss.Count) { 'CHECK' } else { 'PASS' })
$receipt | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $Rp -Encoding utf8NoBOM
$rs = (Get-FileHash -LiteralPath $Rp -Algorithm SHA256).Hash.ToLower(); "$rs  $(Split-Path $Rp -Leaf)" | Set-Content -LiteralPath "$Rp.sha256" -Encoding ascii
Say "receipt $(Split-Path $Rp -Leaf) sha256=$rs"
Say "RESULT: $($receipt.result)$(if ($miss.Count) { ' - not proven: ' + ($miss -join '; ') }). Tell Claude 'done'."
} catch { Say "ERROR: $($_.Exception.Message)"; Say "RESULT: STOPPED at an error (read-only). Tell Claude 'done'."; exit 2 }
