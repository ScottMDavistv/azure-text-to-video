<#
R184 P12b - STUDIO DOWNLOAD FIX (API only). Source d62ba23 on f5a1888: four Python files.
Why: P12a's finished video is saved, but the API still looked for a 5.2.2 publication row that R184 never writes, and the
download setting was off. Now, in R184 mode, the download is proved from the capacity ledger's own records and from the
adopter's own receipt for the final video, which is kept outside the video folder. Only a video with such a receipt can be downloaded.
Rev 2 (WorkSpace review 12-26): High 1, independent receipt; High 2, the probe's workload and every answer are proven.

CHANGES: one new API image (the live API image plus exactly these four files) and one new API revision with four added settings
  (ENABLE_V50_LONG_VIDEO_EXPORT, V50_LONG_VIDEO_CONTAINER, V50_LONG_VIDEO_EXPORT_MAX_BYTES, R184_FINAL_RECEIPTS).
NOT TOUCHED: the lane, collector, settlement, adopter, writer, Studio, any key, identity, permission, schedule or ledger record.
  The activation and render key stay valid (they are bound to the lane image only). No render, no Fal call, no spend.

PHASE 1 (read-only): files, Docker, registries, the live API is exactly the approved one, its read access to the video folder exists.
PHASE 2 (first problem stops it): build, smoke with no network, push to staging, import by digest (the registry is always made
  private again), new revision at 0%, probe it, then move traffic. The rollback command is saved before traffic moves.
Safe to re-run after a stop: finished steps are verified, not redone.
Run:  pwsh -ExecutionPolicy Bypass -File .\p12b_api_download.ps1   [-CheckOnly]
#>
param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rt = 'rg-textvideo-r4-window'; $ArmApi = '2024-03-01'
$Stg = 'acrtextvideo1794671698'; $StgReg = "$Stg.azurecr.io"
$StgId = "/subscriptions/$SubId/resourceGroups/rg-textvideo-dev/providers/Microsoft.ContainerRegistry/registries/$Stg"
$Prod = 'acrv437adb5497afca'; $ProdReg = "$Prod.azurecr.io"
$Commit = 'd62ba23'; $Repo = 'v43/1e5950bf27ef/api'; $Tag = "r184-$Commit"
$OldDigest = 'sha256:5606dfa109d823316c55654d107cc874fea20b0d9ff23e1d455250da2b0f5673'; $ApiOld = "$ProdReg/$Repo@$OldDigest"
$ApiApp = 'ca-textvideo-api-v44-pilot'; $ApiOldRev = "$ApiApp--r184-f5a1888"; $ApiNewRev = "$ApiApp--r184-$Commit"
$CollectorJob = 'job-r184-collector'; $CollectorImage = "$ProdReg/v43/1e5950bf27ef/worker@sha256:480793dabb3445a60e1277f8a47dd994eae7dbb1495e7084c3b994ea3306c003"
# the approved P11n state (its receipt 649cf82a names this hash): the collector's whole template, configuration and identity
$BaseName = 'r184-p11n-baseline-f5a1888.json'; $BaseSha = 'ce710aa920f5e50d8ab36c1b86cd1654f9c6099259056db9bfdc9d5540441776'
$Account = 'fal-e4485d481c5bbf538b79d0fa'; $InvDigest = 'ad570deb0db39180ca647172766cb52106989b48b8e1373e32c4e07ed676e408'
$WriterUrl = 'https://ca-vr-prod-ledger-writer.internal.livelystone-efc4330f.eastus.azurecontainerapps.io'; $WriterAud = 'api://b84822b9-6591-453f-ab57-3732c37f0af0'
$BlobScope = "/subscriptions/$SubId/resourceGroups/rg-video-render-prod-foundation/providers/Microsoft.Storage/storageAccounts/stvrprod41fbffdc/blobServices/default/containers/long-video-pilot"
$Added = [ordered]@{ ENABLE_V50_LONG_VIDEO_EXPORT = 'true'; V50_LONG_VIDEO_CONTAINER = 'long-video-pilot'; V50_LONG_VIDEO_EXPORT_MAX_BYTES = '419430400'
    # P12a's receipt, copied from the adopter run job-r184-adopter-29971660 (15:40:33Z), never from the current blob
    R184_FINAL_RECEIPTS = '{"abe00d66-9f74-4402-a09f-736f07fd4e86":{"projectId":"2f5544c3-264e-42d4-8efc-89dd73a22f16","blobKey":"long-videos/2f5544c3-264e-42d4-8efc-89dd73a22f16/abe00d66-9f74-4402-a09f-736f07fd4e86/final.mp4","blobEtag":"\"0x8DF636693F655DC\"","sizeBytes":1330567,"sha256":"f33614ad7b11e1acce065f03ef98b915865eab18508bbfd1a5a2146386569ef2"}}' }
$Files = [ordered]@{
    'ledger_studio.py' = '2526d25ef5a7cbaf6e93f2b03b1fd3d89168445d0ed6b8b773f6fe9428a28664'
    'long_video_export_routes.py' = '8db8c99a260264aef6003a00f7c73ff25cd0c31fd968af3a02dfc6215be81020'
    'long_video_routes.py' = 'a45bfd0ade675334f09c96c79c7e191d479ffa08a3479917064bcb87eed025ea'
    'main.py' = '1cfd1063cc832ca3c4cd8a6d9b63bca22f751decb77534b5f011e91f0b494942'
}
$IdBase = "/subscriptions/$SubId/resourcegroups/$Rt/providers/Microsoft.ManagedIdentity/userAssignedIdentities"
$CollectorClient = '23e30569-63c4-43d0-8bd7-c5541cace6f1'
$Vault = 'kv-vr-prod-41fbffdc'
$LedgerPins = [ordered]@{ LEDGER_ACCOUNT_FP = $Account; LEDGER_INVENTORY_DIGEST = $InvDigest; LEDGER_WRITER_URL = $WriterUrl
    LEDGER_WRITER_AUDIENCE = $WriterAud; LEDGER_PROTOCOL = '3'; LEDGER_ENVIRONMENT = 'prod' }
