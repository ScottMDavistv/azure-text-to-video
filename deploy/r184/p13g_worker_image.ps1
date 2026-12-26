<#
R184 P13g - ONE IMAGE: the worker from 0305eba (happywan-price-fix-0305eba.diff: one file, ledger_evidence_source.py, on top of 65c8657).
The approved p13a_images.ps1 with the writer, API and Studio parts removed (their images are already live). Same guards.
NO app, job, revision, setting, identity or permission change. Nothing runs against the ledger, storage, Key Vault or Fal.
-CheckOnly runs phase 1 alone.
STAGING TAGS (rev 2): every run uses its own new tag (commit + time + random), so no push can land on an existing tag. A tag counts as free
only if the registry returned a complete tag list for that repository that contains a known older tag and not this one. Any failed,
empty or malformed answer STOPS the script. The same check runs again right before each push.

PHASE 1 (read-only): subscription; Docker linux/amd64; the context and the smoke script match their SHA-256; the staging
  tag is free; the Production registry is private.
PHASE 2 (stops at the first failure): A. extract, every file against MANIFEST.sha256, source commit, pinned wheelhouse.
  B. docker build linux/amd64, single manifest. C. smoke with --network none .
  D. push to staging; the staging digest must equal the tested local image. E. import by digest (registry bypass only during the
  imports, ALWAYS restored in a finally block and read back as private). F. receipt with the Production reference for P13h.
Rollback: none needed (images only).

