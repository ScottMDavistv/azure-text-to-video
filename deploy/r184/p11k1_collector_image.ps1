<#
R184 P11k1 - COLLECTOR ONLY: rebuild the worker from 3e17428 and move job-r184-collector to it (it stays on its every-minute
schedule). Why (12-23): fal-billing-read / fal-requests-read hold Scott's PERSONAL keys as older versions (the team keys were
added on top on Dec 19). 3e17428 lets the collector read its keys from separately named secrets (STUDIO_FAL_COLLECTOR_BILLING_
SECRET_NAME / ..._REQUESTS_SECRET_NAME; unset = the historical names). This step changes ONLY the image: no name or version
setting changes, so the collector keeps reading exactly what it reads today. P11k2 (vault window) moves it to the new
team-fal-billing-read / team-fal-requests-read secrets and removes its access to the personal ones. 3e17428 also contains the
P11h/P11i collector code (rate limit, list price). Reviewed by ChatGPT.
Lane, settlement, adopter, writer, API and Studio are not touched. No Fal write, no ledger command, no render, no spend.
No pause (Scott 12-22 lighter flow); -CheckOnly runs phase 1 alone.
PHASE 1 (read-only): subscription; Docker linux/amd64; context + smoke SHA-256; staging tag free; Production registry private;
  job-r184-collector on Schedule '* * * * *' on the P11i worker d72025cf..., real inventory, no render-key version, no read-key
  name settings.
PHASE 2: build -> no-network smoke -> push to staging -> import to Production by digest (bypass only during the import, always
  restored) -> re-read the job -> PATCH the image only -> read back (only the image changed, schedule unchanged) -> one
  check-only execution on the new image (settings, name-setting code, own token role, writer protocol; no key read).
Review (abc6b56) H: identity and every pinned setting verified before and after; PASS needs role Ledger.Collect, writer,
account and inventory evidence.
Receipt r184-p11k1-receipt-<utc>.json (+ .sha256). Rollback: PATCH the collector image back to d72025cf.
Run:  pwsh -ExecutionPolicy Bypass -File .\p11k1_collector_image.ps1   [-CheckOnly]
#>
param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rt = 'rg-textvideo-r4-window'
$Stg = 'acrtextvideo1794671698'; $StgReg = "$Stg.azurecr.io"
$StgId = "/subscriptions/$SubId/resourceGroups/rg-textvideo-dev/providers/Microsoft.ContainerRegistry/registries/$Stg"
$Prod = 'acrv437adb5497afca'; $ProdReg = "$Prod.azurecr.io"
$Commit = '3e1742850430cb2fc83aa85ab71d3a0acd4664e7'; $Tag = 'r184-3e17428'; $Repo = 'v43/1e5950bf27ef/worker'
$WheelSha = '85907a07f5af16dd47d358b2752999180ab855f88df56bf13221e90252dec1d4'
$TarName = 'r184-p11k-context-3e17428.tar'; $TarSha = '1060b1e5a6d9d60d7179317f0571e542bbdc1618efc7f3e3fca4eb408d9131c2'
$SmokeName = 'p11k_image_smoke_3e17428.py'; $SmokeSha = '099b8036c846d05c2be996ae849cb44706372d07bf732c50e57064a1f5c4a7dc'
$Job = 'job-r184-collector'
$WorkerNowImage = "$ProdReg/v43/1e5950bf27ef/worker@sha256:d72025cfccea171cb2f13deb6ee876f10c4d56197caf192c561697ca934292f7"
$NewAccount = 'fal-e4485d481c5bbf538b79d0fa'
# review H (abc6b56): the exact approved collector workload - identity and every ledger/vault setting - is pinned and must be
# unchanged by the image-only update
$CollectorClient = '23e30569-63c4-43d0-8bd7-c5541cace6f1'
$CollectorIdentity = "/subscriptions/$SubId/resourcegroups/$Rt/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-vr-prod-ledger-collector"
$CollectorPins = [ordered]@{
    AZURE_CLIENT_ID = $CollectorClient; STUDIO_FAL_COLLECTOR_CLIENT_ID = $CollectorClient; STUDIO_FAL_VAULT_NAME = 'kv-vr-prod-41fbffdc'
    LEDGER_ACCOUNT_FP = 'fal-e4485d481c5bbf538b79d0fa'
    LEDGER_INVENTORY_DIGEST = 'ad570deb0db39180ca647172766cb52106989b48b8e1373e32c4e07ed676e408'
    STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION = '16ab6167a64645f28a0c0d98bb09bcd7'
    STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_VERSION = 'd5084425260a4511abcbbef84f679d6f'
    LEDGER_WRITER_URL = 'https://ca-vr-prod-ledger-writer.internal.livelystone-efc4330f.eastus.azurecontainerapps.io'
    LEDGER_WRITER_AUDIENCE = 'api://b84822b9-6591-453f-ab57-3732c37f0af0'; LEDGER_ENVIRONMENT = 'prod' }