$CollectorPins = [ordered]@{ AZURE_CLIENT_ID = $CollectorClient; STUDIO_FAL_COLLECTOR_CLIENT_ID = $CollectorClient; STUDIO_FAL_VAULT_NAME = $Vault
    STUDIO_FAL_COLLECTOR_BILLING_SECRET_NAME = 'team-fal-billing-read'; STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION = '486156ca458c4e939d60b6c36820c641'
    STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_NAME = 'team-fal-requests-read'; STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_VERSION = '51c9a916a0894fb68400eab8512734d0' }
$ApiPins = [ordered]@{ REQUIRE_JOB_API_AUTH = 'true'; ALLOW_UNAUTHENTICATED_DEV = 'false'; ENABLE_PAID_FAL_WORKER = 'false'; STUDIO_HOSTED_FAL_ENABLED = 'false'      # P9 receipt, before/after
    ENABLE_ONE_CLIP_INTAKE = 'false'; ENABLE_LOCAL_STUDIO_ONE_CLIP = 'false'; ENABLE_SYNTHETIC_VIDEO_DISPATCH = 'false'; VIDEO_RENDER_PROVIDER = 'disabled'; VIDEO_PROVIDER = 'disabled'
    PROJECT_OIDC_ISSUER = 'https://login.microsoftonline.com/773e9051-c546-4b75-9432-90f4f8242660/v2.0'; PROJECT_OIDC_AUDIENCE = 'a5a09b74-aead-455f-9de7-9b844c8a8465'
    V52_LONG_VIDEO_REQUIRE_LEDGER_SPLIT = 'true'; V50_LONG_VIDEO_MAX_CENTS = '1200'; V50_LONG_VIDEO_MAX_CONCURRENCY = '1'; LEDGER_ENVIRONMENT = 'prod'; LEDGER_PROTOCOL = '3'
    STUDIO_INTAKE_PAUSED = 'true'; STUDIO_INTAKE_SCOPES = 'long-video-quotes,ledger-setup'; R184_LONG_VIDEO_MODE = '1'; R184_LEDGER_SETUP = '1'
    AZURE_CLIENT_ID = 'd837c2fd-1c11-447a-9efa-fea08454f112'; LEDGER_ACCOUNT_FP = $Account; LEDGER_INVENTORY_DIGEST = $InvDigest
    LEDGER_WRITER_URL = $WriterUrl; LEDGER_WRITER_AUDIENCE = $WriterAud }
$ApiForbidden = @('FAL_KEY', 'FAL_API_KEY', 'FAL_BILLING_KEY', 'FAL_REQUESTS_KEY', 'STUDIO_FAL_RENDER_SECRET_VERSION',
    'V50_LONG_VIDEO_PROVIDER', 'ENABLE_V501_DEV_QUOTE_ONLY', 'ENABLE_V51_LONG_VIDEO_FIXTURE_MODEL', 'API_ACCESS_TOKEN')

