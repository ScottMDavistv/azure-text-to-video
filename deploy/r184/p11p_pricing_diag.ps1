<#
R184 P11p - READ-ONLY pricing diagnostic (12-22, after the baseline). Every collector run reports all three video lengths
"unpriced" and does not say why. This runs ONE execution of job-r184-collector with a command override (the job's own identity
and its pinned READ keys) that waits until half-way between collector runs, then makes 4 read-only Fal calls 4 s apart:
  1. GET models/pricing for the approved endpoint (requests key);
  2. POST models/pricing/estimate for all three shapes, account pricing (requests key);
  3. the same with the billing key;
  4. one shape without account pricing (requests key);
and finally the collector's own price read (2 more calls). It logs each HTTP status and the first 1500 characters of each answer.
No key value is printed. Nothing is written: no ledger command, no state-table write, no render, no spend.
Run:  pwsh -ExecutionPolicy Bypass -File .\p11p_pricing_diag.ps1
#>
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rt = 'rg-textvideo-r4-window'
$Job = 'job-r184-collector'; $ArmApi = '2024-03-01'
$NewAccount = 'fal-e4485d481c5bbf538b79d0fa'
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p11p-log-$Stamp.txt"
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
import json, os, time
from urllib.parse import urlencode
import ledger_evidence_source as les
out = {"job": "fal-pricing-diag"}
time.sleep(max(0, 30 - time.time() % 60) if time.time() % 60 < 30 else 90 - time.time() % 60)   # half-way between collector runs
src = les.production_source(os.environ)
r = src.reader
r.begin()
calls = []
def call(method, path, params, body, key):
    url = les.API + path + ("?" + urlencode(params) if params else "")
    hdr = {"Authorization": "Key " + r._keys[key], "Accept": "application/json"}
    raw_body = None
    if body is not None:
        hdr["Content-Type"] = "application/json"
        raw_body = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    try:
        st, raw = r.send(method, url, hdr, raw_body, 20)
        calls.append({"call": method + " " + path, "key": key, "status": st, "body": (raw or b"")[:1500].decode("utf-8", "replace")})
    except Exception as exc:
        calls.append({"call": method + " " + path, "key": key, "error": type(exc).__name__})
    time.sleep(4)
try:
    shapes = sorted(src.shapes.items())
    out["shapes"] = {k: {"endpoint": v["endpoint"], "billing": v["billing"]} for k, v in shapes}
    ep = shapes[0][1]["endpoint"]
    call("GET", "models/pricing", [("endpoint_id", ep)], None, "requests")
    items = [{"endpoint_id": v["endpoint"], "input": {**v["billing"], "prompt": les.ESTIMATE_PROMPT}} for _, v in shapes]
    call("POST", "models/pricing/estimate", [("expand", "account_pricing")], {"items": items}, "requests")
    call("POST", "models/pricing/estimate", [("expand", "account_pricing")], {"items": items}, "billing")
    call("POST", "models/pricing/estimate", [], {"items": items[:1]}, "requests")
    out["collectorPricesNow"] = {k: v for k, v in src._prices().items()} if hasattr(src, "_prices") else None
    out["diagnostics"] = src.diagnostics
except Exception as exc:
    out["error"] = type(exc).__name__ + ": " + str(exc)[:200]
finally:
    r.end()
out["calls"] = calls
print("R184P11PDIAG " + json.dumps(out, sort_keys=True, default=str))
'@
try {
Say "== P11p pricing diagnostic (read-only). Log: $Log =="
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
for ($i = 1; $i -le 36; $i++) {
    Start-Sleep -Seconds 10
    $s = Az-Json @('containerapp', 'job', 'execution', 'show', '-g', $Rt, '-n', $Job, '--job-execution-name', $name, '--query', 'properties.status') -AllowFail
    if ($s) { $status = [string]$s; if ($status -in @('Succeeded', 'Failed', 'Stopped', 'Degraded')) { break } }
}
$line = $null
for ($i = 1; $i -le 5 -and -not $line; $i++) {
    $lt = (& az containerapp job logs show -g $Rt -n $Job --subscription $SubId --execution $name --container $c.name --tail 60 --format text --only-show-errors 2>$null | Out-String)
    $line = @($lt -split "`n" | Where-Object { $_ -match 'R184P11PDIAG' }) | Select-Object -Last 1
    if (-not $line) { Start-Sleep -Seconds 15 }
}
Say "execution $name status=$status"
Say "$(if ($line) { $line.Trim() } else { '(no output line found)' })"
Say "RESULT: $(if ($line -and $status -eq 'Succeeded') { 'DONE' } else { 'CHECK' }). Tell Claude 'done'."
} catch { Say "ERROR: $($_.Exception.Message)"; Say "RESULT: STOPPED. Tell Claude 'done'."; exit 2 }
