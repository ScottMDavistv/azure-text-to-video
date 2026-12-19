<#
R184 deployment P8 - the deployment gate. READ-ONLY: no Azure change, no Fal spend, no ledger write.
Draft 2026-12-19. Runs straight through (no APPLY pause); everything goes to r184-p8-log-<utc>.txt.

  1. OUTSIDE: from this PC, the writer's internal address must not resolve or connect.
  2. CALLER MATRIX, inside Azure, one check-only execution per job (its own identity), raw HTTP reads
     to the writer (reads only, never a command):
       - no token -> 401; a malformed token -> 401;
       - its own token, a read its role is NOT allowed -> 403;
       - its own token, the wrong ledger account header -> 421;
       - its own token, a read its role IS allowed -> answered (200/400/409/422; a 503 would mean the
         writer cannot reach its storage).
  3. FAL READS (collector job, its two pinned READ keys, no spend): the pilot team's account
     (username + fingerprint + balance), the requests key bound to the same account, one window of
     request items and both billing feeds, and the team's key list (alias, mode, permissions,
     created/expiry, key-id fingerprint). No key value is ever printed.
  Writes r184-p8-receipt-<utc>.json (+ .sha256).
Run:  pwsh -ExecutionPolicy Bypass -File .\p8_gate.ps1
#>
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rt = 'rg-textvideo-r4-window'
$WriterApp = 'ca-vr-prod-ledger-writer'
$Jobs = [ordered]@{ collector = 'job-r184-collector'; lane = 'job-r184-lane-long'; settle = 'job-r184-settlement'; adopter = 'job-r184-adopter' }
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p8-log-$Stamp.txt"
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
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --only-show-errors 2>$errFile; $code = $LASTEXITCODE
          $err = Get-Content -Raw -Path $errFile -ErrorAction SilentlyContinue }
    catch { $out = $null; $code = 1; $err = $_.Exception.Message }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { return "(logs unavailable: $(([string]$err).Trim().Split("`n")[0]))" }
    return (($out | Out-String).Trim())
}
function Failed($r) { return ($null -ne $r -and $r.PSObject.Properties.Name -contains 'failed') }

$matrix = @'
import json, os, sys
import requests
from ledger_identity import LedgerSettings, managed_identity_credential
job = sys.argv[1]
allowed, denied = {"collector": ("freeze", "fence"), "lane": ("fence", "account"),
                   "settle": ("account", "challenge"), "adopter": ("fence", "freeze")}[job]
out = {"job": job}
try:
    s = LedgerSettings(os.environ)
    url = os.environ["LEDGER_WRITER_URL"].rstrip("/")
    tok = managed_identity_credential(s.client_id, os.environ).get_token(s.audience + "/.default").token
    sess = requests.Session(); sess.trust_env = False
    def call(kind, auth, account=None):
        h = {"Content-Type": "application/json", "x-ledger-account": account or os.environ["LEDGER_ACCOUNT_FP"],
             "x-ledger-environment": os.environ["LEDGER_ENVIRONMENT"]}
        if auth:
            h["Authorization"] = "Bearer " + auth
        return sess.post(url + "/v1/read/" + kind, data=b"{}", headers=h, timeout=10, allow_redirects=False).status_code
    out["noToken"] = call(allowed, None)
    out["badToken"] = call(allowed, "e30.e30.x")
    out["deniedRead"] = [denied, call(denied, tok)]
    out["wrongLedger"] = call(allowed, tok, account="synthetic-not-this-ledger")
    out["allowedRead"] = [allowed, call(allowed, tok)]
    out["pass"] = (out["noToken"] == 401 and out["badToken"] == 401 and out["deniedRead"][1] == 403
                   and out["wrongLedger"] == 421 and out["allowedRead"][1] in (200, 400, 409, 422))
except Exception as exc:
    out["pass"], out["error"] = False, type(exc).__name__ + ": " + str(exc)[:200]
print("R184MATRIX " + json.dumps(out, sort_keys=True))
sys.exit(0 if out["pass"] else 1)
'@

$falProbe = @'
import hashlib, json, os, sys
from datetime import datetime, timedelta, timezone
import ledger_evidence_source as les
out = {"probe": "fal-read"}
try:
    src = les.production_source(os.environ)          # the collector's own identity and pinned READ keys
    r = src.reader
    r.begin()
    try:
        doc = r.get("account/billing", [("expand", "credits")])
        fp, nano, currency = src._balance(doc)
        out["account"] = {"username": doc.get("username"), "fingerprint": fp, "currency": currency,
                          "balanceUsd": None if nano is None else str(les.Decimal(nano) / les.Decimal(10 ** 9))}
        src.account = fp                             # bind the requests-key check to THIS team (D1)
        out["requestsKeyBound"] = src._requests_key_bound()
        now = datetime.now(timezone.utc)
        try:
            out["requestItemsLastHour"] = len(src._request_items(now - timedelta(hours=1), now))
        except les.ReadFailed as e:
            out["requestItemsLastHour"] = "unread: " + str(e)
        for source in ("billed", "tagged-billed"):            # each billing feed on its own
            try:
                out["billingEvents-" + source] = len(src._events(source, now - timedelta(hours=1), now))
            except les.ReadFailed as e:
                out["billingEvents-" + source] = "unread: " + str(e)
        keys = []
        for k in r.pages("keys", [("limit", "50")], "keys"):
            keys.append({"alias": k.get("alias"), "mode": k.get("mode"), "preset": k.get("preset"),
                         "permissions": k.get("permissions"), "createdAt": k.get("created_at"),
                         "expiresAt": k.get("expires_at"),
                         "keyIdFp": hashlib.sha256(str(k.get("key_id")).encode()).hexdigest()[:12]})
        out["keys"] = sorted(keys, key=lambda x: str(x["alias"]))
    finally:
        r.end()
    out["pass"] = bool(out.get("account", {}).get("fingerprint")) and out.get("requestsKeyBound") is True
except Exception as exc:
    out["pass"], out["error"] = False, type(exc).__name__ + ": " + str(exc)[:200]
print("R184FAL " + json.dumps(out, sort_keys=True))
sys.exit(0 if out["pass"] else 1)
'@

function Run-Check($jobName, $command, $tag) {
    $j = Az-Json @('containerapp', 'job', 'show', '-g', $Rt, '-n', $jobName, '--query', '{id:id,c:properties.template.containers[0]}')
    $envList = @($j.c.env | ForEach-Object { $e = [ordered]@{ name = $_.name }
                 foreach ($p in @('value', 'secretRef')) { if ($_.PSObject.Properties[$p]) { $e[$p] = $_.PSObject.Properties[$p].Value } }; $e })
    $body = @{ containers = @([ordered]@{ name = $j.c.name; image = $j.c.image; command = $command
                                          resources = [ordered]@{ cpu = 0.5; memory = '1Gi' }; env = $envList }) }
    $bf = [System.IO.Path]::GetTempFileName()
    try { $body | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $bf -Encoding utf8NoBOM
          $ex = Az-Json @('rest', '--method', 'post', '--url', "https://management.azure.com$($j.id)/start?api-version=2024-03-01", '--body', "@$bf") }
    finally { Remove-Item $bf -ErrorAction SilentlyContinue }
    $exName = [string]$ex.name
    Say "$jobName : started $exName"
    $status = $null
    for ($n = 1; $n -le 30; $n++) {
        Start-Sleep -Seconds 10
        $st = Az-Json @('containerapp', 'job', 'execution', 'show', '-g', $Rt, '-n', $jobName, '--job-execution-name', $exName, '--query', 'properties.status') -AllowFail
        if (-not (Failed $st)) { $status = [string]$st; if ($status -in @('Succeeded', 'Failed', 'Stopped', 'Degraded')) { break } }
    }
    $line = $null
    for ($n = 1; $n -le 3 -and -not $line; $n++) {
        $logText = Az-Text @('containerapp', 'job', 'logs', 'show', '-g', $Rt, '-n', $jobName, '--execution', $exName, '--container', $j.c.name, '--tail', '30', '--format', 'text')
        $line = @($logText -split "`n" | Where-Object { $_ -match $tag }) | Select-Object -Last 1
        if (-not $line) { Start-Sleep -Seconds 10 }
    }
    Say "$jobName : status=$status"
    if ($line) { Say "    $($line.Trim())" } else { Say "    (no $tag line found in the logs)" }
    return [ordered]@{ execution = $exName; status = $status; line = $(if ($line) { $line.Trim() }); ok = ($status -eq 'Succeeded') }
}