$Terminal = @('Succeeded', 'Failed', 'Stopped', 'Degraded')
$SingleTypes = @('application/vnd.oci.image.manifest.v1+json', 'application/vnd.docker.distribution.manifest.v2+json')
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p12b-log-$Stamp.txt"; $Rp = Join-Path (Get-Location) "r184-p12b-receipt-$Stamp.json"
$ImageFile = Join-Path (Get-Location) "r184-p12b-image-$Commit.json"
$receipt = [ordered]@{ step = 'p12b-api-download'; utc = $Stamp; commit = $Commit; rollback = @() }
$Phase2 = $false
function Say($m) { $line = "[{0:u}] {1}" -f (Get-Date).ToUniversalTime(), $m; Write-Host $line; Add-Content -LiteralPath $Log -Value $line -Encoding utf8 }
function Stop-Here($m) {
    Say "STOP: $m"
    if ($Phase2) { try { $null = Save-Receipt "STOPPED: $m" } catch {} }
    foreach ($x in @($receipt.rollback)) { Say "  rollback available: $x" }
    Say "RESULT: STOPPED. Nothing was rendered or spent. Tell Claude 'done'."; exit 2
}
function Save-Receipt($result) {
    $receipt.result = $result
    $receipt | ConvertTo-Json -Depth 14 | Set-Content -LiteralPath $Rp -Encoding utf8NoBOM
    $rs = (Get-FileHash -LiteralPath $Rp -Algorithm SHA256).Hash.ToLower()
    "$rs  $(Split-Path $Rp -Leaf)" | Set-Content -LiteralPath "$Rp.sha256" -Encoding ascii
    return $rs
}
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
function RegState {
    $j = az acr show -n $Prod -g $Rt --subscription $SubId --only-show-errors `
        --query "{public:publicNetworkAccess, bypass:networkRuleBypassOptions, admin:adminUserEnabled, anonymous:anonymousPullEnabled}" -o json
    return (($j -join "`n") | ConvertFrom-Json)
}
function IsPrivate($s) { return ($s -and $s.public -eq 'Disabled' -and $s.bypass -eq 'None' -and $s.admin -eq $false -and $s.anonymous -eq $false) }
function AppPath($app) { return "/subscriptions/$SubId/resourceGroups/$Rt/providers/Microsoft.App/containerApps/$app" }
function JobPath($job) { return "/subscriptions/$SubId/resourceGroups/$Rt/providers/Microsoft.App/jobs/$job" }
function Get-App($app) { return (Rest 'get' (AppPath $app) $null) }
function Get-Job($job) { return (Rest 'get' (JobPath $job) $null) }
function SnapOf($o) { return (Snap @($o.properties.template, $o.properties.configuration, $o.identity)) }
function TemplateProblem($t, [string]$command = '') {
    # one container, no init container, volume, mount or extra argument, and exactly this start command (none = the image's own)
    if (@(Prop $t 'containers' | Where-Object { $_ }).Count -ne 1) { return 'containers' }
    foreach ($n in @('initContainers', 'volumes', 'serviceBinds')) { if (@(Prop $t $n | Where-Object { $_ }).Count) { return "unexpected $n" } }
    $c = @($t.containers)[0]
    if (@(Prop $c 'volumeMounts' | Where-Object { $_ }).Count) { return 'unexpected volumeMounts' }
    if (@(Prop $c 'args' | Where-Object { $null -ne $_ }).Count) { return "unexpected arguments: $(@($c.args) -join ' ')" }
    if ((@(Prop $c 'command' | Where-Object { $null -ne $_ }) -join ' ') -cne $command) { return "start command: $(@(Prop $c 'command') -join ' ')" }
    return $null
}
function Wait-Revision($app, $rev) {
    $st = $null
    for ($i = 1; $i -le 36; $i++) {
        Start-Sleep -Seconds 10
        $st = Az-Json @('containerapp', 'revision', 'show', '-g', $Rt, '-n', $app, '--revision', $rev, '--query',
            '{health:properties.healthState,provisioning:properties.provisioningState,fqdn:properties.fqdn}') -AllowFail
        if (Failed $st) { $st = $null; continue }
        if (($st.health -eq 'Healthy' -and $st.provisioning -eq 'Provisioned') -or $st.provisioning -eq 'Failed') { return $st }
        if ($i % 6 -eq 0) { Say "  ... still waiting for $rev ($($i * 10) s)" }
    }
    return $st
}
function Exec-Log($job, $exName, $container) {
    # empty unless the read itself succeeded
    $t = (& az containerapp job logs show -g $Rt -n $job --subscription $SubId --execution $exName --container $container --tail 100 --format text --only-show-errors 2>$null | Out-String)
    if ($LASTEXITCODE -ne 0) { return '' }
    return $t
}
function Run-Check($job, $container, [string[]]$command, $marker) {
    # one execution with a command override (own image, identity and settings); the job itself is not changed
    $envList = @($container.env | Where-Object { $_ } | ForEach-Object { $e = [ordered]@{ name = $_.name }
                 foreach ($p in @('value', 'secretRef')) { if ($_.PSObject.Properties[$p]) { $e[$p] = $_.PSObject.Properties[$p].Value } }; $e })
    $body = @{ containers = @([ordered]@{ name = $container.name; image = $container.image; command = $command
                                          resources = [ordered]@{ cpu = 0.5; memory = '1Gi' }; env = $envList }) }
    $bf = [System.IO.Path]::GetTempFileName()
    try { $body | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $bf -Encoding utf8NoBOM
          $ex = Az-Json @('rest', '--method', 'post', '--url', "https://management.azure.com$(JobPath $job)/start?api-version=$ArmApi", '--body', "@$bf") }
    finally { Remove-Item $bf -ErrorAction SilentlyContinue }
    $exName = [string]$ex.name; if (-not $exName) { throw "$job start returned no execution name" }
    $status = $null
    for ($i = 1; $i -le 30; $i++) {
        Start-Sleep -Seconds 10
        $sx = Az-Json @('containerapp', 'job', 'execution', 'show', '-g', $Rt, '-n', $job, '--job-execution-name', $exName, '--query', 'properties.status') -AllowFail
        if (-not (Failed $sx)) { $status = [string]$sx; if ($status -in $Terminal) { break } }
    }
    $line = $null
    for ($i = 1; $i -le 6 -and -not $line; $i++) {
        $line = @((Exec-Log $job $exName $container.name) -split "`n" | Where-Object { $_ -match "$marker\s+\{" }) | Select-Object -Last 1
        if (-not $line) { Start-Sleep -Seconds 10 }
    }
    $obj = $null
    if ($line -and $line -match "$marker\s+(\{.*\})\s*$") { try { $obj = $Matches[1] | ConvertFrom-Json } catch { $obj = $null } }
    return [ordered]@{ execution = $exName; status = $status; line = $(if ($line) { $line.Trim() }); report = $obj }
}
function Prop($o, $n) { if ($o -and $o.PSObject.Properties[$n]) { return $o.$n }; return $null }
function Has-Client($app, $client) { return ($app.PSObject.Properties['identity'] -and $app.identity -and $app.identity.PSObject.Properties['userAssignedIdentities'] -and @($app.identity.userAssignedIdentities.PSObject.Properties | ForEach-Object { [string](Prop $_.Value 'clientId') }) -ccontains $client) }
function Mask($o, [string[]]$AlsoEnv = @()) {
    # template (image, revision suffix and named settings masked), configuration (traffic list removed: checked by Api-State) and identity
    $t = Copy-Deep $o.properties.template; $c = Copy-Deep $o.properties.configuration
    $t.containers[0].image = 'x'
    $t.PSObject.Properties.Remove('revisionSuffix')
    foreach ($e in @($t.containers[0].env | Where-Object { $_ -and $AlsoEnv -contains $_.name })) { $e.value = 'x' }
    if ($c.PSObject.Properties['ingress'] -and $c.ingress) { $c.ingress.PSObject.Properties.Remove('traffic') }
    return (Snap @($t, $c, $o.identity))
}
function JobProblem($j, $images, $client, $identityName, $pins, [string]$trigger, [string]$command) {
    $c = @($j.properties.template.containers)
    $tp = TemplateProblem $j.properties.template $command; if ($tp) { return $tp }
    if ($images -cnotcontains [string]$c[0].image) { return "image $($c[0].image)" }
    $cfg = $j.properties.configuration
    if ([string]$cfg.triggerType -cne $trigger) { return "trigger $($cfg.triggerType)" }
    if ($trigger -ceq 'Schedule') {
        $cron = $(if ($cfg.PSObject.Properties['scheduleTriggerConfig'] -and $cfg.scheduleTriggerConfig) { [string]$cfg.scheduleTriggerConfig.cronExpression } else { '' })
        if ($cron -cne '* * * * *') { return "schedule '$cron'" }
    }
    if ([string]$j.identity.type -cne 'UserAssigned') { return 'identity type' }
    $ids = @($j.identity.userAssignedIdentities.PSObject.Properties.Name)
    if ($ids.Count -ne 1 -or $ids[0].ToLowerInvariant() -ne "$IdBase/$identityName".ToLowerInvariant() -or [string]$j.identity.userAssignedIdentities.($ids[0]).clientId -ne $client) { return 'identity' }
    $m = EnvMap $c[0].env
    if (@($c[0].env | Where-Object { $_ }).Count -ne $m.Count) { return 'duplicate settings' }
    foreach ($set in @($LedgerPins, $pins)) { foreach ($n in $set.Keys) { if ((EnvVal $m $n) -cne $set[$n]) { return "setting $n" } } }
    if ($m.Contains('LEDGER_ATTEST_CHALLENGE')) { return 'LEDGER_ATTEST_CHALLENGE is set' }
    return $null
}
function Exec-Template($job, $exName) {
    # the execution's OWN template, whole (not the job's); $null while it cannot be read
    $x = Az-Json @('containerapp', 'job', 'execution', 'show', '-g', $Rt, '-n', $job, '--job-execution-name', $exName, '--query', 'properties.template') -AllowFail
    if ((Failed $x) -or $null -eq $x -or @(Prop $x 'containers' | Where-Object { $_ }).Count -eq 0) { return $null }
    return $x
}
function TemplateKey($t) {
    # exact workload: every container and init container (name, image, command, args, every setting, mounts) and every volume
    $out = @()
    foreach ($set in @('initContainers', 'containers')) { foreach ($c in @(Prop $t $set | Where-Object { $_ })) {
        $envs = @(Prop $c 'env' | Where-Object { $_ } | ForEach-Object { "$($_.name)=$(Prop $_ 'value')|$(Prop $_ 'secretRef')" } | Sort-Object -CaseSensitive)
        $out += (@($set, [string](Prop $c 'name'), [string](Prop $c 'image'), (@(Prop $c 'command' | Where-Object { $null -ne $_ }) -join "`t"), (@(Prop $c 'args' | Where-Object { $null -ne $_ }) -join "`t"),
            ($envs -join "`n"), (@(Prop $c 'volumeMounts' | Where-Object { $_ } | ForEach-Object { Snap $_ }) -join "`n")) -join "`n--`n") } }
    $out += (@(Prop $t 'volumes' | Where-Object { $_ } | ForEach-Object { Snap $_ }) -join "`n")
    return ($out -join "`n==`n")
}
function Remote($ref) {
    $o = docker buildx imagetools inspect $ref 2>$null
    if ($LASTEXITCODE -ne 0) { return $null }
    $d = ($o | Select-String '^Digest:\s+(\S+)').Matches | Select-Object -First 1
    $m = ($o | Select-String '^MediaType:\s+(\S+)').Matches | Select-Object -First 1
    if (-not $d) { return $null }
    return [ordered]@{ digest = $d.Groups[1].Value; media = $m.Groups[1].Value }
}