function IdentityProblem($j) {
    $ids = @($j.identity.userAssignedIdentities.PSObject.Properties.Name)
    if ($ids.Count -ne 1 -or $ids[0].ToLowerInvariant() -ne $CollectorIdentity.ToLowerInvariant() -or [string]$j.identity.userAssignedIdentities.($ids[0]).clientId -ne $CollectorClient) { return 'identity' }
    return $null
}
function PinProblem($envMap) { foreach ($n in $CollectorPins.Keys) { if ((EnvVal $envMap $n) -cne $CollectorPins[$n]) { return "setting $n" } }; return $null }
$NewDigest = 'ad570deb0db39180ca647172766cb52106989b48b8e1373e32c4e07ed676e408'
$ArmApi = '2024-03-01'
$SingleTypes = @('application/vnd.oci.image.manifest.v1+json', 'application/vnd.docker.distribution.manifest.v2+json')
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p11k1-log-$Stamp.txt"
$receipt = [ordered]@{ step = 'p11k1-collector-image'; utc = $Stamp; commit = $Commit; rollback = @() }
$Phase2 = $false
function Say($m) { $line = "[{0:u}] {1}" -f (Get-Date).ToUniversalTime(), $m; Write-Host $line; Add-Content -LiteralPath $Log -Value $line -Encoding utf8 }
function Save-Receipt($result) {
    $receipt.result = $result
    $rp = Join-Path (Get-Location) "r184-p11k1-receipt-$Stamp.json"
    $receipt | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath $rp -Encoding utf8NoBOM
    $rs = (Get-FileHash -LiteralPath $rp -Algorithm SHA256).Hash.ToLower()
    "$rs  $(Split-Path $rp -Leaf)" | Set-Content -LiteralPath "$rp.sha256" -Encoding ascii
    return $rs
}
function Stop-Here($m) { Say "STOP: $m"; try { docker logout $StgReg 2>$null | Out-Null } catch {}
    if ($Phase2) { try { $null = Save-Receipt "STOPPED: $m" } catch {} }; Say "RESULT: STOPPED. Tell Claude 'done'."; exit 2 }
function Az-Json([string[]]$A, [switch]$AllowFail) {
    if ($A[0] -ne 'rest' -and $A -notcontains '--subscription') { $A = @($A + @('--subscription', $SubId)) }
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --output json --only-show-errors 2>$errFile; $code = $LASTEXITCODE
          $err = Get-Content -Raw -Path $errFile -ErrorAction SilentlyContinue }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { if ($AllowFail) { return [pscustomobject]@{ failed = $true; error = "$err" } }
                       throw "az $($A[0..([Math]::Min(3,$A.Count-1))] -join ' ') failed: $err" }
    $t = ($out | Out-String).Trim(); if (-not $t) { return $null }; return ($t | ConvertFrom-Json)
}
function Failed($r) { return ($null -ne $r -and $r.PSObject.Properties.Name -contains 'failed') }
function Rest([string]$Method, [string]$Path, $Body) {
    $a = @('rest', '--method', $Method, '--url', "https://management.azure.com$Path`?api-version=$ArmApi")
    if ($null -eq $Body) { return (Az-Json $a) }
    $bf = [System.IO.Path]::GetTempFileName()
    try { $Body | ConvertTo-Json -Depth 30 | Set-Content -LiteralPath $bf -Encoding utf8NoBOM
          return (Az-Json ($a + @('--body', "@$bf"))) }
    finally { Remove-Item $bf -ErrorAction SilentlyContinue }
}
function Copy-Deep($o) { if ($null -eq $o) { return $null }; return ($o | ConvertTo-Json -Depth 40 | ConvertFrom-Json) }
function Snap($o) { return ($o | ConvertTo-Json -Depth 40 -Compress) }
function EnvMap($list) { $m = [ordered]@{}; foreach ($e in @($list | Where-Object { $_ })) { $m[$e.name] = $e }; return $m }
function EnvVal($map, $n) { if ($map.Contains($n) -and $map[$n].PSObject.Properties['value']) { return [string]$map[$n].value }; return $null }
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
$JobPath = "/subscriptions/$SubId/resourceGroups/$Rt/providers/Microsoft.App/jobs/$Job"
function Running {
    $l = @(Az-Json @('containerapp', 'job', 'execution', 'list', '-g', $Rt, '-n', $Job, '--query', "[?properties.status=='Running'].name"))
    return @($l | Where-Object { $_ }).Count
}

