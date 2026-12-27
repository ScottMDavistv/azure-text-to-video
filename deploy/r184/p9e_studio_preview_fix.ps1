<#
R184 P9e - Studio image swap only: gateway accepts the writer's sorted preview objects (exact set); adds account_missing + wording; Studio shows plain ledger
reasons (e.g. "price_unavailable"). Source 01c06a9 (gateway + Studio). API unchanged.
One APPLY pause. Phase 1 read-only: context hash, staging tag free, registry private, Studio on the P9 image in
owner-synthetic with R184 flags, API traffic. Phase 2: build -> page check -> push staging -> import by digest
(bypass window, restored) -> Studio image swap (same settings) -> Healthy -> settings unchanged -> served page
hash -> unsigned quote POST 401. No render, no Fal, no job start, no StudioLiveJobs write.
Run:  pwsh -ExecutionPolicy Bypass -File .\p9e_studio_preview_fix.ps1
#>
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rt = 'rg-textvideo-r4-window'
$Stg = 'acrtextvideo1794671698'; $StgReg = "$Stg.azurecr.io"
$StgId = "/subscriptions/$SubId/resourceGroups/rg-textvideo-dev/providers/Microsoft.ContainerRegistry/registries/$Stg"
$Prod = 'acrv437adb5497afca'; $ProdReg = "$Prod.azurecr.io"
$ApiApp = 'ca-textvideo-api-v44-pilot'; $ApiRev = 'ca-textvideo-api-v44-pilot--r184-300bdc7-src'
$StudioApp = 'ca-textvideo-studio-v44-pilot'
$StudioRepo = 'v43/bc54864a6f2a/studio'; $StudioTag = 'r184-01c06a9'
$OldStudioImage = "$ProdReg/$StudioRepo@sha256:a706c60da422786e90a55aafe0f556ad5380c68a179b072ba64ab3b9389d2831"
$TarName = 'r184-studio-01c06a9.tar'; $TarSha = 'a3134ea111a8848434b70b9b8aaf904604332434574b811b235183385edc2486'
$PageSha = 'cb6cbc12947cd051df14e9eafac615730552ed0e8e166502da5b78d3d489c40c'
$StudioUrl = 'https://ca-textvideo-studio-v44-pilot.livelystone-efc4330f.eastus.azurecontainerapps.io'
$Project = '2f5544c3-264e-42d4-8efc-89dd73a22f16'
$ArmApi = '2024-03-01'
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p9e-log-$Stamp.txt"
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
function Rest([string]$Method, [string]$Path, $Body) {
    $a = @('rest', '--method', $Method, '--url', "https://management.azure.com$Path`?api-version=$ArmApi")
    if ($null -eq $Body) { return (Az-Json $a) }
    $bf = [System.IO.Path]::GetTempFileName()
    try { $Body | ConvertTo-Json -Depth 30 | Set-Content -LiteralPath $bf -Encoding utf8NoBOM
          return (Az-Json ($a + @('--body', "@$bf"))) }
    finally { Remove-Item $bf -ErrorAction SilentlyContinue }
}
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
function EnvMap($list) { $m = [ordered]@{}; foreach ($e in @($list | Where-Object { $_ })) { $m[$e.name] = $e }; return $m }
function EnvVal($map, $n) { if ($map.Contains($n) -and $map[$n].PSObject.Properties['value']) { return [string]$map[$n].value }; return $null }
function Wait-Revision($app, $rev) {
    $st = $null
    for ($i = 1; $i -le 36; $i++) {
        Start-Sleep -Seconds 10
        $st = Az-Json @('containerapp', 'revision', 'show', '-g', $Rt, '-n', $app, '--revision', $rev, '--query',
            '{health:properties.healthState,running:properties.runningState,provisioning:properties.provisioningState,fqdn:properties.fqdn}') -AllowFail
        if (Failed $st) { continue }
        if ($st.health -eq 'Healthy' -and $st.provisioning -eq 'Provisioned') { return $st }
        if ($st.provisioning -eq 'Failed') { return $st }
    }
    return $st
}


