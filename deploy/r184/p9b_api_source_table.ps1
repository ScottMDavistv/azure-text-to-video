<#
R184 P9b - add the one API setting P9 missed: V50_LONG_VIDEO_SOURCE_TABLE=LvSrcS522.
Why: with V52_LONG_VIDEO_REQUIRE_LEDGER_SPLIT=true the quote mint needs all three table names (jobs, ledger,
sources) for the storage binding; without the third it answers 503 reservation_storage_unavailable (seen 12-21).
The mint never writes the source table; the name only enters the binding fingerprint. LvSrcS522 is the value
the 5.2.2 jobs use (P7 settings dump).

One APPLY pause. Phase 1 read-only. Phase 2: new revision 'r184-300bdc7-src' (same image, every setting kept,
this one added) at 0% -> Healthy -> settings read back -> traffic 100%. The P9 revision stays at 0% for rollback.
No render, no Fal, no job start, no StudioLiveJobs write.
Run:  pwsh -ExecutionPolicy Bypass -File .\p9b_api_source_table.ps1
#>
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rt = 'rg-textvideo-r4-window'
$ApiApp = 'ca-textvideo-api-v44-pilot'
$Cur = 'ca-textvideo-api-v44-pilot--r184-300bdc7'; $Suffix = 'r184-300bdc7-src'; $New = "$ApiApp--$Suffix"
$Closed = 'ca-textvideo-api-v44-pilot--r522-bc54864-closed'
$ApiImage = 'acrv437adb5497afca.azurecr.io/v43/1e5950bf27ef/api@sha256:300bdc77378004de00fcc8c730c6b48aaee608c531aedab5129afd65a7fad2e9'
$Name = 'V50_LONG_VIDEO_SOURCE_TABLE'; $Value = 'LvSrcS522'
$ArmApi = '2024-03-01'
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p9b-log-$Stamp.txt"
function Say($m) { $l = "[{0:u}] {1}" -f (Get-Date).ToUniversalTime(), $m; Write-Host $l; Add-Content -LiteralPath $Log -Value $l -Encoding utf8 }
function Stop-Here($m) { Say "STOP: $m"; Say "RESULT: STOPPED. Tell Claude 'done'."; exit 2 }
function Az-Json([string[]]$A, [switch]$AllowFail) {
    $ef = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --output json --only-show-errors 2>$ef; $code = $LASTEXITCODE; $err = Get-Content -Raw -Path $ef -ErrorAction SilentlyContinue }
    finally { Remove-Item $ef -ErrorAction SilentlyContinue }
    if ($code -ne 0) { if ($AllowFail) { return [pscustomobject]@{ failed = $true } }; throw "az $($A[0..([Math]::Min(3,$A.Count-1))] -join ' ') failed: $err" }
    $t = ($out | Out-String).Trim(); if (-not $t) { return $null }; return ($t | ConvertFrom-Json)
}
function Failed($r) { return ($null -ne $r -and $r.PSObject.Properties.Name -contains 'failed') }
function Rest([string]$Method, $Body) {
    $a = @('rest', '--method', $Method, '--url', "https://management.azure.com/subscriptions/$SubId/resourceGroups/$Rt/providers/Microsoft.App/containerApps/$ApiApp`?api-version=$ArmApi")
    if ($null -eq $Body) { return (Az-Json $a) }
    $bf = [System.IO.Path]::GetTempFileName()
    try { $Body | ConvertTo-Json -Depth 30 | Set-Content -LiteralPath $bf -Encoding utf8NoBOM; return (Az-Json ($a + @('--body', "@$bf"))) }
    finally { Remove-Item $bf -ErrorAction SilentlyContinue }
}
function EnvMap($list) { $m = [ordered]@{}; foreach ($e in @($list | Where-Object { $_ })) { $m[$e.name] = $e }; return $m }
function EnvVal($map, $n) { if ($map.Contains($n) -and $map[$n].PSObject.Properties['value']) { return [string]$map[$n].value }; return $null }
function Traffic($app) { return @($app.properties.configuration.ingress.traffic | Where-Object { $_.weight -gt 0 }) }