try {
Say "== P8 gate start (read-only). Log: $Log =="
if ((az account show --query id -o tsv) -ne $SubId) { throw 'wrong subscription' }
$fqdn = Az-Json @('containerapp', 'show', '-g', $Rt, '-n', $WriterApp, '--query', 'properties.configuration.ingress.fqdn')
Say "writer address $fqdn"

# 1. outside
$dnsOk = $false
try { $null = Resolve-DnsName -Name $fqdn -ErrorAction Stop -QuickTimeout; Say "OUTSIDE: the address RESOLVES from this PC" }
catch { $dnsOk = $true; Say "OUTSIDE: the address does not resolve from this PC (expected)" }
$connOk = $false
try { $null = Invoke-WebRequest -Uri "https://$fqdn/healthz" -TimeoutSec 10 -ErrorAction Stop; Say "OUTSIDE: /healthz ANSWERED from this PC" }
catch { $connOk = $true; Say "OUTSIDE: no connection from this PC (expected)" }

# 2. caller matrix
$results = [ordered]@{}
foreach ($k in $Jobs.Keys) { $results["matrix-$k"] = Run-Check $Jobs[$k] @('python', '-c', $matrix, $k) 'R184MATRIX' }

# 3. Fal reads (collector)
$results['fal-read'] = Run-Check $Jobs['collector'] @('python', '-c', $falProbe) 'R184FAL'

$allOk = $dnsOk -and $connOk -and -not (@($results.Values | Where-Object { -not $_.ok }).Count)
$receipt = [ordered]@{ step = 'P8'; utc = $Stamp; writerFqdn = $fqdn; outside = [ordered]@{ resolves = (-not $dnsOk); connects = (-not $connOk) }
                       checks = $results; result = $(if ($allOk) { 'PASS' } else { 'CHECK' }) }
$rp = Join-Path (Get-Location) "r184-p8-receipt-$Stamp.json"
$receipt | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $rp -Encoding utf8NoBOM
$rs = (Get-FileHash -LiteralPath $rp -Algorithm SHA256).Hash.ToLower()
"$rs  $(Split-Path $rp -Leaf)" | Set-Content -LiteralPath "$rp.sha256" -Encoding ascii
Say "receipt $(Split-Path $rp -Leaf) sha256=$rs"
Say "RESULT: $($receipt.result). Tell Claude 'done'."
} catch {
    Say "ERROR: $($_.Exception.Message)"
    Say "RESULT: STOPPED at an error. Tell Claude 'done'."
}