function Unsigned([string]$path) {
    try { $r = Invoke-WebRequest -Uri "$StudioUrl$path" -Method Post -Body '{}' -ContentType 'application/json' `
              -Headers @{ Origin = $StudioUrl } -MaximumRedirection 0 -UseBasicParsing -TimeoutSec 30 -SkipHttpErrorCheck
          return [int]$r.StatusCode } catch { return "error: $($_.Exception.Message)" }
}
$receipt = [ordered]@{ step = 'p9e-studio-preview-fix'; utc = $Stamp }
try {
Say "== P9e PHASE 1 (read-only). Log: $Log =="
if ((az account show --query id -o tsv) -ne $SubId) { Stop-Here 'wrong subscription' }
$eng = docker version --format '{{.Server.Os}}/{{.Server.Arch}}' 2>$null
if ($LASTEXITCODE -ne 0 -or $eng -ne 'linux/amd64') { Stop-Here "Docker Desktop is not running a linux/amd64 engine ($eng)" }
$tar = Join-Path $PSScriptRoot $TarName
if (-not (Test-Path -LiteralPath $tar)) { Stop-Here "missing $tar" }
$h = (Get-FileHash -LiteralPath $tar -Algorithm SHA256).Hash.ToLower()
Say "sha256 $TarName = $h"
if ($h -ne $TarSha) { Stop-Here 'Studio context SHA-256 differs' }
$null = az acr repository show -n $Stg --image "${StudioRepo}:$StudioTag" --subscription $SubId --only-show-errors -o none 2>$null
if ($LASTEXITCODE -eq 0) { Stop-Here "staging already has ${StudioRepo}:$StudioTag" }
$s0 = RegState
Say "Production registry: public=$($s0.public) bypass=$($s0.bypass) admin=$($s0.admin) anonymous=$($s0.anonymous)"
if (-not (IsPrivate $s0)) { Stop-Here 'Production registry is not private' }
$studio = Az-Json @('containerapp', 'show', '-g', $Rt, '-n', $StudioApp, '--query', '{image:properties.template.containers[0].image,env:properties.template.containers[0].env,latest:properties.latestRevisionName}')
$se = EnvMap $studio.env
Say "Studio $($studio.latest) image $($studio.image) mode=$(EnvVal $se 'STUDIO_DURABLE_MODE') quotes=$(EnvVal $se 'STUDIO_ENABLE_LONG_VIDEO_QUOTES') r184=$(EnvVal $se 'STUDIO_ENABLE_R184_LEDGER')"
if ($studio.image -ne $OldStudioImage) { Stop-Here 'Studio is not on the P9d image' }
if ((EnvVal $se 'STUDIO_DURABLE_MODE') -cne 'owner-synthetic' -or (EnvVal $se 'STUDIO_ENABLE_R184_LEDGER') -ne 'true') { Stop-Here 'Studio mode/flags are not the P9c state' }
$api = Az-Json @('containerapp', 'show', '-g', $Rt, '-n', $ApiApp, '--query', 'properties.configuration.ingress.traffic')
$t = @($api | Where-Object { $_.weight -gt 0 })
Say "API traffic: $(($t | ForEach-Object { "$($_.revisionName)=$($_.weight)" }) -join ', ')"
if ($t.Count -ne 1 -or $t[0].revisionName -ne $ApiRev) { Stop-Here "API traffic is not 100% on $ApiRev" }
$receipt.studioBefore = [ordered]@{ image = $studio.image; revision = $studio.latest }
Say 'PLAN: build the 01c06a9 Studio, import it, swap the Studio image (settings unchanged).'
Say 'PHASE 1 PASS. Nothing changed. Send Claude "ready"; after Claude confirms, type APPLY.'
$answer = Read-Host 'Type APPLY to continue'
Add-Content -LiteralPath $Log -Value "operator answered: $answer" -Encoding utf8
if ($answer -cne 'APPLY') { Say 'RESULT: STOPPED BY OPERATOR - nothing was changed.'; exit 0 }
Say '== PHASE 2 =='
# A. Studio build + push
$ctx = Join-Path $PSScriptRoot 'build-r184-studio-01c06a9'
if (Test-Path -LiteralPath $ctx) { Stop-Here "$ctx already exists; move it away first" }
New-Item -ItemType Directory -Path $ctx | Out-Null
tar -xf $tar -C $ctx
if ($LASTEXITCODE -ne 0) { Stop-Here 'could not extract the context' }
$bad = 0; $n = 0
foreach ($line in Get-Content -LiteralPath (Join-Path $ctx 'MANIFEST.sha256')) {
    $hh, $f = $line -split '\s+', 2
    $f = $f.TrimStart('*'); if ($f.StartsWith('./')) { $f = $f.Substring(2) }
    $n++
    if ((Get-FileHash -LiteralPath (Join-Path $ctx $f) -Algorithm SHA256).Hash.ToLower() -ne $hh) { $bad++; Say "  manifest mismatch: $f" }
}
Say "manifest files=$n mismatches=$bad"
if ($bad -ne 0) { Stop-Here 'context contents differ' }
$local = 'r184-studio:local-01c06a9'
docker build --platform linux/amd64 --pull --provenance=false --sbom=false -f (Join-Path $ctx 'Dockerfile') -t $local $ctx
if ($LASTEXITCODE -ne 0) { Stop-Here 'docker build failed' }
$imgId = (docker image inspect $local --format '{{.Id}}')
$inside = (docker run --rm --platform linux/amd64 --network none --entrypoint sha256sum $local /app/static/index.html) -split '\s+' | Select-Object -First 1
Say "page inside image sha256 $inside"
if ($inside -ne $PageSha) { Stop-Here 'the page inside the image is not the r184 build (nothing pushed)' }
az acr login -n $Stg --subscription $SubId --only-show-errors
if ($LASTEXITCODE -ne 0) { Stop-Here 'staging sign-in failed' }
$ref = "${StgReg}/${StudioRepo}:$StudioTag"
if (Remote $ref) { Stop-Here "$ref appeared since the check" }
docker image tag $local $ref
docker image push $ref
if ($LASTEXITCODE -ne 0) { Stop-Here "push failed: $ref" }
$r = Remote $ref
docker logout $StgReg | Out-Null
Say "staging $ref -> $($r.digest) ($($r.media)); local image id $imgId"
if (-not $r -or $r.digest -ne $imgId -or ($r.media -ne 'application/vnd.oci.image.manifest.v1+json' -and $r.media -ne 'application/vnd.docker.distribution.manifest.v2+json')) {
    Stop-Here 'staging digest is not the tested single image manifest' }
$studioDigest = $r.digest
$receipt.studioBuild = [ordered]@{ localImageId = $imgId; pageSha256 = $inside; stagingDigest = $studioDigest }

# B. import into Production
$imported = $false
try {
    Say 'Production registry bypass -> AzureServices (temporary)'
    az acr update -n $Prod -g $Rt --subscription $SubId --allow-trusted-services true --only-show-errors -o none
    if ($LASTEXITCODE -ne 0) { throw 'could not set the bypass' }
    for ($i = 1; $i -le 6 -and -not $imported; $i++) {
        az acr import --name $Prod -g $Rt --subscription $SubId --registry $StgId --source "$StudioRepo@$studioDigest" --image "${StudioRepo}:$StudioTag" --only-show-errors
        if ($LASTEXITCODE -eq 0) { $imported = $true; Say "import accepted (attempt $i)" } else { Start-Sleep -Seconds 30 }
    }
} finally {
    az acr update -n $Prod -g $Rt --subscription $SubId --allow-trusted-services false --only-show-errors -o none
    Say "bypass -> None (restore exit $LASTEXITCODE)"
}
Start-Sleep -Seconds 10
$s1 = RegState
Say "Production registry after: public=$($s1.public) bypass=$($s1.bypass) admin=$($s1.admin) anonymous=$($s1.anonymous)"
$receipt.registryAfter = $s1
if (-not (IsPrivate $s1)) { Say 'RESULT: CHECK - REGISTRY NOT BACK TO PRIVATE. Tell Claude now.'; exit 1 }
if (-not $imported) { Stop-Here 'import did not succeed (registry is private again)' }
$StudioImage = "$ProdReg/$StudioRepo@$studioDigest"


Az-Json @('containerapp', 'update', '-g', $Rt, '-n', $StudioApp, '--image', $StudioImage, '--query', 'id') | Out-Null
Say "ROLLBACK Studio: az containerapp update -g $Rt -n $StudioApp --image $OldStudioImage"
$s2 = Az-Json @('containerapp', 'show', '-g', $Rt, '-n', $StudioApp, '--query', '{image:properties.template.containers[0].image,env:properties.template.containers[0].env,latest:properties.latestRevisionName}')
$ss = Wait-Revision $StudioApp $s2.latest
Say "Studio $($s2.latest) health=$($ss.health) running=$($ss.running) provisioning=$($ss.provisioning)"
$e2 = EnvMap $s2.env
$changed = @(@($se.Keys) + @($e2.Keys) | Select-Object -Unique | Where-Object { (EnvVal $se $_) -cne (EnvVal $e2 $_) })
Say "readback: image ok=$($s2.image -eq $StudioImage) settings changed=$($changed -join ',')"
$page = $null; $hz = $null; $after = $null
for ($i = 1; $i -le 6; $i++) {
    Start-Sleep -Seconds 10
    try { $resp = Invoke-WebRequest -Uri "$StudioUrl/" -UseBasicParsing -TimeoutSec 20
          $page = [System.BitConverter]::ToString([System.Security.Cryptography.SHA256]::Create().ComputeHash($resp.RawContentStream.ToArray())).Replace('-', '').ToLower()
          $hz = (Invoke-WebRequest -Uri "$StudioUrl/healthz" -UseBasicParsing -TimeoutSec 20).StatusCode } catch { $page = 'error' }
    if ($page -eq $PageSha) { break }
}
$after = Unsigned "/projects/$Project/long-video/quotes"
Say "served page $page (expected $PageSha); /healthz $hz; unsigned quote POST $after (expected 401)"
$ok = ($ss -and $ss.health -eq 'Healthy' -and $s2.image -eq $StudioImage -and $changed.Count -eq 0 -and $page -eq $PageSha -and $hz -eq 200 -and $after -eq 401)
$receipt.studio = [ordered]@{ image = $StudioImage; revision = $s2.latest; state = $ss; settingsChanged = $changed; servedPage = $page; healthz = $hz; unsignedQuote = $after }
$receipt.rollback = "az containerapp update -g $Rt -n $StudioApp --image $OldStudioImage"
$receipt.result = $(if ($ok) { 'PASS' } else { 'CHECK' })
$rp = Join-Path (Get-Location) "r184-p9e-receipt-$Stamp.json"
$receipt | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $rp -Encoding utf8NoBOM
$rs = (Get-FileHash -LiteralPath $rp -Algorithm SHA256).Hash.ToLower()
"$rs  $(Split-Path $rp -Leaf)" | Set-Content -LiteralPath "$rp.sha256" -Encoding ascii
Say "receipt $(Split-Path $rp -Leaf) sha256=$rs"
Say "RESULT: $($receipt.result). Tell Claude 'done'."
} catch { Say "ERROR: $($_.Exception.Message)"; Say "RESULT: STOPPED at an error. Tell Claude 'done'."; exit 2 }
