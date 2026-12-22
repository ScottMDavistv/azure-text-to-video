<#
R184 P11d1 - READ-ONLY collector-read diagnostic (runs the collector's own Fal reading code twice, 20 s apart, logging each call's status; no writer, no state, no ledger)
Earlier: R184 P11d0 - READ-ONLY Fal read diagnostic (12-22): the collector trial's 2nd run could not read the billing feeds and
every shape was unpriced. This calls the same Fal read APIs with the collector's own READ keys and logs each HTTP status,
rate-limit headers and the first 300 characters of the answer (never a key). Nothing is written. Earlier helper text:
  - the team fingerprint and the Fal balance in nano-USD, parsed by the collector's own code (fundedNano must equal it);
  - the team's key list as the collector records it at the baseline (key-ID fingerprints, mode, permissions);
  - the key-list digest (same formula as the activation attestation);
  - the public egress IP the Container Apps jobs use (for approvedRender.egressIps and the render key's allowlist).
One execution of job-r184-collector with a command override, using the job's own identity and its pinned READ keys.
Nothing is written anywhere: no ledger command, no state-table write, no Fal write, no key value printed.
No pause (Scott 12-22: lighter flow for read-only/low-risk steps).

Run:  pwsh -ExecutionPolicy Bypass -File .\p11d1_collector_read_diag.ps1
#>
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rt = 'rg-textvideo-r4-window'
$Job = 'job-r184-collector'; $ArmApi = '2024-03-01'
$NewAccount = 'fal-e4485d481c5bbf538b79d0fa'
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p11d1-log-$Stamp.txt"
function Say($m) { $line = "[{0:u}] {1}" -f (Get-Date).ToUniversalTime(), $m; Write-Host $line; Add-Content -LiteralPath $Log -Value $line -Encoding utf8 }
function Az-Json([string[]]$A, [switch]$AllowFail) {
    if ($A[0] -ne 'rest' -and $A -notcontains '--subscription') { $A = @($A + @('--subscription', $SubId)) }
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --output json --only-show-errors 2>$errFile; $code = $LASTEXITCODE
          $err = Get-Content -Raw -Path $errFile -ErrorAction SilentlyContinue }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { if ($AllowFail) { return $null }; throw "az $($A[0..([Math]::Min(3,$A.Count-1))] -join ' ') failed: $err" }
    $t = ($out | Out-String).Trim(); if (-not $t) { return $null }; return ($t | ConvertFrom-Json)
}
$prog = @'
import json, os, time, traceback
import ledger_evidence_source as les
out = {"job": "fal-read-diag2", "ticks": []}
src = les.production_source(os.environ)
log = []
orig_send = src.reader.send
def send(method, url, headers, body, timeout, **kw):
    t0 = time.monotonic()
    try:
        st, raw = orig_send(method, url, headers, body, timeout, **kw)
        log.append({"u": url.split("/v1/")[-1][:110], "st": st, "ms": int((time.monotonic()-t0)*1000), "b": (raw or b"")[:160].decode("utf-8", "replace") if st != 200 else len(raw or b"")})
        return st, raw
    except Exception as exc:
        log.append({"u": url.split("/v1/")[-1][:110], "exc": type(exc).__name__ + ":" + str(exc)[:80], "ms": int((time.monotonic()-t0)*1000)})
        raise
src.reader.send = send
orig_req = src.reader._request
def req(*a, **k):
    try:
        return orig_req(*a, **k)
    except les.ReadFailed as exc:
        log.append({"readfailed": str(exc), "deadline_left": round((src.reader.deadline or 0) - src.reader.clock(), 1)})
        raise
src.reader._request = req
for n in (2, 3):
    log.clear()
    t0 = time.monotonic()
    try:
        rows = src.rows(1, n, deadline=time.monotonic() + 150)
        kinds = [r.get("kind") for r in rows]
    except Exception as exc:
        kinds = ["EXC " + type(exc).__name__ + ": " + str(exc)[:120]]
    out["ticks"].append({"gen": n, "s": round(time.monotonic()-t0, 1), "kinds": kinds, "diag": src.diagnostics, "calls": list(log)})
    time.sleep(20)
print("R184P11DIAG " + json.dumps(out, sort_keys=True, default=str))
'@
try {
Say "== P11d1 collector read diagnostic (read-only). Log: $Log =="
if ((az account show --subscription $SubId --query id -o tsv) -ne $SubId) { throw 'cannot read the Video Render subscription' }
$j = Az-Json @('rest', '--method', 'get', '--url', "https://management.azure.com/subscriptions/$SubId/resourceGroups/$Rt/providers/Microsoft.App/jobs/$Job`?api-version=$ArmApi")
$c = $j.properties.template.containers[0]
$acct = @($c.env | Where-Object { $_.name -eq 'LEDGER_ACCOUNT_FP' })[0].value
Say "collector job on account $acct, trigger $($j.properties.configuration.triggerType)"
if ($acct -cne $NewAccount) { throw 'collector is not on the real ledger account' }
$envList = @($c.env | Where-Object { $_ } | ForEach-Object { $e = [ordered]@{ name = $_.name }
             foreach ($p in @('value', 'secretRef')) { if ($_.PSObject.Properties[$p]) { $e[$p] = $_.PSObject.Properties[$p].Value } }; $e })
$body = @{ containers = @([ordered]@{ name = $c.name; image = $c.image; command = @('python', '-c', $prog)
                                      resources = [ordered]@{ cpu = 0.5; memory = '1Gi' }; env = $envList }) }
$bf = [System.IO.Path]::GetTempFileName()
try { $body | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $bf -Encoding utf8NoBOM
      $ex = Az-Json @('rest', '--method', 'post', '--url', "https://management.azure.com$($j.id)/start?api-version=$ArmApi", '--body', "@$bf") }
finally { Remove-Item $bf -ErrorAction SilentlyContinue }
$name = [string]$ex.name; $status = $null
for ($i = 1; $i -le 30; $i++) {
    Start-Sleep -Seconds 10
    $s = Az-Json @('containerapp', 'job', 'execution', 'show', '-g', $Rt, '-n', $Job, '--job-execution-name', $name, '--query', 'properties.status') -AllowFail
    if ($s) { $status = [string]$s; if ($status -in @('Succeeded', 'Failed', 'Stopped', 'Degraded')) { break } }
}
$line = $null
for ($i = 1; $i -le 5 -and -not $line; $i++) {
    $lt = (& az containerapp job logs show -g $Rt -n $Job --subscription $SubId --execution $name --container $c.name --tail 40 --format text --only-show-errors 2>$null | Out-String)
    $line = @($lt -split "`n" | Where-Object { $_ -match 'R184P11DIAG' }) | Select-Object -Last 1
    if (-not $line) { Start-Sleep -Seconds 15 }
}
Say "execution $name status=$status"
Say "$(if ($line) { $line.Trim() } else { '(no output line found)' })"
Say "RESULT: $(if ($line -and $status -eq 'Succeeded') { 'DONE' } else { 'CHECK' }). Tell Claude 'done'."
} catch { Say "ERROR: $($_.Exception.Message)"; Say "RESULT: STOPPED. Tell Claude 'done'."; exit 2 }
