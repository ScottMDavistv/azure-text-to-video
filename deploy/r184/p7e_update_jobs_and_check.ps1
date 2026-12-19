<#
R184 deployment P7e - point the four R184 jobs at the REBUILT worker image (5758667, identity-guard fix)
and re-run the check-only executions. Draft 2026-12-19.

DEFAULT IS A DRY RUN (read-only): verifies the P5b2 receipt, shows each job's current image and the new one.
With -Apply:
  1. az containerapp job update --image <new worker by digest> for each of the four jobs; the lane job's
     LEDGER_DEPLOYMENT_IMAGE_DIGEST is set to the new digest (its deployment binding);
  2. reads back: Manual, retry 0, new image, no render-key version;
  3. starts ONE check-only execution per job (settings, own writer token and role, writer protocol and
     inventory; no Fal call, no ledger command, no storage read or write);
  4. writes r184-p7e-receipt-<utc>.json (+ .sha256) and r184-p7e-log-<utc>.txt.
Run:  pwsh -ExecutionPolicy Bypass -File .\p7e_update_jobs_and_check.ps1 -P5b2Receipt .\r184-p5b2-receipt-<utc>.json          (dry run)
      ... -Apply
#>
param([Parameter(Mandatory = $true)][string]$P5b2Receipt, [switch]$Apply)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rt = 'rg-textvideo-r4-window'
$Image = $null                                    # from the P5b2 receipt
$Jobs = [ordered]@{ collector = 'job-r184-collector'; lane = 'job-r184-lane-long'; settle = 'job-r184-settlement'; adopter = 'job-r184-adopter' }
$Started = @{}
$P7a = @{ table = 'ee8b9de0-c8b5-4314-981c-ad154d97584b'; blob = 'a2559eff-74ca-46f4-924c-94503eec8781' }

