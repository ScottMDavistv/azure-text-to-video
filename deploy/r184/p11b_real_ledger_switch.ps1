<#
R184 P11b - switch the R184 path from the SYNTHETIC rehearsal ledger to the REAL Fal ledger, create its account row
(create-only), and turn on the owner's Ledger setup page. Source eec3557 (ChatGPT APPROVED 12-22). Needs the P11a
receipt (images already in Production).

WHAT THIS DOES NOT DO: no render, no Fal spend, no Fal key, no render-key grant, no job schedule, no StudioLiveJobs
write, no owner ledger command (cutover, scope, freeze, activation stay with Scott in Studio). Intake stays paused;
only the quote and ledger-setup routes are admitted. The quote table stays LvLedgerS522 (decision in the runbook).

Real ledger inventory (one entry; same writer audience, identity and storage):
  account fal-e4485d481c5bbf538b79d0fa (team dev-render), environment prod, table LvCapF184, synthetic false
  digest ad570deb0db39180ca647172766cb52106989b48b8e1373e32c4e07ed676e408 (was 837e2baf... synthetic)

PHASE 1 - CHECKS (read-only; stops on any drift):
  subscription; P11a receipt + .sha256 (PASS, commit eec3557, three Production references);
  writer: Single mode, current image and the exact synthetic inventory/account, no LEDGER_INIT_ACCOUNT,
    internal ingress at the pinned FQDN; the writer identity has Storage Table Data Contributor on LvCapF184;
    the LvCapF184 table exists;
  four jobs: Manual, worker ca8ed7b5..., synthetic account and digest, no render-key version;
  API: Multiple mode, 100% on --r184-300bdc7-src (current image), intake paused with scope long-video-quotes,
    R184 mode on, no setup flag yet; new revision name free;
  Studio: current P9e image, owner-synthetic, R184 ledger flag on, setup flag absent.
Then it PAUSES: say "ready" to Claude; after Claude confirms, type APPLY (anything else stops).

PHASE 2 - APPLY (stops at the first failure; rollback commands are logged as it goes):
  A. writer revision r184-eec3557-f: new writer image, real inventory/account, LEDGER_INIT_ACCOUNT=<real account>;
     wait Healthy; read its log line {"ledger":"init-account","account":...,"result":"created"|"exists"};
  B. writer revision r184-eec3557-f2: the same without LEDGER_INIT_ACCOUNT; wait Healthy;
  C. four jobs: LEDGER_ACCOUNT_FP / LEDGER_INVENTORY_JSON / LEDGER_INVENTORY_DIGEST set to the real values (image and
     every other setting unchanged, still Manual); one check-only execution per job (settings, its own token and
     role, writer protocol AND inventory digest via /healthz);
  D. API revision r184-eec3557 at 0%: new API image, LEDGER_* copied from the updated lane job,
     R184_LEDGER_SETUP=1, STUDIO_INTAKE_SCOPES=long-video-quotes,ledger-setup; staged settings read back; one
     check-only probe (collector job, command override, no secrets, no redirects) against the NEW revision:
       /health 200; unsigned setup preview, setup status and setup stop = 401 identity_required;
       unsigned quote ledger-preview = 401 identity_required; unsigned job create = 503 studio_intake_paused;
       writer /healthz ok with the real inventory digest and protocol 3;
     traffic 100% to it only on that exact parsed evidence (old revision kept at 0%);
  E. Studio: new image + STUDIO_ENABLE_R184_SETUP=true (all else unchanged); Healthy; served page hash;
     unsigned setup status through the gateway is refused (401).
Writes r184-p11b-log-<utc>.txt and r184-p11b-receipt-<utc>.json (+ .sha256).

Run:  pwsh -ExecutionPolicy Bypass -File .\p11b_real_ledger_switch.ps1 -P11aReceipt .\r184-p11a-receipt-<utc>.json
#>
param([Parameter(Mandatory = $true)][string]$P11aReceipt)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rt = 'rg-textvideo-r4-window'
$StorageRg = 'rg-video-render-prod-foundation'; $Storage = 'stvrprod41fbffdc'
$ProdReg = 'acrv437adb5497afca.azurecr.io'
$Commit = 'eec3557ef93a7336c34e9567ccb5201fbe59dc8f'
$WriterApp = 'ca-vr-prod-ledger-writer'; $WriterIdentity = 'id-vr-prod-ledger-writer'
$WriterUrl = 'https://ca-vr-prod-ledger-writer.internal.livelystone-efc4330f.eastus.azurecontainerapps.io'
$WriterAudience = 'api://b84822b9-6591-453f-ab57-3732c37f0af0'
$WriterOldImage = "$ProdReg/v43/1e5950bf27ef/ledger-writer@sha256:812452c800a9d39e0465ca01d97ad1af0f9ab664c5b71c0300a5444b31725af6"
$WorkerImage = "$ProdReg/v43/1e5950bf27ef/worker@sha256:ca8ed7b55e76583a07a94c0105d5ca7398296d5b4670f78186bc480d58d9b39c"
$ApiApp = 'ca-textvideo-api-v44-pilot'; $ApiLive = 'ca-textvideo-api-v44-pilot--r184-300bdc7-src'
$ApiOldImage = "$ProdReg/v43/1e5950bf27ef/api@sha256:300bdc77378004de00fcc8c730c6b48aaee608c531aedab5129afd65a7fad2e9"
$ApiSuffix = 'r184-eec3557'; $ApiNew = "$ApiApp--$ApiSuffix"
$ApiClientId = 'd837c2fd-1c11-447a-9efa-fea08454f112'
$StudioApp = 'ca-textvideo-studio-v44-pilot'
$StudioOldImage = "$ProdReg/v43/bc54864a6f2a/studio@sha256:d4875340fd836c196f8d811db41ea7010aa0afb17c90a24760624e18f5483874"
$StudioUrl = 'https://ca-textvideo-studio-v44-pilot.livelystone-efc4330f.eastus.azurecontainerapps.io'
$PageSha = '8003587d624edf4bfd0c40272cf591553ceb6465edb372266e837d3331f75f72'
$Project = '2f5544c3-264e-42d4-8efc-89dd73a22f16'
$Jobs = [ordered]@{ collector = 'job-r184-collector'; lane = 'job-r184-lane-long'; settle = 'job-r184-settlement'; adopter = 'job-r184-adopter' }
$LaneJob = 'job-r184-lane-long'; $ProbeJob = 'job-r184-collector'
$OldAccount = 'synthetic-r184-rehearsal'
$OldDigest = '837e2baf72387cbe7a0305de0d0fa07175fdf5042efd6988b9e2e26c2ef274f5'
$OldInventory = '[{"account":"synthetic-r184-rehearsal","audience":"api://b84822b9-6591-453f-ab57-3732c37f0af0","environment":"prod","identity":"8b81bbc9-0802-46e1-a419-7745137a75c2","storageAccount":"stvrprod41fbffdc","synthetic":true,"table":"LvCapS184"}]'
$NewAccount = 'fal-e4485d481c5bbf538b79d0fa'
$NewDigest = 'ad570deb0db39180ca647172766cb52106989b48b8e1373e32c4e07ed676e408'
$NewInventory = '[{"account":"fal-e4485d481c5bbf538b79d0fa","audience":"api://b84822b9-6591-453f-ab57-3732c37f0af0","environment":"prod","identity":"8b81bbc9-0802-46e1-a419-7745137a75c2","storageAccount":"stvrprod41fbffdc","synthetic":false,"table":"LvCapF184"}]'
$CopyFromLane = @('LEDGER_WRITER_URL', 'LEDGER_WRITER_AUDIENCE', 'LEDGER_ACCOUNT_FP', 'LEDGER_ENVIRONMENT',
                  'LEDGER_INVENTORY_JSON', 'LEDGER_INVENTORY_DIGEST', 'LEDGER_PROTOCOL')
