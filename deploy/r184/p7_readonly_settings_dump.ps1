<#
R184 P7 helper - READ-ONLY. Lists the plain settings of the live API (latest and active revisions) and the
three 5.2.2 long-video jobs, so Claude can find the quote table and the quote-policy limits.
Secret references are listed by NAME only (their values are never read). Writes r184-p7-settings-<utc>.json.
Run:  pwsh -ExecutionPolicy Bypass -File .\p7_readonly_settings_dump.ps1
#>
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rt = 'rg-textvideo-r4-window'
function Az-Json([string[]]$A) {
    $out = & az @A --output json --only-show-errors
    if ($LASTEXITCODE -ne 0) { throw "az $($A[0..2] -join ' ') failed" }
    $t = ($out | Out-String).Trim(); if (-not $t) { return $null }; return ($t | ConvertFrom-Json)
}
function Plain($envList) {
    $o = [ordered]@{}
    foreach ($e in @($envList)) {
        if (-not $e) { continue }
        $v = $e.PSObject.Properties['value']; $s = $e.PSObject.Properties['secretRef']
        $o[$e.name] = if ($null -ne $v) { [string]$v.Value } elseif ($null -ne $s) { "<secretRef:$($s.Value)>" } else { '<none>' }
    }
    return $o
}
if ((az account show --query id -o tsv) -ne $SubId) { throw 'wrong subscription' }
$r = [ordered]@{ kind = 'r184-p7-settings-dump'; utc = (Get-Date).ToUniversalTime().ToString('o') }
$api = Az-Json @('containerapp', 'show', '-g', $Rt, '-n', 'ca-textvideo-api-v44-pilot', '--query', '{latest:properties.latestRevisionName,traffic:properties.configuration.ingress.traffic,env:properties.template.containers[0].env}')
$r.apiLatest = [ordered]@{ revision = $api.latest; traffic = $api.traffic; env = (Plain $api.env) }
$revs = @(Az-Json @('containerapp', 'revision', 'list', '-g', $Rt, '-n', 'ca-textvideo-api-v44-pilot', '--query', "[?properties.active].{name:name,weight:properties.trafficWeight,env:properties.template.containers[0].env}"))
$r.apiActiveRevisions = [ordered]@{}
foreach ($x in $revs) { if ($x) { $r.apiActiveRevisions[$x.name] = [ordered]@{ weight = $x.weight; env = (Plain $x.env) } } }
$r.jobs = [ordered]@{}
foreach ($j in @('job-v501-prod-render', 'job-v501-prod-settlement', 'job-v501-prod-assembly')) {
    $x = Az-Json @('containerapp', 'job', 'show', '-g', $Rt, '-n', $j, '--query', 'properties.template.containers[0].env')
    $r.jobs[$j] = Plain $x
}
$p = Join-Path (Get-Location) ("r184-p7-settings-" + (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ') + '.json')
$r | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $p -Encoding utf8NoBOM
Write-Host "Wrote $p (read-only; nothing changed). Tell Claude it's done."