$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p7e-log-$Stamp.txt"
function Say($m) { $line = "[{0:u}] {1}" -f (Get-Date).ToUniversalTime(), $m; Write-Host $line; Add-Content -LiteralPath $Log -Value $line -Encoding utf8 }
function Az-Json([string[]]$A, [switch]$AllowFail) {
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --output json --only-show-errors 2>$errFile; $code = $LASTEXITCODE
          $err = Get-Content -Raw -Path $errFile -ErrorAction SilentlyContinue }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { if ($AllowFail) { return [pscustomobject]@{ failed = $true; error = "$err" } }
                       throw "az $($A[0..([Math]::Min(3,$A.Count-1))] -join ' ') failed: $err" }
    $t = ($out | Out-String).Trim(); if (-not $t) { return $null }; return ($t | ConvertFrom-Json)
}
function Az-Text([string[]]$A) {
    # Plain text (no JSON parsing); never throws.
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --only-show-errors 2>$errFile; $code = $LASTEXITCODE
          $err = Get-Content -Raw -Path $errFile -ErrorAction SilentlyContinue }
    catch { $out = $null; $code = 1; $err = $_.Exception.Message }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { return "(logs unavailable: $(([string]$err).Trim().Split("`n")[0]))" }
    return (($out | Out-String).Trim())
}
function Failed($r) { return ($null -ne $r -and $r.PSObject.Properties.Name -contains 'failed') }

$check = @'
import base64, json, os, sys
job = sys.argv[1]
out = {"job": job}
try:
    from ledger_identity import LedgerSettings, connect, managed_identity_credential, require_managed_identity_backend
    require_managed_identity_backend(os.environ)
    s = LedgerSettings(os.environ)
    if job == "collector":
        import ledger_jobs_main
        ledger_jobs_main.validate_collector_settings(os.environ)
    elif job == "adopter":
        import ledger_adopter_main
        ledger_adopter_main.validate_settings(os.environ)
    elif job == "lane":
        assert os.environ["LEDGER_LANE"] == "long-video"
        assert not os.environ.get("STUDIO_FAL_RENDER_SECRET_VERSION")
    out["settings"] = "ok"
    tok = managed_identity_credential(s.client_id, os.environ).get_token(s.audience + "/.default").token
    claims = json.loads(base64.urlsafe_b64decode(tok.split(".")[1] + "=="))
    out["roles"], out["oid"] = claims.get("roles"), claims.get("oid")
    connect(os.environ)
    out["writer"] = "protocol and inventory ok"
    out["pass"] = True
except Exception as exc:
    out["pass"], out["error"] = False, type(exc).__name__ + ": " + str(exc)[:200]
print("R184CHECK " + json.dumps(out, sort_keys=True))
sys.exit(0 if out["pass"] else 1)
'@

try {
Say "== P7e start ($(if ($Apply) { 'APPLY' } else { 'DRY RUN' })). Log: $Log =="
if ((az account show --query id -o tsv) -ne $SubId) { throw 'wrong subscription' }
if (-not (Test-Path -LiteralPath $P5b2Receipt) -or -not (Test-Path -LiteralPath "$P5b2Receipt.sha256")) { throw "missing $P5b2Receipt or its .sha256" }
$want = ((Get-Content -LiteralPath "$P5b2Receipt.sha256" -Raw).Trim() -split '\s+')[0]
$got = (Get-FileHash -LiteralPath $P5b2Receipt -Algorithm SHA256).Hash.ToLower()
if ($want -ne $got) { throw 'P5b2 receipt SHA-256 differs' }
$r5 = Get-Content -LiteralPath $P5b2Receipt -Raw | ConvertFrom-Json
if ($r5.step -ne 'P5b2' -or $r5.result -ne 'PASS' -or $r5.commit -ne '575866754a40e90405463de626c2032273ff060b') { throw 'not a P5b2 PASS receipt for 5758667' }
$Image = [string]$r5.images.worker.ref
if ($Image -notmatch '^acrv437adb5497afca\.azurecr\.io/v43/1e5950bf27ef/worker@sha256:[0-9a-f]{64}$') { throw "unexpected worker image $Image" }
$Digest = ($Image -split '@')[1]
Say "new worker image $Image"
foreach ($k in $Jobs.Keys) {
    $cur = Az-Json @('containerapp', 'job', 'show', '-g', $Rt, '-n', $Jobs[$k], '--query', 'properties.template.containers[0].image')
    Say ("{0,-20} now {1}" -f $Jobs[$k], ($cur -split '@')[1])
}
if (-not $Apply) { Say 'DRY RUN: nothing was changed. Re-run with -Apply after approval.'; exit 0 }
foreach ($k in $Jobs.Keys) {
    $a = @('containerapp', 'job', 'update', '-g', $Rt, '-n', $Jobs[$k], '--image', $Image, '--query', 'id')
    if ($k -eq 'lane') { $a += @('--set-env-vars', "LEDGER_DEPLOYMENT_IMAGE_DIGEST=$Digest") }
    Az-Json $a | Out-Null
    Say "updated $($Jobs[$k]) -> new worker image"
}
$adopterPid = Az-Json @('identity', 'show', '-g', $Rt, '-n', 'id-vr-prod-lv-adopter', '--query', 'principalId')
$grants = @(Az-Json @('role', 'assignment', 'list', '--assignee', $adopterPid, '--all', '--query', '[].{name:name,role:roleDefinitionName,scope:scope}'))
$p7aOk = $true
foreach ($k in @($P7a.Keys)) {
    $g = @($grants | Where-Object { $_ -and $_.name -eq $P7a[$k] })
    if ($g.Count -ne 1) { $p7aOk = $false; Say "P7a readback: $k assignment $($P7a[$k]) NOT found" }
    else { Say "P7a readback: $($g[0].role) on $(($g[0].scope -split '/')[-1])" }
}

$jobInfo = [ordered]@{}
$p7bOk = $true
foreach ($k in $Jobs.Keys) {
    $j = Az-Json @('containerapp', 'job', 'show', '-g', $Rt, '-n', $Jobs[$k], '--query',
        '{id:id,trigger:properties.configuration.triggerType,retry:properties.configuration.replicaRetryLimit,timeout:properties.configuration.replicaTimeout,container:properties.template.containers[0]}')
    $envNames = @($j.container.env | ForEach-Object { $_.name })
    $ok = ($j.trigger -eq 'Manual' -and $j.retry -eq 0 -and $j.container.image -eq $Image -and $envNames -notcontains 'STUDIO_FAL_RENDER_SECRET_VERSION')
    if ($k -eq 'lane') {
        $dg = @($j.container.env | Where-Object { $_.name -eq 'LEDGER_DEPLOYMENT_IMAGE_DIGEST' } | ForEach-Object { $_.value })
        if ($dg.Count -ne 1 -or $dg[0] -ne $Digest) { $ok = $false; Say "lane deployment digest is not the new image" }
    }
    if (-not $ok) { $p7bOk = $false }
    Say ("P7b readback {0,-20} trigger={1} retry={2} timeout={3} image ok={4} render version absent={5}" -f $Jobs[$k], $j.trigger, $j.retry, $j.timeout,
         ($j.container.image -eq $Image), ($envNames -notcontains 'STUDIO_FAL_RENDER_SECRET_VERSION'))
    $jobInfo[$k] = $j
}

$checks = [ordered]@{}; $allOk = $true
foreach ($k in $Jobs.Keys) {
    $name = $Jobs[$k]; $j = $jobInfo[$k]
    if ($Started.ContainsKey($k)) { $exName = $Started[$k]; Say "P7c $name : reading the execution already started ($exName)" }
    else {
        $envList = @($j.container.env | ForEach-Object { $e = [ordered]@{ name = $_.name }
                 foreach ($p in @('value', 'secretRef')) { if ($_.PSObject.Properties[$p]) { $e[$p] = $_.PSObject.Properties[$p].Value } }; $e })
        $body = @{ containers = @([ordered]@{ name = $j.container.name; image = $Image; command = @('python', '-c', $check, $k)
                                              resources = [ordered]@{ cpu = 0.5; memory = '1Gi' }; env = $envList }) }
        $bf = [System.IO.Path]::GetTempFileName()
        try { $body | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $bf -Encoding utf8NoBOM
              $ex = Az-Json @('rest', '--method', 'post', '--url', "https://management.azure.com$($j.id)/start?api-version=2024-03-01", '--body', "@$bf") }
        finally { Remove-Item $bf -ErrorAction SilentlyContinue }
        $exName = [string]$ex.name
        Say "P7c $name : started check-only execution $exName"
    }
    $status = $null
    for ($n = 1; $n -le 30; $n++) {
        $st = Az-Json @('containerapp', 'job', 'execution', 'show', '-g', $Rt, '-n', $name, '--job-execution-name', $exName, '--query', 'properties.status') -AllowFail
        if (-not (Failed $st)) { $status = [string]$st; if ($status -in @('Succeeded', 'Failed', 'Stopped', 'Degraded')) { break } }
        Start-Sleep -Seconds 10
    }
    $logText = Az-Text @('containerapp', 'job', 'logs', 'show', '-g', $Rt, '-n', $name, '--execution', $exName, '--container', $j.container.name, '--tail', '30', '--format', 'text')
    $line = @($logText -split "`n" | Where-Object { $_ -match 'R184CHECK' }) | Select-Object -Last 1
    Say "P7c $name : status=$status"
    if ($line) { Say "    $($line.Trim())" } else { Say "    $(($logText -split "`n" | Select-Object -Last 3) -join ' | ')" }
    $ok = ($status -eq 'Succeeded'); if (-not $ok) { $allOk = $false }
    $checks[$name] = [ordered]@{ execution = $exName; status = $status; checkLine = $(if ($line) { $line.Trim() }); ok = $ok }
}

$result = $(if ($allOk -and $p7aOk -and $p7bOk) { 'PASS' } else { 'CHECK' })
$receipt = [ordered]@{ step = 'P7e'; utc = $Stamp; worker = $Image; p5b2ReceiptSha256 = $got; note = 'jobs moved to the 5758667 worker (identity-guard fix); check-only executions re-run'
                       p7a = [ordered]@{ adopterPrincipal = $adopterPid; assignments = $P7a; ok = $p7aOk }
                       p7b = [ordered]@{ jobs = @($Jobs.Values); ok = $p7bOk }; p7c = $checks; result = $result
                       rollback = @('az containerapp job delete -g rg-textvideo-r4-window -n <job> --yes (each of the four)', 'az role assignment delete --ids <each P7a assignment>') }
$rp = Join-Path (Get-Location) "r184-p7e-receipt-$Stamp.json"
$receipt | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $rp -Encoding utf8NoBOM
$rs = (Get-FileHash -LiteralPath $rp -Algorithm SHA256).Hash.ToLower()
"$rs  $(Split-Path $rp -Leaf)" | Set-Content -LiteralPath "$rp.sha256" -Encoding ascii
Say "receipt $(Split-Path $rp -Leaf) sha256=$rs"
Say "RESULT: $result"
if ($result -eq 'PASS') { exit 0 } else { exit 1 }
} catch {
    Say "ERROR: $($_.Exception.Message)"
    Say "RESULT: STOPPED at an error. Log: $Log"
    exit 2
}
