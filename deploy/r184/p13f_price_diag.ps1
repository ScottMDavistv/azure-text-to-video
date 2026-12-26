<#
R184 P13f - READ-ONLY price diagnostic for HappyWan. The new collector reports all three HappyWan lengths "unpriced" (12-26 18:17Z) and does
not say why. Same method as the approved p11p_pricing_diag.ps1: ONE execution of job-r184-collector with a command override (its own
identity and pinned READ keys), between two collector runs, making 4 read-only Fal calls 6 s apart, all with the billing-read or
requests-read key the collector already uses for them:
  1. GET models/pricing for alibaba/happy-wan/text-to-video;
  2. POST models/pricing/estimate for 5, 10 and 15 s at 720p, account pricing (exactly the collector's own request);
  3. the same without account pricing;
  4. 10 s at 480p and 1080p, account pricing (shows how Fal expresses the resolution).
An estimate prices a planned request; it never starts one. Logs the HTTP status and only allowlisted fields. No key value is printed.
Nothing is written: no ledger command, no setting, no render, no spend. The job itself is not changed.
Run:  pwsh -ExecutionPolicy Bypass -File .\p13f_price_diag.ps1
#>
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rt = 'rg-textvideo-r4-window'
$Job = 'job-r184-collector'; $ArmApi = '2024-03-01'
$NewAccount = 'fal-e4485d481c5bbf538b79d0fa'
# H2 (review): the exact approved collector workload. Anything else stops before the one start POST.
$WantImage = 'acrv437adb5497afca.azurecr.io/v43/1e5950bf27ef/worker@sha256:9d1199efd51f40c7fef4cc7994b8098b889ecf9f50260c7ac1806d4df9073472'
$WantPins = [ordered]@{
    LEDGER_ACCOUNT_FP = 'fal-e4485d481c5bbf538b79d0fa'
    LEDGER_INVENTORY_DIGEST = 'ad570deb0db39180ca647172766cb52106989b48b8e1373e32c4e07ed676e408'
    AZURE_CLIENT_ID = '23e30569-63c4-43d0-8bd7-c5541cace6f1'
    STUDIO_FAL_VAULT_NAME = 'kv-vr-prod-41fbffdc'
    STUDIO_FAL_COLLECTOR_BILLING_SECRET_NAME = 'team-fal-billing-read'; STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION = '486156ca458c4e939d60b6c36820c641'
    STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_NAME = 'team-fal-requests-read'; STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_VERSION = '51c9a916a0894fb68400eab8512734d0' }
$WantIdentity = '/subscriptions/41fbffdc-1793-44f9-b70f-220ea8a9bc6c/resourcegroups/rg-textvideo-r4-window/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-vr-prod-ledger-collector'
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p13f-log-$Stamp.txt"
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
time.sleep((32 - time.time()) % 60)                             # second 32: after this minute's collector run, done before the next
src = les.production_source(os.environ)
r = src.reader
r.begin()
calls = []
SECRETS = [k for k in r._keys.values() if k] + [p for k in r._keys.values() for p in str(k).split(":") if len(p) >= 8]
ALLOWED = {"prices", "next_cursor", "has_more", "endpoint_id", "unit_price", "unit", "currency", "status", "confidence",
           "pricing", "cost_total", "items", "index", "error", "type", "message", "quantity", "unit_quantity",
           "unitPrice", "specDigest", "estimateNano", "unavailable", "unpriced", "wan26-720p-5s", "wan26-720p-10s",
           "wan26-720p-15s", "components", "name", "rate", "amount", "cost_subtotal", "subtotal", "discount", "discounts",
           "percent_discount", "description", "label", "unit_label", "confidence_reason", "reason", "code", "input", "param"}
def scrub(text):
    text = str(text)
    for sec in sorted(SECRETS, key=len, reverse=True):          # redact BEFORE cutting (review H1)
        text = text.replace(sec, "[redacted]")
    return text[:300]
def keep(v, depth=0):
    """H1 (review): only allowlisted fields, strings scrubbed of any key material and cut to 300 chars."""
    if depth > 6:
        return "(deep)"
    if isinstance(v, dict):
        return {k: keep(x, depth + 1) for k, x in v.items() if k in ALLOWED} | {"_otherFields": sorted(scrub(k)[:40] for k in v if k not in ALLOWED)[:20]}
    if isinstance(v, list):
        return [keep(x, depth + 1) for x in v[:10]]
    if isinstance(v, str):
        return scrub(v)
    return v
def call(method, path, params, body, key):
    url = les.API + path + ("?" + urlencode(params) if params else "")
    hdr = {"Authorization": "Key " + r._keys[key], "Accept": "application/json"}
    raw_body = None
    if body is not None:
        hdr["Content-Type"] = "application/json"
        raw_body = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    try:
        st, raw = r.send(method, url, hdr, raw_body, 20)
        try:
            doc = json.loads(raw or b"null")
            shown = keep(doc)
        except ValueError:
            shown = "(not JSON, %d bytes)" % len(raw or b"")
        calls.append({"call": method + " " + path, "key": key, "status": st, "answer": shown})
    except Exception as exc:
        calls.append({"call": method + " " + path, "key": key, "error": type(exc).__name__})
    time.sleep(6)
try:
    shapes = [(k, v) for k, v in sorted(src.shapes.items()) if k.startswith("happywan-")]
    out["shapes"] = {k: {"endpoint": v["endpoint"], "billing": v["billing"], "units": v["units"]} for k, v in shapes}
    ep = "alibaba/happy-wan/text-to-video"
    call("GET", "models/pricing", [("endpoint_id", ep)], None, "requests")
    items = [{"endpoint_id": ep, "input": {**v["billing"], "prompt": les.ESTIMATE_PROMPT}} for _, v in shapes]
    call("POST", "models/pricing/estimate", [("expand", "account_pricing")], {"items": items}, "billing")
    call("POST", "models/pricing/estimate", [], {"items": items}, "billing")
    other = [{"endpoint_id": ep, "input": {**items[0]["input"], "resolution": x}} for x in ("480p", "1080p")]
    call("POST", "models/pricing/estimate", [("expand", "account_pricing")], {"items": other}, "billing")
except Exception as exc:
    out["error"] = type(exc).__name__ + ": " + scrub(exc)[:200]
finally:
    r.end()
out["calls"] = calls
text = json.dumps(out, sort_keys=True, default=str)
for sec in sorted(SECRETS, key=len, reverse=True):              # review H1: a last pass over the whole line
    text = text.replace(sec, "[redacted]")
print("R184P13F " + text)
'@
try {
Say "== P13f HappyWan price diagnostic (read-only). Log: $Log =="
if ((az account show --subscription $SubId --query id -o tsv) -ne $SubId) { throw 'cannot read the Video Render subscription' }
$j = Az-Json @('rest', '--method', 'get', '--url', "https://management.azure.com/subscriptions/$SubId/resourceGroups/$Rt/providers/Microsoft.App/jobs/$Job`?api-version=$ArmApi")
$c = $j.properties.template.containers[0]
$acct = @($c.env | Where-Object { $_.name -eq 'LEDGER_ACCOUNT_FP' })[0].value
Say "collector job on account $acct, trigger $($j.properties.configuration.triggerType)"
if ($acct -cne $NewAccount) { throw 'collector is not on the real ledger account' }
$cs = @($j.properties.template.containers)
if ($cs.Count -ne 1 -or $c.image -cne $WantImage) { throw "collector image is not the P13a worker image ($($c.image))" }
foreach ($n in $WantPins.Keys) {
    $v = @($c.env | Where-Object { $_.name -eq $n })
    if ($v.Count -ne 1 -or -not $v[0].PSObject.Properties['value'] -or [string]$v[0].value -cne $WantPins[$n]) { throw "collector setting $n is not the pinned value" }
}
foreach ($n in @('STUDIO_FAL_RENDER_SECRET_VERSION')) { if (@($c.env | Where-Object { $_.name -eq $n }).Count -ne 0) { throw "collector has $n" } }
$ids = @($j.identity.userAssignedIdentities.PSObject.Properties.Name)
if ($ids.Count -ne 1 -or $ids[0] -ne $WantIdentity) { throw "collector identity is not exactly id-vr-prod-ledger-collector ($($ids -join ','))" }
Say "pinned workload verified: P13a image, account, inventory, identity 23e30569..., the two team read keys"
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
    $line = @($lt -split "`n" | Where-Object { $_ -match 'R184P13F' }) | Select-Object -Last 1
    if (-not $line) { Start-Sleep -Seconds 15 }
}
Say "execution $name status=$status"
Say "$(if ($line) { $line.Trim() } else { '(no output line found)' })"
Say "RESULT: $(if ($line -and $status -eq 'Succeeded') { 'DONE' } else { 'CHECK' }). Tell Claude 'done'."
} catch { Say "ERROR: $($_.Exception.Message)"; Say "RESULT: STOPPED. Tell Claude 'done'."; exit 2 }
