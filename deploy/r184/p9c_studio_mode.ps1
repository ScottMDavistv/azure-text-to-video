<#
R184 P9c - switch the Studio gateway from STUDIO_DURABLE_MODE=owner-reads to owner-synthetic.
Why (12-21): in owner-reads the gateway answers EVERY project write with 405 before auth or relay, so the
long-video quote never reaches the API (seen as 405 in the browser). owner-synthetic relays owner-signed writes;
the API stays the gate: intake paused with ONLY the long-video-quotes scope, synthetic dispatch, one-clip
intake and the paid worker all off, ledger on the synthetic inventory. Same image; nothing else changes.

One APPLY pause. Phase 1 read-only: Studio image/flags/owner binding; API traffic + safety settings.
Phase 2: set the one setting -> wait Healthy -> settings read back -> served page hash -> an UNSIGNED quote
POST from this PC must now be 401 (reached auth; was 405) and an unsigned job create must not be 2xx.
No render, no Fal, no job start, no StudioLiveJobs write.
Run:  pwsh -ExecutionPolicy Bypass -File .\p9c_studio_mode.ps1
#>
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rt = 'rg-textvideo-r4-window'
$StudioApp = 'ca-textvideo-studio-v44-pilot'; $ApiApp = 'ca-textvideo-api-v44-pilot'
$StudioImage = 'acrv437adb5497afca.azurecr.io/v43/bc54864a6f2a/studio@sha256:b56756f13c3c51ac4697047025dc2f7ca3555b85dd00d3f49fc5dc8d602fa83a'
$ApiRev = 'ca-textvideo-api-v44-pilot--r184-300bdc7-src'
$StudioUrl = 'https://ca-textvideo-studio-v44-pilot.livelystone-efc4330f.eastus.azurecontainerapps.io'
$PageSha = 'bbf1c9c341294e0397d592ff5dcbfbb5c7104cbf19dfd4afb5b35caf98ec78f1'
$Project = '2f5544c3-264e-42d4-8efc-89dd73a22f16'
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p9c-log-$Stamp.txt"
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
function EnvMap($list) { $m = [ordered]@{}; foreach ($e in @($list | Where-Object { $_ })) { $m[$e.name] = $e }; return $m }
function EnvVal($map, $n) { if ($map.Contains($n) -and $map[$n].PSObject.Properties['value']) { return [string]$map[$n].value }; return $null }
function Studio { return (Az-Json @('containerapp', 'show', '-g', $Rt, '-n', $StudioApp, '--query', '{image:properties.template.containers[0].image,env:properties.template.containers[0].env,latest:properties.latestRevisionName}')) }
function Unsigned([string]$path) {
    try {
        $r = Invoke-WebRequest -Uri "$StudioUrl$path" -Method Post -Body '{}' -ContentType 'application/json' `
            -Headers @{ Origin = $StudioUrl } -MaximumRedirection 0 -UseBasicParsing -TimeoutSec 20 -SkipHttpErrorCheck
        return [int]$r.StatusCode
    } catch { return "error: $($_.Exception.Message)" }
}

$receipt = [ordered]@{ step = 'p9c-studio-mode'; utc = $Stamp }
try {
Say "== P9c PHASE 1 (read-only). Log: $Log =="
if ((az account show --query id -o tsv) -ne $SubId) { Stop-Here 'wrong subscription' }
$s = Studio; $se = EnvMap $s.env
Say "Studio revision $($s.latest) image $($s.image)"
foreach ($n in @('STUDIO_DURABLE_MODE', 'STUDIO_ENABLE_LONG_VIDEO_QUOTES', 'STUDIO_ENABLE_LONG_VIDEO_EXPORT', 'STUDIO_ENABLE_R184_LEDGER', 'STUDIO_OWNER_ENTRA_OBJECT_ID', 'STUDIO_OWNER_PROJECT_ID', 'STUDIO_HOSTED_FAL_OWNER_ID')) {
    Say "  $n=$(EnvVal $se $n)" }
if ($s.image -ne $StudioImage) { Stop-Here 'Studio image is not the P9 image' }
if ((EnvVal $se 'STUDIO_DURABLE_MODE') -cne 'owner-reads') { Stop-Here 'Studio mode is not owner-reads' }
if ((EnvVal $se 'STUDIO_ENABLE_LONG_VIDEO_QUOTES') -ne 'true' -or (EnvVal $se 'STUDIO_ENABLE_R184_LEDGER') -ne 'true') { Stop-Here 'Studio quote/ledger flags are not on' }
if ((EnvVal $se 'STUDIO_OWNER_PROJECT_ID') -ne $Project) { Stop-Here 'Studio owner project is not the pilot project' }
$oid = EnvVal $se 'STUDIO_OWNER_ENTRA_OBJECT_ID'
if (-not $oid -or $oid -notmatch '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' -or $oid -eq '00000000-0000-0000-0000-000000000000') { Stop-Here 'Studio owner object ID missing or invalid' }
if ($se.Contains('STUDIO_ENTRY_EXPIRES_UTC')) { Stop-Here 'Studio has a temporary entry expiry; synthetic mode would refuse to bind' }
$api = Az-Json @('containerapp', 'show', '-g', $Rt, '-n', $ApiApp, '--query', '{traffic:properties.configuration.ingress.traffic}')
$t = @($api.traffic | Where-Object { $_.weight -gt 0 })
Say "API traffic: $(($t | ForEach-Object { "$($_.revisionName)=$($_.weight)" }) -join ', ')"
if ($t.Count -ne 1 -or $t[0].revisionName -ne $ApiRev -or $t[0].weight -ne 100) { Stop-Here "API traffic is not 100% on $ApiRev" }
$ae = EnvMap (Az-Json @('containerapp', 'revision', 'show', '-g', $Rt, '-n', $ApiApp, '--revision', $ApiRev, '--query', 'properties.template.containers[0].env'))
$must = [ordered]@{ STUDIO_INTAKE_PAUSED = 'true'; STUDIO_INTAKE_SCOPES = 'long-video-quotes'; ENABLE_SYNTHETIC_VIDEO_DISPATCH = 'false'
                    ENABLE_ONE_CLIP_INTAKE = 'false'; ENABLE_LOCAL_STUDIO_ONE_CLIP = 'false'; ENABLE_PAID_FAL_WORKER = 'false'
                    STUDIO_HOSTED_FAL_ENABLED = 'false'; VIDEO_RENDER_PROVIDER = 'disabled'; VIDEO_PROVIDER = 'disabled' }
$bad = @($must.Keys | Where-Object { (EnvVal $ae $_) -cne $must[$_] })
Say "API safety settings: $(($must.Keys | ForEach-Object { "$_=$(EnvVal $ae $_)" }) -join '; ')"
if ($bad.Count -ne 0) { Stop-Here "API safety settings differ: $($bad -join ', ')" }
$before = Unsigned "/projects/$Project/long-video/quotes"
Say "unsigned quote POST via Studio now: $before (expected 405 in owner-reads)"
$receipt.before = [ordered]@{ revision = $s.latest; mode = 'owner-reads'; unsignedQuote = $before }
Say 'PLAN: set STUDIO_DURABLE_MODE=owner-synthetic on the Studio (same image, nothing else).'
Say 'PHASE 1 PASS. Nothing changed. Send Claude "ready"; after Claude confirms, type APPLY.'
$answer = Read-Host 'Type APPLY to continue'
Add-Content -LiteralPath $Log -Value "operator answered: $answer" -Encoding utf8
if ($answer -cne 'APPLY') { Say 'RESULT: STOPPED BY OPERATOR - nothing was changed.'; exit 0 }

Say '== PHASE 2 =='
Az-Json @('containerapp', 'update', '-g', $Rt, '-n', $StudioApp, '--set-env-vars', 'STUDIO_DURABLE_MODE=owner-synthetic', '--query', 'id') | Out-Null
Say "ROLLBACK: az containerapp update -g $Rt -n $StudioApp --set-env-vars STUDIO_DURABLE_MODE=owner-reads"
$s2 = Studio
$st = $null
for ($i = 1; $i -le 36; $i++) {
    Start-Sleep -Seconds 10
    $st = Az-Json @('containerapp', 'revision', 'show', '-g', $Rt, '-n', $StudioApp, '--revision', $s2.latest, '--query', '{health:properties.healthState,running:properties.runningState,provisioning:properties.provisioningState}') -AllowFail
    if (-not (Failed $st) -and ($st.health -eq 'Healthy' -or $st.provisioning -eq 'Failed')) { break }
}
Say "Studio $($s2.latest) health=$($st.health) running=$($st.running) provisioning=$($st.provisioning)"
$e2 = EnvMap $s2.env
$changed = @(@($se.Keys) + @($e2.Keys) | Select-Object -Unique | Where-Object { $_ -ne 'STUDIO_DURABLE_MODE' -and (EnvVal $se $_) -cne (EnvVal $e2 $_) })
Say "readback: mode=$(EnvVal $e2 'STUDIO_DURABLE_MODE') image ok=$($s2.image -eq $StudioImage) other settings changed=$($changed -join ',')"
$page = $null; $hz = $null; $after = $null; $job = $null
for ($i = 1; $i -le 6; $i++) {
    Start-Sleep -Seconds 10
    try { $resp = Invoke-WebRequest -Uri "$StudioUrl/" -UseBasicParsing -TimeoutSec 20
          $page = [System.BitConverter]::ToString([System.Security.Cryptography.SHA256]::Create().ComputeHash($resp.RawContentStream.ToArray())).Replace('-', '').ToLower()
          $hz = (Invoke-WebRequest -Uri "$StudioUrl/healthz" -UseBasicParsing -TimeoutSec 20).StatusCode } catch { $page = "error" }
    $after = Unsigned "/projects/$Project/long-video/quotes"
    if ($page -eq $PageSha -and $after -eq 401) { break }
}
$job = Unsigned "/projects/$Project/jobs"
Say "served page $page (expected $PageSha); /healthz $hz"
Say "unsigned quote POST via Studio: $after (expected 401 = reached sign-in check); unsigned job create: $job (must not be 2xx)"
$ok = ((-not (Failed $st)) -and $st.health -eq 'Healthy' -and (EnvVal $e2 'STUDIO_DURABLE_MODE') -ceq 'owner-synthetic' -and $s2.image -eq $StudioImage `
       -and $changed.Count -eq 0 -and $page -eq $PageSha -and $hz -eq 200 -and $after -eq 401 -and -not ($job -is [int] -and $job -ge 200 -and $job -lt 300))
$receipt.after = [ordered]@{ revision = $s2.latest; state = $st; mode = (EnvVal $e2 'STUDIO_DURABLE_MODE'); otherChanged = $changed; page = $page; healthz = $hz; unsignedQuote = $after; unsignedJobCreate = $job }
$receipt.rollback = "az containerapp update -g $Rt -n $StudioApp --set-env-vars STUDIO_DURABLE_MODE=owner-reads"
$receipt.result = $(if ($ok) { 'PASS' } else { 'CHECK' })
$rp = Join-Path (Get-Location) "r184-p9c-receipt-$Stamp.json"
$receipt | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $rp -Encoding utf8NoBOM
$rs = (Get-FileHash -LiteralPath $rp -Algorithm SHA256).Hash.ToLower()
"$rs  $(Split-Path $rp -Leaf)" | Set-Content -LiteralPath "$rp.sha256" -Encoding ascii
Say "receipt $(Split-Path $rp -Leaf) sha256=$rs"
Say "RESULT: $($receipt.result). Tell Claude 'done'."
} catch { Say "ERROR: $($_.Exception.Message)"; Say "RESULT: STOPPED at an error. Tell Claude 'done'."; exit 2 }
