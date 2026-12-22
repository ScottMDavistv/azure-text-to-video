<#
R184 P11s - READ-ONLY helper: gathers the inputs Claude needs to prepare the Ledger setup steps 1 (cutover inventory
digest) and 2 (pilot scope), exactly as the collector itself will see them:
  - the team fingerprint and the Fal balance in nano-USD, parsed by the collector's own code (fundedNano must equal it);
  - the team's key list as the collector records it at the baseline (key-ID fingerprints, mode, permissions);
  - the key-list digest (same formula as the activation attestation);
  - the public egress IP the Container Apps jobs use (for approvedRender.egressIps and the render key's allowlist).
One execution of job-r184-collector with a command override, using the job's own identity and its pinned READ keys.
Nothing is written anywhere: no ledger command, no state-table write, no Fal write, no key value printed.
No pause (Scott 12-22: lighter flow for read-only/low-risk steps).

Run:  pwsh -ExecutionPolicy Bypass -File .\p11s_scope_inputs.ps1
#>
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rt = 'rg-textvideo-r4-window'
$Job = 'job-r184-collector'; $ArmApi = '2024-03-01'
$NewAccount = 'fal-e4485d481c5bbf538b79d0fa'
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p11s-log-$Stamp.txt"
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
import json, os, urllib.request
out = {"job": "scope-inputs"}
try:
    from ledger_evidence_source import production_source, key_policy_attestation
    src = production_source(os.environ)
    src.reader.begin()
    try:
        doc = src.reader.get("account/billing", [("expand", "credits")])
        team, bal, cur = src._balance(doc)
        out.update(teamFp=team, balanceNano=(str(bal) if bal is not None else None), currency=cur)
        row = src._keys_row({"freezeId": "scope-inputs"}, 0, 0, None)
        out["keysReadStatus"] = row["readStatus"]
        out["keys"] = json.loads(row["keys"])
        out["keyListDigest"] = key_policy_attestation(src.reader, account=src.account, key_id_fp="0" * 64)["key_list_digest"]
    finally:
        src.reader.end()
except Exception as exc:
    out["error"] = type(exc).__name__ + ": " + str(exc)[:160]
ips = []
for url in ("https://api.ipify.org", "https://ifconfig.me/ip"):
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            ips.append(r.read(64).decode().strip())
    except Exception as exc:
        ips.append("unavailable: " + type(exc).__name__)
out["egress"] = ips
print("R184P11SCOPE " + json.dumps(out, sort_keys=True))
'@
try {
Say "== P11s scope inputs (read-only). Log: $Log =="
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
    $line = @($lt -split "`n" | Where-Object { $_ -match 'R184P11SCOPE' }) | Select-Object -Last 1
    if (-not $line) { Start-Sleep -Seconds 15 }
}
Say "execution $name status=$status"
Say "$(if ($line) { $line.Trim() } else { '(no output line found)' })"
Say "RESULT: $(if ($line -and $status -eq 'Succeeded') { 'DONE' } else { 'CHECK' }). Tell Claude 'done'."
} catch { Say "ERROR: $($_.Exception.Message)"; Say "RESULT: STOPPED. Tell Claude 'done'."; exit 2 }
