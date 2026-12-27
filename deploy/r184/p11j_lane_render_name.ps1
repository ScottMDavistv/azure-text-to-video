<#
R184 P11j - LANE ONLY: rebuild the worker from 82bb700 and move job-r184-lane-long to it (image + its own
LEDGER_DEPLOYMENT_IMAGE_DIGEST). Why: "fal-render" in the production vault holds Scott's personal key (P11d phase 1, 12-22), so the
pilot team's render key goes into a new secret "team-fal-render". 82bb700 makes the render secret name a validated setting
(STUDIO_FAL_RENDER_SECRET_NAME; without it the historical "fal-render"). This script does NOT set that name or any key version:
P11d does that after the key is stored. Nothing here reads a key, calls Fal, renders or spends. The lane stays Manual.
No pause (low-risk, image only; Scott 12-22 lighter flow); -CheckOnly runs phase 1 alone.
PHASE 1 (read-only): subscription; Docker linux/amd64; context + smoke SHA-256; staging tag free; Production registry private;
  job-r184-lane-long exactly the approved workload on worker ca8ed7b5... (Manual, command, identity, ledger settings, writer
  origin) with no render-key name or version and no execution in flight.
PHASE 2: build -> no-network smoke -> push to staging -> import to Production by digest (bypass only during the import, always
  restored) -> re-read the lane -> PATCH image + LEDGER_DEPLOYMENT_IMAGE_DIGEST only -> read back (only those two changed, still
  Manual) -> one check-only execution on the new image (settings, own token role, writer protocol; no key read).
Receipt r184-p11j-receipt-<utc>.json (+ .sha256). Rollback: PATCH the lane back to ca8ed7b5... with its old digest setting.
Run:  pwsh -ExecutionPolicy Bypass -File .\p11j_lane_render_name.ps1   [-CheckOnly]
#>
param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rt = 'rg-textvideo-r4-window'
$Stg = 'acrtextvideo1794671698'; $StgReg = "$Stg.azurecr.io"
$StgId = "/subscriptions/$SubId/resourceGroups/rg-textvideo-dev/providers/Microsoft.ContainerRegistry/registries/$Stg"
$Prod = 'acrv437adb5497afca'; $ProdReg = "$Prod.azurecr.io"
$Commit = '82bb70058f49322ce90983fcca5a654af66825bc'; $Tag = 'r184-82bb700'; $Repo = 'v43/1e5950bf27ef/worker'
$WheelSha = '85907a07f5af16dd47d358b2752999180ab855f88df56bf13221e90252dec1d4'
$TarName = 'r184-p11j-context-82bb700.tar'; $TarSha = 'deb1ab9f3f331fcbd2f81a0463227747b1aff03a58db0d1165e6abf60e78c563'
$SmokeName = 'p11j_image_smoke_82bb700.py'; $SmokeSha = '5c58ee9f718c613cfaf109d76d0afaafa9458d4a6d6fe31075c98afeb805ceb9'
$Job = 'job-r184-lane-long'
$WorkerNowImage = "$ProdReg/v43/1e5950bf27ef/worker@sha256:ca8ed7b55e76583a07a94c0105d5ca7398296d5b4670f78186bc480d58d9b39c"
$LaneClient = 'ce476182-84be-499c-a3a5-2666fd02a3f6'
$LaneIdentity = "/subscriptions/$SubId/resourcegroups/$Rt/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-vr-prod-lane-long"
$LanePins = [ordered]@{
    AZURE_CLIENT_ID = $LaneClient; STUDIO_FAL_RENDER_CLIENT_ID = $LaneClient; STUDIO_FAL_VAULT_NAME = 'kv-vr-prod-41fbffdc'
    LEDGER_LANE = 'long-video'; LEDGER_ACCOUNT_FP = 'fal-e4485d481c5bbf538b79d0fa'
    LEDGER_INVENTORY_DIGEST = 'ad570deb0db39180ca647172766cb52106989b48b8e1373e32c4e07ed676e408'
    LEDGER_WRITER_URL = 'https://ca-vr-prod-ledger-writer.internal.livelystone-efc4330f.eastus.azurecontainerapps.io'
    LEDGER_WRITER_AUDIENCE = 'api://b84822b9-6591-453f-ab57-3732c37f0af0'; LEDGER_ENVIRONMENT = 'prod'
    LEDGER_DEPLOYMENT_IMAGE_DIGEST = 'sha256:ca8ed7b55e76583a07a94c0105d5ca7398296d5b4670f78186bc480d58d9b39c' }
