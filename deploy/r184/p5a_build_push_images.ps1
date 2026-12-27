<#
R184 deployment P5a - build the three R184 images on this PC and push them to the STAGING registry.
Draft 2026-12-19. Source: branch claude/r184-capacity-ledger at 1e5950bf27efc37d08834263f1234f12b1ad9c15
(ChatGPT APPROVED for offline image prep, 12-19).

Production is untouched: no app, job, identity, permission or Production-registry change. Import into
Production is P5b. Nothing is run against real storage, Fal or the ledger.

DEFAULT IS A DRY RUN (read-only checks):
  - signed-in subscription is Video Render; Docker Desktop is running a linux/amd64 engine;
  - the build context r184-p5-context-1e5950b.tar and p5_image_smoke.py match their SHA-256;
  - none of the three staging tags exists yet (never overwrites).
With -Apply, in this order (stops at the first failure):
  1. extracts the context into .\build-p5 (must not exist) and checks every file against MANIFEST.sha256
     and the source commit;
  2. docker build --platform linux/amd64 (single manifest: no provenance/SBOM attestations) for
     writer (Dockerfile.writer), worker (Dockerfile.worker) and api (Dockerfile), each with the pinned
     offline wheelhouse (V501_WHEELHOUSE_SHA256) - no PyPI access needed;
  3. runs p5_image_smoke.py inside each image with --network none (imports, contract file, uid 10001
     for writer/worker, pinned FFmpeg in the worker, no wheelhouse or operator code left);
  4. az acr login to staging (your sign-in; no tokens or passwords), pushes each image, reads the remote
     digest back (must be a single image manifest), signs out;
  5. writes a receipt r184-p5a-receipt-<utc>.json (+ .sha256) with local image IDs and staging digests.

Run:  pwsh -ExecutionPolicy Bypass -File .\p5a_build_push_images.ps1            (dry run)
      pwsh -ExecutionPolicy Bypass -File .\p5a_build_push_images.ps1 -Apply
#>
param([switch]$Apply)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubId      = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'
$Stg        = 'acrtextvideo1794671698'; $StgReg = "$Stg.azurecr.io"
$Commit     = '1e5950bf27efc37d08834263f1234f12b1ad9c15'
$Prefix     = $Commit.Substring(0, 12)
$Tag        = 'r184-1e5950b'
$TarName    = 'r184-p5-context-1e5950b.tar'
$TarSha     = '80f50987343af1d2d5b71cbf18855853b2b7193994597ee64233e02d0809794a'
$WheelSha   = '85907a07f5af16dd47d358b2752999180ab855f88df56bf13221e90252dec1d4'
$SmokeName  = 'p5_image_smoke.py'
$SmokeSha   = '8654ce246eb9a9cb1c8f9a08cdec460e33d21c891f38e840ca8766bed09812cc'
$Images     = [ordered]@{
    writer = @{ file = 'Dockerfile.writer'; repo = "v43/$Prefix/ledger-writer" }
    worker = @{ file = 'Dockerfile.worker'; repo = "v43/$Prefix/worker" }
    api    = @{ file = 'Dockerfile';        repo = "v43/$Prefix/api" }
}

function Step($m) { Write-Host ("[{0:u}] {1}" -f (Get-Date).ToUniversalTime(), $m) }
function Stop-Here($m) { Step "STOP: $m"; try { docker logout $StgReg 2>$null | Out-Null } catch {}; exit 2 }
function Native([scriptblock]$b) { & $b; return $LASTEXITCODE }
function Remote($ref) {
    $o = docker buildx imagetools inspect $ref 2>$null
    if ($LASTEXITCODE -ne 0) { return $null }
    $d = ($o | Select-String '^Digest:\s+(\S+)').Matches | Select-Object -First 1
    $m = ($o | Select-String '^MediaType:\s+(\S+)').Matches | Select-Object -First 1
    if (-not $d) { return $null }
    return [ordered]@{ digest = $d.Groups[1].Value; media = $m.Groups[1].Value }
}
function Tag-Exists($repo) {
    $null = az acr repository show -n $Stg --image "${repo}:$Tag" --subscription $SubId --only-show-errors -o none 2>$null
    return ($LASTEXITCODE -eq 0)
}

Step ("== P5a start ({0}) ==" -f ($(if ($Apply) { 'APPLY' } else { 'DRY RUN' })))
$sub = az account show --query id -o tsv
if ($LASTEXITCODE -ne 0 -or $sub -ne $SubId) { Stop-Here "signed-in subscription is not Video Render ($sub). Nothing changed." }
$eng = docker version --format '{{.Server.Os}}/{{.Server.Arch}}' 2>$null
if ($LASTEXITCODE -ne 0 -or $eng -ne 'linux/amd64') { Stop-Here "Docker Desktop is not running a linux/amd64 engine ($eng). Nothing changed." }
Step "docker engine $eng"