Run:  pwsh -ExecutionPolicy Bypass -File .\p13g_worker_image.ps1   [-CheckOnly]
#>
param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rt = 'rg-textvideo-r4-window'
$Stg = 'acrtextvideo1794671698'; $StgReg = "$Stg.azurecr.io"
$StgId = "/subscriptions/$SubId/resourceGroups/rg-textvideo-dev/providers/Microsoft.ContainerRegistry/registries/$Stg"
$Prod = 'acrv437adb5497afca'; $ProdReg = "$Prod.azurecr.io"
$Commit = '0305ebad7874cd09b4925f7774abc0c4a373c838'
$Tag = "r184-0305eba-$((Get-Date).ToUniversalTime().ToString('yyyyMMddHHmmss'))-$([guid]::NewGuid().ToString('N').Substring(0, 8))"      # new on every run
$WheelSha = '85907a07f5af16dd47d358b2752999180ab855f88df56bf13221e90252dec1d4'
$BackTar = 'r184-p13-context-0305eba.tar'; $BackSha = 'ad36ca36b44106f28d12b984013abc64fbe29f76f4d8c4d88309352a85629de4'
$SmokeName = 'p13g_image_smoke_0305eba.py'; $SmokeSha = '9111dc2a8a6c7e919d13c3dbdc919c0b2b0ae40e21d1d93ffb3b6f03c5914722'
$Images = [ordered]@{
    worker = @{ ctx = 'back'; file = 'Dockerfile.worker'; repo = 'v43/1e5950bf27ef/worker' }
}
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p13g-log-$Stamp.txt"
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
function Tag-Free([string]$repo, [string]$tag) {
    # positive proof only: a genuine, complete tag list that holds the known 12-24 tag and not this one. Everything else throws.
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az acr repository show-tags -n $Stg --repository $repo --subscription $SubId --only-show-errors -o json 2>$errFile; $code = $LASTEXITCODE
          $err = "$(Get-Content -Raw -Path $errFile -ErrorAction SilentlyContinue)".Trim() }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { throw "the staging tag list of $repo could not be read (exit $code): $err" }
    $t = ($out | Out-String).Trim()
    if (-not $t.StartsWith('[') -or -not $t.EndsWith(']')) { throw "the staging tag list of $repo is not a list" }
    $l = ConvertFrom-Json -InputObject $t -NoEnumerate
    if ($l -isnot [System.Array] -or $l.Count -eq 0 -or @($l | Where-Object { $_ -isnot [string] -or -not $_ }).Count) { throw "the staging tag list of $repo is empty or malformed" }
    if ($l -cnotcontains 'r184-f5a1888') { throw "the staging tag list of $repo lacks the known tag r184-f5a1888; it is not complete" }
    return ($l -notcontains $tag)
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
$receipt = [ordered]@{ step = 'p13g-worker-image'; utc = $Stamp; commit = $Commit; tag = $Tag; production = 'apps untouched' }
try {
Say "== P13g PHASE 1 (read-only). Log: $Log =="
if ((az account show --subscription $SubId --query id -o tsv) -ne $SubId) { Stop-Here 'wrong subscription' }
$eng = docker version --format '{{.Server.Os}}/{{.Server.Arch}}' 2>$null
if ($LASTEXITCODE -ne 0 -or $eng -ne 'linux/amd64') { Stop-Here "Docker Desktop is not running a linux/amd64 engine ($eng)" }
Say "docker engine $eng"
foreach ($f in @(@($BackTar, $BackSha), @($SmokeName, $SmokeSha))) {
    $p = Join-Path $PSScriptRoot $f[0]
    if (-not (Test-Path -LiteralPath $p)) { Stop-Here "missing $p" }
    $h = (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLower()
    Say "sha256 $($f[0]) = $h"
    if ($h -ne $f[1]) { Stop-Here "SHA-256 differs for $($f[0])" }
}
foreach ($k in $Images.Keys) {
    $repo = $Images[$k].repo
    if (-not (Tag-Free $repo $Tag)) { Stop-Here "staging already has ${repo}:$Tag; not overwriting" }
    Say "staging ${repo}:$Tag is proven free"
}
$s0 = RegState
Say "Production registry: public=$($s0.public) bypass=$($s0.bypass) admin=$($s0.admin) anonymous=$($s0.anonymous)"
if (-not (IsPrivate $s0)) { Stop-Here 'Production registry is not private' }
Say 'PLAN: build the worker from 0305eba, smoke, push to staging, import into Production. No app changes.'
if ($CheckOnly) { Say 'PHASE 1 PASS (check only). Nothing changed.'; exit 0 }
Say 'PHASE 1 PASS. Continuing (no pause).'
Say '== PHASE 2 =='

# A. contexts
$ctxs = @{}
foreach ($c in @(, @('back', $BackTar))) {
    $dir = Join-Path $PSScriptRoot "build-p13g-$($c[0])-0305eba-$Stamp"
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
    $local = "r184-${k}:local-0305eba"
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
    if ($true) {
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
    docker image tag $built[$k].local $ref
    if ($LASTEXITCODE -ne 0) { Stop-Here "could not tag the local image for $ref (nothing pushed for $k)" }
    if (-not (Tag-Free $Images[$k].repo $Tag)) { Stop-Here "$ref appeared since the check; not overwriting" }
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
    # P13h when each job pulls exactly this reference.
    $prodRefs[$k] = "$ProdReg/$($Images[$k].repo)@$($pushed[$k].digest)"
}
$receipt.production = $prodRefs
$receipt.result = 'PASS'
$rp = Join-Path (Get-Location) "r184-p13g-receipt-$Stamp.json"
$receipt | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $rp -Encoding utf8NoBOM
$rs = (Get-FileHash -LiteralPath $rp -Algorithm SHA256).Hash.ToLower()
"$rs  $(Split-Path $rp -Leaf)" | Set-Content -LiteralPath "$rp.sha256" -Encoding ascii
Say "receipt $(Split-Path $rp -Leaf) sha256=$rs"
foreach ($k in $prodRefs.Keys) { Say ("  {0,-7} {1}" -f $k, $prodRefs[$k]) }
Say "RESULT: PASS - worker image in Production, jobs untouched. Tell Claude 'done'."
} catch { Say "ERROR: $($_.Exception.Message)"; Say "RESULT: STOPPED at an error. Tell Claude 'done'."; exit 2 }