$NewAccount = 'fal-e4485d481c5bbf538b79d0fa'
$NewDigest = 'ad570deb0db39180ca647172766cb52106989b48b8e1373e32c4e07ed676e408'
$ArmApi = '2024-03-01'
$SingleTypes = @('application/vnd.oci.image.manifest.v1+json', 'application/vnd.docker.distribution.manifest.v2+json')
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p11j-log-$Stamp.txt"
$receipt = [ordered]@{ step = 'p11j-lane-render-name'; utc = $Stamp; commit = $Commit; rollback = @() }
$Phase2 = $false
function Say($m) { $line = "[{0:u}] {1}" -f (Get-Date).ToUniversalTime(), $m; Write-Host $line; Add-Content -LiteralPath $Log -Value $line -Encoding utf8 }
function Save-Receipt($result) {
    $receipt.result = $result
    $rp = Join-Path (Get-Location) "r184-p11j-receipt-$Stamp.json"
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
    $l = @(Az-Json @('containerapp', 'job', 'execution', 'list', '-g', $Rt, '-n', $Job, '--query', "[?!contains(['Succeeded','Failed','Stopped','Degraded'], properties.status)].name"))
    return @($l | Where-Object { $_ }).Count
}

$check = @'
import base64, json, os, sys
out = {"job": "lane"}
try:
    from ledger_identity import LedgerSettings, connect, managed_identity_credential, require_managed_identity_backend
    import ledger_worker_main, studio_vault_credentials as v
    require_managed_identity_backend(os.environ)
    assert os.environ["LEDGER_LANE"] == "long-video"
    assert not os.environ.get("STUDIO_FAL_RENDER_SECRET_VERSION") and not os.environ.get("STUDIO_FAL_RENDER_SECRET_NAME")
    out["renderNameSetting"] = v._render_secrets({"STUDIO_FAL_RENDER_SECRET_NAME": "team-fal-render"})[0][0]
    out["deploymentDigest"] = os.environ["LEDGER_DEPLOYMENT_IMAGE_DIGEST"]
    s = LedgerSettings(os.environ)
    tok = managed_identity_credential(s.client_id, os.environ).get_token(s.audience + "/.default").token
    out["roles"] = json.loads(base64.urlsafe_b64decode(tok.split(".")[1] + "==")).get("roles")
    connect(os.environ)
    out["writer"] = "protocol and inventory ok"
    out["pass"] = True
except Exception as exc:
    out["pass"], out["error"] = False, type(exc).__name__ + ": " + str(exc)[:200]
print("R184P11JCHECK " + json.dumps(out, sort_keys=True))
sys.exit(0 if out["pass"] else 1)
'@

