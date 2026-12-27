<#
R184 gap-2 rollout - ONE script (Scott: one pause, auto-log). Draft 2026-12-19.
Source: 9a86342a7be34d2db00ed93a2aaf947e67bd3a19 (ChatGPT APPROVED: settlement job runs payload cleanup).
Only the worker image changes (the API and writer images are untouched).

PHASE 1 - CHECKS (read-only): subscription; Docker linux/amd64; context and smoke-script SHA-256;
staging tag v43/1e5950bf27ef/worker:r184-9a86342 free; Production registry private; the four jobs exist
and are Manual; the settlement job has no payload settings yet. Then it PAUSES:
say "ready" to Claude; after Claude confirms, type APPLY (anything else stops, nothing changed).

PHASE 2 - APPLY (stops at the first failure; the registry bypass is ALWAYS restored):
  A. build the worker (Dockerfile.worker, pinned wheelhouse, single manifest), no-network smoke check;
  B. push to staging under your sign-in, read the digest back;
  C. import into Production by digest (bypass AzureServices only for the import, then None, read back);
  D. move all four jobs to the new worker (lane's deployment digest updated); give job-r184-settlement
     LEDGER_PAYLOAD_STORAGE_ACCOUNT=stvrprod41fbffdc and LEDGER_PAYLOAD_TABLE=LvShotPayloads;
  E. one check-only execution per job (settings, own token and ledger role, writer protocol and
     inventory; the settlement check also confirms its payload settings). No Fal call, no ledger
     command, no storage read or write.
Writes r184-gap2-log-<utc>.txt and r184-gap2-receipt-<utc>.json (+ .sha256).

Run:  pwsh -ExecutionPolicy Bypass -File .\gap2_rollout.ps1
#>
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rt = 'rg-textvideo-r4-window'
$Stg = 'acrtextvideo1794671698'; $StgReg = "$Stg.azurecr.io"
$StgId = "/subscriptions/$SubId/resourceGroups/rg-textvideo-dev/providers/Microsoft.ContainerRegistry/registries/$Stg"
$Prod = 'acrv437adb5497afca'; $ProdReg = "$Prod.azurecr.io"
$Commit = '9a86342a7be34d2db00ed93a2aaf947e67bd3a19'
$Repo = 'v43/1e5950bf27ef/worker'; $Tag = 'r184-9a86342'
$TarName = 'r184-p5-context-9a86342.tar'; $TarSha = '0e267880ef8bac287ae4772e1f11f7a3a165d02fcc021fb1c5fbde38351c964e'
$WheelSha = '85907a07f5af16dd47d358b2752999180ab855f88df56bf13221e90252dec1d4'
$SmokeName = 'p5_image_smoke_9a86342.py'; $SmokeSha = 'a08b636be6c8fcbe7d5208972753781ee8e628a01cfdc7a98ce54f797f9b6d01'
$Jobs = [ordered]@{ collector = 'job-r184-collector'; lane = 'job-r184-lane-long'; settle = 'job-r184-settlement'; adopter = 'job-r184-adopter' }
$PayloadSettings = [ordered]@{ LEDGER_PAYLOAD_STORAGE_ACCOUNT = 'stvrprod41fbffdc'; LEDGER_PAYLOAD_TABLE = 'LvShotPayloads' }

$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-gap2-log-$Stamp.txt"
function Say($m) { $line = "[{0:u}] {1}" -f (Get-Date).ToUniversalTime(), $m; Write-Host $line; Add-Content -LiteralPath $Log -Value $line -Encoding utf8 }
function Stop-Here($m) { Say "STOP: $m"; try { docker logout $StgReg 2>$null | Out-Null } catch {}; Say "RESULT: STOPPED. Tell Claude 'done'."; exit 2 }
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
function Remote($ref) {
    $o = docker buildx imagetools inspect $ref 2>$null
    if ($LASTEXITCODE -ne 0) { return $null }
    $d = ($o | Select-String '^Digest:\s+(\S+)').Matches | Select-Object -First 1
    $m = ($o | Select-String '^MediaType:\s+(\S+)').Matches | Select-Object -First 1
    if (-not $d) { return $null }
    return [ordered]@{ digest = $d.Groups[1].Value; media = $m.Groups[1].Value }
}
function RegState {
    $j = az acr show -n $Prod -g $Rt --subscription $SubId --only-show-errors `
        --query "{public:publicNetworkAccess, bypass:networkRuleBypassOptions, admin:adminUserEnabled, anonymous:anonymousPullEnabled}" -o json
    return (($j -join "`n") | ConvertFrom-Json)
}
function IsPrivate($s) { return ($s -and $s.public -eq 'Disabled' -and $s.bypass -eq 'None' -and $s.admin -eq $false -and $s.anonymous -eq $false) }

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
    elif job == "settle":
        import inspect, ledger_jobs_main
        assert os.environ.get("LEDGER_PAYLOAD_TABLE") == "LvShotPayloads"
        assert os.environ.get("LEDGER_PAYLOAD_STORAGE_ACCOUNT") == "stvrprod41fbffdc"
        assert "payload_table" in inspect.signature(ledger_jobs_main.settlement_main).parameters
        out["payloadCleanup"] = "configured"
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
# ================================================================== PHASE 1
Say "== gap-2 rollout: PHASE 1 checks (read-only). Log: $Log =="
if ((az account show --query id -o tsv) -ne $SubId) { Stop-Here 'wrong subscription' }
$eng = docker version --format '{{.Server.Os}}/{{.Server.Arch}}' 2>$null
if ($LASTEXITCODE -ne 0 -or $eng -ne 'linux/amd64') { Stop-Here "Docker Desktop is not running a linux/amd64 engine ($eng)" }
Say "docker engine $eng"
$tar = Join-Path $PSScriptRoot $TarName; $smoke = Join-Path $PSScriptRoot $SmokeName
foreach ($f in @(@($tar, $TarSha), @($smoke, $SmokeSha))) {
    if (-not (Test-Path -LiteralPath $f[0])) { Stop-Here "missing $($f[0])" }
    $h = (Get-FileHash -LiteralPath $f[0] -Algorithm SHA256).Hash.ToLower()
    Say "sha256 $(Split-Path $f[0] -Leaf) = $h"
    if ($h -ne $f[1]) { Stop-Here "SHA-256 differs for $(Split-Path $f[0] -Leaf)" }
}
$null = az acr repository show -n $Stg --image "${Repo}:$Tag" --subscription $SubId --only-show-errors -o none 2>$null
if ($LASTEXITCODE -eq 0) { Stop-Here "staging already has ${Repo}:$Tag" }
Say "staging ${Repo}:$Tag is free"
$s0 = RegState
Say "Production registry: public=$($s0.public) bypass=$($s0.bypass) admin=$($s0.admin) anonymous=$($s0.anonymous)"
if (-not (IsPrivate $s0)) { Stop-Here 'Production registry is not private' }
foreach ($k in $Jobs.Keys) {
    $j = Az-Json @('containerapp', 'job', 'show', '-g', $Rt, '-n', $Jobs[$k], '--query',
        '{trigger:properties.configuration.triggerType,image:properties.template.containers[0].image,env:properties.template.containers[0].env}')
    if ($j.trigger -ne 'Manual') { Stop-Here "$($Jobs[$k]) is not Manual" }
    $names = @($j.env | ForEach-Object { $_.name })
    if ($names -contains 'STUDIO_FAL_RENDER_SECRET_VERSION') { Stop-Here "$($Jobs[$k]) has a render-key version" }
    Say ("{0,-20} Manual, image {1}, payload settings present: {2}" -f $Jobs[$k], ($j.image -split '@')[1].Substring(0, 19),
         (@($names | Where-Object { $PayloadSettings.Contains($_) }).Count))
}
Say 'PHASE 1 PASS. Nothing has been changed.'
Say 'Send Claude the word "ready". After Claude confirms, type APPLY here. Anything else stops.'
$answer = Read-Host 'Type APPLY to continue'
Add-Content -LiteralPath $Log -Value "operator answered: $answer" -Encoding utf8
if ($answer -cne 'APPLY') { Say 'RESULT: STOPPED BY OPERATOR - nothing was changed.'; exit 0 }

# ================================================================== PHASE 2
Say '== PHASE 2 apply =='
# A. build + smoke
$ctx = Join-Path $PSScriptRoot 'build-9a86342'
if (Test-Path -LiteralPath $ctx) { Stop-Here 'build-9a86342 already exists; move it away first' }
New-Item -ItemType Directory -Path $ctx | Out-Null
tar -xf $tar -C $ctx
if ($LASTEXITCODE -ne 0) { Stop-Here 'could not extract the context' }
$bad = 0; $n = 0
foreach ($line in Get-Content -LiteralPath (Join-Path $ctx 'MANIFEST.sha256')) {
    $h, $f = $line -split '\s+', 2
    $f = $f.TrimStart('*'); if ($f.StartsWith('./')) { $f = $f.Substring(2) }
    $n++
    if ((Get-FileHash -LiteralPath (Join-Path $ctx $f) -Algorithm SHA256).Hash.ToLower() -ne $h) { $bad++; Say "  manifest mismatch: $f" }
}
$src = (Get-Content -LiteralPath (Join-Path $ctx 'SOURCE_COMMIT') -Raw).Trim()
Say "manifest files=$n mismatches=$bad source=$src"
if ($bad -ne 0 -or $src -ne $Commit) { Stop-Here 'context contents differ' }
$local = 'r184-worker:local-9a86342'
docker build --platform linux/amd64 --pull --provenance=false --sbom=false --build-arg "V501_WHEELHOUSE_SHA256=$WheelSha" `
    -f (Join-Path $ctx 'Dockerfile.worker') -t $local $ctx
if ($LASTEXITCODE -ne 0) { Stop-Here 'docker build failed' }
$imgId = (docker image inspect $local --format '{{.Id}}')
$smokeOut = Get-Content -LiteralPath $smoke -Raw | docker run -i --rm --platform linux/amd64 --network none -e LEDGER_WRITER_AUTOSTART=0 --entrypoint python $local - worker
$smokeCode = $LASTEXITCODE
Say "smoke: $(($smokeOut | Out-String).Trim())"
if ($smokeCode -ne 0) { Stop-Here 'smoke failed (nothing pushed)' }

# B. push to staging
az acr login -n $Stg --subscription $SubId --only-show-errors
if ($LASTEXITCODE -ne 0) { Stop-Here 'staging sign-in failed' }
$ref = "${StgReg}/${Repo}:$Tag"
if (Remote $ref) { Stop-Here "$ref appeared since the check" }
docker image tag $local $ref
docker image push $ref
if ($LASTEXITCODE -ne 0) { Stop-Here "push failed: $ref" }
$r = Remote $ref
docker logout $StgReg | Out-Null
Say "staging $ref -> $($r.digest) ($($r.media)); local image id $imgId"
if (-not $r -or $r.digest -ne $imgId -or ($r.media -ne 'application/vnd.oci.image.manifest.v1+json' -and $r.media -ne 'application/vnd.docker.distribution.manifest.v2+json')) {
    Stop-Here 'staging digest is not the tested single image manifest' }
$digest = $r.digest

# C. import into Production
$imported = $false
try {
    Say 'Production registry bypass -> AzureServices (temporary)'
    az acr update -n $Prod -g $Rt --subscription $SubId --allow-trusted-services true --only-show-errors -o none
    if ($LASTEXITCODE -ne 0) { throw 'could not set the bypass' }
    for ($i = 1; $i -le 6 -and -not $imported; $i++) {
        az acr import --name $Prod -g $Rt --subscription $SubId --registry $StgId --source "$Repo@$digest" --image "${Repo}:$Tag" --only-show-errors
        if ($LASTEXITCODE -eq 0) { $imported = $true; Say "import accepted (attempt $i)" } else { Start-Sleep -Seconds 30 }
    }
} finally {
    az acr update -n $Prod -g $Rt --subscription $SubId --allow-trusted-services false --only-show-errors -o none
    Say "bypass -> None (restore exit $LASTEXITCODE)"
}
Start-Sleep -Seconds 10
$s1 = RegState
Say "Production registry after: public=$($s1.public) bypass=$($s1.bypass) admin=$($s1.admin) anonymous=$($s1.anonymous)"
if (-not (IsPrivate $s1)) { Say 'RESULT: CHECK - REGISTRY NOT BACK TO PRIVATE. Tell Claude now.'; exit 1 }
if (-not $imported) { Stop-Here 'import did not succeed (registry is private again)' }
$Image = "$ProdReg/$Repo@$digest"

# D. jobs
foreach ($k in $Jobs.Keys) {
    $a = @('containerapp', 'job', 'update', '-g', $Rt, '-n', $Jobs[$k], '--image', $Image, '--query', 'id')
    if ($k -eq 'lane') { $a += @('--set-env-vars', "LEDGER_DEPLOYMENT_IMAGE_DIGEST=$digest") }
    if ($k -eq 'settle') { $a += @('--set-env-vars') + @($PayloadSettings.Keys | ForEach-Object { "$_=$($PayloadSettings[$_])" }) }
    Az-Json $a | Out-Null
    Say "updated $($Jobs[$k])"
}
$jobsOk = $true; $jobInfo = [ordered]@{}
foreach ($k in $Jobs.Keys) {
    $j = Az-Json @('containerapp', 'job', 'show', '-g', $Rt, '-n', $Jobs[$k], '--query',
        '{id:id,trigger:properties.configuration.triggerType,retry:properties.configuration.replicaRetryLimit,container:properties.template.containers[0]}')
    $envItems = @($j.container.env | Where-Object { $_ })
    $val = { param($n) $e = @($envItems | Where-Object { $_.name -eq $n }); if ($e.Count -eq 1 -and $e[0].PSObject.Properties['value']) { [string]$e[0].value } }
    $ok = ($j.trigger -eq 'Manual' -and $j.retry -eq 0 -and $j.container.image -eq $Image -and -not (& $val 'STUDIO_FAL_RENDER_SECRET_VERSION'))
    if ($k -eq 'lane' -and (& $val 'LEDGER_DEPLOYMENT_IMAGE_DIGEST') -ne $digest) { $ok = $false }
    if ($k -eq 'settle') { foreach ($p in $PayloadSettings.Keys) { if ((& $val $p) -ne $PayloadSettings[$p]) { $ok = $false } } }
    Say ("readback {0,-20} ok={1}" -f $Jobs[$k], $ok)
    if (-not $ok) { $jobsOk = $false }
    $jobInfo[$k] = $j
}
if (-not $jobsOk) { Stop-Here 'a job read-back differs' }

# E. check-only executions
$checks = [ordered]@{}; $allOk = $true
foreach ($k in $Jobs.Keys) {
    $j = $jobInfo[$k]
    $envList = @($j.container.env | ForEach-Object { $e = [ordered]@{ name = $_.name }
                 foreach ($p in @('value', 'secretRef')) { if ($_.PSObject.Properties[$p]) { $e[$p] = $_.PSObject.Properties[$p].Value } }; $e })
    $body = @{ containers = @([ordered]@{ name = $j.container.name; image = $Image; command = @('python', '-c', $check, $k)
                                          resources = [ordered]@{ cpu = 0.5; memory = '1Gi' }; env = $envList }) }
    $bf = [System.IO.Path]::GetTempFileName()
    try { $body | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $bf -Encoding utf8NoBOM
          $ex = Az-Json @('rest', '--method', 'post', '--url', "https://management.azure.com$($j.id)/start?api-version=2024-03-01", '--body', "@$bf") }
    finally { Remove-Item $bf -ErrorAction SilentlyContinue }
    $exName = [string]$ex.name; $status = $null
    for ($i = 1; $i -le 30; $i++) {
        Start-Sleep -Seconds 10
        $st = Az-Json @('containerapp', 'job', 'execution', 'show', '-g', $Rt, '-n', $Jobs[$k], '--job-execution-name', $exName, '--query', 'properties.status') -AllowFail
        if (-not (Failed $st)) { $status = [string]$st; if ($status -in @('Succeeded', 'Failed', 'Stopped', 'Degraded')) { break } }
    }
    $line = $null
    for ($i = 1; $i -le 3 -and -not $line; $i++) {
        $logText = Az-Text @('containerapp', 'job', 'logs', 'show', '-g', $Rt, '-n', $Jobs[$k], '--execution', $exName, '--container', $j.container.name, '--tail', '30', '--format', 'text')
        $line = @($logText -split "`n" | Where-Object { $_ -match 'R184CHECK' }) | Select-Object -Last 1
        if (-not $line) { Start-Sleep -Seconds 10 }
    }
    Say "check $($Jobs[$k]) $exName status=$status"
    if ($line) { Say "    $($line.Trim())" }
    $ok = ($status -eq 'Succeeded'); if (-not $ok) { $allOk = $false }
    $checks[$Jobs[$k]] = [ordered]@{ execution = $exName; status = $status; line = $(if ($line) { $line.Trim() }); ok = $ok }
}

$result = $(if ($allOk) { 'PASS' } else { 'CHECK' })
$rc = [ordered]@{ step = 'gap2-rollout'; utc = $Stamp; commit = $Commit; contextSha256 = $TarSha; smokeSha256 = $SmokeSha
                  localImageId = $imgId; stagingDigest = $digest; productionImage = $Image; registryAfter = $s1
                  settlementPayloadSettings = $PayloadSettings; checks = $checks; result = $result }
$rp = Join-Path (Get-Location) "r184-gap2-receipt-$Stamp.json"
$rc | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $rp -Encoding utf8NoBOM
$rs = (Get-FileHash -LiteralPath $rp -Algorithm SHA256).Hash.ToLower()
"$rs  $(Split-Path $rp -Leaf)" | Set-Content -LiteralPath "$rp.sha256" -Encoding ascii
Say "receipt $(Split-Path $rp -Leaf) sha256=$rs"
Say "RESULT: $result. Tell Claude 'done'."
} catch {
    Say "ERROR: $($_.Exception.Message)"
    Say "RESULT: STOPPED at an error. Tell Claude 'done'."
    exit 2
}