$tar = Join-Path $PSScriptRoot $TarName
$smoke = Join-Path $PSScriptRoot $SmokeName
foreach ($f in @(@($tar, $TarSha), @($smoke, $SmokeSha))) {
    if (-not (Test-Path -LiteralPath $f[0])) { Stop-Here "missing $($f[0]). Nothing changed." }
    $h = (Get-FileHash -LiteralPath $f[0] -Algorithm SHA256).Hash.ToLower()
    Step "sha256 $(Split-Path $f[0] -Leaf) = $h"
    if ($h -ne $f[1]) { Stop-Here "SHA-256 differs for $(Split-Path $f[0] -Leaf). Nothing changed." }
}
foreach ($k in $Images.Keys) {
    $repo = $Images[$k].repo
    if (Tag-Exists $repo) { Stop-Here "staging already has ${repo}:$Tag; not overwriting. Nothing changed." }
    Step "staging ${repo}:$Tag is free"
}
if (-not $Apply) { Write-Host 'RESULT: DRY RUN PASS - inputs verified, staging tags free. Re-run with -Apply to build and push.'; exit 0 }

# ---- 1. context ------------------------------------------------------------------------------------
$ctx = Join-Path $PSScriptRoot 'build-p5'
if (Test-Path -LiteralPath $ctx) { Stop-Here 'build-p5 already exists; move it away first.' }
New-Item -ItemType Directory -Path $ctx | Out-Null
tar -xf $tar -C $ctx
if ($LASTEXITCODE -ne 0) { Stop-Here 'could not extract the context' }
$bad = 0; $n = 0
foreach ($line in Get-Content -LiteralPath (Join-Path $ctx 'MANIFEST.sha256')) {
    $h, $f = $line -split '\s+', 2
    $f = $f.TrimStart('*'); if ($f.StartsWith('./')) { $f = $f.Substring(2) }
    $n++
    if ((Get-FileHash -LiteralPath (Join-Path $ctx $f) -Algorithm SHA256).Hash.ToLower() -ne $h) { $bad++; Step "  manifest mismatch: $f" }
}
$src = (Get-Content -LiteralPath (Join-Path $ctx 'SOURCE_COMMIT') -Raw).Trim()
$wh = (Get-FileHash -LiteralPath (Join-Path $ctx 'v501_wheelhouse.tar') -Algorithm SHA256).Hash.ToLower()
Step "manifest files=$n mismatches=$bad source=$src wheelhouse=$wh"
if ($bad -ne 0 -or $src -ne $Commit -or $wh -ne $WheelSha) { Stop-Here 'context contents differ' }

# ---- 2 + 3. build and smoke --------------------------------------------------------------------------
$built = [ordered]@{}
foreach ($k in $Images.Keys) {
    $local = "r184-${k}:local-$Prefix"
    Step "== build $k ($($Images[$k].file)) =="
    docker build --platform linux/amd64 --pull --provenance=false --sbom=false `
        --build-arg "V501_WHEELHOUSE_SHA256=$WheelSha" -f (Join-Path $ctx $Images[$k].file) -t $local $ctx
    if ($LASTEXITCODE -ne 0) { Stop-Here "docker build failed: $k" }
    $id = docker image inspect $local --format '{{.Id}} {{.Os}}/{{.Architecture}}'
    Step "local $local = $id"
    if ($id -notmatch '^sha256:[0-9a-f]{64} linux/amd64$') { Stop-Here "unexpected local image: $id" }
    Step "== smoke $k (no network) =="
    $out = Get-Content -LiteralPath $smoke -Raw | docker run -i --rm --platform linux/amd64 --network none `
        -e LEDGER_WRITER_AUTOSTART=0 --entrypoint python $local - $k
    $code = $LASTEXITCODE
    Write-Host $out
    if ($code -ne 0) { Stop-Here "smoke failed: $k (nothing pushed)" }
    $built[$k] = [ordered]@{ local = $local; imageId = ($id -split ' ')[0]; smoke = ($out | Out-String).Trim() }
}

# ---- 4. push to staging --------------------------------------------------------------------------------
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
    Step "staging readback $ref -> $($r.digest) ($($r.media))"
    if (-not $r -or ($r.media -ne 'application/vnd.oci.image.manifest.v1+json' -and $r.media -ne 'application/vnd.docker.distribution.manifest.v2+json')) {
        Stop-Here "remote manifest for $k is not a single image manifest" }
    $pushed[$k] = [ordered]@{ repo = $Images[$k].repo; tag = $Tag; digest = $r.digest; media = $r.media }
}
docker logout $StgReg | Out-Null

# ---- 5. receipt ----------------------------------------------------------------------------------------
$utc = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$receipt = [ordered]@{
    step = 'P5a'; utc = $utc; commit = $Commit; context = [ordered]@{ tar = $TarName; sha256 = $TarSha; wheelhouse = $WheelSha }
    smokeSha256 = $SmokeSha; dockerEngine = $eng; staging = $Stg; built = $built; pushed = $pushed
    production = 'untouched'
}
$rp = Join-Path $PSScriptRoot "r184-p5a-receipt-$utc.json"
$receipt | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $rp -Encoding utf8
$rs = (Get-FileHash -LiteralPath $rp -Algorithm SHA256).Hash.ToLower()
"$rs  $(Split-Path $rp -Leaf)" | Set-Content -LiteralPath "$rp.sha256" -Encoding ascii
Step "receipt $(Split-Path $rp -Leaf) sha256=$rs"
foreach ($k in $pushed.Keys) { Write-Host ("  {0,-7} {1}/{2}@{3}" -f $k, $StgReg, $pushed[$k].repo, $pushed[$k].digest) }
Write-Host 'RESULT: PASS - three R184 images built, smoke-checked and pushed to staging. Production untouched. Next: P5b import.'
exit 0