$Probe = @'
import json, os, sys, urllib.request, urllib.error
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None
opener = urllib.request.build_opener(NoRedirect)
base, writer, digest = sys.argv[1].rstrip("/"), sys.argv[2].rstrip("/"), sys.argv[3]
P, Q, T = "00000000-0000-4000-8000-000000000001", "00000000-0000-4000-8000-000000000002", "00000000-0000-4000-8000-0000000000a1"
def call(method, url):
    h = {"X-Video-Trace-Id": T}
    if method == "POST":
        h["Content-Length"] = "0"
    req = urllib.request.Request(url, method=method, data=(b"" if method == "POST" else None), headers=h)
    try:
        with opener.open(req, timeout=60) as r:
            status, raw, hd = r.status, r.read(4096), r.headers
    except urllib.error.HTTPError as e:
        status, raw, hd = e.code, e.read(4096), e.headers
    except Exception as e:
        return [type(e).__name__, None, False]
    try:
        doc = json.loads(raw)
    except Exception:
        doc = None
    return [status, doc, hd.get_all("X-Video-Trace-Id") == [T]]
def code(r):
    d = r[1]
    return d["detail"].get("code") if isinstance(d, dict) and isinstance(d.get("detail"), dict) else None
out = {"job": "probe", "execution": os.environ.get("CONTAINER_APP_JOB_EXECUTION_NAME", ""), "target": base}
out["health"] = call("GET", base + "/health")[0]
for name, method, path in (("setup_preview", "POST", f"/projects/{P}/ledger/setup/freeze-for-baseline/preview"),
                           ("setup_status", "GET", f"/projects/{P}/ledger/setup"),
                           ("setup_stop", "POST", f"/projects/{P}/ledger/setup/stop"),
                           ("quote_preview", "POST", f"/projects/{P}/long-video/quotes/{Q}/ledger-preview")):
    r = call(method, base + path); out[name] = [r[0], code(r), r[2]]
