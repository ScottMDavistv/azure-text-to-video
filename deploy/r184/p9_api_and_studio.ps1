<#
R184 P9 - API in ledger mode + Studio with the ledger approval screen. ONE script, one APPLY pause, auto-log.
Draft 2026-12-19 for Scott's run on 12-20. Source: branch claude/r184-capacity-ledger.
  API image : v43/1e5950bf27ef/api@sha256:300bdc77... (5758667, already in Production since P5b2)
  Studio    : context r184-studio-5489810.tar (a536c0e gateway + Studio, built with the 'r184' flags)

WHAT THIS DOES NOT DO: no render, no Fal call, no render key, no job start other than one check-only
probe, no StudioLiveJobs write, no change to the four R184 jobs or the writer. The ledger stays on the
synthetic inventory, so an approval cannot release paid work.

PHASE 1 - CHECKS (read-only):
  subscription; Docker linux/amd64; Studio context SHA-256; staging tag free; Production registry private;
  API: Multiple revision mode, live revision ca-textvideo-api-v44-pilot--r522-bc54864-closed at 100%,
       intake hard stop 'all'; API image digest present in Production; new revision suffix free;
  ledger values copied from job-r184-lane-long (writer URL, audience, account, environment, inventory
       and digest) and checked against the expected digest;
  API identity's grants on LvShotPayloads and LvLedgerS522 listed (HOLD if none on either);
  Studio: Single revision mode, current image recorded for rollback.
Then it PAUSES: say "ready" to Claude; after Claude confirms, type APPLY (anything else stops).

PHASE 2 - APPLY (stops at the first failure; registry bypass ALWAYS restored):
  A. build Studio from the context, check the page inside the image, push to staging, read the digest;
  B. import into Production by digest (bypass only for the import, then None, read back);
  C. API: new revision 'r184-300bdc7' at 0% traffic with the settings below; wait for Healthy;
  D. one check-only probe (collector job, command override, no secrets) calls the NEW revision only:
     no redirects followed; GET /health = 200; unsigned POST .../ledger-preview = 401 identity_required
     (ledger mode on, quote scope admitted); unsigned POST .../jobs = 503 studio_intake_paused (all other
     writes still closed). Nothing is written. The staged revision's settings (pinned writer URL and
     audience, inventory digest, intake, identity, no forbidden settings) are read back before the probe;
  E. traffic 100% to the new revision (old revision kept for rollback at 0%);
  F. Studio -> new image + STUDIO_ENABLE_R184_LEDGER=true; wait for Healthy; served page hash checked.
Writes r184-p9-log-<utc>.txt and r184-p9-receipt-<utc>.json (+ .sha256). Rollback commands are logged.

API settings added or changed (all others kept exactly):
  STUDIO_INTAKE_PAUSED all -> true, STUDIO_INTAKE_SCOPES=long-video-quotes (quote routes only; single-clip
  stays closed), ENABLE_V50_LONG_VIDEO_QUOTES/RESERVATIONS=true, ENABLE_V51_LONG_VIDEO_MODEL_QUOTES=true,
  V50 limits 120 s / 12 shots / concurrency 1 / 1200 cents (Scott 12-19), V52_LONG_VIDEO_LEDGER_TABLE=LvLedgerS522,
  V52_LONG_VIDEO_REQUIRE_LEDGER_SPLIT=true, R184_LONG_VIDEO_MODE=1, LEDGER_* (from the lane job), LEDGER_PROTOCOL=3,
  LEDGER_PAYLOAD_STORAGE_ACCOUNT=stvrprod41fbffdc, LEDGER_PAYLOAD_TABLE=LvShotPayloads.