$SetupSettings = [ordered]@{ R184_LEDGER_SETUP = '1'; STUDIO_INTAKE_SCOPES = 'long-video-quotes,ledger-setup' }
$ApiForbidden = @('FAL_KEY', 'FAL_API_KEY', 'FAL_BILLING_KEY', 'FAL_REQUESTS_KEY', 'STUDIO_FAL_RENDER_SECRET_VERSION',
                  'V50_LONG_VIDEO_PROVIDER', 'ENABLE_V501_DEV_QUOTE_ONLY', 'ENABLE_V51_LONG_VIDEO_FIXTURE_MODEL', 'API_ACCESS_TOKEN')
$ArmApi = '2024-03-01'

$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p11b-log-$Stamp.txt"
function Say($m) { $line = "[{0:u}] {1}" -f (Get-Date).ToUniversalTime(), $m; Write-Host $line; Add-Content -LiteralPath $Log -Value $line -Encoding utf8 }
$Phase2 = $false
function Stop-Here($m) { Say "STOP: $m"; if ($Phase2) { try { $null = Save-Receipt "STOPPED: $m" } catch {} }; Say "RESULT: STOPPED. Tell Claude 'done'."; exit 2 }
function Pin([string[]]$A) {
    # ChatGPT P11 kit H3: every CLI call names the subscription (az rest calls carry it in the URL)
    if ($A[0] -ne 'rest' -and $A -notcontains '--subscription') { return @($A + @('--subscription', $SubId)) }
    return $A
}
function Az-Json([string[]]$A, [switch]$AllowFail) {
    $A = Pin $A
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --output json --only-show-errors 2>$errFile; $code = $LASTEXITCODE
          $err = Get-Content -Raw -Path $errFile -ErrorAction SilentlyContinue }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { if ($AllowFail) { return [pscustomobject]@{ failed = $true; error = "$err" } }
                       throw "az $($A[0..([Math]::Min(3,$A.Count-1))] -join ' ') failed: $err" }
    $t = ($out | Out-String).Trim(); if (-not $t) { return $null }; return ($t | ConvertFrom-Json)
}
function Az-Text([string[]]$A) {
    $A = Pin $A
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
function Copy-Deep($o) { if ($null -eq $o) { return $null }; return ($o | ConvertTo-Json -Depth 40 | ConvertFrom-Json) }
function Snap($o) { return ($o | ConvertTo-Json -Depth 40 -Compress) }
function Save-Receipt($result) {
    # ChatGPT P11 kit H1: a partial receipt (with rollback commands) is on disk before and after each mutation
    $receipt.result = $result
    $rp = Join-Path (Get-Location) "r184-p11b-receipt-$Stamp.json"
    $receipt | ConvertTo-Json -Depth 14 | Set-Content -LiteralPath $rp -Encoding utf8NoBOM
    $rs = (Get-FileHash -LiteralPath $rp -Algorithm SHA256).Hash.ToLower()
    "$rs  $(Split-Path $rp -Leaf)" | Set-Content -LiteralPath "$rp.sha256" -Encoding ascii
    return $rs
}
function EnvMap($list) { $m = [ordered]@{}; foreach ($e in @($list | Where-Object { $_ })) { $m[$e.name] = $e }; return $m }
function EnvVal($map, $n) { if ($map.Contains($n) -and $map[$n].PSObject.Properties['value']) { return [string]$map[$n].value }; return $null }
function Env-With($list, $set, [string[]]$remove) {
    # every existing entry kept exactly (values and secretRefs), except the names being set or removed
    $out = [System.Collections.ArrayList]::new()
    foreach ($e in @($list | Where-Object { $_ })) { if ($set.Contains($e.name) -or ($remove -contains $e.name)) { continue }; [void]$out.Add($e) }
    foreach ($k in $set.Keys) { [void]$out.Add([ordered]@{ name = $k; value = $set[$k] }) }
    return @($out)
}
function Env-Diff($a, $b) {
    $ma = EnvMap $a; $mb = EnvMap $b
    return @(@($ma.Keys) + @($mb.Keys) | Select-Object -Unique | Where-Object {
        $x = $(if ($ma.Contains($_)) { $ma[$_] | ConvertTo-Json -Compress -Depth 5 } else { '' })
        $y = $(if ($mb.Contains($_)) { $mb[$_] | ConvertTo-Json -Compress -Depth 5 } else { '' })
        $x -cne $y })
}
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
    if (Failed $st) { return $null }                   # strict mode: never read .health off an error object
    return $st
}
function AppPath($app) { return "/subscriptions/$SubId/resourceGroups/$Rt/providers/Microsoft.App/containerApps/$app" }
function JobPath($job) { return "/subscriptions/$SubId/resourceGroups/$Rt/providers/Microsoft.App/jobs/$job" }
function Run-Once($jobName, $container, $image, $command, $envList, $marker) {
    # one execution with a command override; returns status and the last log line carrying $marker
    $j = Az-Json @('containerapp', 'job', 'show', '-g', $Rt, '-n', $jobName, '--query', 'id')
    $body = @{ containers = @([ordered]@{ name = $container; image = $image; command = $command
                                          resources = [ordered]@{ cpu = 0.5; memory = '1Gi' }; env = @($envList) }) }
    $bf = [System.IO.Path]::GetTempFileName()
    try { $body | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $bf -Encoding utf8NoBOM
          $ex = Az-Json @('rest', '--method', 'post', '--url', "https://management.azure.com$j/start?api-version=$ArmApi", '--body', "@$bf") }
    finally { Remove-Item $bf -ErrorAction SilentlyContinue }
    $exName = [string]$ex.name; $status = $null
    for ($i = 1; $i -le 30; $i++) {
        Start-Sleep -Seconds 10
        $sx = Az-Json @('containerapp', 'job', 'execution', 'show', '-g', $Rt, '-n', $jobName, '--job-execution-name', $exName, '--query', 'properties.status') -AllowFail
        if (-not (Failed $sx)) { $status = [string]$sx; if ($status -in @('Succeeded', 'Failed', 'Stopped', 'Degraded')) { break } }
    }
    $line = $null
    for ($i = 1; $i -le 4 -and -not $line; $i++) {
        $lt = Az-Text @('containerapp', 'job', 'logs', 'show', '-g', $Rt, '-n', $jobName, '--execution', $exName, '--container', $container, '--tail', '40', '--format', 'text')
        $line = @($lt -split "`n" | Where-Object { $_ -match $marker }) | Select-Object -Last 1
        if (-not $line) { Start-Sleep -Seconds 15 }
    }
    return [ordered]@{ execution = $exName; status = $status; line = $(if ($line) { $line.Trim() }) }
}
function Parse-Line($line, $marker) {
    if (-not $line) { return $null }
    try { return (($line -replace "^.*?$marker\s+", '') | ConvertFrom-Json) } catch { return $null }
}
function EnvList($container) {
    return @($container.env | Where-Object { $_ } | ForEach-Object { $e = [ordered]@{ name = $_.name }
             foreach ($p in @('value', 'secretRef')) { if ($_.PSObject.Properties[$p]) { $e[$p] = $_.PSObject.Properties[$p].Value } }; $e })
}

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
        assert os.environ.get("LEDGER_PAYLOAD_TABLE") == "LvShotPayloads"
    out["account"] = os.environ["LEDGER_ACCOUNT_FP"]
    out["inventoryDigest"] = os.environ["LEDGER_INVENTORY_DIGEST"]
    out["settings"] = "ok"
    tok = managed_identity_credential(s.client_id, os.environ).get_token(s.audience + "/.default").token
    claims = json.loads(base64.urlsafe_b64decode(tok.split(".")[1] + "=="))
    out["roles"] = claims.get("roles")
    connect(os.environ)
    out["writer"] = "protocol and inventory ok"
    out["pass"] = True