r = call("GET", base + f"/projects/{P}/long-video/quotes/{Q}/export"); out["export"] = [r[0], code(r)]
r = call("POST", base + f"/projects/{P}/jobs"); out["job_create"] = [r[0], code(r)]
w = call("GET", writer + "/healthz"); wd = w[1] if isinstance(w[1], dict) else {}
out["writer"] = [w[0], wd.get("ok") is True, wd.get("inventory") == digest, wd.get("protocol") == 3]
out["pass"] = (out["health"] == 200 and out["export"] == [401, "identity_required"] and all(out[n] == [401, "identity_required", True] for n in ("setup_preview", "setup_status", "setup_stop"))
               and out["quote_preview"][:2] == [401, "identity_required"] and out["job_create"] == [503, "studio_intake_paused"]
               and out["writer"] == [200, True, True, True])
print("R184P12B " + json.dumps(out, sort_keys=True))
sys.exit(0 if out["pass"] else 1)
'@
$Smoke = @'
import hashlib, json, os, sys
want = json.loads(os.environ["WANT"])
out = {n: hashlib.sha256(open("/app/" + n, "rb").read()).hexdigest() == h for n, h in want.items()}
sys.path.insert(0, "/app")
import main
out["export_route"] = any(p.endswith("/long-video/quotes/{quote_id}/export") for p in main.app.openapi()["paths"])
import ledger_studio, long_video_hosted
q, p = "abe00d66-9f74-4402-a09f-736f07fd4e86", "2f5544c3-264e-42d4-8efc-89dd73a22f16"
out["p12a_receipt"] = ledger_studio.final_receipt(os.environ, p, q)["sha256"] == "f33614ad7b11e1acce065f03ef98b915865eab18508bbfd1a5a2146386569ef2"
out["r184_proof"] = callable(ledger_studio.verified_final)
out["target"] = long_video_hosted.export_settings() == ("https://stvrprod41fbffdc.blob.core.windows.net/long-video-pilot", 419430400)
out["no_ledger_engine"] = not os.path.exists("/app/fal_capacity_ledger.py")
print(json.dumps({"pass": all(out.values()), "checks": out}, sort_keys=True)); sys.exit(0 if all(out.values()) else 1)
'@
function Api-State($a, [string]$new) {
    $t = @($a.properties.configuration.ingress.traffic)
    if (@($t | Where-Object { (Prop $_ 'latestRevision') }).Count) { return 'traffic follows latestRevision' }
    $live = @($t | Where-Object { [int](Prop $_ 'weight') -gt 0 })
    if ($a.properties.configuration.activeRevisionsMode -cne 'Multiple' -or $live.Count -ne 1 -or $live[0].weight -ne 100) { return 'mode or traffic' }
    $latest = [string]$a.properties.latestRevisionName; $im = [string]$a.properties.template.containers[0].image
    if ($live[0].revisionName -ceq $ApiOldRev -and $latest -ceq $ApiOldRev -and $im -ceq $ApiOld) { return 'old' }
    if (-not $new -or $latest -cne $ApiNewRev -or $im -cne $new) { return "unexpected revision ($latest) or image" }
    if ($live[0].revisionName -ceq $ApiOldRev) { return 'staged' }
    if ($live[0].revisionName -ceq $ApiNewRev) { return 'new' }
    return 'unexpected traffic'
}
function Plain($o) {
    # everything except image, revision name, traffic and the added settings; settings compared by name
    $t = Copy-Deep $o.properties.template; $c = Copy-Deep $o.properties.configuration
    $t.containers[0].image = 'x'; $t.PSObject.Properties.Remove('revisionSuffix'); $c.ingress.PSObject.Properties.Remove('traffic')
    $t.containers[0].env = @($t.containers[0].env | Where-Object { $_ -and @($Added.Keys) -cnotcontains [string]$_.name })
    return (Snap @($t, $c, $o.identity))
}
function Added-Ok($o) { $e = @($o.properties.template.containers[0].env); foreach ($n in $Added.Keys) { $r = @($e | Where-Object { $_.name -ceq $n }); if ($r.Count -ne 1 -or [string](Prop $r[0] 'value') -cne $Added[$n]) { return $false } }; return $true }
function Added-None($o) { return (@($o.properties.template.containers[0].env | Where-Object { @($Added.Keys) -ccontains [string]$_.name }).Count -eq 0) }

