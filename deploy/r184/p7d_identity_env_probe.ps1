<#
R184 P7d - one check-only run of job-r184-adopter that prints the NAMES (never values) of the
identity-related settings the platform puts in the container, and the host of IDENTITY_ENDPOINT /
MSI_ENDPOINT. No token, no Fal, no ledger, no storage. Writes r184-p7d-log-<utc>.txt.
Run:  pwsh -ExecutionPolicy Bypass -File .\p7d_identity_env_probe.ps1
#>
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rt = 'rg-textvideo-r4-window'; $Job = 'job-r184-adopter'
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p7d-log-$Stamp.txt"
function Say($m) { $line = "[{0:u}] {1}" -f (Get-Date).ToUniversalTime(), $m; Write-Host $line; Add-Content -LiteralPath $Log -Value $line -Encoding utf8 }
if ((az account show --query id -o tsv) -ne $SubId) { throw 'wrong subscription' }
$probe = @'
import json, os
from urllib.parse import urlparse
names = sorted(n for n in os.environ if any(t in n for t in ("IDENTITY", "MSI", "IMDS", "AZURE_", "FEDERATED", "CERTIFICATE", "PASSWORD", "USERNAME", "SECRET")))
hosts = {n: (urlparse(os.environ[n]).scheme + "://" + str(urlparse(os.environ[n]).hostname) + ":" + str(urlparse(os.environ[n]).port))
         for n in ("IDENTITY_ENDPOINT", "MSI_ENDPOINT", "IMDS_ENDPOINT") if os.environ.get(n)}
print("R184PROBE " + json.dumps({"names": names, "endpointHosts": hosts}, sort_keys=True))
'@
$j = (az containerapp job show -g $Rt -n $Job --query '{id:id,c:properties.template.containers[0]}' -o json --only-show-errors | Out-String | ConvertFrom-Json)
$envList = @($j.c.env | ForEach-Object { $e = [ordered]@{ name = $_.name }
             foreach ($p in @('value', 'secretRef')) { if ($_.PSObject.Properties[$p]) { $e[$p] = $_.PSObject.Properties[$p].Value } }; $e })
$body = @{ containers = @([ordered]@{ name = $j.c.name; image = $j.c.image; command = @('python', '-c', $probe)
                                      resources = [ordered]@{ cpu = 0.5; memory = '1Gi' }; env = $envList }) }
$bf = [System.IO.Path]::GetTempFileName()
try { $body | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $bf -Encoding utf8NoBOM
      $ex = (az rest --method post --url "https://management.azure.com$($j.id)/start?api-version=2024-03-01" --body "@$bf" -o json --only-show-errors | Out-String | ConvertFrom-Json) }
finally { Remove-Item $bf -ErrorAction SilentlyContinue }
Say "started $($ex.name)"
for ($n = 1; $n -le 30; $n++) {
    Start-Sleep -Seconds 10
    $st = az containerapp job execution show -g $Rt -n $Job --job-execution-name $ex.name --query properties.status -o tsv --only-show-errors 2>$null
    if ($st -in @('Succeeded', 'Failed', 'Stopped', 'Degraded')) { break }
}
Say "status=$st"
$out = az containerapp job logs show -g $Rt -n $Job --execution $ex.name --container $j.c.name --tail 20 --format text --only-show-errors 2>&1 | Out-String
$line = @($out -split "`n" | Where-Object { $_ -match 'R184PROBE' }) | Select-Object -Last 1
if ($line) { Say $line.Trim() } else { Say "no probe line in logs: $(($out -split "`n" | Select-Object -Last 3) -join ' | ')" }
Say "Done. Tell Claude."