$receipt = [ordered]@{ step = 'p9b-api-source-table'; utc = $Stamp }
try {
Say "== P9b PHASE 1 (read-only). Log: $Log =="
if ((az account show --query id -o tsv) -ne $SubId) { Stop-Here 'wrong subscription' }
$api = Rest 'get' $null
$t = Traffic $api
Say "API traffic: $(($t | ForEach-Object { "$($_.revisionName)=$($_.weight)" }) -join ', ')"
if ($t.Count -ne 1 -or $t[0].revisionName -ne $Cur -or $t[0].weight -ne 100) { Stop-Here "API traffic is not 100% on $Cur" }
if ($api.properties.latestRevisionName -ne $Cur) { Stop-Here "latest revision is $($api.properties.latestRevisionName), not $Cur" }
$ex = Az-Json @('containerapp', 'revision', 'show', '-g', $Rt, '-n', $ApiApp, '--revision', $New, '--query', 'name') -AllowFail
if (-not (Failed $ex)) { Stop-Here "$New already exists" }
$c = @($api.properties.template.containers)
if ($c.Count -ne 1 -or $c[0].image -ne $ApiImage) { Stop-Here 'API container/image is not the P9 one' }
$env0 = EnvMap $c[0].env
foreach ($k in @{ R184_LONG_VIDEO_MODE = '1'; V52_LONG_VIDEO_REQUIRE_LEDGER_SPLIT = 'true'; V52_LONG_VIDEO_LEDGER_TABLE = 'LvLedgerS522'; AZURE_JOBS_TABLE = 'StudioLiveJobs'; STUDIO_INTAKE_PAUSED = 'true' }.GetEnumerator()) {
    if ((EnvVal $env0 $k.Key) -cne $k.Value) { Stop-Here "$($k.Key) is not $($k.Value)" } }
if ($env0.Contains($Name)) { Stop-Here "$Name is already set to '$(EnvVal $env0 $Name)'" }
Say "PLAN: new revision $New = $Cur + $Name=$Value; 0% -> Healthy -> read back -> 100%."
Say 'PHASE 1 PASS. Nothing changed. Send Claude "ready"; after Claude confirms, type APPLY.'
$answer = Read-Host 'Type APPLY to continue'
Add-Content -LiteralPath $Log -Value "operator answered: $answer" -Encoding utf8
if ($answer -cne 'APPLY') { Say 'RESULT: STOPPED BY OPERATOR - nothing was changed.'; exit 0 }

Say '== PHASE 2 =='
$tpl = $api.properties.template
$tpl.containers[0].env = @(@($c[0].env | Where-Object { $_ }) + @([ordered]@{ name = $Name; value = $Value }))
$tpl.revisionSuffix = $Suffix
$null = Rest 'patch' @{ properties = @{ template = $tpl } }
Say "requested $New"
$st = $null
for ($i = 1; $i -le 36; $i++) {
    Start-Sleep -Seconds 10
    $st = Az-Json @('containerapp', 'revision', 'show', '-g', $Rt, '-n', $ApiApp, '--revision', $New, '--query', '{health:properties.healthState,running:properties.runningState,provisioning:properties.provisioningState}') -AllowFail
    if (-not (Failed $st) -and ($st.health -eq 'Healthy' -or $st.provisioning -eq 'Failed')) { break }
}
Say "$New health=$($st.health) running=$($st.running) provisioning=$($st.provisioning)"
$t2 = Traffic (Rest 'get' $null)
Say "API traffic: $(($t2 | ForEach-Object { "$($_.revisionName)=$($_.weight)" }) -join ', ')"
if ($t2.Count -ne 1 -or $t2[0].revisionName -ne $Cur) { Stop-Here "traffic moved unexpectedly. ROLLBACK: az containerapp ingress traffic set -g $Rt -n $ApiApp --revision-weight $Cur=100" }
if ((Failed $st) -or $st.health -ne 'Healthy') { Stop-Here "$New is not Healthy (0% traffic; live API unchanged)" }
$rv = Az-Json @('containerapp', 'revision', 'show', '-g', $Rt, '-n', $ApiApp, '--revision', $New, '--query', 'properties.template.containers[0]')
$rvEnv = EnvMap $rv.env
$names0 = @($env0.Keys) + @($Name)
$diff = @($names0 | Where-Object { -not $rvEnv.Contains($_) }) + @($rvEnv.Keys | Where-Object { $names0 -notcontains $_ })
$changed = @($env0.Keys | Where-Object { (EnvVal $env0 $_) -cne (EnvVal $rvEnv $_) })
Say "readback: image ok=$($rv.image -eq $ApiImage); $Name=$(EnvVal $rvEnv $Name); names differing=$($diff -join ','); values changed=$($changed -join ',')"
if ($rv.image -ne $ApiImage -or (EnvVal $rvEnv $Name) -cne $Value -or $diff.Count -ne 0 -or $changed.Count -ne 0) { Stop-Here 'staged settings differ (0% traffic; live API unchanged)' }
Az-Json @('containerapp', 'ingress', 'traffic', 'set', '-g', $Rt, '-n', $ApiApp, '--revision-weight', "$New=100", "$Cur=0") | Out-Null
$t3 = Traffic (Rest 'get' $null)
Say "API traffic now: $(($t3 | ForEach-Object { "$($_.revisionName)=$($_.weight)" }) -join ', ')"
Say "ROLLBACK to P9 revision: az containerapp ingress traffic set -g $Rt -n $ApiApp --revision-weight $Cur=100 $New=0"
Say "ROLLBACK to closed 5.2.2: az containerapp ingress traffic set -g $Rt -n $ApiApp --revision-weight $Closed=100 $New=0"
$ok = ($t3.Count -eq 1 -and $t3[0].revisionName -eq $New -and $t3[0].weight -eq 100)
$receipt.revision = $New; $receipt.added = @{ $Name = $Value }; $receipt.state = $st; $receipt.result = $(if ($ok) { 'PASS' } else { 'CHECK' })
$rp = Join-Path (Get-Location) "r184-p9b-receipt-$Stamp.json"
$receipt | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $rp -Encoding utf8NoBOM
$rs = (Get-FileHash -LiteralPath $rp -Algorithm SHA256).Hash.ToLower()
"$rs  $(Split-Path $rp -Leaf)" | Set-Content -LiteralPath "$rp.sha256" -Encoding ascii
Say "receipt $(Split-Path $rp -Leaf) sha256=$rs"
Say "RESULT: $($receipt.result). Tell Claude 'done'."
} catch { Say "ERROR: $($_.Exception.Message)"; Say "RESULT: STOPPED at an error. Tell Claude 'done'."; exit 2 }
