<#
R184 P11f - STUDIO IMAGE ONLY from 6b51940:
  - the owner (Ledger.Owner) sign-in token is always freshly issued (MSAL forceRefresh). The writer accepts an owner
    token only if it was issued in the last 5 minutes and never used; a cached token gave "Your sign-in for this
    step expired" on the cutover confirm (owner_token_stale);
  - a Ledger setup failure without a reason code now shows the HTTP status and error text (Scott 12-22).
Gateway code is unchanged. Settings, API, writer and jobs are untouched. No render, spend, key or schedule.
No pause (Scott 12-22 lighter flow); -CheckOnly runs phase 1 alone.

PHASE 1 (read-only): subscription; Docker; context hash; staging tag free; registry private; Studio on the P11b3 image
  3f19f6ed... with STUDIO_ENABLE_R184_SETUP=true.
PHASE 2: extract + manifest -> build -> page inside the image = expected hash -> push staging (digest = local image ID)
  -> import by digest (bypass restored in finally) -> Studio re-read unchanged since phase 1 -> image swap only ->
  Healthy -> settings unchanged -> served page hash -> unsigned setup status 401.
Rollback (logged and in the receipt): az containerapp update ... --image <the P11b3 Studio image>.

Run:  pwsh -ExecutionPolicy Bypass -File .\p11f_studio_owner_token.ps1   [-CheckOnly]
#>
param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rt = 'rg-textvideo-r4-window'
$Stg = 'acrtextvideo1794671698'; $StgReg = "$Stg.azurecr.io"
$StgId = "/subscriptions/$SubId/resourceGroups/rg-textvideo-dev/providers/Microsoft.ContainerRegistry/registries/$Stg"
$Prod = 'acrv437adb5497afca'; $ProdReg = "$Prod.azurecr.io"
$StudioApp = 'ca-textvideo-studio-v44-pilot'
$Repo = 'v43/bc54864a6f2a/studio'; $Tag = 'r184-6b51940'
$OldImage = "$ProdReg/v43/bc54864a6f2a/studio@sha256:3f19f6eda5c137a3af5c9ba82b0d0bfe58fcd0747c7e00611f54d4ee02209b97"
$TarName = 'r184-studio-6b51940.tar'; $TarSha = '2f54893699d4a5be0e9eea7bccc7127db969d120d39456bab696f83f5888a76f'
$PageSha = 'b8d5005e40bd393f16b52ac6a01decaff71ce372ad1708b18f22abe57b6bcfec'
$StudioUrl = 'https://ca-textvideo-studio-v44-pilot.livelystone-efc4330f.eastus.azurecontainerapps.io'
$Project = '2f5544c3-264e-42d4-8efc-89dd73a22f16'
$SingleTypes = @('application/vnd.oci.image.manifest.v1+json', 'application/vnd.docker.distribution.manifest.v2+json')
$ArmApi = '2024-03-01'
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p11f-log-$Stamp.txt"
$receipt = [ordered]@{ step = 'p11f-studio-owner-token'; utc = $Stamp; rollback = "az containerapp update -g $Rt -n $StudioApp --subscription $SubId --image $OldImage" }
function Say($m) { $line = "[{0:u}] {1}" -f (Get-Date).ToUniversalTime(), $m; Write-Host $line; Add-Content -LiteralPath $Log -Value $line -Encoding utf8 }
function Save-Receipt($result) {
    $receipt.result = $result
    $rp = Join-Path (Get-Location) "r184-p11f-receipt-$Stamp.json"
    $receipt | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $rp -Encoding utf8NoBOM
    $rs = (Get-FileHash -LiteralPath $rp -Algorithm SHA256).Hash.ToLower()
    "$rs  $(Split-Path $rp -Leaf)" | Set-Content -LiteralPath "$rp.sha256" -Encoding ascii
    return $rs
}
function Stop-Here($m) { Say "STOP: $m"; try { docker logout $StgReg 2>$null | Out-Null } catch {}; Say "RESULT: STOPPED. Tell Claude 'done'."; exit 2 }
function Rest([string]$Method, [string]$Path, $Body) {
    $a = @('rest', '--method', $Method, '--url', "https://management.azure.com$Path`?api-version=$ArmApi", '--output', 'json', '--only-show-errors')
    $out = & az @a; if ($LASTEXITCODE -ne 0) { throw "az rest $Method failed" }
    return (($out | Out-String) | ConvertFrom-Json)
}
function Snap($o) { return ($o | ConvertTo-Json -Depth 40 -Compress) }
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
$AppPath = "/subscriptions/$SubId/resourceGroups/$Rt/providers/Microsoft.App/containerApps/$StudioApp"
try {
Say "== P11f PHASE 1 (read-only). Log: $Log =="
if ((az account show --subscription $SubId --query id -o tsv) -ne $SubId) { Stop-Here 'cannot read the Video Render subscription' }
$eng = docker version --format '{{.Server.Os}}/{{.Server.Arch}}' 2>$null
if ($LASTEXITCODE -ne 0 -or $eng -ne 'linux/amd64') { Stop-Here "Docker Desktop is not running a linux/amd64 engine ($eng)" }
$tar = Join-Path $PSScriptRoot $TarName
if (-not (Test-Path -LiteralPath $tar)) { Stop-Here "missing $tar" }
$h = (Get-FileHash -LiteralPath $tar -Algorithm SHA256).Hash.ToLower()
Say "sha256 $TarName = $h"
if ($h -ne $TarSha) { Stop-Here 'Studio context SHA-256 differs' }
$null = az acr repository show -n $Stg --image "${Repo}:$Tag" --subscription $SubId --only-show-errors -o none 2>$null
if ($LASTEXITCODE -eq 0) { Stop-Here "staging already has ${Repo}:$Tag" }
$s0 = RegState
if (-not (IsPrivate $s0)) { Stop-Here 'Production registry is not private' }
$studio = Rest 'get' $AppPath $null
$snap0 = Snap @($studio.properties.template, $studio.properties.configuration)
$c = $studio.properties.template.containers[0]
$setup = @($c.env | Where-Object { $_.name -eq 'STUDIO_ENABLE_R184_SETUP' })
Say "Studio $($studio.properties.latestRevisionName) image $($c.image) setup=$(if ($setup.Count) { $setup[0].value })"
if ($c.image -ne $OldImage -or $setup.Count -ne 1 -or $setup[0].value -ne 'true') { Stop-Here 'Studio is not in the P11b3 state' }
if ($CheckOnly) { Say 'PHASE 1 PASS (check only). Nothing changed.'; exit 0 }
Say 'PHASE 1 PASS. Continuing (no pause, Scott 12-22).'

$ctx = Join-Path $PSScriptRoot 'build-p11f-studio-6b51940'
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
if ($bad -ne 0 -or $n -eq 0) { Stop-Here 'context contents differ' }
$local = 'r184-studio:local-6b51940'
docker build --platform linux/amd64 --pull --provenance=false --sbom=false -f (Join-Path $ctx 'Dockerfile') -t $local $ctx
if ($LASTEXITCODE -ne 0) { Stop-Here 'docker build failed (nothing pushed)' }
$imgId = (docker image inspect $local --format '{{.Id}}')
$inside = (docker run --rm --platform linux/amd64 --network none --entrypoint sha256sum $local /app/static/index.html) -split '\s+' | Select-Object -First 1
Say "local $imgId; page inside image $inside (expected $PageSha)"
if ($inside -ne $PageSha) { Stop-Here 'the page inside the image is not the 6b51940 build (nothing pushed)' }
az acr login -n $Stg --subscription $SubId --only-show-errors
if ($LASTEXITCODE -ne 0) { Stop-Here 'staging sign-in failed' }
$ref = "${StgReg}/${Repo}:$Tag"
if (Remote $ref) { Stop-Here "$ref appeared since the check" }
docker image tag $local $ref
docker image push $ref
if ($LASTEXITCODE -ne 0) { Stop-Here "push failed: $ref" }
$r = Remote $ref
docker logout $StgReg | Out-Null
Say "staging $ref -> $($r.digest) ($($r.media))"
if (-not $r -or $r.digest -ne $imgId -or $SingleTypes -notcontains $r.media) { Stop-Here 'staging digest is not the tested single image manifest' }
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

$now = Rest 'get' $AppPath $null
$same = ((Snap @($now.properties.template, $now.properties.configuration)) -ceq $snap0)
Say "re-read before mutation: Studio unchanged since phase 1 = $same"
if (-not $same) { Stop-Here 'Studio changed since phase 1; not swapping' }
$null = Save-Receipt 'IN_PROGRESS'
Say "ROLLBACK: $($receipt.rollback)"
az containerapp update -g $Rt -n $StudioApp --subscription $SubId --image $NewImage --only-show-errors -o none
if ($LASTEXITCODE -ne 0) { Stop-Here 'Studio image update failed' }
$s2 = Rest 'get' $AppPath $null
$rev = $s2.properties.latestRevisionName
$health = $null
for ($i = 1; $i -le 36; $i++) {
    Start-Sleep -Seconds 10
    $rs0 = Rest 'get' "$AppPath/revisions/$rev" $null
    $health = $rs0.properties.healthState
    if ($health -eq 'Healthy' -and $rs0.properties.provisioningState -eq 'Provisioned') { break }
}
$s3 = Rest 'get' $AppPath $null
$t1 = $s3.properties.template | ConvertTo-Json -Depth 40 | ConvertFrom-Json; $t0 = $studio.properties.template | ConvertTo-Json -Depth 40 | ConvertFrom-Json
$t1.containers[0].image = 'x'; $t0.containers[0].image = 'x'
foreach ($t in @($t1, $t0)) { if ($t.PSObject.Properties['revisionSuffix']) { $t.revisionSuffix = 'x' } }
$onlyImage = ((Snap $t1) -ceq (Snap $t0))
$page = $null; $hz = $null
for ($i = 1; $i -le 6 -and $page -ne $PageSha; $i++) {
    Start-Sleep -Seconds 10
    try { $resp = Invoke-WebRequest -Uri "$StudioUrl/" -UseBasicParsing -TimeoutSec 20
          $page = [System.BitConverter]::ToString([System.Security.Cryptography.SHA256]::Create().ComputeHash($resp.RawContentStream.ToArray())).Replace('-', '').ToLower()
          $hz = (Invoke-WebRequest -Uri "$StudioUrl/healthz" -UseBasicParsing -TimeoutSec 20).StatusCode } catch { $page = 'error' }
}
$unsigned = $null
try { $u = Invoke-WebRequest -Uri "$StudioUrl/projects/$Project/ledger/setup" -Method Get -MaximumRedirection 0 -UseBasicParsing -TimeoutSec 30 -SkipHttpErrorCheck
      $unsigned = [int]$u.StatusCode } catch { $unsigned = "error" }
Say "Studio $rev health=$health; image ok=$($s3.properties.template.containers[0].image -eq $NewImage); only the image changed=$onlyImage; page $page; /healthz $hz; unsigned setup $unsigned"
$ok = ($health -eq 'Healthy' -and $s3.properties.template.containers[0].image -eq $NewImage -and $onlyImage -and $page -eq $PageSha -and $hz -eq 200 -and $unsigned -eq 401)
$receipt.studio = [ordered]@{ revision = $rev; health = $health; onlyImage = $onlyImage; page = $page; healthz = $hz; unsignedSetup = $unsigned }
$rs = Save-Receipt $(if ($ok) { 'PASS' } else { 'CHECK' })
Say "receipt r184-p11f-receipt-$Stamp.json sha256=$rs"
Say "RESULT: $(if ($ok) { 'PASS' } else { 'CHECK' }). Tell Claude 'done'."
} catch { Say "ERROR: $($_.Exception.Message)"; Say "RESULT: STOPPED at an error. Tell Claude 'done'."; exit 2 }
