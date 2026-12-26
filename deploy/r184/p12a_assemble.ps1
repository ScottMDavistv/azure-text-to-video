# R184 P12a RECOVERY ONLY: join and save the final video of ONE finished plan, once.
# Use only if the plan is settled but the download still says it is not ready.
# Starts one run of the adopter job with its own image, identity and settings and the command
# "ledger_adopter_main.py assemble <quote ID>". It cannot render: that job has no render key and no
# send code. The job definition is not changed, and a final video that already exists is never overwritten.
param([Parameter(Mandatory = $true)][string]$QuoteId)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$Sub = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rg = 'rg-textvideo-r4-window'; $Job = 'job-r184-adopter'
$Image = 'acrv437adb5497afca.azurecr.io/v43/1e5950bf27ef/worker@sha256:ca8ed7b55e76583a07a94c0105d5ca7398296d5b4670f78186bc480d58d9b39c'
$Client = '1dcba9f4-416b-4229-be7b-f3831791233f'
$Stamp = [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p12a-assemble-log-$Stamp.txt"
function Say($m) { $l = "[$([DateTime]::UtcNow.ToString('yyyy-MM-dd HH:mm:ss'))Z] $m"; Write-Host $l; Add-Content -LiteralPath $Log -Value $l }
function Stop-Here($m) { Say "RESULT: STOP - $m. Nothing was rendered or spent."; exit 1 }
function Az-Json([string[]]$a) {
    $o = & az @a --subscription $Sub --only-show-errors -o json 2>$null
    if ($LASTEXITCODE -ne 0) { throw "az $($a[0..2] -join ' ') failed" }
    return ($o -join "`n") | ConvertFrom-Json
}
try {
    if ($QuoteId -cnotmatch '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$') { Stop-Here 'the quote ID is not a lower-case ID copied from Studio' }
    $j = Az-Json @('containerapp', 'job', 'show', '-g', $Rg, '-n', $Job)
    $cs = @($j.properties.template.containers); $c = $cs[0]
    $id = @($c.env | Where-Object { $_.name -ceq 'AZURE_CLIENT_ID' })
    if ($cs.Count -ne 1 -or $c.image -cne $Image -or (@($c.command) -join ' ') -cne 'python ledger_adopter_main.py' -or $id.Count -ne 1 -or $id[0].value -cne $Client) {
        Stop-Here 'the adopter job is not the approved workload' }
    $envList = @($c.env | ForEach-Object { $e = [ordered]@{ name = $_.name }
        foreach ($p in 'value', 'secretRef') { if ($_.PSObject.Properties[$p] -and $null -ne $_.$p) { $e[$p] = $_.$p } }; $e })
    $body = @{ containers = @([ordered]@{ name = $c.name; image = $c.image; command = @('python', 'ledger_adopter_main.py', 'assemble', $QuoteId)
                                          resources = [ordered]@{ cpu = $c.resources.cpu; memory = $c.resources.memory }; env = $envList }) }
    $bf = Join-Path (Get-Location) "r184-p12a-assemble-body-$Stamp.json"
    $body | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $bf -Encoding utf8NoBOM
    Say "starting one assemble run for quote $QuoteId"
    $ex = Az-Json @('rest', '--method', 'post', '--url', "https://management.azure.com/subscriptions/$Sub/resourceGroups/$Rg/providers/Microsoft.App/jobs/$Job/start?api-version=2024-03-01", '--body', "@$bf")
    $name = [string]$ex.name
    if ($name -cnotmatch '^job-r184-adopter-[a-z0-9]+$') { Stop-Here 'Azure did not return a run name' }
    $status = ''
    for ($i = 0; $i -lt 60; $i++) {
        Start-Sleep -Seconds 10
        try { $status = [string](Az-Json @('containerapp', 'job', 'execution', 'show', '-g', $Rg, '-n', $Job, '--job-execution-name', $name)).properties.status } catch { $status = '' }
        if ($status -in 'Succeeded', 'Failed', 'Stopped', 'Degraded') { break }
    }
    $r = $null
    for ($i = 0; $i -lt 6 -and -not $r; $i++) {
        $t = & az containerapp job logs show -g $Rg -n $Job --execution $name --container $c.name --tail 100 --format text --subscription $Sub --only-show-errors 2>$null
        foreach ($l in @($t)) { if ($l -match '(\{.*"job": "adopter".*\})\s*$') { try { $r = $Matches[1] | ConvertFrom-Json } catch { $r = $null } } }
        if (-not $r) { Start-Sleep -Seconds 10 }
    }
    Say "$name status=$status report=$(if ($r) { $r | ConvertTo-Json -Compress -Depth 6 } else { 'none' })"
    $f = if ($r -and $r.PSObject.Properties['final']) { $r.final } else { $null }
    if ($status -cne 'Succeeded' -or -not $f -or $r.approval -cne $QuoteId -or $f.sha256 -cnotmatch '^[0-9a-f]{64}$' -or -not $f.blobKey.EndsWith("/$QuoteId/final.mp4")) {
        Stop-Here 'the final video was not confirmed; do not run this again, send Claude this log' }
    Say "RESULT: PASS - the final video is saved ($($f.sizeBytes) bytes, sha256 $($f.sha256)). Nothing was rendered or spent."
} catch { Stop-Here "error: $($_.Exception.Message)" }