except Exception as exc:
    out["pass"], out["error"] = False, type(exc).__name__ + ": " + str(exc)[:200]
print("R184P11CHECK " + json.dumps(out, sort_keys=True))
sys.exit(0 if out["pass"] else 1)
'@

$probe = @'
import json, sys, urllib.request, urllib.error
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None
opener = urllib.request.build_opener(NoRedirect)
base, writer, digest = sys.argv[1].rstrip("/"), sys.argv[2].rstrip("/"), sys.argv[3]
P, Q = "00000000-0000-4000-8000-000000000001", "00000000-0000-4000-8000-000000000002"
def call(method, url):
    req = urllib.request.Request(url, method=method, data=(b"" if method == "POST" else None),
                                 headers={"Content-Length": "0"} if method == "POST" else {})
    try:
        with opener.open(req, timeout=20) as r:
            status, raw = r.status, r.read(4096)
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read(4096)
    except Exception as e:
        return [type(e).__name__, None, None]
    try:
        doc = json.loads(raw)
    except Exception:
        doc = None
    return [status, doc]
def code(r):
    d = r[1]
    return d["detail"].get("code") if isinstance(d, dict) and isinstance(d.get("detail"), dict) else None
out = {}
h = call("GET", base + "/health"); out["health"] = [h[0]]
for name, method, path in (("setup_preview", "POST", f"/projects/{P}/ledger/setup/freeze-for-baseline/preview"),
                           ("setup_status", "GET", f"/projects/{P}/ledger/setup"),
                           ("setup_stop", "POST", f"/projects/{P}/ledger/setup/stop"),
                           ("quote_preview", "POST", f"/projects/{P}/long-video/quotes/{Q}/ledger-preview"),
                           ("job_create", "POST", f"/projects/{P}/jobs")):
    r = call(method, base + path); out[name] = [r[0], code(r)]
w = call("GET", writer + "/healthz")
wd = w[1] if isinstance(w[1], dict) else {}
out["writer"] = [w[0], wd.get("ok") is True, wd.get("inventory") == digest, str(wd.get("protocol", "")).startswith("3")]
out["pass"] = (out["health"] == [200]
               and all(out[n] == [401, "identity_required"] for n in ("setup_preview", "setup_status", "setup_stop", "quote_preview"))
               and out["job_create"] == [503, "studio_intake_paused"]
               and out["writer"] == [200, True, True, True])
print("R184P11PROBE " + json.dumps(out, sort_keys=True))
sys.exit(0 if out["pass"] else 1)
'@