try {
Say "== P11j PHASE 1 (read-only). Log: $Log =="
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
$snap0 = Snap @($jobObj.properties.template, $jobObj.properties.configuration)
$jcs = @($jobObj.properties.template.containers)
$je = EnvMap $jcs[0].env
$ids0 = @($jobObj.identity.userAssignedIdentities.PSObject.Properties.Name)
$ok = ($jobObj.properties.configuration.triggerType -eq 'Manual' -and $jcs.Count -eq 1 -and $jcs[0].image -ceq $WorkerNowImage `
       -and (@($jcs[0].command) -join ' ') -ceq 'python ledger_worker_main.py' -and $ids0.Count -eq 1 -and $ids0[0].ToLowerInvariant() -eq $LaneIdentity.ToLowerInvariant() `
       -and -not $je.Contains('STUDIO_FAL_RENDER_SECRET_VERSION') -and -not $je.Contains('STUDIO_FAL_RENDER_SECRET_NAME'))
foreach ($n in $LanePins.Keys) { if ((EnvVal $je $n) -cne $LanePins[$n]) { $ok = $false; Say "lane setting $n differs" } }
$run = Running
Say "$Job trigger=$($jobObj.properties.configuration.triggerType) image=$($jcs[0].image) real inventory, no render key = $ok; running executions=$run"
if (-not $ok) { Stop-Here 'the lane job is not the approved workload (Manual, worker ca8ed7b5, command, identity, ledger settings, no render key)' }
if ($run -ne 0) { Stop-Here 'a lane execution is in flight' }
$receipt.jobBefore = [ordered]@{ image = $jcs[0].image; trigger = $jobObj.properties.configuration.triggerType }
if ($CheckOnly) { Say 'PHASE 1 PASS (check only). Nothing changed.'; exit 0 }
Say 'PHASE 1 PASS. Continuing (no pause, Scott 12-22).'
$Phase2 = $true

# build
$ctx = Join-Path $PSScriptRoot 'build-p11j-82bb700'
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
$local = 'r184-worker:local-82bb700'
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

# move the lane job (image + its deployment digest setting only)
$cur = Rest 'get' $JobPath $null
$same = ((Snap @($cur.properties.template, $cur.properties.configuration)) -ceq $snap0)
$run = Running
Say "re-read before mutation: job unchanged since phase 1 = $same; running executions=$run"
if (-not $same) { Stop-Here 'the lane job changed since phase 1; not updating it' }
if ($run -ne 0) { Stop-Here 'a lane execution is in flight; not updating it' }

$rb = "$Job : PATCH image back to $WorkerNowImage and LEDGER_DEPLOYMENT_IMAGE_DIGEST back to sha256:ca8ed7b5... (other settings unchanged)"
$receipt.rollback += $rb
$null = Save-Receipt 'IN_PROGRESS'
Say "ROLLBACK: $rb"
$tpl = Copy-Deep $jobObj.properties.template
$tpl.containers[0].image = $NewImage
$laneDigest = ($NewImage -split '@')[1]
$dEnv = @($tpl.containers[0].env | Where-Object { $_.name -eq 'LEDGER_DEPLOYMENT_IMAGE_DIGEST' })
if ($dEnv.Count -ne 1) { Stop-Here 'lane deployment digest setting missing' }
$dEnv[0].value = $laneDigest
$null = Rest 'patch' $JobPath @{ properties = @{ template = $tpl } }
$after = $null
for ($i = 1; $i -le 18; $i++) {
    Start-Sleep -Seconds 10
    $after = Rest 'get' $JobPath $null
    if ($after.properties.provisioningState -in @('Succeeded', 'Failed')) { break }
}
$tplA = Copy-Deep $after.properties.template; $tplB = Copy-Deep $jobObj.properties.template
$tplA.containers[0].image = 'x'; $tplB.containers[0].image = 'x'
foreach ($t in @($tplA, $tplB)) { foreach ($e in @($t.containers[0].env | Where-Object { $_.name -eq 'LEDGER_DEPLOYMENT_IMAGE_DIGEST' })) { $e.value = 'x' } }
$digestOk = ((EnvVal (EnvMap $after.properties.template.containers[0].env) 'LEDGER_DEPLOYMENT_IMAGE_DIGEST') -ceq $laneDigest)
$onlyImage = ((Snap $tplA) -ceq (Snap $tplB)) -and ((Snap $after.properties.configuration) -ceq (Snap $jobObj.properties.configuration)) -and ((Snap $after.identity) -ceq (Snap $jobObj.identity))   # review: identity too
Say "$Job provisioning=$($after.properties.provisioningState); image ok=$($after.properties.template.containers[0].image -eq $NewImage); only the image and digest setting changed=$onlyImage; digest ok=$digestOk; trigger=$($after.properties.configuration.triggerType)"
if ($after.properties.provisioningState -ne 'Succeeded' -or $after.properties.template.containers[0].image -ne $NewImage -or -not $onlyImage `
    -or -not $digestOk -or $after.properties.configuration.triggerType -ne 'Manual') { Stop-Here "job read-back differs. Roll back: $rb" }
$receipt.job = [ordered]@{ image = $NewImage; deploymentDigest = $laneDigest; trigger = 'Manual' }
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
    $line = @($lt -split "`n" | Where-Object { $_ -match 'R184P11JCHECK' }) | Select-Object -Last 1
    if (-not $line) { Start-Sleep -Seconds 15 }
}
Say "check $exName status=$status"
if ($line) { Say "    $($line.Trim())" }
$pc = $null; if ($line) { try { $pc = ($line.Trim() -replace '^.*?R184P11JCHECK\s+', '') | ConvertFrom-Json } catch { $pc = $null } }
function Prop($o, $n) { if ($o -and $o.PSObject.Properties[$n]) { return $o.$n }; return $null }
# review H: every expected value is required, not just printed
$ok = ($status -eq 'Succeeded' -and $pc -and (Prop $pc 'pass') -is [bool] -and (Prop $pc 'pass') -eq $true `
       -and (Prop $pc 'job') -ceq 'lane' -and (Prop $pc 'renderNameSetting') -ceq 'team-fal-render' `
       -and (Prop $pc 'deploymentDigest') -ceq $laneDigest -and (@(Prop $pc 'roles') -join ',') -ceq 'Ledger.DispatchLong' `
       -and (Prop $pc 'writer') -ceq 'protocol and inventory ok')
$receipt.check = [ordered]@{ execution = $exName; status = $status; line = $(if ($line) { $line.Trim() }); ok = $ok }
$rs = Save-Receipt $(if ($ok) { 'PASS' } else { 'CHECK' })
Say "receipt r184-p11j-receipt-$Stamp.json sha256=$rs"
Say "RESULT: $(if ($ok) { 'PASS' } else { 'CHECK' }). Tell Claude 'done'."
} catch { Say "ERROR: $($_.Exception.Message)"; if ($Phase2) { try { $null = Save-Receipt "ERROR: $($_.Exception.Message)" } catch {} }; Say "RESULT: STOPPED at an error. Tell Claude 'done'."; exit 2 }
