<#
R184 P11m - IMAGES ONLY for the R184 closeout: writer, API, worker and Studio from f5a1888 (tree 1897c1ee...: observability +
H1 + H2, WorkSpace APPROVED 12-24). Same steps and guards as the approved P11a, plus the worker image. Smoke-checks each image
with no network, pushes to STAGING, imports into the Production registry by digest.
NO app, job, revision, setting, identity or permission change. Nothing runs against the ledger, storage, Key Vault or Fal.
No pause (Scott 12-22 lighter flow: no key, no spend); -CheckOnly runs phase 1 alone.

PHASE 1 (read-only): subscription; Docker linux/amd64; both contexts and the smoke script match their SHA-256; the four staging
  tags are free; the Production registry is private.
PHASE 2 (stops at the first failure): A. extract, every file against MANIFEST.sha256, source commit, pinned wheelhouse.
  B. docker build linux/amd64, single manifest. C. smoke with --network none (Studio: page and gateway file hashes).
  D. push to staging; the staging digest must equal the tested local image. E. import by digest (registry bypass only during the
  imports, ALWAYS restored in a finally block and read back as private). F. receipt with four Production references for P11n.
Rollback: none needed (images only).

Run:  pwsh -ExecutionPolicy Bypass -File .\p11m_images.ps1   [-CheckOnly]
#>
param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rt = 'rg-textvideo-r4-window'
$Stg = 'acrtextvideo1794671698'; $StgReg = "$Stg.azurecr.io"
$StgId = "/subscriptions/$SubId/resourceGroups/rg-textvideo-dev/providers/Microsoft.ContainerRegistry/registries/$Stg"
$Prod = 'acrv437adb5497afca'; $ProdReg = "$Prod.azurecr.io"
$Commit = 'f5a188809ffe03e8523f6fba08d390b5d2ac31eb'
$Tag = 'r184-f5a1888'
$WheelSha = '85907a07f5af16dd47d358b2752999180ab855f88df56bf13221e90252dec1d4'
$BackTar = 'r184-p11m-context-f5a1888.tar'; $BackSha = '5a3ccf5e3f2e5b59885235f679d2c32b7ac46ef69ec6ab0e16c68499e2d559dc'
$StudioTar = 'r184-studio-f5a1888.tar'; $StudioSha = '385e85169ab74ee46e3fbbb381b98274914d755346edad4e94c6a34333ac0e74'
$SmokeName = 'p11m_image_smoke_f5a1888.py'; $SmokeSha = '504561a2bc400fe9e19863d6c76663ce1726ff7f1a30cc99954b3445e0743b45'
$PageSha = '461a06bfb68e74759f904db6a54699fa5d22886ea399ffa91045e215662d8674'
$GatewaySha = '3a5785f3df168b7a744a6c3a5a2b3ba8d96d65a9961527fd83eb9f957cd18624'
$Images = [ordered]@{
    writer = @{ ctx = 'back'; file = 'Dockerfile.writer'; repo = 'v43/1e5950bf27ef/ledger-writer' }
    api    = @{ ctx = 'back'; file = 'Dockerfile';        repo = 'v43/1e5950bf27ef/api' }
    worker = @{ ctx = 'back'; file = 'Dockerfile.worker'; repo = 'v43/1e5950bf27ef/worker' }
    studio = @{ ctx = 'studio'; file = 'Dockerfile';      repo = 'v43/bc54864a6f2a/studio' }
}
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p11m-log-$Stamp.txt"
function Say($m) { $line = "[{0:u}] {1}" -f (Get-Date).ToUniversalTime(), $m; Write-Host $line; Add-Content -LiteralPath $Log -Value $line -Encoding utf8 }
function Stop-Here($m) { Say "STOP: $m"; try { docker logout $StgReg 2>$null | Out-Null } catch {}; Say "RESULT: STOPPED. Tell Claude 'done'."; exit 2 }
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
function Check-Manifest($ctx) {
    $bad = 0; $n = 0
    foreach ($line in Get-Content -LiteralPath (Join-Path $ctx 'MANIFEST.sha256')) {
        $hh, $f = $line -split '\s+', 2
        $f = $f.TrimStart('*'); if ($f.StartsWith('./')) { $f = $f.Substring(2) }
        $n++
        if ((Get-FileHash -LiteralPath (Join-Path $ctx $f) -Algorithm SHA256).Hash.ToLower() -ne $hh) { $bad++; Say "  manifest mismatch: $f" }
    }
    Say "manifest $(Split-Path $ctx -Leaf): files=$n mismatches=$bad"
    return ($bad -eq 0 -and $n -gt 0)
}
$SingleTypes = @('application/vnd.oci.image.manifest.v1+json', 'application/vnd.docker.distribution.manifest.v2+json')
$receipt = [ordered]@{ step = 'p11m-images'; utc = $Stamp; commit = $Commit; tag = $Tag; production = 'apps untouched' }
try {
Say "== P11m PHASE 1 (read-only). Log: $Log =="
if ((az account show --subscription $SubId --query id -o tsv) -ne $SubId) { Stop-Here 'wrong subscription' }
$eng = docker version --format '{{.Server.Os}}/{{.Server.Arch}}' 2>$null
if ($LASTEXITCODE -ne 0 -or $eng -ne 'linux/amd64') { Stop-Here "Docker Desktop is not running a linux/amd64 engine ($eng)" }
Say "docker engine $eng"
foreach ($f in @(@($BackTar, $BackSha), @($StudioTar, $StudioSha), @($SmokeName, $SmokeSha))) {
    $p = Join-Path $PSScriptRoot $f[0]
    if (-not (Test-Path -LiteralPath $p)) { Stop-Here "missing $p" }
    $h = (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLower()
    Say "sha256 $($f[0]) = $h"
    if ($h -ne $f[1]) { Stop-Here "SHA-256 differs for $($f[0])" }
}
foreach ($k in $Images.Keys) {
    $repo = $Images[$k].repo
    $null = az acr repository show -n $Stg --image "${repo}:$Tag" --subscription $SubId --only-show-errors -o none 2>$null
    if ($LASTEXITCODE -eq 0) { Stop-Here "staging already has ${repo}:$Tag; not overwriting" }
    Say "staging ${repo}:$Tag is free"
}
$s0 = RegState
Say "Production registry: public=$($s0.public) bypass=$($s0.bypass) admin=$($s0.admin) anonymous=$($s0.anonymous)"
if (-not (IsPrivate $s0)) { Stop-Here 'Production registry is not private' }
Say 'PLAN: build writer, API, worker and Studio from f5a1888, smoke, push to staging, import into Production. No app changes.'
if ($CheckOnly) { Say 'PHASE 1 PASS (check only). Nothing changed.'; exit 0 }
Say 'PHASE 1 PASS. Continuing (no pause).'
Say '== PHASE 2 =='

# A. contexts
$ctxs = @{}
foreach ($c in @(@('back', $BackTar), @('studio', $StudioTar))) {
    $dir = Join-Path $PSScriptRoot "build-p11m-$($c[0])-f5a1888"
    if (Test-Path -LiteralPath $dir) { Stop-Here "$dir already exists; move it away first" }
    New-Item -ItemType Directory -Path $dir | Out-Null
    tar -xf (Join-Path $PSScriptRoot $c[1]) -C $dir
    if ($LASTEXITCODE -ne 0) { Stop-Here "could not extract $($c[1])" }
    if (-not (Check-Manifest $dir)) { Stop-Here "context $($c[1]) contents differ" }
    $ctxs[$c[0]] = $dir
}
$src = (Get-Content -LiteralPath (Join-Path $ctxs.back 'SOURCE_COMMIT') -Raw).Trim()
$wh = (Get-FileHash -LiteralPath (Join-Path $ctxs.back 'v501_wheelhouse.tar') -Algorithm SHA256).Hash.ToLower()
Say "backend source=$src wheelhouse=$wh"
if ($src -ne $Commit -or $wh -ne $WheelSha) { Stop-Here 'backend context source or wheelhouse differs' }

# B + C. build and smoke
$smoke = Join-Path $PSScriptRoot $SmokeName
$built = [ordered]@{}
foreach ($k in $Images.Keys) {
    $ctx = $ctxs[$Images[$k].ctx]
    $local = "r184-${k}:local-f5a1888"
    Say "== build $k ($($Images[$k].file)) =="
    if ($Images[$k].ctx -eq 'back') {
        docker build --platform linux/amd64 --pull --provenance=false --sbom=false `
            --build-arg "V501_WHEELHOUSE_SHA256=$WheelSha" -f (Join-Path $ctx $Images[$k].file) -t $local $ctx
    } else {
        docker build --platform linux/amd64 --pull --provenance=false --sbom=false -f (Join-Path $ctx $Images[$k].file) -t $local $ctx
    }
    if ($LASTEXITCODE -ne 0) { Stop-Here "docker build failed: $k (nothing pushed)" }
    $id = docker image inspect $local --format '{{.Id}} {{.Os}}/{{.Architecture}}'
    Say "local $local = $id"
    if ($id -notmatch '^sha256:[0-9a-f]{64} linux/amd64$') { Stop-Here "unexpected local image: $id" }
    if ($k -eq 'studio') {
        $inside = (docker run --rm --platform linux/amd64 --network none --entrypoint sha256sum $local /app/static/index.html) -split '\s+' | Select-Object -First 1
        Say "studio page inside image sha256 $inside (expected $PageSha)"
        if ($inside -ne $PageSha) { Stop-Here 'the Studio page inside the image is not the f5a1888 r184 build (nothing pushed)' }
        $gw = (docker run --rm --platform linux/amd64 --network none --entrypoint sha256sum $local /app/studio_durable_gateway/app.py) -split '\s+' | Select-Object -First 1
        Say "studio gateway inside image sha256 $gw (expected $GatewaySha)"
        if ($gw -ne $GatewaySha) { Stop-Here 'the gateway inside the image is not the reviewed file (nothing pushed)' }
        $smokeOut = "page $inside gateway $gw"
    } else {
        $smokeOut = Get-Content -LiteralPath $smoke -Raw | docker run -i --rm --platform linux/amd64 --network none `
            -e LEDGER_WRITER_AUTOSTART=0 --entrypoint python $local - $k
        $code = $LASTEXITCODE
        Say "smoke $k : $(($smokeOut | Out-String).Trim())"
        if ($code -ne 0) { Stop-Here "smoke failed: $k (nothing pushed)" }
    }
    $built[$k] = [ordered]@{ local = $local; imageId = ($id -split ' ')[0]; smoke = ($smokeOut | Out-String).Trim() }
}
$receipt.built = $built

# D. push to staging
az acr login -n $Stg --subscription $SubId --only-show-errors
if ($LASTEXITCODE -ne 0) { Stop-Here 'staging sign-in failed (nothing pushed)' }
$pushed = [ordered]@{}
foreach ($k in $Images.Keys) {
    $ref = "${StgReg}/$($Images[$k].repo):$Tag"
    if (Remote $ref) { Stop-Here "$ref appeared since the check; not overwriting" }
    docker image tag $built[$k].local $ref
    docker image push $ref
    if ($LASTEXITCODE -ne 0) { Stop-Here "push failed: $ref" }
    $r = Remote $ref
    Say "staging $ref -> $($r.digest) ($($r.media))"
    if (-not $r -or $r.digest -ne $built[$k].imageId -or $SingleTypes -notcontains $r.media) {
        Stop-Here "staging digest for $k is not the tested single image manifest" }
    $pushed[$k] = [ordered]@{ repo = $Images[$k].repo; digest = $r.digest }
}
docker logout $StgReg | Out-Null
$receipt.staging = $pushed

# E. import into Production by digest
$imported = [ordered]@{}
try {
    Say 'Production registry bypass -> AzureServices (temporary, imports only)'
    az acr update -n $Prod -g $Rt --subscription $SubId --allow-trusted-services true --only-show-errors -o none
    if ($LASTEXITCODE -ne 0) { throw 'could not set the bypass' }
    foreach ($k in $Images.Keys) {
        $src = "$($Images[$k].repo)@$($pushed[$k].digest)"
        for ($i = 1; $i -le 6 -and -not $imported.Contains($k); $i++) {
            az acr import --name $Prod -g $Rt --subscription $SubId --registry $StgId --source $src --image "$($Images[$k].repo):$Tag" --only-show-errors
            if ($LASTEXITCODE -eq 0) { $imported[$k] = $i; Say "import $k accepted (attempt $i)" } else { Start-Sleep -Seconds 30 }
        }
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
foreach ($k in $Images.Keys) { if (-not $imported.Contains($k)) { Stop-Here "import of $k did not succeed (registry is private again)" } }
$prodRefs = [ordered]@{}
foreach ($k in $Images.Keys) {
    # Imported by digest (content-addressed). The registry's data plane is private, so the digest is proven at
    # P11n when each app pulls exactly this reference.
    $prodRefs[$k] = "$ProdReg/$($Images[$k].repo)@$($pushed[$k].digest)"
}
$receipt.production = $prodRefs
$receipt.result = 'PASS'
$rp = Join-Path (Get-Location) "r184-p11m-receipt-$Stamp.json"
$receipt | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $rp -Encoding utf8NoBOM
$rs = (Get-FileHash -LiteralPath $rp -Algorithm SHA256).Hash.ToLower()
"$rs  $(Split-Path $rp -Leaf)" | Set-Content -LiteralPath "$rp.sha256" -Encoding ascii
Say "receipt $(Split-Path $rp -Leaf) sha256=$rs"
foreach ($k in $prodRefs.Keys) { Say ("  {0,-7} {1}" -f $k, $prodRefs[$k]) }
Say "RESULT: PASS - images in Production, apps untouched. Tell Claude 'done'."
} catch { Say "ERROR: $($_.Exception.Message)"; Say "RESULT: STOPPED at an error. Tell Claude 'done'."; exit 2 }