Run:  pwsh -ExecutionPolicy Bypass -File .\p9_api_and_studio.ps1
#>
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rt = 'rg-textvideo-r4-window'
$Stg = 'acrtextvideo1794671698'; $StgReg = "$Stg.azurecr.io"
$StgId = "/subscriptions/$SubId/resourceGroups/rg-textvideo-dev/providers/Microsoft.ContainerRegistry/registries/$Stg"
$Prod = 'acrv437adb5497afca'; $ProdReg = "$Prod.azurecr.io"
$ApiApp = 'ca-textvideo-api-v44-pilot'; $ApiLive = 'ca-textvideo-api-v44-pilot--r522-bc54864-closed'
$ApiImage = "$ProdReg/v43/1e5950bf27ef/api@sha256:300bdc77378004de00fcc8c730c6b48aaee608c531aedab5129afd65a7fad2e9"
$ApiSuffix = 'r184-300bdc7'; $ApiNew = "$ApiApp--$ApiSuffix"
$ApiClientId = 'd837c2fd-1c11-447a-9efa-fea08454f112'; $ApiPrincipal = '7d8095ae-422d-4a7e-817b-23be11f340ad'
$StudioApp = 'ca-textvideo-studio-v44-pilot'
$StudioRepo = 'v43/bc54864a6f2a/studio'; $StudioTag = 'r184-5489810'
$TarName = 'r184-studio-5489810.tar'; $TarSha = '6fca3f56ee1203c12a3350383cfbacd6cf650a26c161b849e0262d0d962eacf5'
$PageSha = 'bbf1c9c341294e0397d592ff5dcbfbb5c7104cbf19dfd4afb5b35caf98ec78f1'
$StudioUrl = 'https://ca-textvideo-studio-v44-pilot.livelystone-efc4330f.eastus.azurecontainerapps.io'
$LaneJob = 'job-r184-lane-long'; $ProbeJob = 'job-r184-collector'
$InventoryDigest = '837e2baf72387cbe7a0305de0d0fa07175fdf5042efd6988b9e2e26c2ef274f5'
$Storage = 'stvrprod41fbffdc'
# ChatGPT P9 High 1: the owner token's destination is pinned, not only copied (approved P6c writer).
$WriterApp = 'ca-vr-prod-ledger-writer'
$WriterUrl = 'https://ca-vr-prod-ledger-writer.internal.livelystone-efc4330f.eastus.azurecontainerapps.io'
$WriterAudience = 'api://b84822b9-6591-453f-ab57-3732c37f0af0'
$CopyFromLane = @('LEDGER_WRITER_URL', 'LEDGER_WRITER_AUDIENCE', 'LEDGER_ACCOUNT_FP', 'LEDGER_ENVIRONMENT',
                  'LEDGER_INVENTORY_JSON', 'LEDGER_INVENTORY_DIGEST', 'LEDGER_PROTOCOL')
$ApiAdd = [ordered]@{
    STUDIO_INTAKE_PAUSED = 'true'; STUDIO_INTAKE_SCOPES = 'long-video-quotes'
    ENABLE_V50_LONG_VIDEO_QUOTES = 'true'; ENABLE_V50_LONG_VIDEO_RESERVATIONS = 'true'
    ENABLE_V51_LONG_VIDEO_MODEL_QUOTES = 'true'
    V50_LONG_VIDEO_MAX_TOTAL_SECONDS = '120'; V50_LONG_VIDEO_MAX_SHOTS = '12'
    V50_LONG_VIDEO_MAX_CONCURRENCY = '1'; V50_LONG_VIDEO_MAX_CENTS = '1200'
    V52_LONG_VIDEO_LEDGER_TABLE = 'LvLedgerS522'; V52_LONG_VIDEO_REQUIRE_LEDGER_SPLIT = 'true'
    R184_LONG_VIDEO_MODE = '1'
    LEDGER_PAYLOAD_STORAGE_ACCOUNT = $Storage; LEDGER_PAYLOAD_TABLE = 'LvShotPayloads'
}
# The API must never carry these (a Fal key, a render secret or the Dev quote lane).
$ApiForbidden = @('FAL_KEY', 'FAL_API_KEY', 'FAL_BILLING_KEY', 'FAL_REQUESTS_KEY', 'STUDIO_FAL_RENDER_SECRET_VERSION',
                  'V50_LONG_VIDEO_PROVIDER', 'ENABLE_V501_DEV_QUOTE_ONLY', 'ENABLE_V51_LONG_VIDEO_FIXTURE_MODEL', 'API_ACCESS_TOKEN')
$ArmApi = '2024-03-01'

$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p9-log-$Stamp.txt"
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

$probe = @'
import json, sys, urllib.request, urllib.error
# ChatGPT P9 High 2: no redirects, exact statuses AND exact machine-readable codes.
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None
opener = urllib.request.build_opener(NoRedirect)
base = sys.argv[1].rstrip("/")
P, Q = "00000000-0000-4000-8000-000000000001", "00000000-0000-4000-8000-000000000002"
def call(method, path):
    req = urllib.request.Request(base + path, method=method, data=(b"" if method == "POST" else None),
                                 headers={"Content-Length": "0"} if method == "POST" else {})
    try:
        with opener.open(req, timeout=20) as r:
            status, raw = r.status, r.read(4096)
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read(4096)
    except Exception as e:
        return [type(e).__name__, None]
    try:
        doc = json.loads(raw)
    except Exception:
        doc = None
    code = doc.get("detail", {}).get("code") if isinstance(doc, dict) and isinstance(doc.get("detail"), dict) else None
    return [status, code]