$check = @'
import base64, json, os, sys
out = {"job": "collector"}
try:
    from ledger_identity import LedgerSettings, connect, managed_identity_credential, require_managed_identity_backend
    import ledger_jobs_main, ledger_evidence_source as les
    require_managed_identity_backend(os.environ)
    ledger_jobs_main.validate_collector_settings(os.environ)
    s = LedgerSettings(os.environ)
    out["account"] = os.environ["LEDGER_ACCOUNT_FP"]; out["inventoryDigest"] = os.environ["LEDGER_INVENTORY_DIGEST"]
    out["rateLimitWait"] = les.RATE_LIMIT_WAIT
    out["unitFold"] = les._unit("seconds")
    import studio_vault_credentials as v
    out["readNames"] = [n for n, _ in v._read_secrets({"STUDIO_FAL_COLLECTOR_BILLING_SECRET_NAME": "team-fal-billing-read",
                        "STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_NAME": "team-fal-requests-read"}, v._COLLECTOR)]
    out["readNamesNow"] = [n for n, _ in v._read_secrets(os.environ, v._COLLECTOR)]
    tok = managed_identity_credential(s.client_id, os.environ).get_token(s.audience + "/.default").token
    out["roles"] = json.loads(base64.urlsafe_b64decode(tok.split(".")[1] + "==")).get("roles")
    connect(os.environ)
    out["writer"] = "protocol and inventory ok"
    out["pass"] = True
except Exception as exc:
    out["pass"], out["error"] = False, type(exc).__name__ + ": " + str(exc)[:200]
print("R184P11KCHECK " + json.dumps(out, sort_keys=True))
sys.exit(0 if out["pass"] else 1)
'@