function Collector-Problem($j) {
    # the exact approved P11n workload: pinned image, start command, schedule, identity, settings and complete template
    $b = JobProblem $j @($CollectorImage) $CollectorClient 'id-vr-prod-ledger-collector' $CollectorPins 'Schedule' 'python ledger_jobs_main.py collector'
    if ($b) { return $b }
    if ((Mask $j) -cne [string]$Baseline.collector) { return 'it differs from the approved P11n baseline in more than its image' }
    return $null
}
function Typed($o, $n) { $v = Prop $o $n; if ($null -eq $v) { return 'null' }; return (ConvertTo-Json -InputObject $v -Compress -Depth 5) }
function Probe-Problem($p, $exName, $target) {
    # every answer, with its exact JSON type and value; the report's own verdict alone proves nothing
    if ($null -eq $p) { return 'no report' }
    $denied = '[401,"identity_required",true]'
    $want = [ordered]@{ job = '"probe"'; execution = (ConvertTo-Json $exName); target = (ConvertTo-Json $target); health = '200'; setup_preview = $denied; setup_status = $denied; setup_stop = $denied
        quote_preview = $denied; export = '[401,"identity_required"]'; job_create = '[503,"studio_intake_paused"]'; writer = '[200,true,true,true]'; pass = 'true' }
    if ((@($p.PSObject.Properties.Name | Sort-Object -CaseSensitive) -join ',') -cne (@($want.Keys | Sort-Object -CaseSensitive) -join ',')) { return 'its list of answers is not the expected one' }
    foreach ($n in $want.Keys) { if ((Typed $p $n) -cne $want[$n]) { return "answer $n is $(Typed $p $n)" } }
    return $null
}
function Staged-Problem([string]$wantState) {
    # everything about the new API revision, read again now
    $x = Get-App $ApiApp
    if ((Api-State $x $ApiNew) -cne $wantState) { return "state $(Api-State $x $ApiNew)" }
    $t = TemplateProblem $x.properties.template; if ($t) { return "template: $t" }
    if ((Plain $x) -cne (Plain $api)) { return 'something other than the image and the four settings changed' }
    if (-not (Added-Ok $x)) { return 'the four download settings are not exact' }
    $e = EnvMap $x.properties.template.containers[0].env
    foreach ($n in $ApiPins.Keys) { if ((EnvVal $e $n) -cne $ApiPins[$n]) { return "setting $n" } }
    foreach ($n in $ApiForbidden) { if ($e.Contains($n)) { return "setting $n is present" } }
    if (-not (Has-Client $x $ApiPins.AZURE_CLIENT_ID)) { return 'identity' }
    $v = Az-Json @('containerapp', 'revision', 'show', '-g', $Rt, '-n', $ApiApp, '--revision', $ApiNewRev, '--query', '{health:properties.healthState,provisioning:properties.provisioningState,active:properties.active,template:properties.template}')
    if ((Prop $v 'health') -cne 'Healthy' -or (Prop $v 'provisioning') -cne 'Provisioned' -or (Prop $v 'active') -isnot [bool] -or -not $v.active) { return 'the revision is not healthy and active' }
    if ((TemplateKey $v.template) -cne (TemplateKey $x.properties.template)) { return "the revision's own image or settings are not the app's" }
    return $null
}