out = {"health": call("GET", "/health"),
       "preview_unsigned": call("POST", f"/projects/{P}/long-video/quotes/{Q}/ledger-preview"),
       "job_create_unsigned": call("POST", f"/projects/{P}/jobs")}
out["pass"] = (out["health"][0] == 200 and out["preview_unsigned"] == [401, "identity_required"]
               and out["job_create_unsigned"] == [503, "studio_intake_paused"])
print("R184P9PROBE " + json.dumps(out, sort_keys=True))
sys.exit(0 if out["pass"] else 1)
'@

$receipt = [ordered]@{ step = 'p9-api-and-studio'; utc = $Stamp }
try {
# ================================================================== PHASE 1
Say "== P9: PHASE 1 checks (read-only). Log: $Log =="
if ((az account show --query id -o tsv) -ne $SubId) { Stop-Here 'wrong subscription' }
$eng = docker version --format '{{.Server.Os}}/{{.Server.Arch}}' 2>$null
if ($LASTEXITCODE -ne 0 -or $eng -ne 'linux/amd64') { Stop-Here "Docker Desktop is not running a linux/amd64 engine ($eng)" }
Say "docker engine $eng"
$tar = Join-Path $PSScriptRoot $TarName
if (-not (Test-Path -LiteralPath $tar)) { Stop-Here "missing $tar" }
$h = (Get-FileHash -LiteralPath $tar -Algorithm SHA256).Hash.ToLower()
Say "sha256 $TarName = $h"
if ($h -ne $TarSha) { Stop-Here 'Studio context SHA-256 differs' }
$null = az acr repository show -n $Stg --image "${StudioRepo}:$StudioTag" --subscription $SubId --only-show-errors -o none 2>$null
if ($LASTEXITCODE -eq 0) { Stop-Here "staging already has ${StudioRepo}:$StudioTag" }
Say "staging ${StudioRepo}:$StudioTag is free"
$s0 = RegState
Say "Production registry: public=$($s0.public) bypass=$($s0.bypass) admin=$($s0.admin) anonymous=$($s0.anonymous)"
if (-not (IsPrivate $s0)) { Stop-Here 'Production registry is not private' }
$apiRepoDigest = ($ApiImage -split '@')[1]
$null = az acr repository show -n $Prod --image "v43/1e5950bf27ef/api@$apiRepoDigest" --subscription $SubId --only-show-errors -o none 2>$null
$apiInProd = ($LASTEXITCODE -eq 0)
Say "API image in Production registry: $apiInProd (a private-registry read may be refused from your PC; the revision start proves it)"

# API
$api = Rest 'get' "/subscriptions/$SubId/resourceGroups/$Rt/providers/Microsoft.App/containerApps/$ApiApp" $null
$mode = $api.properties.configuration.activeRevisionsMode
$traffic = @($api.properties.configuration.ingress.traffic)
Say "API mode=$mode latest=$($api.properties.latestRevisionName) traffic=$(($traffic | ForEach-Object { "$($_.revisionName)=$($_.weight)" }) -join ', ')"
if ($mode -ne 'Multiple') { Stop-Here 'API is not in Multiple revision mode' }
$live = @($traffic | Where-Object { $_.weight -gt 0 })
if ($live.Count -ne 1 -or $live[0].revisionName -ne $ApiLive -or $live[0].weight -ne 100) { Stop-Here "API traffic is not 100% on $ApiLive" }
if (@($traffic | Where-Object { $_.PSObject.Properties['latestRevision'] -and $_.latestRevision }).Count -ne 0) { Stop-Here 'API traffic follows latestRevision; a new revision would go live at once' }
$exists = Az-Json @('containerapp', 'revision', 'show', '-g', $Rt, '-n', $ApiApp, '--revision', $ApiNew, '--query', 'name') -AllowFail
if (-not (Failed $exists)) { Stop-Here "$ApiNew already exists" }
$containers = @($api.properties.template.containers)
if ($containers.Count -ne 1) { Stop-Here "API has $($containers.Count) containers" }
$apiEnv = EnvMap $containers[0].env
Say "API live image $($containers[0].image)"
if ((EnvVal $apiEnv 'STUDIO_INTAKE_PAUSED') -ne 'all') { Stop-Here 'API intake is not the hard stop (all); the plan assumed it is' }
if ((EnvVal $apiEnv 'AZURE_CLIENT_ID') -ne $ApiClientId) { Stop-Here 'API AZURE_CLIENT_ID differs' }
foreach ($n in $ApiForbidden) { if ($apiEnv.Contains($n)) { Stop-Here "API already has $n" } }
$receipt.apiBefore = [ordered]@{ image = $containers[0].image; liveRevision = $ApiLive; env = $containers[0].env }

# Ledger values: copied exactly from the lane job (same writer, same inventory)
$lane = Az-Json @('containerapp', 'job', 'show', '-g', $Rt, '-n', $LaneJob, '--query', 'properties.template.containers[0].env')
$laneEnv = EnvMap $lane
$ledger = [ordered]@{}
foreach ($n in $CopyFromLane) { $v = EnvVal $laneEnv $n; if (-not $v) { Stop-Here "$LaneJob has no $n" }; $ledger[$n] = $v }
if ($ledger.LEDGER_INVENTORY_DIGEST -ne $InventoryDigest) { Stop-Here 'inventory digest differs from the rehearsal inventory' }
if ($ledger.LEDGER_WRITER_URL -cne $WriterUrl) { Stop-Here "lane writer URL '$($ledger.LEDGER_WRITER_URL)' is not the pinned writer $WriterUrl" }
if ($ledger.LEDGER_WRITER_AUDIENCE -cne $WriterAudience) { Stop-Here 'lane writer audience is not the pinned audience' }
$wfq = Az-Json @('containerapp', 'show', '-g', $Rt, '-n', $WriterApp, '--query', '{fqdn:properties.configuration.ingress.fqdn,external:properties.configuration.ingress.external}')
if ("https://$($wfq.fqdn)" -cne $WriterUrl -or $wfq.external -ne $false) { Stop-Here "writer app ingress is $($wfq.fqdn) external=$($wfq.external), not the pinned internal writer" }
Say "writer pinned: $WriterUrl (matches $WriterApp internal ingress)"
$invHash = [System.BitConverter]::ToString([System.Security.Cryptography.SHA256]::Create().ComputeHash([System.Text.Encoding]::UTF8.GetBytes($ledger.LEDGER_INVENTORY_JSON))).Replace('-', '').ToLower()
Say "ledger: writer $($ledger.LEDGER_WRITER_URL), audience $($ledger.LEDGER_WRITER_AUDIENCE), account $($ledger.LEDGER_ACCOUNT_FP), env $($ledger.LEDGER_ENVIRONMENT), protocol $($ledger.LEDGER_PROTOCOL)"
Say "ledger: inventory digest $($ledger.LEDGER_INVENTORY_DIGEST) (JSON text sha256 $invHash, for the receipt)"

# API identity grants (read only)
$grants = @(Az-Json @('role', 'assignment', 'list', '--assignee-object-id', $ApiPrincipal, '--all', '--query',
    '[].{role:roleDefinitionName,scope:scope}'))
$gPay = @($grants | Where-Object { $_.scope -like '*/tables/LvShotPayloads' })
$gQuote = @($grants | Where-Object { $_.scope -like '*/tables/LvLedgerS522' })
foreach ($g in $gPay + $gQuote) { Say "API grant: '$($g.role)' on $(($g.scope -split '/')[-1])" }
if ($gPay.Count -eq 0) { Stop-Here 'the API identity has no grant on LvShotPayloads (P2/P3 should have given Row Creator)' }
if ($gQuote.Count -eq 0) { Stop-Here 'the API identity has no grant on LvLedgerS522; quote mint would fail. Tell Claude.' }
$receipt.apiGrants = $gPay + $gQuote

# Studio
$studio = Az-Json @('containerapp', 'show', '-g', $Rt, '-n', $StudioApp, '--query',
    '{mode:properties.configuration.activeRevisionsMode,image:properties.template.containers[0].image,env:properties.template.containers[0].env,latest:properties.latestRevisionName}')
$studioEnv = EnvMap $studio.env
Say "Studio mode=$($studio.mode) image=$($studio.image) revision=$($studio.latest)"
Say "Studio quotes=$(EnvVal $studioEnv 'STUDIO_ENABLE_LONG_VIDEO_QUOTES') export=$(EnvVal $studioEnv 'STUDIO_ENABLE_LONG_VIDEO_EXPORT') r184=$(EnvVal $studioEnv 'STUDIO_ENABLE_R184_LEDGER')"
if ((EnvVal $studioEnv 'STUDIO_ENABLE_LONG_VIDEO_QUOTES') -ne 'true') { Stop-Here 'Studio quotes flag is not on (expected the 5.2.2 pilot Studio)' }
if ($studio.image -notlike "$ProdReg/$StudioRepo@sha256:*") { Stop-Here 'Studio image is not in the expected repository' }
$receipt.studioBefore = [ordered]@{ image = $studio.image; revision = $studio.latest; mode = $studio.mode }

Say 'PLAN: API new revision at 0% -> probe -> 100%; Studio image swap + STUDIO_ENABLE_R184_LEDGER=true.'
Say ('PLAN API settings: ' + (($ApiAdd.Keys | ForEach-Object { "$_=$($ApiAdd[$_])" }) -join '; ') + '; LEDGER_* from the lane job')
Say 'PHASE 1 PASS. Nothing has been changed.'
Say 'Send Claude the word "ready". After Claude confirms, type APPLY here. Anything else stops.'
$answer = Read-Host 'Type APPLY to continue'
Add-Content -LiteralPath $Log -Value "operator answered: $answer" -Encoding utf8
if ($answer -cne 'APPLY') { Say 'RESULT: STOPPED BY OPERATOR - nothing was changed.'; exit 0 }

# ================================================================== PHASE 2
Say '== PHASE 2 apply =='
# A. Studio build + push
$ctx = Join-Path $PSScriptRoot 'build-r184-studio-5489810'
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
$local = 'r184-studio:local-5489810'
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

# C. API new revision at 0%
$newEnv = [System.Collections.ArrayList]::new()
foreach ($e in @($containers[0].env | Where-Object { $_ })) {
    if ($ApiAdd.Contains($e.name) -or $ledger.Contains($e.name)) { continue }
    [void]$newEnv.Add($e)
}
foreach ($k in $ApiAdd.Keys) { [void]$newEnv.Add([ordered]@{ name = $k; value = $ApiAdd[$k] }) }
foreach ($k in $ledger.Keys) { [void]$newEnv.Add([ordered]@{ name = $k; value = $ledger[$k] }) }
$tpl = $api.properties.template
$tpl.containers[0].image = $ApiImage
$tpl.containers[0].env = @($newEnv)
if ($tpl.PSObject.Properties['revisionSuffix']) { $tpl.revisionSuffix = $ApiSuffix } else { $tpl | Add-Member -NotePropertyName revisionSuffix -NotePropertyValue $ApiSuffix }
# Template only: the traffic list names $ApiLive explicitly (checked in phase 1), so the new revision starts at 0%.
$patch = @{ properties = @{ template = $tpl } }
$null = Rest 'patch' "/subscriptions/$SubId/resourceGroups/$Rt/providers/Microsoft.App/containerApps/$ApiApp" $patch
Say "API: requested revision $ApiNew (traffic kept 100% on $ApiLive)"
$st = Wait-Revision $ApiApp $ApiNew
Say "API $ApiNew health=$($st.health) running=$($st.running) provisioning=$($st.provisioning)"
$api2 = Rest 'get' "/subscriptions/$SubId/resourceGroups/$Rt/providers/Microsoft.App/containerApps/$ApiApp" $null
$t2 = @($api2.properties.configuration.ingress.traffic | Where-Object { $_.weight -gt 0 })
Say "API traffic now: $(($t2 | ForEach-Object { "$($_.revisionName)=$($_.weight)" }) -join ', ')"
if ($t2.Count -ne 1 -or $t2[0].revisionName -ne $ApiLive) { Stop-Here "API traffic moved unexpectedly. ROLLBACK: az containerapp ingress traffic set -g $Rt -n $ApiApp --revision-weight $ApiLive=100" }
if (-not $st -or $st.health -ne 'Healthy') { Stop-Here "$ApiNew is not Healthy (it has 0% traffic; live API unchanged)" }
# ChatGPT P9 High 1: read the STAGED revision back before any traffic moves.
$rv = Az-Json @('containerapp', 'revision', 'show', '-g', $Rt, '-n', $ApiApp, '--revision', $ApiNew, '--query', 'properties.template.containers[0]')
$rvEnv = EnvMap $rv.env
$want = [ordered]@{ LEDGER_WRITER_URL = $WriterUrl; LEDGER_WRITER_AUDIENCE = $WriterAudience; LEDGER_INVENTORY_DIGEST = $InventoryDigest
                    R184_LONG_VIDEO_MODE = '1'; STUDIO_INTAKE_PAUSED = 'true'; STUDIO_INTAKE_SCOPES = 'long-video-quotes'; AZURE_CLIENT_ID = $ApiClientId }
$diff = @($want.Keys | Where-Object { (EnvVal $rvEnv $_) -cne $want[$_] })
$forb = @($ApiForbidden | Where-Object { $rvEnv.Contains($_) })
Say "staged revision readback: image ok=$($rv.image -eq $ApiImage); differing=$($diff -join ',') forbidden=$($forb -join ',')"
if ($rv.image -ne $ApiImage -or $diff.Count -ne 0 -or $forb.Count -ne 0) { Stop-Here "staged revision settings differ (0% traffic; live API unchanged)" }
$receipt.apiRevision = [ordered]@{ name = $ApiNew; image = $ApiImage; state = $st; settingsAdded = $ApiAdd; ledgerFromLane = @($ledger.Keys); pinnedWriter = $WriterUrl }

# D. probe the new revision only
$fqdn = (Az-Json @('containerapp', 'revision', 'show', '-g', $Rt, '-n', $ApiApp, '--revision', $ApiNew, '--query', 'properties.fqdn'))
if (-not $fqdn) { Stop-Here "no FQDN for $ApiNew" }
$pj = Az-Json @('containerapp', 'job', 'show', '-g', $Rt, '-n', $ProbeJob, '--query', '{id:id,c:properties.template.containers[0]}')
$body = @{ containers = @([ordered]@{ name = $pj.c.name; image = $pj.c.image; command = @('python', '-c', $probe, "https://$fqdn")
                                      resources = [ordered]@{ cpu = 0.5; memory = '1Gi' }; env = @() }) }
$bf = [System.IO.Path]::GetTempFileName()
try { $body | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $bf -Encoding utf8NoBOM
      $ex = Az-Json @('rest', '--method', 'post', '--url', "https://management.azure.com$($pj.id)/start?api-version=$ArmApi", '--body', "@$bf") }
finally { Remove-Item $bf -ErrorAction SilentlyContinue }
$exName = [string]$ex.name; $status = $null
for ($i = 1; $i -le 30; $i++) {
    Start-Sleep -Seconds 10
    $sx = Az-Json @('containerapp', 'job', 'execution', 'show', '-g', $Rt, '-n', $ProbeJob, '--job-execution-name', $exName, '--query', 'properties.status') -AllowFail
    if (-not (Failed $sx)) { $status = [string]$sx; if ($status -in @('Succeeded', 'Failed', 'Stopped', 'Degraded')) { break } }
}
$pline = $null
for ($i = 1; $i -le 3 -and -not $pline; $i++) {
    $lt = Az-Text @('containerapp', 'job', 'logs', 'show', '-g', $Rt, '-n', $ProbeJob, '--execution', $exName, '--container', $pj.c.name, '--tail', '30', '--format', 'text')
    $pline = @($lt -split "`n" | Where-Object { $_ -match 'R184P9PROBE' }) | Select-Object -Last 1
    if (-not $pline) { Start-Sleep -Seconds 10 }
}
Say "probe $exName status=$status"
if ($pline) { Say "    $($pline.Trim())" }
$receipt.probe = [ordered]@{ execution = $exName; status = $status; line = $(if ($pline) { $pline.Trim() }) }
# ChatGPT P9 re-review High 2: traffic moves only on Succeeded AND the parsed probe evidence of THIS execution.
$evidence = $false
if ($pline) {
    try {
        $pj2 = ($pline.Trim() -replace '^.*?R184P9PROBE\s+', '') | ConvertFrom-Json
        $evidence = ($pj2.pass -eq $true -and
            @($pj2.health)[0] -eq 200 -and
            @($pj2.preview_unsigned)[0] -eq 401 -and @($pj2.preview_unsigned)[1] -ceq 'identity_required' -and
            @($pj2.job_create_unsigned)[0] -eq 503 -and @($pj2.job_create_unsigned)[1] -ceq 'studio_intake_paused')
    } catch { $evidence = $false }
}
$receipt.probe.evidence = $evidence
Say "probe evidence parsed and exact: $evidence"
if ($status -ne 'Succeeded' -or -not $evidence) { Stop-Here "the new API revision did not pass the probe with exact evidence (0% traffic; live API unchanged). Optional cleanup: az containerapp revision deactivate -g $Rt -n $ApiApp --revision $ApiNew" }

# E. traffic
Az-Json @('containerapp', 'ingress', 'traffic', 'set', '-g', $Rt, '-n', $ApiApp, '--revision-weight', "$ApiNew=100", "$ApiLive=0") | Out-Null
$api3 = Rest 'get' "/subscriptions/$SubId/resourceGroups/$Rt/providers/Microsoft.App/containerApps/$ApiApp" $null
$t3 = @($api3.properties.configuration.ingress.traffic | Where-Object { $_.weight -gt 0 })
Say "API traffic now: $(($t3 | ForEach-Object { "$($_.revisionName)=$($_.weight)" }) -join ', ')"
Say "ROLLBACK API: az containerapp ingress traffic set -g $Rt -n $ApiApp --revision-weight $ApiLive=100 $ApiNew=0"
if ($t3.Count -ne 1 -or $t3[0].revisionName -ne $ApiNew -or $t3[0].weight -ne 100) { Stop-Here 'API traffic read-back differs' }

# F. Studio
Az-Json @('containerapp', 'update', '-g', $Rt, '-n', $StudioApp, '--image', $StudioImage, '--set-env-vars', 'STUDIO_ENABLE_R184_LEDGER=true', '--query', 'id') | Out-Null
$sl = (Az-Json @('containerapp', 'show', '-g', $Rt, '-n', $StudioApp, '--query', 'properties.latestRevisionName'))
$ss = Wait-Revision $StudioApp $sl
Say "Studio $sl health=$($ss.health) running=$($ss.running) provisioning=$($ss.provisioning)"
Say "ROLLBACK Studio: az containerapp update -g $Rt -n $StudioApp --image $($studio.image) --remove-env-vars STUDIO_ENABLE_R184_LEDGER"
$page = $null; $hz = $null
for ($i = 1; $i -le 6 -and $page -ne $PageSha; $i++) {
    Start-Sleep -Seconds 10
    try { $resp = Invoke-WebRequest -Uri "$StudioUrl/" -UseBasicParsing -TimeoutSec 20
          $page = [System.BitConverter]::ToString([System.Security.Cryptography.SHA256]::Create().ComputeHash($resp.RawContentStream.ToArray())).Replace('-', '').ToLower()
          $hz = (Invoke-WebRequest -Uri "$StudioUrl/healthz" -UseBasicParsing -TimeoutSec 20).StatusCode } catch { $page = "error: $($_.Exception.Message)" }
}
Say "served page sha256 $page (expected $PageSha); /healthz $hz"
$receipt.studio = [ordered]@{ image = $StudioImage; revision = $sl; state = $ss; servedPage = $page; healthz = $hz }

$ok = ($ss -and $ss.health -eq 'Healthy' -and $page -eq $PageSha -and $hz -eq 200)
$receipt.result = $(if ($ok) { 'PASS' } else { 'CHECK' })
$receipt.rollback = @("az containerapp ingress traffic set -g $Rt -n $ApiApp --revision-weight $ApiLive=100 $ApiNew=0",
                      "az containerapp update -g $Rt -n $StudioApp --image $($studio.image) --remove-env-vars STUDIO_ENABLE_R184_LEDGER")
$rp = Join-Path (Get-Location) "r184-p9-receipt-$Stamp.json"
$receipt | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath $rp -Encoding utf8NoBOM
$rs = (Get-FileHash -LiteralPath $rp -Algorithm SHA256).Hash.ToLower()
"$rs  $(Split-Path $rp -Leaf)" | Set-Content -LiteralPath "$rp.sha256" -Encoding ascii
Say "receipt $(Split-Path $rp -Leaf) sha256=$rs"
Say "RESULT: $($receipt.result). Tell Claude 'done'."
} catch {
    Say "ERROR: $($_.Exception.Message)"
    Say "RESULT: STOPPED at an error. Tell Claude 'done'."
    exit 2
}