$receipt = [ordered]@{ step = 'p11b-real-ledger-switch'; utc = $Stamp; commit = $Commit; newInventoryDigest = $NewDigest; rollback = @() }
try {
# ================================================================== PHASE 1
Say "== P11b PHASE 1 (read-only). Log: $Log =="
if ((az account show --subscription $SubId --query id -o tsv) -ne $SubId) { Stop-Here 'cannot read the Video Render subscription' }
if (-not (Test-Path -LiteralPath $P11aReceipt) -or -not (Test-Path -LiteralPath "$P11aReceipt.sha256")) { Stop-Here "missing $P11aReceipt or its .sha256" }
$want = ((Get-Content -LiteralPath "$P11aReceipt.sha256" -Raw).Trim() -split '\s+')[0]
$got = (Get-FileHash -LiteralPath $P11aReceipt -Algorithm SHA256).Hash.ToLower()
if ($got -ne $want) { Stop-Here 'P11a receipt SHA-256 differs from its .sha256' }
$ra = Get-Content -LiteralPath $P11aReceipt -Raw | ConvertFrom-Json
if ($ra.step -ne 'p11a-images' -or $ra.result -ne 'PASS' -or $ra.commit -ne $Commit) { Stop-Here 'P11a receipt is not a PASS for eec3557' }
$WriterImage = [string]$ra.production.writer; $ApiImage = [string]$ra.production.api; $StudioImage = [string]$ra.production.studio
foreach ($p in @(@($WriterImage, 'v43/1e5950bf27ef/ledger-writer'), @($ApiImage, 'v43/1e5950bf27ef/api'), @($StudioImage, 'v43/bc54864a6f2a/studio'))) {
    if ($p[0] -notmatch "^$([regex]::Escape("$ProdReg/$($p[1])"))@sha256:[0-9a-f]{64}$") { Stop-Here "P11a reference $($p[0]) is not a Production digest reference" }
}
Say "P11a receipt ${got}: writer $WriterImage; api $ApiImage; studio $StudioImage"
$receipt.p11aReceiptSha256 = $got

# writer
$writer = Rest 'get' (AppPath $WriterApp) $null
$writerSnap = Snap @($writer.properties.template, $writer.properties.configuration)     # incl. Single mode + internal ingress (H3 r2)
$writerCfgSnap = Snap $writer.properties.configuration
$writerEnv0 = Copy-Deep $writer.properties.template.containers[0].env     # immutable before-state (H1)
$wc = @($writer.properties.template.containers)
if ($writer.properties.configuration.activeRevisionsMode -ne 'Single' -or $wc.Count -ne 1) { Stop-Here 'writer is not a single-container, Single-mode app' }
if ($wc[0].image -ne $WriterOldImage) { Stop-Here "writer image is $($wc[0].image), not the P6c image" }
$we = EnvMap $wc[0].env
if ((EnvVal $we 'LEDGER_ACCOUNT_FP') -cne $OldAccount -or (EnvVal $we 'LEDGER_INVENTORY') -cne $OldInventory) { Stop-Here 'writer is not on the exact synthetic inventory' }
if ($we.Contains('LEDGER_INIT_ACCOUNT')) { Stop-Here 'writer already has LEDGER_INIT_ACCOUNT' }
$ing = $writer.properties.configuration.ingress
if ("https://$($ing.fqdn)" -cne $WriterUrl -or $ing.external -ne $false) { Stop-Here 'writer ingress is not the pinned internal FQDN' }
Say "writer $($writer.properties.latestRevisionName): synthetic inventory, image P6c, internal ingress ok"
$wid = Az-Json @('identity', 'show', '-g', $Rt, '-n', $WriterIdentity, '--query', '{principalId:principalId,clientId:clientId}')
if ((EnvVal $we 'AZURE_CLIENT_ID') -ne $wid.clientId) { Stop-Here 'writer AZURE_CLIENT_ID is not its identity' }
$fScope = "/subscriptions/$SubId/resourceGroups/$StorageRg/providers/Microsoft.Storage/storageAccounts/$Storage/tableServices/default/tables/LvCapF184"
$fGrant = @(Az-Json @('role', 'assignment', 'list', '--scope', $fScope, '--assignee', $wid.principalId, '--query', "[?roleDefinitionName=='Storage Table Data Contributor'].id") | Where-Object { $_ })
Say "writer grant on LvCapF184: $($fGrant.Count) (Storage Table Data Contributor)"
if ($fGrant.Count -lt 1) { Stop-Here 'the writer identity has no Storage Table Data Contributor on LvCapF184' }
$ft = Az-Json @('rest', '--method', 'get', '--url', "https://management.azure.com$fScope`?api-version=2023-05-01", '--query', 'name') -AllowFail
if ((Failed $ft) -or $ft -ne 'LvCapF184') { Stop-Here 'table LvCapF184 not found' }
Say 'table LvCapF184 exists'
$receipt.writerBefore = [ordered]@{ image = $wc[0].image; revision = $writer.properties.latestRevisionName; inventoryDigest = $OldDigest }

# jobs
$jobInfo = [ordered]@{}
foreach ($k in $Jobs.Keys) {
    $j = Rest 'get' (JobPath $Jobs[$k]) $null
    $c = @($j.properties.template.containers)
    $je = EnvMap $c[0].env
    $ok = ($j.properties.configuration.triggerType -eq 'Manual' -and $c.Count -eq 1 -and $c[0].image -eq $WorkerImage `
           -and (EnvVal $je 'LEDGER_ACCOUNT_FP') -ceq $OldAccount -and (EnvVal $je 'LEDGER_INVENTORY_DIGEST') -eq $OldDigest `
           -and (EnvVal $je 'LEDGER_INVENTORY_JSON') -ceq $OldInventory -and -not $je.Contains('STUDIO_FAL_RENDER_SECRET_VERSION') `
           -and (EnvVal $je 'LEDGER_WRITER_URL') -ceq $WriterUrl)
    Say ("{0,-20} Manual={1} worker ok={2} synthetic={3} ok={4}" -f $Jobs[$k], ($j.properties.configuration.triggerType -eq 'Manual'), ($c[0].image -eq $WorkerImage), ((EnvVal $je 'LEDGER_ACCOUNT_FP') -ceq $OldAccount), $ok)
    if (-not $ok) { Stop-Here "$($Jobs[$k]) is not in the expected state" }
    $jobInfo[$k] = $j
}
$jobSnap = [ordered]@{}; $jobEnv0 = [ordered]@{}
foreach ($k in $Jobs.Keys) { $jobSnap[$k] = Snap @($jobInfo[$k].properties.template, $jobInfo[$k].properties.configuration); $jobEnv0[$k] = Copy-Deep $jobInfo[$k].properties.template.containers[0].env }

# API
$api = Rest 'get' (AppPath $ApiApp) $null
$traffic = @($api.properties.configuration.ingress.traffic)
$live = @($traffic | Where-Object { $_.weight -gt 0 })
Say "API mode=$($api.properties.configuration.activeRevisionsMode) traffic=$(($traffic | ForEach-Object { "$($_.revisionName)=$($_.weight)" }) -join ', ')"
if ($api.properties.configuration.activeRevisionsMode -ne 'Multiple') { Stop-Here 'API is not in Multiple revision mode' }
if ($api.properties.latestRevisionName -ne $ApiLive) { Stop-Here "API latest revision is $($api.properties.latestRevisionName), not the live $ApiLive (the new template is built from it)" }
if ($live.Count -ne 1 -or $live[0].revisionName -ne $ApiLive -or $live[0].weight -ne 100) { Stop-Here "API traffic is not 100% on $ApiLive" }
if (@($traffic | Where-Object { $_.PSObject.Properties['latestRevision'] -and $_.latestRevision }).Count -ne 0) { Stop-Here 'API traffic follows latestRevision' }
$exists = Az-Json @('containerapp', 'revision', 'show', '-g', $Rt, '-n', $ApiApp, '--revision', $ApiNew, '--query', 'name') -AllowFail
if (-not (Failed $exists)) { Stop-Here "$ApiNew already exists" }
$lr = Az-Json @('containerapp', 'revision', 'show', '-g', $Rt, '-n', $ApiApp, '--revision', $ApiLive, '--query', 'properties.template.containers[0]')
$le = EnvMap $lr.env
Say "API live image $($lr.image)"
if ($lr.image -ne $ApiOldImage) { Stop-Here 'API live image is not the P9 image' }
foreach ($p in @(@('STUDIO_INTAKE_PAUSED', 'true'), @('STUDIO_INTAKE_SCOPES', 'long-video-quotes'), @('R184_LONG_VIDEO_MODE', '1'), @('AZURE_CLIENT_ID', $ApiClientId), @('LEDGER_ACCOUNT_FP', $OldAccount))) {
    if ((EnvVal $le $p[0]) -cne $p[1]) { Stop-Here "API live $($p[0]) is '$(EnvVal $le $p[0])', expected '$($p[1])'" } }
if ($le.Contains('R184_LEDGER_SETUP')) { Stop-Here 'API live revision already has R184_LEDGER_SETUP' }
foreach ($n in $ApiForbidden) { if ($le.Contains($n)) { Stop-Here "API live revision has $n" } }
$receipt.apiBefore = [ordered]@{ liveRevision = $ApiLive; image = $lr.image }
$apiSnap = Snap @($api.properties.template, $api.properties.configuration)          # incl. Multiple mode + traffic (H3 r2)
$apiEnv0 = Copy-Deep $lr.env

# Studio
$studio = Rest 'get' (AppPath $StudioApp) $null
$sc = @($studio.properties.template.containers)
$se = EnvMap $sc[0].env
Say "Studio $($studio.properties.latestRevisionName) image $($sc[0].image) mode=$(EnvVal $se 'STUDIO_DURABLE_MODE') r184=$(EnvVal $se 'STUDIO_ENABLE_R184_LEDGER') setup=$(EnvVal $se 'STUDIO_ENABLE_R184_SETUP')"
if ($sc[0].image -ne $StudioOldImage) { Stop-Here 'Studio is not on the P9e image' }
if ((EnvVal $se 'STUDIO_DURABLE_MODE') -cne 'owner-synthetic' -or (EnvVal $se 'STUDIO_ENABLE_R184_LEDGER') -ne 'true') { Stop-Here 'Studio mode/flags are not the P9c state' }
if ($se.Contains('STUDIO_ENABLE_R184_SETUP')) { Stop-Here 'Studio already has STUDIO_ENABLE_R184_SETUP' }
$receipt.studioBefore = [ordered]@{ image = $sc[0].image; revision = $studio.properties.latestRevisionName }
$studioSnap = Snap @($studio.properties.template, $studio.properties.configuration)
$studioEnv0 = Copy-Deep $sc[0].env
function Same-As-Approved($what) {
    # ChatGPT P11 kit H3: what the operator approved is re-read and compared right before each mutation
    if ((az account show --subscription $SubId --query id -o tsv) -ne $SubId) { Stop-Here 'subscription not readable at mutation time' }
    switch ($what) {
        'writer' { $ww = Rest 'get' (AppPath $WriterApp) $null; $ok = ((Snap @($ww.properties.template, $ww.properties.configuration)) -ceq $writerSnap) }
        'jobs'   { $ok = $true; foreach ($k in $Jobs.Keys) { $jj = Rest 'get' (JobPath $Jobs[$k]) $null
                     if ((Snap @($jj.properties.template, $jj.properties.configuration)) -cne $jobSnap[$k]) { $ok = $false } } }
        'api'    { $aa = Rest 'get' (AppPath $ApiApp) $null; $ok = ((Snap @($aa.properties.template, $aa.properties.configuration)) -ceq $apiSnap) }
        'studio' { $st0 = Rest 'get' (AppPath $StudioApp) $null; $ok = ((Snap @($st0.properties.template, $st0.properties.configuration)) -ceq $studioSnap) }
        default  { if ($what -like 'job:*') { $k = $what.Substring(4); $jj = Rest 'get' (JobPath $Jobs[$k]) $null
                     $ok = ((Snap @($jj.properties.template, $jj.properties.configuration)) -ceq $jobSnap[$k]) } else { $ok = $false } }
    }
    Say "re-read before mutation: $what unchanged since phase 1 = $ok"
    if (-not $ok) { Stop-Here "$what changed after phase 1; nothing more is changed. Send Claude the log." }
}

Say "PLAN: writer -> real ledger $NewAccount (LvCapF184, digest $NewDigest), create the account row; jobs -> real inventory;"
Say "      API revision $ApiNew at 0% -> probe -> 100% (setup routes on); Studio -> new image + setup page."
Say 'PHASE 1 PASS. Nothing changed. Send Claude "ready"; after Claude confirms, type APPLY.'
$answer = Read-Host 'Type APPLY to continue'
Add-Content -LiteralPath $Log -Value "operator answered: $answer" -Encoding utf8
if ($answer -cne 'APPLY') { Say 'RESULT: STOPPED BY OPERATOR - nothing was changed.'; exit 0 }

# ================================================================== PHASE 2
Say '== PHASE 2 =='
$Phase2 = $true
foreach ($w in @('writer', 'jobs', 'api', 'studio')) { Same-As-Approved $w }
$null = Save-Receipt "IN_PROGRESS"
$wRollback = "writer: PATCH template back to image $WriterOldImage with LEDGER_ACCOUNT_FP=$OldAccount and the synthetic LEDGER_INVENTORY (see receipt writerBefore); jobs and API then need the synthetic values too"
# A. writer with account init
Same-As-Approved 'writer'
$tplA = Copy-Deep $writer.properties.template
$tplA.containers[0].image = $WriterImage
$tplA.containers[0].env = Env-With $writerEnv0 ([ordered]@{ LEDGER_ACCOUNT_FP = $NewAccount; LEDGER_INVENTORY = $NewInventory; LEDGER_INIT_ACCOUNT = $NewAccount }) @()
if ($tplA.PSObject.Properties['revisionSuffix']) { $tplA.revisionSuffix = 'r184-eec3557-f' } else { $tplA | Add-Member -NotePropertyName revisionSuffix -NotePropertyValue 'r184-eec3557-f' }
$receipt.rollback += $wRollback
$null = Save-Receipt "IN_PROGRESS"
$null = Rest 'patch' (AppPath $WriterApp) @{ properties = @{ template = $tplA } }
Say "ROLLBACK (writer): $wRollback"
$revA = "$WriterApp--r184-eec3557-f"
$stA = Wait-Revision $WriterApp $revA
Say "writer $revA health=$($stA.health) running=$($stA.running) provisioning=$($stA.provisioning)"
if (-not $stA -or $stA.health -ne 'Healthy') { Stop-Here "$revA is not Healthy (Single mode keeps the previous revision until the new one is ready)" }
$initLine = $null
for ($i = 1; $i -le 8 -and -not $initLine; $i++) {
    $lt = Az-Text @('containerapp', 'logs', 'show', '-g', $Rt, '-n', $WriterApp, '--revision', $revA, '--tail', '200', '--format', 'text')
    $initLine = @($lt -split "`n" | Where-Object { $_ -match '"ledger":\s*"init-account"' }) | Select-Object -Last 1
    if (-not $initLine) { Start-Sleep -Seconds 15 }
}
$init = $null
if ($initLine) { try { $init = ($initLine.Trim() -replace '^[^{]*', '') | ConvertFrom-Json } catch { $init = $null } }
Say "writer init line: $(if ($initLine) { $initLine.Trim() } else { '(not found)' })"
$receipt.writerInit = [ordered]@{ revision = $revA; line = $(if ($initLine) { $initLine.Trim() }) }
if (-not $init -or $init.account -cne $NewAccount -or $init.result -notin @('created', 'exists')) { Stop-Here 'the writer did not report the real account row as created or existing' }

# B. writer without LEDGER_INIT_ACCOUNT (H3 r2: compare against the intended F state first)
$cur = Rest 'get' (AppPath $WriterApp) $null
$fDiff = @(Env-Diff $tplA.containers[0].env $cur.properties.template.containers[0].env)
$fOk = ($cur.properties.template.containers[0].image -eq $WriterImage -and $fDiff.Count -eq 0 -and $cur.properties.latestRevisionName -eq $revA `
        -and (Snap $cur.properties.configuration) -ceq $writerCfgSnap)
Say "writer before F2: matches the intended F revision and approved configuration = $fOk (env diff: $($fDiff -join ','))"
if (-not $fOk) { Stop-Here 'the writer is not exactly the intended F revision; not changing it further' }
$tplB = $cur.properties.template
$tplB.containers[0].env = Env-With $tplB.containers[0].env ([ordered]@{}) @('LEDGER_INIT_ACCOUNT')
$tplB.revisionSuffix = 'r184-eec3557-f2'
$null = Rest 'patch' (AppPath $WriterApp) @{ properties = @{ template = $tplB } }
$revB = "$WriterApp--r184-eec3557-f2"
$stB = Wait-Revision $WriterApp $revB
$wNow = Rest 'get' (AppPath $WriterApp) $null
$wNe = EnvMap $wNow.properties.template.containers[0].env
$wDiff = @(Env-Diff $writerEnv0 $wNow.properties.template.containers[0].env)
Say "writer $revB health=$($stB.health); image ok=$($wNow.properties.template.containers[0].image -eq $WriterImage); settings changed=$($wDiff -join ',')"
if (-not $stB -or $stB.health -ne 'Healthy' -or $wNow.properties.template.containers[0].image -ne $WriterImage -or $wNe.Contains('LEDGER_INIT_ACCOUNT') `
    -or (@($wDiff | Where-Object { $_ -notin @('LEDGER_ACCOUNT_FP', 'LEDGER_INVENTORY') }).Count -ne 0) `
    -or (EnvVal $wNe 'LEDGER_ACCOUNT_FP') -cne $NewAccount -or (EnvVal $wNe 'LEDGER_INVENTORY') -cne $NewInventory) { Stop-Here 'writer read-back differs' }
$receipt.writer = [ordered]@{ image = $WriterImage; revision = $revB; state = $stB; settingsChanged = $wDiff }
$null = Save-Receipt "IN_PROGRESS"

# C. jobs
$jobSet = [ordered]@{ LEDGER_ACCOUNT_FP = $NewAccount; LEDGER_INVENTORY_JSON = $NewInventory; LEDGER_INVENTORY_DIGEST = $NewDigest }
Same-As-Approved 'jobs'
$receipt.rollback += 'jobs: set LEDGER_ACCOUNT_FP / LEDGER_INVENTORY_JSON / LEDGER_INVENTORY_DIGEST back to the synthetic values'
$null = Save-Receipt "IN_PROGRESS"
foreach ($k in $Jobs.Keys) {
    Same-As-Approved "job:$k"                          # H3 r2: each job re-read right before its own change
    $j = $jobInfo[$k]
    $tpl = Copy-Deep $j.properties.template
    $before = $jobEnv0[$k]
    $tpl.containers[0].env = Env-With $before $jobSet @()
    $null = Rest 'patch' (JobPath $Jobs[$k]) @{ properties = @{ template = $tpl } }
    $after = Rest 'get' (JobPath $Jobs[$k]) $null
    $d = @(Env-Diff $before $after.properties.template.containers[0].env)
    $ok = ($after.properties.configuration.triggerType -eq 'Manual' -and $after.properties.template.containers[0].image -eq $WorkerImage `
           -and @($d | Where-Object { $_ -notin $jobSet.Keys }).Count -eq 0)
    Say ("job {0,-20} updated; changed={1}; ok={2}" -f $Jobs[$k], ($d -join ','), $ok)
    if (-not $ok) { Stop-Here "$($Jobs[$k]) read-back differs" }
    $jobInfo[$k] = $after
}
$checks = [ordered]@{}
foreach ($k in $Jobs.Keys) {
    $c = $jobInfo[$k].properties.template.containers[0]
    $r = Run-Once $Jobs[$k] $c.name $WorkerImage @('python', '-c', $check, $k) (EnvList $c) 'R184P11CHECK'
    $pc = Parse-Line $r.line 'R184P11CHECK'
    $ok = ($r.status -eq 'Succeeded' -and $pc -and $pc.pass -eq $true -and $pc.account -ceq $NewAccount -and $pc.inventoryDigest -eq $NewDigest)
    Say "check $($Jobs[$k]) $($r.execution) status=$($r.status) ok=$ok"
    if ($r.line) { Say "    $($r.line)" }
    $r.ok = $ok; $checks[$Jobs[$k]] = $r
    if (-not $ok) { Stop-Here "$($Jobs[$k]) check failed on the real ledger" }
}
$receipt.jobChecks = $checks
$null = Save-Receipt "IN_PROGRESS"

# D. API revision at 0%
$laneEnv = EnvMap $jobInfo['lane'].properties.template.containers[0].env
$ledger = [ordered]@{}
foreach ($n in $CopyFromLane) { $v = EnvVal $laneEnv $n; if (-not $v) { Stop-Here "$LaneJob has no $n" }; $ledger[$n] = $v }
if ($ledger.LEDGER_ACCOUNT_FP -cne $NewAccount -or $ledger.LEDGER_INVENTORY_DIGEST -ne $NewDigest -or $ledger.LEDGER_WRITER_URL -cne $WriterUrl -or $ledger.LEDGER_WRITER_AUDIENCE -cne $WriterAudience) {
    Stop-Here 'lane ledger values are not the real, pinned values' }
$ApiNewSettings = [ordered]@{}; foreach ($k in $ledger.Keys) { $ApiNewSettings[$k] = $ledger[$k] }; foreach ($k in $SetupSettings.Keys) { $ApiNewSettings[$k] = $SetupSettings[$k] }
Same-As-Approved 'api'
$tpl = Copy-Deep $api.properties.template
$tpl.containers[0].image = $ApiImage
$tpl.containers[0].env = Env-With $apiEnv0 $ApiNewSettings @()
if ($tpl.PSObject.Properties['revisionSuffix']) { $tpl.revisionSuffix = $ApiSuffix } else { $tpl | Add-Member -NotePropertyName revisionSuffix -NotePropertyValue $ApiSuffix }
$null = Rest 'patch' (AppPath $ApiApp) @{ properties = @{ template = $tpl } }
Say "API: requested $ApiNew (traffic kept 100% on $ApiLive)"
$st = Wait-Revision $ApiApp $ApiNew
$api2 = Rest 'get' (AppPath $ApiApp) $null
$t2 = @($api2.properties.configuration.ingress.traffic | Where-Object { $_.weight -gt 0 })
Say "API $ApiNew health=$($st.health); traffic now $(($t2 | ForEach-Object { "$($_.revisionName)=$($_.weight)" }) -join ', ')"
if ($t2.Count -ne 1 -or $t2[0].revisionName -ne $ApiLive) { Stop-Here "API traffic moved unexpectedly. ROLLBACK: az containerapp ingress traffic set -g $Rt -n $ApiApp --revision-weight $ApiLive=100" }
if (-not $st -or $st.health -ne 'Healthy') { Stop-Here "$ApiNew is not Healthy (0% traffic; live API unchanged)" }
$rv = Az-Json @('containerapp', 'revision', 'show', '-g', $Rt, '-n', $ApiApp, '--revision', $ApiNew, '--query', 'properties.template.containers[0]')
$rvEnv = EnvMap $rv.env
$aDiff = @(Env-Diff $apiEnv0 $rv.env)
$unexpected = @($aDiff | Where-Object { $_ -notin @('LEDGER_ACCOUNT_FP', 'LEDGER_INVENTORY_JSON', 'LEDGER_INVENTORY_DIGEST', 'R184_LEDGER_SETUP', 'STUDIO_INTAKE_SCOPES') })
$forb = @($ApiForbidden | Where-Object { $rvEnv.Contains($_) })
$wantA = [ordered]@{ LEDGER_WRITER_URL = $WriterUrl; LEDGER_WRITER_AUDIENCE = $WriterAudience; LEDGER_INVENTORY_DIGEST = $NewDigest; LEDGER_ACCOUNT_FP = $NewAccount
                     R184_LONG_VIDEO_MODE = '1'; R184_LEDGER_SETUP = '1'; STUDIO_INTAKE_PAUSED = 'true'; STUDIO_INTAKE_SCOPES = 'long-video-quotes,ledger-setup'; AZURE_CLIENT_ID = $ApiClientId }
$bad = @($wantA.Keys | Where-Object { (EnvVal $rvEnv $_) -cne $wantA[$_] })
Say "staged API readback: image ok=$($rv.image -eq $ApiImage); changed=$($aDiff -join ','); unexpected=$($unexpected -join ','); wrong=$($bad -join ','); forbidden=$($forb -join ',')"
if ($rv.image -ne $ApiImage -or $unexpected.Count -ne 0 -or $bad.Count -ne 0 -or $forb.Count -ne 0) { Stop-Here 'staged API revision settings differ (0% traffic; live API unchanged)' }
$fqdn = Az-Json @('containerapp', 'revision', 'show', '-g', $Rt, '-n', $ApiApp, '--revision', $ApiNew, '--query', 'properties.fqdn')
if (-not $fqdn) { Stop-Here "no FQDN for $ApiNew" }
$pc = $jobInfo['collector'].properties.template.containers[0]
$pr = Run-Once $ProbeJob $pc.name $WorkerImage @('python', '-c', $probe, "https://$fqdn", $WriterUrl, $NewDigest) @() 'R184P11PROBE'
Say "probe $($pr.execution) status=$($pr.status)"
if ($pr.line) { Say "    $($pr.line)" }
$pp = Parse-Line $pr.line 'R184P11PROBE'
$evidence = $false
if ($pp) {
    try {
        $evidence = ($pp.pass -eq $true -and @($pp.health)[0] -eq 200 -and
            @(@('setup_preview', 'setup_status', 'setup_stop', 'quote_preview') | Where-Object { @($pp.$_)[0] -ne 401 -or @($pp.$_)[1] -cne 'identity_required' }).Count -eq 0 -and
            @($pp.job_create)[0] -eq 503 -and @($pp.job_create)[1] -ceq 'studio_intake_paused' -and
            @($pp.writer)[0] -eq 200 -and @($pp.writer)[1] -eq $true -and @($pp.writer)[2] -eq $true -and @($pp.writer)[3] -eq $true)
    } catch { $evidence = $false }
}
$pr.evidence = $evidence; $receipt.probe = $pr
Say "probe evidence parsed and exact: $evidence"
if ($pr.status -ne 'Succeeded' -or -not $evidence) { Stop-Here "the new API revision did not pass the probe (0% traffic; live API unchanged). Cleanup: az containerapp revision deactivate -g $Rt -n $ApiApp --revision $ApiNew" }
$tp = @((Rest 'get' (AppPath $ApiApp) $null).properties.configuration.ingress.traffic)
$pinOk = (@($tp | Where-Object { $_.PSObject.Properties['latestRevision'] -and $_.latestRevision }).Count -eq 0 -and
          @($tp | Where-Object { $_.weight -gt 0 }).Count -eq 1 -and @($tp | Where-Object { $_.weight -gt 0 })[0].revisionName -eq $ApiLive -and
          @($tp | Where-Object { $_.weight -gt 0 })[0].weight -eq 100)
$apiRb = "az containerapp ingress traffic set -g $Rt -n $ApiApp --subscription $SubId --revision-weight $ApiLive=100 $ApiNew=0"
$receipt.rollback += $apiRb
Say "before promotion: traffic still explicitly pinned 100% to $ApiLive = $pinOk"
if (-not $pinOk) { Stop-Here "API traffic is no longer pinned to $ApiLive; not promoting. Check: az containerapp ingress traffic show -g $Rt -n $ApiApp --subscription $SubId" }
$null = Save-Receipt "IN_PROGRESS"
Az-Json @('containerapp', 'ingress', 'traffic', 'set', '-g', $Rt, '-n', $ApiApp, '--revision-weight', "$ApiNew=100", "$ApiLive=0") | Out-Null
$api3 = Rest 'get' (AppPath $ApiApp) $null
$t3 = @($api3.properties.configuration.ingress.traffic | Where-Object { $_.weight -gt 0 })
Say "API traffic now: $(($t3 | ForEach-Object { "$($_.revisionName)=$($_.weight)" }) -join ', '). ROLLBACK API: $apiRb"
if ($t3.Count -ne 1 -or $t3[0].revisionName -ne $ApiNew -or $t3[0].weight -ne 100) { Stop-Here 'API traffic read-back differs' }
$receipt.api = [ordered]@{ revision = $ApiNew; image = $ApiImage; state = $st; settingsChanged = $aDiff }
$null = Save-Receipt "IN_PROGRESS"
Same-As-Approved 'studio'
$studioRb = "az containerapp update -g $Rt -n $StudioApp --subscription $SubId --image $StudioOldImage --remove-env-vars STUDIO_ENABLE_R184_SETUP"
$receipt.rollback += $studioRb
$null = Save-Receipt "IN_PROGRESS"

# E. Studio
Az-Json @('containerapp', 'update', '-g', $Rt, '-n', $StudioApp, '--image', $StudioImage, '--set-env-vars', 'STUDIO_ENABLE_R184_SETUP=true', '--query', 'id') | Out-Null
Say "ROLLBACK Studio: $studioRb"
$s2 = Rest 'get' (AppPath $StudioApp) $null
$ss = Wait-Revision $StudioApp $s2.properties.latestRevisionName
$sDiff = @(Env-Diff $studioEnv0 $s2.properties.template.containers[0].env)
Say "Studio $($s2.properties.latestRevisionName) health=$($ss.health); image ok=$($s2.properties.template.containers[0].image -eq $StudioImage); changed=$($sDiff -join ',')"
$page = $null; $hz = $null
for ($i = 1; $i -le 6 -and $page -ne $PageSha; $i++) {
    Start-Sleep -Seconds 10
    try { $resp = Invoke-WebRequest -Uri "$StudioUrl/" -UseBasicParsing -TimeoutSec 20
          $page = [System.BitConverter]::ToString([System.Security.Cryptography.SHA256]::Create().ComputeHash($resp.RawContentStream.ToArray())).Replace('-', '').ToLower()
          $hz = (Invoke-WebRequest -Uri "$StudioUrl/healthz" -UseBasicParsing -TimeoutSec 20).StatusCode } catch { $page = 'error' }
}
$unsigned = $null
try { $u = Invoke-WebRequest -Uri "$StudioUrl/projects/$Project/ledger/setup" -Method Get -MaximumRedirection 0 -UseBasicParsing -TimeoutSec 30 -SkipHttpErrorCheck
      $unsigned = [int]$u.StatusCode } catch { $unsigned = "error: $($_.Exception.Message)" }
Say "served page $page (expected $PageSha); /healthz $hz; unsigned setup status via Studio $unsigned (expected 401)"
$ok = ($ss -and $ss.health -eq 'Healthy' -and $s2.properties.template.containers[0].image -eq $StudioImage -and (@($sDiff) -join ',') -eq 'STUDIO_ENABLE_R184_SETUP' `
       -and $page -eq $PageSha -and $hz -eq 200 -and $unsigned -eq 401)
$receipt.studio = [ordered]@{ image = $StudioImage; revision = $s2.properties.latestRevisionName; state = $ss; settingsChanged = $sDiff; servedPage = $page; healthz = $hz; unsignedSetup = $unsigned }
$rs = Save-Receipt $(if ($ok) { 'PASS' } else { 'CHECK' })
Say "receipt r184-p11b-receipt-$Stamp.json sha256=$rs"
Say "RESULT: $($receipt.result). Tell Claude 'done'."
} catch { Say "ERROR: $($_.Exception.Message)"; if ($Phase2) { try { $null = Save-Receipt "ERROR: $($_.Exception.Message)" } catch {} }; Say "RESULT: STOPPED at an error. Tell Claude 'done'."; exit 2 }