try {
Say "== P12b PHASE 1 (read-only). Log: $Log =="
if ((az account show --subscription $SubId --query id -o tsv) -ne $SubId) { Stop-Here 'cannot read the Video Render subscription' }
$dir = Join-Path $PSScriptRoot "p12b-files-$Commit"
if (@(Get-ChildItem -LiteralPath $dir -File).Count -ne $Files.Count) { Stop-Here "the folder $dir does not hold exactly the four files" }
foreach ($f in $Files.Keys) { if ((Get-FileHash -LiteralPath (Join-Path $dir $f) -Algorithm SHA256).Hash.ToLower() -cne $Files[$f]) { Stop-Here "$f is not the reviewed file" } }
Say 'the four files are the reviewed ones'
if (-not (IsPrivate (RegState))) { Stop-Here 'the Production registry is not private' }
$ApiNew = ''
if (Test-Path -LiteralPath $ImageFile) {
    $x = Get-Content -LiteralPath $ImageFile -Raw | ConvertFrom-Json
    if ($x.commit -cne $Commit -or [string]$x.digest -cnotmatch '^sha256:[0-9a-f]{64}$') { Stop-Here 'the saved image record is not usable' }
    $ApiNew = "$ProdReg/$Repo@$($x.digest)"; Say "re-run: the image is already in Production ($($x.digest))"
} else {
    $eng = docker version --format '{{.Server.Os}}/{{.Server.Arch}}' 2>$null
    if ($LASTEXITCODE -ne 0 -or $eng -ne 'linux/amd64') { Stop-Here "Docker Desktop is not running a linux/amd64 engine ($eng)" }
    $null = az acr repository show -n $Stg --image "${Repo}:$Tag" --subscription $SubId --only-show-errors -o none 2>$null
    if ($LASTEXITCODE -eq 0) { Stop-Here "staging already has ${Repo}:$Tag from an unfinished run; tell Claude" }
}
$api = Get-App $ApiApp
$state = Api-State $api $ApiNew
$tp = TemplateProblem $api.properties.template; if ($tp) { Stop-Here "the API template is not the approved one ($tp)" }
$ae = EnvMap $api.properties.template.containers[0].env
$bad = @($ApiPins.Keys | Where-Object { (EnvVal $ae $_) -cne $ApiPins[$_] }) + @($ApiForbidden | Where-Object { $ae.Contains($_) })
Say "API: $state; settings not as approved: $(if ($bad.Count) { $bad -join ',' } else { 'none' })"
if ($state -notin @('old', 'staged', 'new') -or $bad.Count -or -not (Has-Client $api $ApiPins.AZURE_CLIENT_ID)) { Stop-Here 'the API is not in the expected state' }
if ($(if ($state -eq 'old') { -not (Added-None $api) } else { -not (Added-Ok $api) })) { Stop-Here 'the download settings are not in the expected state' }
$prin = @($api.identity.userAssignedIdentities.PSObject.Properties | Where-Object { [string](Prop $_.Value 'clientId') -ceq $ApiPins.AZURE_CLIENT_ID } | ForEach-Object { [string]$_.Value.principalId })
$ra = @(Az-Json @('role', 'assignment', 'list', '--scope', $BlobScope, '--query', '[].{role:roleDefinitionName,principal:principalId,scope:scope}') | Where-Object { $_ -and $_.principal -ceq $prin[0] -and $_.role -ceq 'Storage Blob Data Reader' -and $_.scope -ieq $BlobScope })
if ($prin.Count -ne 1 -or $ra.Count -ne 1) { Stop-Here 'the API does not have its read access to the video folder' }
Say 'the API already has read-only access to the video folder'
$bf = Join-Path (Get-Location) $BaseName
if (-not (Test-Path -LiteralPath $bf) -or (Get-FileHash -LiteralPath $bf -Algorithm SHA256).Hash.ToLower() -cne $BaseSha) { Stop-Here "the approved P11n baseline is missing or changed ($BaseName)" }
$Baseline = Get-Content -LiteralPath $bf -Raw | ConvertFrom-Json
$cp = Collector-Problem (Get-Job $CollectorJob); if ($cp) { Stop-Here "the collector, whose image runs the probe, is not the approved workload ($cp)" }
Say 'the probe workload is the approved P11n collector image, identity, configuration and template'
if ($CheckOnly) { Say 'PHASE 1 PASS (check only). Nothing changed.'; exit 0 }
Say 'PHASE 1 PASS. Continuing (no key, no spend). About 5-10 minutes.'

$Phase2 = $true
$null = Save-Receipt 'IN_PROGRESS'
if (-not $ApiNew) {
    Say '== build =='
    az acr login -n $Stg --subscription $SubId --only-show-errors
    if ($LASTEXITCODE -ne 0) { Stop-Here 'staging sign-in failed' }
    $ctx = Join-Path $PSScriptRoot "build-p12b-$Stamp"; New-Item -ItemType Directory -Path $ctx | Out-Null
    foreach ($f in $Files.Keys) { Copy-Item -LiteralPath (Join-Path $dir $f) -Destination $ctx }
    "FROM $StgReg/$Repo@$OldDigest`nCOPY $(@($Files.Keys) -join ' ') /app/`n" | Set-Content -LiteralPath (Join-Path $ctx 'Dockerfile') -Encoding utf8NoBOM -NoNewline
    $local = "r184-api:local-$Commit"
    docker build --platform linux/amd64 --pull --provenance=false --sbom=false -t $local $ctx
    if ($LASTEXITCODE -ne 0) { Stop-Here 'docker build failed (nothing pushed)' }
    $id = [string](docker image inspect $local --format '{{.Id}}')
    if ($id -cnotmatch '^sha256:[0-9a-f]{64}$') { Stop-Here "unexpected local image $id" }
    $envFile = Join-Path $ctx 'smoke.env'
    @("WANT=$($Files | ConvertTo-Json -Compress)", 'ENABLE_V50_LONG_VIDEO_QUOTES=true', 'ENABLE_V50_LONG_VIDEO_RESERVATIONS=true', 'AZURE_STORAGE_ACCOUNT=stvrprod41fbffdc') + @($Added.Keys | ForEach-Object { "$_=$($Added[$_])" }) | Set-Content -LiteralPath $envFile -Encoding utf8NoBOM
    $so = $Smoke | docker run -i --rm --platform linux/amd64 --network none --env-file $envFile --entrypoint python $local -
    $code = $LASTEXITCODE; $so = ($so | Out-String).Trim(); Say "smoke: $so"
    if ($code -ne 0) { Stop-Here 'the image smoke check failed (nothing pushed)' }
    $ref = "$StgReg/${Repo}:$Tag"
    if (Remote $ref) { Stop-Here "$ref appeared since the check; not overwriting" }
    docker image tag $local $ref; docker image push $ref
    if ($LASTEXITCODE -ne 0) { Stop-Here 'push to staging failed' }
    $r = Remote $ref
    if (-not $r -or $r.digest -cne $id -or $SingleTypes -cnotcontains $r.media) { Stop-Here 'the staging digest is not the tested image' }
    docker logout $StgReg | Out-Null
    $done = $false
    try {
        Say 'Production registry bypass -> AzureServices (temporary, this import only)'
        az acr update -n $Prod -g $Rt --subscription $SubId --allow-trusted-services true --only-show-errors -o none
        if ($LASTEXITCODE -ne 0) { throw 'could not set the bypass' }
        for ($i = 1; $i -le 6 -and -not $done; $i++) {
            az acr import --name $Prod -g $Rt --subscription $SubId --registry $StgId --source "$Repo@$($r.digest)" --image "${Repo}:$Tag" --only-show-errors
            if ($LASTEXITCODE -eq 0) { $done = $true; Say "import accepted (attempt $i)" } else { Start-Sleep -Seconds 30 }
        }
    } finally { az acr update -n $Prod -g $Rt --subscription $SubId --allow-trusted-services false --only-show-errors -o none; Say "bypass -> None (exit $LASTEXITCODE)" }
    Start-Sleep -Seconds 10
    if (-not (IsPrivate (RegState))) { Stop-Here 'THE PRODUCTION REGISTRY IS NOT BACK TO PRIVATE. Tell Claude now' }
    if (-not $done) { Stop-Here 'the import did not succeed (the registry is private again)' }
    $ApiNew = "$ProdReg/$Repo@$($r.digest)"
    [ordered]@{ commit = $Commit; digest = $r.digest; base = $OldDigest; smoke = $so } | ConvertTo-Json | Set-Content -LiteralPath $ImageFile -Encoding utf8NoBOM
}
$receipt.image = $ApiNew; $null = Save-Receipt 'IN_PROGRESS'

Say '== new API revision =='
if ($state -eq 'old') {
    if ((SnapOf (Get-App $ApiApp)) -cne (SnapOf $api)) { Stop-Here 'the API changed since phase 1' }
    $tpl = Copy-Deep $api.properties.template; $tpl.containers[0].image = $ApiNew
    $tpl.containers[0].env = @($tpl.containers[0].env) + @($Added.Keys | ForEach-Object { [pscustomobject]@{ name = $_; value = $Added[$_] } })
    if ($tpl.PSObject.Properties['revisionSuffix']) { $tpl.revisionSuffix = "r184-$Commit" } else { $tpl | Add-Member -NotePropertyName revisionSuffix -NotePropertyValue "r184-$Commit" }
    $null = Rest 'patch' (AppPath $ApiApp) @{ properties = @{ template = $tpl } }
    Say "requested $ApiNewRev at 0% (traffic stays on $ApiOldRev)"
}
$st = Wait-Revision $ApiApp $ApiNewRev
$want = $(if ($state -eq 'new') { 'new' } else { 'staged' }); $sp = Staged-Problem $want
Say "$ApiNewRev health=$(if ($st) { $st.health } else { 'unknown' }); check: $(if ($sp) { $sp } else { 'only the image and four settings changed' })"
if (-not $st -or $sp) { Stop-Here 'the new API revision is not as expected (not promoted)' }
if ([string]$st.fqdn -notmatch "^$([regex]::Escape($ApiNewRev))\.") { Stop-Here 'the new revision has no address of its own' }
$base = "https://$($st.fqdn)"
$cp = Collector-Problem (Get-Job $CollectorJob); if ($cp) { Stop-Here "the collector is not the approved workload ($cp); not promoted" }
$cmd = @('python', '-c', $Probe, $base, $WriterUrl, $InvDigest)
$cc = [pscustomobject]@{ name = 'r184'; image = $CollectorImage; env = @() }                          # the pinned image; the probe gets no settings at all
$pr = Run-Check $CollectorJob $cc $cmd 'R184P12B'
$pp = $pr.report
Say "probe $($pr.execution) status=$($pr.status): $(if ($pp) { $pp | ConvertTo-Json -Compress } else { 'no report line' })"
$receipt.probe = [ordered]@{ execution = $pr.execution; status = $pr.status; line = $pr.line; image = $CollectorImage }
if ($pr.status -cne 'Succeeded') { Stop-Here 'the probe run did not succeed (not promoted)' }
$own = Exec-Template $CollectorJob $pr.execution
$wantRun = [pscustomobject]@{ containers = @([pscustomobject]@{ name = 'r184'; image = $CollectorImage; command = $cmd; env = @() }) }
if (-not $own -or (TemplateKey $own) -cne (TemplateKey $wantRun)) { Stop-Here "the probe run's own image, command or settings are not exactly what was asked for (not promoted)" }
$prob = Probe-Problem $pp $pr.execution $base; if ($prob) { Stop-Here "the probe did not prove the new revision: $prob (not promoted)" }
$cp = Collector-Problem (Get-Job $CollectorJob); if ($cp) { Stop-Here "the collector changed during the probe ($cp); not promoted" }
Say 'probe proven: exact image, command and no settings; all twelve answers exact'
if ($state -ne 'new') {
    $rb = "az containerapp ingress traffic set -g $Rt -n $ApiApp --subscription $SubId --revision-weight $ApiOldRev=100 $ApiNewRev=0"
    $receipt.rollback += $rb; $null = Save-Receipt 'IN_PROGRESS'; Say "ROLLBACK (do not run unless told): $rb"
    $sp = Staged-Problem 'staged'; if ($sp) { Stop-Here "right before the switch: $sp; not promoted" }
    $null = Az-Json @('containerapp', 'ingress', 'traffic', 'set', '-g', $Rt, '-n', $ApiApp, '--revision-weight', "$ApiNewRev=100", "$ApiOldRev=0")
}
$sp = Staged-Problem 'new'; if ($sp) { Stop-Here "read-back after the switch: $sp" }
$receipt.api = [ordered]@{ revision = $ApiNewRev; image = $ApiNew; traffic = 100 }
$rs = Save-Receipt 'PASS'
Say "receipt $(Split-Path $Rp -Leaf) sha256=$rs"
Say "RESULT: PASS - Studio download now works from the ledger's records. Nothing was rendered or spent. Tell Claude 'done'."
} catch { Say "ERROR: $($_.Exception.Message)"; if ($Phase2) { try { $null = Save-Receipt "ERROR: $($_.Exception.Message)" } catch {} }
          foreach ($x in @($receipt.rollback)) { Say "  rollback available: $x" }; Say "RESULT: STOPPED at an error. Nothing was rendered or spent. Tell Claude 'done'."; exit 2 }