try {
Say "== P11k1 PHASE 1 (read-only). Log: $Log =="
if ((az account show --subscription $SubId --query id -o tsv) -ne $SubId) { Stop-Here 'cannot read the Video Render subscription' }
$eng = docker version --format '{{.Server.Os}}/{{.Server.Arch}}' 2>$null
if ($LASTEXITCODE -ne 0 -or $eng -ne 'linux/amd64') { Stop-Here "Docker Desktop is not running a linux/amd64 engine ($eng)" }
foreach ($f in @(@($TarName, $TarSha), @($SmokeName, $SmokeSha))) {
    $p = Join-Path $PSScriptRoot $f[0]
    if (-not (Test-Path -LiteralPath $p)) { Stop-Here "missing $p" }
    $h = (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLower()
    Say "sha256 $($f[0]) = $h"
    if ($h -ne $f[1]) { Stop-Here "SHA-256 differs for $($f[0])" }
}
$null = az acr repository show -n $Stg --image "${Repo}:$Tag" --subscription $SubId --only-show-errors -o none 2>$null
if ($LASTEXITCODE -eq 0) { Stop-Here "staging already has ${Repo}:$Tag" }
$s0 = RegState
Say "Production registry: public=$($s0.public) bypass=$($s0.bypass) admin=$($s0.admin) anonymous=$($s0.anonymous)"
if (-not (IsPrivate $s0)) { Stop-Here 'Production registry is not private' }
$jobObj = Rest 'get' $JobPath $null
$snap0 = Snap @($jobObj.properties.template, $jobObj.properties.configuration, $jobObj.identity)
$jcs = @($jobObj.properties.template.containers)
$je = EnvMap $jcs[0].env
$cron0 = $(if ($jobObj.properties.configuration.PSObject.Properties['scheduleTriggerConfig'] -and $jobObj.properties.configuration.scheduleTriggerConfig) { [string]$jobObj.properties.configuration.scheduleTriggerConfig.cronExpression } else { '' })
$ok = ($jobObj.properties.configuration.triggerType -eq 'Schedule' -and $cron0 -eq '* * * * *' -and $jcs.Count -eq 1 -and $jcs[0].image -eq $WorkerNowImage `
       -and (EnvVal $je 'LEDGER_ACCOUNT_FP') -ceq $NewAccount -and (EnvVal $je 'LEDGER_INVENTORY_DIGEST') -ceq $NewDigest `
       -and -not $je.Contains('STUDIO_FAL_RENDER_SECRET_VERSION') -and -not $je.Contains('STUDIO_FAL_RENDER_SECRET_NAME') `
       -and -not $je.Contains('STUDIO_FAL_COLLECTOR_BILLING_SECRET_NAME') -and -not $je.Contains('STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_NAME'))
$pinBad = $(if (IdentityProblem $jobObj) { IdentityProblem $jobObj } else { PinProblem $je })
Say "$Job identity and pinned settings (client, vault, account, inventory, read-key versions, writer URL/audience/environment): $(if ($pinBad) { "DIFFER ($pinBad)" } else { 'as approved' })"
if ($pinBad) { Stop-Here "the collector job is not the approved workload ($pinBad)" }
$run = Running
Say "$Job trigger=$($jobObj.properties.configuration.triggerType) cron='$cron0' image=$($jcs[0].image) real inventory, no render key, no read-key names = $ok; running executions=$run"
if (-not $ok) { Stop-Here 'the collector job is not in the expected state (Schedule every minute, P11i worker d72025cf, real inventory, no name settings)' }
if ($run -ne 0) { Say 'a scheduled collector run is in progress (expected every minute; the image change applies to later runs)' }
$receipt.jobBefore = [ordered]@{ image = $jcs[0].image; trigger = $jobObj.properties.configuration.triggerType }
if ($CheckOnly) { Say 'PHASE 1 PASS (check only). Nothing changed.'; exit 0 }
Say 'PHASE 1 PASS. Continuing (no pause, Scott 12-22).'
$Phase2 = $true

# build
$ctx = Join-Path $PSScriptRoot 'build-p11k1-3e17428'
if (Test-Path -LiteralPath $ctx) { Stop-Here "$ctx already exists; move it away first" }
New-Item -ItemType Directory -Path $ctx | Out-Null
tar -xf (Join-Path $PSScriptRoot $TarName) -C $ctx
if ($LASTEXITCODE -ne 0) { Stop-Here 'could not extract the context' }
$bad = 0; $n = 0
foreach ($line in Get-Content -LiteralPath (Join-Path $ctx 'MANIFEST.sha256')) {
    $hh, $f = $line -split '\s+', 2
    $f = $f.TrimStart('*'); if ($f.StartsWith('./')) { $f = $f.Substring(2) }
    $n++
    if ((Get-FileHash -LiteralPath (Join-Path $ctx $f) -Algorithm SHA256).Hash.ToLower() -ne $hh) { $bad++; Say "  manifest mismatch: $f" }
}
$src = (Get-Content -LiteralPath (Join-Path $ctx 'SOURCE_COMMIT') -Raw).Trim()
$wh = (Get-FileHash -LiteralPath (Join-Path $ctx 'v501_wheelhouse.tar') -Algorithm SHA256).Hash.ToLower()
Say "manifest files=$n mismatches=$bad source=$src wheelhouse=$wh"
if ($bad -ne 0 -or $n -eq 0 -or $src -ne $Commit -or $wh -ne $WheelSha) { Stop-Here 'context contents differ' }
$local = 'r184-worker:local-3e17428'
docker build --platform linux/amd64 --pull --provenance=false --sbom=false --build-arg "V501_WHEELHOUSE_SHA256=$WheelSha" `
    -f (Join-Path $ctx 'Dockerfile.worker') -t $local $ctx
if ($LASTEXITCODE -ne 0) { Stop-Here 'docker build failed (nothing pushed)' }
$imgId = (docker image inspect $local --format '{{.Id}}')
$smokeOut = Get-Content -LiteralPath (Join-Path $PSScriptRoot $SmokeName) -Raw | docker run -i --rm --platform linux/amd64 --network none `
    --entrypoint python $local - worker
$code = $LASTEXITCODE
Say "local $local = $imgId; smoke: $(($smokeOut | Out-String).Trim())"
if ($code -ne 0) { Stop-Here 'smoke failed (nothing pushed)' }
az acr login -n $Stg --subscription $SubId --only-show-errors
if ($LASTEXITCODE -ne 0) { Stop-Here 'staging sign-in failed (nothing pushed)' }
$ref = "${StgReg}/${Repo}:$Tag"
if (Remote $ref) { Stop-Here "$ref appeared since the check" }
docker image tag $local $ref
docker image push $ref
if ($LASTEXITCODE -ne 0) { Stop-Here "push failed: $ref" }
$r = Remote $ref
docker logout $StgReg | Out-Null
Say "staging $ref -> $($r.digest) ($($r.media))"
if (-not $r -or $r.digest -ne $imgId -or $SingleTypes -notcontains $r.media) { Stop-Here 'staging digest is not the tested single image manifest' }
$receipt.build = [ordered]@{ localImageId = $imgId; stagingDigest = $r.digest; smoke = ($smokeOut | Out-String).Trim() }
$imported = $false
try {
    Say 'Production registry bypass -> AzureServices (temporary, import only)'
    az acr update -n $Prod -g $Rt --subscription $SubId --allow-trusted-services true --only-show-errors -o none
    if ($LASTEXITCODE -ne 0) { throw 'could not set the bypass' }
    for ($i = 1; $i -le 6 -and -not $imported; $i++) {
        az acr import --name $Prod -g $Rt --subscription $SubId --registry $StgId --source "$Repo@$($r.digest)" --image "${Repo}:$Tag" --only-show-errors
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
$NewImage = "$ProdReg/$Repo@$($r.digest)"
$receipt.newImage = $NewImage

# move the collector job (image only)
$cur = Rest 'get' $JobPath $null
$same = ((Snap @($cur.properties.template, $cur.properties.configuration, $cur.identity)) -ceq $snap0)
$run = Running
Say "re-read before mutation: job unchanged since phase 1 = $same; running executions=$run"
if (-not $same) { Stop-Here 'the collector job changed since phase 1; not updating it' }

$rb = "$Job : PATCH image back to $WorkerNowImage (settings unchanged)"
$receipt.rollback += $rb
$null = Save-Receipt 'IN_PROGRESS'
Say "ROLLBACK: $rb"
$tpl = Copy-Deep $jobObj.properties.template
$tpl.containers[0].image = $NewImage
$null = Rest 'patch' $JobPath @{ properties = @{ template = $tpl } }
$after = $null
for ($i = 1; $i -le 18; $i++) {
    Start-Sleep -Seconds 10
    $after = Rest 'get' $JobPath $null
    if ($after.properties.provisioningState -in @('Succeeded', 'Failed')) { break }
}
$tplA = Copy-Deep $after.properties.template; $tplB = Copy-Deep $jobObj.properties.template
$tplA.containers[0].image = 'x'; $tplB.containers[0].image = 'x'
$onlyImage = ((Snap $tplA) -ceq (Snap $tplB)) -and ((Snap $after.properties.configuration) -ceq (Snap $jobObj.properties.configuration)) `
    -and ((Snap $after.identity) -ceq (Snap $jobObj.identity)) -and -not (IdentityProblem $after) -and -not (PinProblem (EnvMap $after.properties.template.containers[0].env))
Say "$Job provisioning=$($after.properties.provisioningState); image ok=$($after.properties.template.containers[0].image -eq $NewImage); only the image changed=$onlyImage; trigger=$($after.properties.configuration.triggerType)"
if ($after.properties.provisioningState -ne 'Succeeded' -or $after.properties.template.containers[0].image -ne $NewImage -or -not $onlyImage `
    -or $after.properties.configuration.triggerType -ne 'Schedule') { Stop-Here "job read-back differs. Roll back: $rb" }
$receipt.job = [ordered]@{ image = $NewImage; trigger = 'Schedule'; cron = $cron0 }
$null = Save-Receipt 'IN_PROGRESS'

# check-only execution on the new image (no Fal call, no ledger command)
$jc = $after.properties.template.containers[0]
$envList = @($jc.env | Where-Object { $_ } | ForEach-Object { $e = [ordered]@{ name = $_.name }
             foreach ($p in @('value', 'secretRef')) { if ($_.PSObject.Properties[$p]) { $e[$p] = $_.PSObject.Properties[$p].Value } }; $e })
$body = @{ containers = @([ordered]@{ name = $jc.name; image = $NewImage; command = @('python', '-c', $check)
                                      resources = [ordered]@{ cpu = 0.5; memory = '1Gi' }; env = $envList }) }
$bf = [System.IO.Path]::GetTempFileName()
try { $body | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $bf -Encoding utf8NoBOM
      $ex = Az-Json @('rest', '--method', 'post', '--url', "https://management.azure.com$JobPath/start?api-version=$ArmApi", '--body', "@$bf") }
finally { Remove-Item $bf -ErrorAction SilentlyContinue }
$exName = [string]$ex.name; $status = $null
for ($i = 1; $i -le 30; $i++) {
    Start-Sleep -Seconds 10
    $sx = Az-Json @('containerapp', 'job', 'execution', 'show', '-g', $Rt, '-n', $Job, '--job-execution-name', $exName, '--query', 'properties.status') -AllowFail
    if (-not (Failed $sx)) { $status = [string]$sx; if ($status -in @('Succeeded', 'Failed', 'Stopped', 'Degraded')) { break } }
}
$line = $null
for ($i = 1; $i -le 4 -and -not $line; $i++) {
    $lt = (& az containerapp job logs show -g $Rt -n $Job --subscription $SubId --execution $exName --container $jc.name --tail 40 --format text --only-show-errors 2>$null | Out-String)
    $line = @($lt -split "`n" | Where-Object { $_ -match 'R184P11KCHECK' }) | Select-Object -Last 1
    if (-not $line) { Start-Sleep -Seconds 15 }
}
Say "check $exName status=$status"
if ($line) { Say "    $($line.Trim())" }
$pc = $null; if ($line) { try { $pc = ($line.Trim() -replace '^.*?R184P11KCHECK\s+', '') | ConvertFrom-Json } catch { $pc = $null } }
$ok = ($status -eq 'Succeeded' -and $pc -and $pc.PSObject.Properties['pass'] -and $pc.pass -eq $true `
       -and $pc.PSObject.Properties['readNames'] -and (@($pc.readNames) -join ',') -ceq 'team-fal-billing-read,team-fal-requests-read' `
       -and $pc.PSObject.Properties['readNamesNow'] -and (@($pc.readNamesNow) -join ',') -ceq 'fal-billing-read,fal-requests-read' `
       -and $pc.PSObject.Properties['job'] -and $pc.job -ceq 'collector' `
       -and $pc.PSObject.Properties['roles'] -and $pc.roles -is [System.Array] -and $pc.roles.Count -eq 1 -and $pc.roles[0] -ceq 'Ledger.Collect' `
       -and $pc.PSObject.Properties['writer'] -and $pc.writer -ceq 'protocol and inventory ok' `
       -and $pc.PSObject.Properties['account'] -and $pc.account -ceq $NewAccount `
       -and $pc.PSObject.Properties['inventoryDigest'] -and $pc.inventoryDigest -ceq $NewDigest)
$receipt.check = [ordered]@{ execution = $exName; status = $status; line = $(if ($line) { $line.Trim() }); ok = $ok }
$rs = Save-Receipt $(if ($ok) { 'PASS' } else { 'CHECK' })
Say "receipt r184-p11k1-receipt-$Stamp.json sha256=$rs"
Say "RESULT: $(if ($ok) { 'PASS' } else { 'CHECK' }). Tell Claude 'done'."
} catch { Say "ERROR: $($_.Exception.Message)"; if ($Phase2) { try { $null = Save-Receipt "ERROR: $($_.Exception.Message)" } catch {} }; Say "RESULT: STOPPED at an error. Tell Claude 'done'."; exit 2 }
