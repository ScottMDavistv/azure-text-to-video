<#
R184 P11n - ROLLOUT of the closeout images (P11m, source f5a1888) to Production, before any activation:
  1 ledger writer   2 API (new revision at 0% -> probe -> 100%)   3 Studio   4 collector   5 lane (image + its deployment digest)
Only images change (plus the lane's own LEDGER_DEPLOYMENT_IMAGE_DIGEST). No setting, identity, grant, key, schedule, ledger command,
Fal call from this script, activation, Resume or render. Settlement, adopter, one-clip and personal secrets are not touched.

SAFETY GATE: before the first change, before the lane change and at the end, the settlement identity reads the ledger (read-only).
It must report BOTH stops latched, NO activation, baseline set, no exposure; the stop version and epoch must not change.
(An activation is bound to the lane image: a later lane change would need a new render key. So this runs before activation.)

PHASE 1 (read-only): SHA-checked PASS P11m receipt; registry private; every app and job is exactly the approved workload, on
  either its current image or the new one. Re-running after a stop is safe: a stage already on the new image is verified, not redone.
PHASE 2: each stage re-reads its resource, writes its rollback command to the receipt BEFORE the change, changes it, reads it back,
  and proves it. The first problem stops the script; later stages are not touched.
Receipt r184-p11n-receipt-<utc>.json (+ .sha256), log r184-p11n-log-<utc>.txt. P11d3 takes its image pins from this receipt.

Run:  pwsh -ExecutionPolicy Bypass -File .\p11n_rollout.ps1   [-CheckOnly]
#>
param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rt = 'rg-textvideo-r4-window'
$Prod = 'acrv437adb5497afca'; $ProdReg = "$Prod.azurecr.io"; $ArmApi = '2024-03-01'
$Commit = 'f5a188809ffe03e8523f6fba08d390b5d2ac31eb'
$PageSha = '461a06bfb68e74759f904db6a54699fa5d22886ea399ffa91045e215662d8674'
$Account = 'fal-e4485d481c5bbf538b79d0fa'
$InvDigest = 'ad570deb0db39180ca647172766cb52106989b48b8e1373e32c4e07ed676e408'
$Inventory = '[{"account":"fal-e4485d481c5bbf538b79d0fa","audience":"api://b84822b9-6591-453f-ab57-3732c37f0af0","environment":"prod","identity":"8b81bbc9-0802-46e1-a419-7745137a75c2","storageAccount":"stvrprod41fbffdc","synthetic":false,"table":"LvCapF184"}]'
$WriterUrl = 'https://ca-vr-prod-ledger-writer.internal.livelystone-efc4330f.eastus.azurecontainerapps.io'
$WriterAud = 'api://b84822b9-6591-453f-ab57-3732c37f0af0'
$StudioUrl = 'https://ca-textvideo-studio-v44-pilot.livelystone-efc4330f.eastus.azurecontainerapps.io'
$Project = '2f5544c3-264e-42d4-8efc-89dd73a22f16'
$Vault = 'kv-vr-prod-41fbffdc'
$WriterApp = 'ca-vr-prod-ledger-writer'; $ApiApp = 'ca-textvideo-api-v44-pilot'; $StudioApp = 'ca-textvideo-studio-v44-pilot'
$CollectorJob = 'job-r184-collector'; $LaneJob = 'job-r184-lane-long'; $SettleJob = 'job-r184-settlement'
$Suffix = 'r184-f5a1888'
# the running images (PASS receipts P11l, P11b3, P11f, P11k8/P11k9, P11j)
$WriterOld = "$ProdReg/v43/1e5950bf27ef/ledger-writer@sha256:81a261a05f80290b8ae6f0928d74a22e250ca3af36bd83d7e8616b0a1e21188a"; $WriterOldRev = "$WriterApp--r184-f1087d9"
$ApiOld = "$ProdReg/v43/1e5950bf27ef/api@sha256:032d19be689eb544df6377febcd788656cca0ce8397229dcebe1cd1524aae292"; $ApiOldRev = "$ApiApp--r184-eec3557-b"
$StudioOld = "$ProdReg/v43/bc54864a6f2a/studio@sha256:a63b44d9ecc7ddcb8fe87e36d995c5c2a372d54937ed4e0cde965e146f66b40c"
$CollectorOld = "$ProdReg/v43/1e5950bf27ef/worker@sha256:179aa1440e9b22e8bcb184ee32464f1ec5f4065c772be09103ea87dfeb27b540"
$LaneOld = "$ProdReg/v43/1e5950bf27ef/worker@sha256:450565fe8aabeeb7276ebbbfb00dcfc83ef27786917f3d8cf8401225e335af02"
$SettleImage = "$ProdReg/v43/1e5950bf27ef/worker@sha256:ca8ed7b55e76583a07a94c0105d5ca7398296d5b4670f78186bc480d58d9b39c"
$IdBase = "/subscriptions/$SubId/resourcegroups/$Rt/providers/Microsoft.ManagedIdentity/userAssignedIdentities"
$CollectorClient = '23e30569-63c4-43d0-8bd7-c5541cace6f1'; $LaneClient = 'ce476182-84be-499c-a3a5-2666fd02a3f6'; $SettleClient = '950483f7-b61d-411c-96a9-4a57c4a293b2'
$WriterClient = '8b81bbc9-0802-46e1-a419-7745137a75c2'   # the inventory's writer identity is checked by the writer itself at start
$LedgerPins = [ordered]@{ LEDGER_ACCOUNT_FP = $Account; LEDGER_INVENTORY_DIGEST = $InvDigest; LEDGER_WRITER_URL = $WriterUrl
    LEDGER_WRITER_AUDIENCE = $WriterAud; LEDGER_ENVIRONMENT = 'prod' }
$CollectorPins = [ordered]@{ AZURE_CLIENT_ID = $CollectorClient; STUDIO_FAL_COLLECTOR_CLIENT_ID = $CollectorClient; STUDIO_FAL_VAULT_NAME = $Vault
    STUDIO_FAL_COLLECTOR_BILLING_SECRET_NAME = 'team-fal-billing-read'; STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION = '486156ca458c4e939d60b6c36820c641'
    STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_NAME = 'team-fal-requests-read'; STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_VERSION = '51c9a916a0894fb68400eab8512734d0' }
$LanePins = [ordered]@{ AZURE_CLIENT_ID = $LaneClient; STUDIO_FAL_RENDER_CLIENT_ID = $LaneClient; STUDIO_FAL_VAULT_NAME = $Vault; LEDGER_LANE = 'long-video'
    STUDIO_FAL_RENDER_SECRET_NAME = 'team-fal-render'; STUDIO_FAL_RENDER_SECRET_VERSION = '5875841b00db4efbbea20e6e1b63aa1f' }
$ApiPins = [ordered]@{ STUDIO_INTAKE_PAUSED = 'true'; STUDIO_INTAKE_SCOPES = 'long-video-quotes,ledger-setup'; R184_LONG_VIDEO_MODE = '1'; R184_LEDGER_SETUP = '1'
    AZURE_CLIENT_ID = 'd837c2fd-1c11-447a-9efa-fea08454f112'; LEDGER_ACCOUNT_FP = $Account; LEDGER_INVENTORY_DIGEST = $InvDigest
    LEDGER_WRITER_URL = $WriterUrl; LEDGER_WRITER_AUDIENCE = $WriterAud }
$ApiForbidden = @('FAL_KEY', 'FAL_API_KEY', 'FAL_BILLING_KEY', 'FAL_REQUESTS_KEY', 'STUDIO_FAL_RENDER_SECRET_VERSION',
    'V50_LONG_VIDEO_PROVIDER', 'ENABLE_V501_DEV_QUOTE_ONLY', 'ENABLE_V51_LONG_VIDEO_FIXTURE_MODEL', 'API_ACCESS_TOKEN')
$Terminal = @('Succeeded', 'Failed', 'Stopped', 'Degraded')

$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p11n-log-$Stamp.txt"
$Rp = Join-Path (Get-Location) "r184-p11n-receipt-$Stamp.json"
$receipt = [ordered]@{ step = 'p11n-rollout'; utc = $Stamp; commit = $Commit; rollback = @() }
$Phase2 = $false
function Say($m) { $line = "[{0:u}] {1}" -f (Get-Date).ToUniversalTime(), $m; Write-Host $line; Add-Content -LiteralPath $Log -Value $line -Encoding utf8 }
function Save-Receipt($result) {
    $receipt.result = $result
    $receipt | ConvertTo-Json -Depth 14 | Set-Content -LiteralPath $Rp -Encoding utf8NoBOM
    $rs = (Get-FileHash -LiteralPath $Rp -Algorithm SHA256).Hash.ToLower()
    "$rs  $(Split-Path $Rp -Leaf)" | Set-Content -LiteralPath "$Rp.sha256" -Encoding ascii
    return $rs
}
function Stop-Here($m) {
    Say "STOP: $m"
    if ($Phase2) { try { $null = Save-Receipt "STOPPED: $m" } catch {} }
    foreach ($x in @($receipt.rollback)) { Say "  rollback available: $x" }
    Say "RESULT: STOPPED. Tell Claude 'done'."; exit 2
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
function SameButImage($a, $b, [string[]]$AlsoEnv = @()) {
    # template (image, revision suffix and the named settings masked), configuration and identity must be equal
    $x = Copy-Deep $a.properties.template; $y = Copy-Deep $b.properties.template
    foreach ($t in @($x, $y)) {
        $t.containers[0].image = 'x'
        if ($t.PSObject.Properties['revisionSuffix']) { $t.revisionSuffix = 'x' }
        foreach ($e in @($t.containers[0].env | Where-Object { $_ -and $AlsoEnv -contains $_.name })) { $e.value = 'x' }
    }
    return ((Snap $x) -ceq (Snap $y) -and (Snap $a.properties.configuration) -ceq (Snap $b.properties.configuration) -and (Snap $a.identity) -ceq (Snap $b.identity))
}
function JobProblem($j, $images, $client, $identityName, $pins, [string]$trigger, [string]$command) {
    $c = @($j.properties.template.containers)
    if ($c.Count -ne 1) { return 'containers' }
    if ($images -cnotcontains [string]$c[0].image) { return "image $($c[0].image)" }
    $cfg = $j.properties.configuration
    if ([string]$cfg.triggerType -cne $trigger) { return "trigger $($cfg.triggerType)" }
    if ($trigger -ceq 'Schedule') {
        $cron = $(if ($cfg.PSObject.Properties['scheduleTriggerConfig'] -and $cfg.scheduleTriggerConfig) { [string]$cfg.scheduleTriggerConfig.cronExpression } else { '' })
        if ($cron -cne '* * * * *') { return "schedule '$cron'" }
    }
    if ($command -and (@($c[0].command) -join ' ') -cne $command) { return 'command' }
    if ([string]$j.identity.type -cne 'UserAssigned') { return 'identity type' }
    $ids = @($j.identity.userAssignedIdentities.PSObject.Properties.Name)
    if ($ids.Count -ne 1 -or $ids[0].ToLowerInvariant() -ne "$IdBase/$identityName".ToLowerInvariant() -or [string]$j.identity.userAssignedIdentities.($ids[0]).clientId -ne $client) { return 'identity' }
    $m = EnvMap $c[0].env
    if (@($c[0].env | Where-Object { $_ }).Count -ne $m.Count) { return 'duplicate settings' }
    foreach ($set in @($LedgerPins, $pins)) { foreach ($n in $set.Keys) { if ((EnvVal $m $n) -cne $set[$n]) { return "setting $n" } } }
    if ($m.Contains('LEDGER_ATTEST_CHALLENGE')) { return 'LEDGER_ATTEST_CHALLENGE is set' }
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
function Executions($job) {
    $l = Az-Json @('containerapp', 'job', 'execution', 'list', '-g', $Rt, '-n', $job, '--query', '[].{name:name,status:properties.status,start:properties.startTime}')
    return @($l | Where-Object { $_ })
}
function Exec-Log($job, $exName, $container) {
    return (& az containerapp job logs show -g $Rt -n $job --subscription $SubId --execution $exName --container $container --tail 100 --format text --only-show-errors 2>$null | Out-String)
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
function Bound($r, $jobWord, $client) {
    # evidence only if the run succeeded and its own line names this execution, job and identity
    $p = $r.report
    return ($r.status -ceq 'Succeeded' -and $p -and (Prop $p 'pass') -is [bool] -and (Prop $p 'pass') -and (Prop $p 'job') -ceq $jobWord `
            -and (Prop $p 'execution') -ceq $r.execution -and (Prop $p 'clientId') -ceq $client)
}

$head = @'
import base64, json, os, sys
out = {"job": sys.argv[1], "execution": os.environ.get("CONTAINER_APP_JOB_EXECUTION_NAME", ""), "clientId": os.environ.get("AZURE_CLIENT_ID", "")}
try:
    from ledger_identity import LedgerSettings, connect, managed_identity_credential, require_managed_identity_backend
    require_managed_identity_backend(os.environ)
    s = LedgerSettings(os.environ)
    tok = managed_identity_credential(s.client_id, os.environ).get_token(s.audience + "/.default").token
    out["roles"] = json.loads(base64.urlsafe_b64decode(tok.split(".")[1] + "==")).get("roles")
    client = connect(os.environ)
    out["writer"] = "protocol and inventory ok"

'@
$tail = @'

    out["pass"] = True
except Exception as exc:
    out["pass"], out["error"] = False, type(exc).__name__[:40]
print("R184P11N " + json.dumps(out, sort_keys=True))
sys.exit(0 if out["pass"] else 1)
'@
$StateProg = $head + @'
    a, act = client.read("account"), client.read("activation")
    if a.kind != "committed" or act.kind != "committed":
        raise RuntimeError("read")
    out["activation"] = "none" if act.result is None else str(act.result.get("state"))
    for k in ("admissionStopped", "dispatchStopped", "baselineSet", "collectorEpoch", "stopVersion", "exposureNano", "unmatchedNano", "postedNano"):
        out[k] = a.result[k]
'@ + $tail
$CollectorCheck = $head + @'
    import ledger_jobs_main, r184_observability
    ledger_jobs_main.validate_collector_settings(os.environ)
    import studio_vault_credentials as v
    out["readNames"] = [n for n, _ in v._read_secrets(os.environ, v._COLLECTOR)]
'@ + $tail
$LaneCheck = $head + @'
    import ledger_worker_main, r184_observability, studio_vault_credentials as v
    out["renderName"] = v._render_secrets(os.environ)[0][0]
    out["deploymentDigest"] = os.environ["LEDGER_DEPLOYMENT_IMAGE_DIGEST"]
'@ + $tail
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
r = call("POST", base + f"/projects/{P}/jobs"); out["job_create"] = [r[0], code(r)]
w = call("GET", writer + "/healthz"); wd = w[1] if isinstance(w[1], dict) else {}
out["writer"] = [w[0], wd.get("ok") is True, wd.get("inventory") == digest, wd.get("protocol") == 3]
out["pass"] = (out["health"] == 200 and all(out[n] == [401, "identity_required", True] for n in ("setup_preview", "setup_status", "setup_stop"))
               and out["quote_preview"][:2] == [401, "identity_required"] and out["job_create"] == [503, "studio_intake_paused"]
               and out["writer"] == [200, True, True, True])
print("R184P11N " + json.dumps(out, sort_keys=True))
sys.exit(0 if out["pass"] else 1)
'@
function Ledger-State($why) {
    $sj = Get-Job $SettleJob
    $bad = JobProblem $sj @($SettleImage) $SettleClient 'id-vr-prod-ledger-settle' ([ordered]@{ AZURE_CLIENT_ID = $SettleClient }) 'Manual' 'python ledger_jobs_main.py settlement'
    if ($bad) { Stop-Here "the settlement job is not the approved workload ($bad)" }
    $r = Run-Check $SettleJob $sj.properties.template.containers[0] @('python', '-c', $StateProg, 'ledger-state') 'R184P11N'
    $p = $r.report
    Say "ledger state ($why) $($r.execution) status=$($r.status): $(if ($p) { $p | ConvertTo-Json -Compress } else { 'no report line' })"
    $safe = ((Bound $r 'ledger-state' $SettleClient) -and (@(Prop $p 'roles') -join ',') -ceq 'Ledger.Settle' `
             -and (Prop $p 'admissionStopped') -is [bool] -and (Prop $p 'admissionStopped') -and (Prop $p 'dispatchStopped') -is [bool] -and (Prop $p 'dispatchStopped') `
             -and (Prop $p 'activation') -ceq 'none' -and (Prop $p 'baselineSet') -is [bool] -and (Prop $p 'baselineSet') `
             -and [string](Prop $p 'exposureNano') -ceq '0' -and [string](Prop $p 'unmatchedNano') -ceq '0' -and [string](Prop $p 'postedNano') -ceq '0')
    if (-not $safe) { Stop-Here "the ledger is not proven safe ($why): both stops latched, no activation, baseline set and no charges are required" }
    return [ordered]@{ execution = $r.execution; stopVersion = [int]$p.stopVersion; epoch = [int]$p.collectorEpoch; activation = 'none'; stopsLatched = $true }
}
function Newest-Receipt($pattern, $step) {
    foreach ($rf in @(Get-ChildItem -LiteralPath (Get-Location) -Filter $pattern | Sort-Object Name -Descending)) {
        $sf = "$($rf.FullName).sha256"; if (-not (Test-Path -LiteralPath $sf)) { continue }
        $h = (Get-FileHash -LiteralPath $rf.FullName -Algorithm SHA256).Hash.ToLower()
        if ($h -ne ((Get-Content -LiteralPath $sf -Raw).Trim() -split '\s+')[0]) { continue }
        try { $rj = Get-Content -LiteralPath $rf.FullName -Raw | ConvertFrom-Json } catch { continue }
        if ($rj.step -ceq $step -and $rj.result -ceq 'PASS' -and $rj.commit -ceq $Commit) { return ,@($rj, $rf.Name, $h) }
    }
    return $null
}

try {
# ================================================================== PHASE 1 (read-only)
Say "== P11n PHASE 1 (read-only). Log: $Log =="
if ((az account show --subscription $SubId --query id -o tsv) -ne $SubId) { Stop-Here 'cannot read the Video Render subscription' }
$m0 = Newest-Receipt 'r184-p11m-receipt-*.json' 'p11m-images'
if (-not $m0) { Stop-Here 'no SHA-checked PASS P11m receipt for f5a1888 in this folder' }
$img = $m0[0].production
foreach ($p in @(@('writer', 'v43/1e5950bf27ef/ledger-writer'), @('api', 'v43/1e5950bf27ef/api'), @('worker', 'v43/1e5950bf27ef/worker'), @('studio', 'v43/bc54864a6f2a/studio'))) {
    if ([string]$img.($p[0]) -notmatch "^$([regex]::Escape("$ProdReg/$($p[1])"))@sha256:[0-9a-f]{64}$") { Stop-Here "the P11m $($p[0]) reference is not a Production digest" }
    if ([string]$m0[0].built.($p[0]).imageId -cne ([string]$img.($p[0]) -split '@')[1] -or [string]$m0[0].staging.($p[0]).digest -cne ([string]$img.($p[0]) -split '@')[1]) { Stop-Here "the P11m $($p[0]) digests do not agree" }
}
$WriterNew = [string]$img.writer; $ApiNew = [string]$img.api; $WorkerNew = [string]$img.worker; $StudioNew = [string]$img.studio
$WorkerDigest = ($WorkerNew -split '@')[1]; $LaneOldDigest = ($LaneOld -split '@')[1]
$WriterNewRev = "$WriterApp--$Suffix"; $ApiNewRev = "$ApiApp--$Suffix"
$receipt.p11m = [ordered]@{ receipt = $m0[1]; sha256 = $m0[2]; images = $img }
Say "P11m PASS $($m0[1])"
if (-not (IsPrivate (RegState))) { Stop-Here 'the Production registry is not private' }

$writer = Get-App $WriterApp
$wc = @($writer.properties.template.containers); $we = EnvMap $wc[0].env; $ing = $writer.properties.configuration.ingress
$writerState = $(if ($wc[0].image -ceq $WriterOld -and $writer.properties.latestRevisionName -ceq $WriterOldRev) { 'old' }
                 elseif ($wc[0].image -ceq $WriterNew -and $writer.properties.latestRevisionName -ceq $WriterNewRev) { 'new' } else { 'unexpected' })
$wOk = ($writerState -ne 'unexpected' -and $writer.properties.configuration.activeRevisionsMode -ceq 'Single' -and $wc.Count -eq 1 -and (EnvVal $we 'AZURE_CLIENT_ID') -ceq $WriterClient `
        -and (EnvVal $we 'LEDGER_ACCOUNT_FP') -ceq $Account -and (EnvVal $we 'LEDGER_INVENTORY') -ceq $Inventory -and -not $we.Contains('LEDGER_INIT_ACCOUNT') `
        -and "https://$($ing.fqdn)" -ceq $WriterUrl -and $ing.external -eq $false)
Say "writer: $writerState, approved configuration=$wOk"
if (-not $wOk) { Stop-Here "the writer is not in the expected state ($($wc[0].image), $($writer.properties.latestRevisionName))" }

function Api-State($a) {
    $t = @($a.properties.configuration.ingress.traffic)
    if (@($t | Where-Object { $_.PSObject.Properties['latestRevision'] -and $_.latestRevision }).Count -ne 0) { return 'traffic follows latestRevision' }
    $live = @($t | Where-Object { $_.weight -gt 0 })
    if ($a.properties.configuration.activeRevisionsMode -cne 'Multiple' -or $live.Count -ne 1 -or $live[0].weight -ne 100) { return 'mode or traffic' }
    $latest = [string]$a.properties.latestRevisionName; $im = [string]$a.properties.template.containers[0].image
    if ($live[0].revisionName -ceq $ApiOldRev -and $latest -ceq $ApiOldRev -and $im -ceq $ApiOld) { return 'old' }
    if ($live[0].revisionName -ceq $ApiOldRev -and $latest -ceq $ApiNewRev -and $im -ceq $ApiNew) { return 'staged' }
    if ($live[0].revisionName -ceq $ApiNewRev -and $latest -ceq $ApiNewRev -and $im -ceq $ApiNew) { return 'new' }
    return "unexpected revision ($latest) or image"
}
$api = Get-App $ApiApp
$apiState = Api-State $api
$ae = EnvMap $api.properties.template.containers[0].env
$aBad = @($ApiPins.Keys | Where-Object { (EnvVal $ae $_) -cne $ApiPins[$_] }) + @($ApiForbidden | Where-Object { $ae.Contains($_) })
Say "API: $apiState, settings not as approved: $(if ($aBad.Count) { $aBad -join ',' } else { 'none' })"
if ($apiState -notin @('old', 'staged', 'new') -or $aBad.Count -ne 0) { Stop-Here 'the API is not in the expected state' }

$studio = Get-App $StudioApp
$sc = @($studio.properties.template.containers); $se = EnvMap $sc[0].env
$studioState = $(if ($sc[0].image -ceq $StudioOld) { 'old' } elseif ($sc[0].image -ceq $StudioNew -and $studio.properties.latestRevisionName -ceq "$StudioApp--$Suffix") { 'new' } else { 'unexpected' })
$sOk = ($studioState -ne 'unexpected' -and $sc.Count -eq 1 -and (EnvVal $se 'STUDIO_DURABLE_MODE') -ceq 'owner-synthetic' -and (EnvVal $se 'STUDIO_ENABLE_R184_LEDGER') -ceq 'true' -and (EnvVal $se 'STUDIO_ENABLE_R184_SETUP') -ceq 'true')
Say "Studio: $studioState, approved configuration=$sOk"
if (-not $sOk) { Stop-Here "Studio is not in the expected state ($($sc[0].image))" }

$collector = Get-Job $CollectorJob
$bad = JobProblem $collector @($CollectorOld, $WorkerNew) $CollectorClient 'id-vr-prod-ledger-collector' $CollectorPins 'Schedule' ''
if (-not $bad) { $ce = EnvMap $collector.properties.template.containers[0].env; foreach ($n in @('STUDIO_FAL_RENDER_SECRET_NAME', 'STUDIO_FAL_RENDER_SECRET_VERSION')) { if ($ce.Contains($n)) { $bad = "setting $n present" } } }
if ($bad) { Stop-Here "the collector is not the approved workload ($bad)" }
$collectorState = $(if ($collector.properties.template.containers[0].image -ceq $WorkerNew) { 'new' } else { 'old' })
Say "collector: $collectorState, every minute, approved workload"

function Lane-Problem($j) {
    $b = JobProblem $j @($LaneOld, $WorkerNew) $LaneClient 'id-vr-prod-lane-long' $LanePins 'Manual' 'python ledger_worker_main.py'
    if ($b) { return $b }
    $c = $j.properties.template.containers[0]
    if ((EnvVal (EnvMap $c.env) 'LEDGER_DEPLOYMENT_IMAGE_DIGEST') -cne ([string]$c.image -split '@')[1]) { return 'its deployment digest is not its image' }
    return $null
}
$lane = Get-Job $LaneJob
$bad = Lane-Problem $lane
if ($bad) { Stop-Here "the lane is not the approved workload ($bad)" }
$laneState = $(if ($lane.properties.template.containers[0].image -ceq $WorkerNew) { 'new' } else { 'old' })
if (@(Executions $LaneJob | Where-Object { $_.status -notin $Terminal }).Count) { Stop-Here 'a lane execution is in flight' }
Say "lane: $laneState, Manual, idle, approved workload"
Say "PLAN: writer $writerState -> new; API $apiState -> new; Studio $studioState -> new; collector $collectorState -> new; lane $laneState -> new"
if ($CheckOnly) { Say 'PHASE 1 PASS (check only). Nothing changed.'; exit 0 }
Say 'PHASE 1 PASS. Continuing (no pause: no key, no spend). About 15-20 minutes.'

# ================================================================== PHASE 2
$Phase2 = $true
$null = Save-Receipt 'IN_PROGRESS'
$state0 = Ledger-State 'before any change'
$receipt.stateBefore = $state0
function Same-State($s) { return ($s.stopVersion -eq $state0.stopVersion -and $s.epoch -eq $state0.epoch) }

# ------------------------------------------------------------------ 1 writer
Say '== 1/5 writer =='
if ($writerState -eq 'old') {
    if ((SnapOf (Get-App $WriterApp)) -cne (SnapOf $writer)) { Stop-Here 'the writer changed since phase 1' }
    $rb = "az containerapp update -g $Rt -n $WriterApp --subscription $SubId --image $WriterOld --revision-suffix r184-f1087d9-rb"
    $receipt.rollback += $rb; $null = Save-Receipt 'IN_PROGRESS'; Say "ROLLBACK: $rb"
    $tpl = Copy-Deep $writer.properties.template
    $tpl.containers[0].image = $WriterNew
    if ($tpl.PSObject.Properties['revisionSuffix']) { $tpl.revisionSuffix = $Suffix } else { $tpl | Add-Member -NotePropertyName revisionSuffix -NotePropertyValue $Suffix }
    $null = Rest 'patch' (AppPath $WriterApp) @{ properties = @{ template = $tpl } }
}
$st = Wait-Revision $WriterApp $WriterNewRev
$w2 = Get-App $WriterApp
$ok = ($st -and $st.health -ceq 'Healthy' -and $w2.properties.template.containers[0].image -ceq $WriterNew -and $w2.properties.latestRevisionName -ceq $WriterNewRev -and (SameButImage $w2 $writer))
Say "writer $WriterNewRev health=$(if ($st) { $st.health } else { 'unknown' }); only the image changed=$(SameButImage $w2 $writer)"
if (-not $ok) { Stop-Here 'the writer read-back differs' }
$s1 = Ledger-State 'through the new writer'
if (-not (Same-State $s1)) { Stop-Here 'the stop version or collector epoch changed while the writer was replaced' }
$receipt.writer = [ordered]@{ revision = $WriterNewRev; image = $WriterNew; health = $st.health; state = $s1 }
$null = Save-Receipt 'IN_PROGRESS'

# ------------------------------------------------------------------ 2 API
Say '== 2/5 API =='
if ($apiState -eq 'old') {
    if ((SnapOf (Get-App $ApiApp)) -cne (SnapOf $api)) { Stop-Here 'the API changed since phase 1' }
    $tpl = Copy-Deep $api.properties.template
    $tpl.containers[0].image = $ApiNew
    if ($tpl.PSObject.Properties['revisionSuffix']) { $tpl.revisionSuffix = $Suffix } else { $tpl | Add-Member -NotePropertyName revisionSuffix -NotePropertyValue $Suffix }
    $null = Rest 'patch' (AppPath $ApiApp) @{ properties = @{ template = $tpl } }
    Say "requested $ApiNewRev at 0% (traffic stays on $ApiOldRev)"
}
$st = Wait-Revision $ApiApp $ApiNewRev
$a2 = Get-App $ApiApp
$want = $(if ($apiState -eq 'new') { 'new' } else { 'staged' })
$ok = ($st -and $st.health -ceq 'Healthy' -and (Api-State $a2) -ceq $want -and (SameButImage $a2 $api))
Say "$ApiNewRev health=$(if ($st) { $st.health } else { 'unknown' }); state=$(Api-State $a2); only the image changed=$(SameButImage $a2 $api)"
if (-not $ok) { Stop-Here 'the new API revision is not as expected (it is not promoted by this run)' }
$cj = Get-Job $CollectorJob
if (JobProblem $cj @($CollectorOld, $WorkerNew) $CollectorClient 'id-vr-prod-ledger-collector' $CollectorPins 'Schedule' '') { Stop-Here 'the collector job changed' }
$cc = Copy-Deep $cj.properties.template.containers[0]; $cc.env = @()                    # the probe gets no settings at all
$base = "https://$($st.fqdn)"
if ([string]$st.fqdn -notmatch "^$([regex]::Escape($ApiNewRev))\.") { Stop-Here 'the new API revision has no address of its own' }
$pr = Run-Check $CollectorJob $cc @('python', '-c', $Probe, $base, $WriterUrl, $InvDigest) 'R184P11N'
$pp = $pr.report
Say "probe $($pr.execution) status=$($pr.status): $(if ($pp) { $pp | ConvertTo-Json -Compress } else { 'no report line' })"
function Row($n) { return (@(Prop $pp $n) | ForEach-Object { [string]$_ }) -join '|' }
$ok = ($pr.status -ceq 'Succeeded' -and $pp -and (Prop $pp 'pass') -is [bool] -and (Prop $pp 'pass') -and (Prop $pp 'execution') -ceq $pr.execution -and (Prop $pp 'target') -ceq $base `
       -and (Prop $pp 'health') -eq 200 -and @('setup_preview', 'setup_status', 'setup_stop' | Where-Object { (Row $_) -cne '401|identity_required|True' }).Count -eq 0 `
       -and (Row 'quote_preview') -clike '401|identity_required|*' -and (Row 'job_create') -ceq '503|studio_intake_paused' -and (Row 'writer') -ceq '200|True|True|True')
$receipt.probe = [ordered]@{ execution = $pr.execution; status = $pr.status; line = $pr.line; ok = $ok }
if (-not $ok) { Stop-Here 'the new API revision did not pass the probe (it is not promoted by this run)' }
if ($apiState -ne 'new') {
    if ((Api-State (Get-App $ApiApp)) -cne 'staged') { Stop-Here 'the API traffic changed; not promoting' }
    $rb = "az containerapp ingress traffic set -g $Rt -n $ApiApp --subscription $SubId --revision-weight $ApiOldRev=100 $ApiNewRev=0"
    $receipt.rollback += $rb; $null = Save-Receipt 'IN_PROGRESS'; Say "ROLLBACK: $rb"
    $null = Az-Json @('containerapp', 'ingress', 'traffic', 'set', '-g', $Rt, '-n', $ApiApp, '--revision-weight', "$ApiNewRev=100", "$ApiOldRev=0")
}
$a3 = Get-App $ApiApp
if ((Api-State $a3) -cne 'new') { Stop-Here "API traffic read-back differs ($(Api-State $a3))" }
Say "API traffic 100% on $ApiNewRev"
$receipt.api = [ordered]@{ revision = $ApiNewRev; image = $ApiNew; health = $st.health }
$null = Save-Receipt 'IN_PROGRESS'

# ------------------------------------------------------------------ 3 Studio
Say '== 3/5 Studio =='
if ($studioState -eq 'old') {
    if ((SnapOf (Get-App $StudioApp)) -cne (SnapOf $studio)) { Stop-Here 'Studio changed since phase 1' }
    $rb = "az containerapp update -g $Rt -n $StudioApp --subscription $SubId --image $StudioOld"
    $receipt.rollback += $rb; $null = Save-Receipt 'IN_PROGRESS'; Say "ROLLBACK: $rb"
    $tpl = Copy-Deep $studio.properties.template
    $tpl.containers[0].image = $StudioNew
    if ($tpl.PSObject.Properties['revisionSuffix']) { $tpl.revisionSuffix = $Suffix } else { $tpl | Add-Member -NotePropertyName revisionSuffix -NotePropertyValue $Suffix }
    $null = Rest 'patch' (AppPath $StudioApp) @{ properties = @{ template = $tpl } }
}
$rev = "$StudioApp--$Suffix"
$st = Wait-Revision $StudioApp $rev
$page = $null; $hz = $null; $unsigned = $null; $echo = $false; $trace = '00000000-0000-4000-8000-0000000000b1'
for ($i = 1; $i -le 9 -and $page -cne $PageSha; $i++) {
    Start-Sleep -Seconds 10
    try { $resp = Invoke-WebRequest -Uri "$StudioUrl/" -UseBasicParsing -TimeoutSec 20
          $page = [System.BitConverter]::ToString([System.Security.Cryptography.SHA256]::Create().ComputeHash($resp.RawContentStream.ToArray())).Replace('-', '').ToLower()
          $hz = [int](Invoke-WebRequest -Uri "$StudioUrl/healthz" -UseBasicParsing -TimeoutSec 20).StatusCode } catch { $page = 'error' }
}
try { $u = Invoke-WebRequest -Uri "$StudioUrl/projects/$Project/ledger/setup" -Method Get -Headers @{ 'X-Video-Trace-Id' = $trace } -MaximumRedirection 0 -UseBasicParsing -TimeoutSec 30 -SkipHttpErrorCheck
      $unsigned = [int]$u.StatusCode; $echo = ((@($u.Headers['X-Video-Trace-Id']) -join ',') -ceq $trace) } catch { $unsigned = 'error' }
$s3 = Get-App $StudioApp
$ok = ($st -and $st.health -ceq 'Healthy' -and $s3.properties.template.containers[0].image -ceq $StudioNew -and $s3.properties.latestRevisionName -ceq $rev -and (SameButImage $s3 $studio) `
       -and $page -ceq $PageSha -and $hz -eq 200 -and $unsigned -eq 401 -and $echo)
Say "Studio $rev health=$(if ($st) { $st.health } else { 'unknown' }); only the image changed=$(SameButImage $s3 $studio); page ok=$($page -ceq $PageSha); /healthz $hz; unsigned setup $unsigned; request ID echoed=$echo"
$receipt.studio = [ordered]@{ revision = $rev; image = $StudioNew; page = $page; healthz = $hz; unsignedSetup = $unsigned; requestIdEchoed = $echo }
if (-not $ok) { Stop-Here 'the Studio read-back differs' }
$null = Save-Receipt 'IN_PROGRESS'

# ------------------------------------------------------------------ 4 collector
Say '== 4/5 collector =='
if ($collectorState -eq 'old') {
    $c1 = Get-Job $CollectorJob
    if ((SnapOf $c1) -cne (SnapOf $collector)) { Stop-Here 'the collector changed since phase 1' }
    $rb = "az containerapp job update -g $Rt -n $CollectorJob --subscription $SubId --image $CollectorOld"
    $receipt.rollback += $rb; $null = Save-Receipt 'IN_PROGRESS'; Say "ROLLBACK: $rb"
    $tpl = Copy-Deep $collector.properties.template; $tpl.containers[0].image = $WorkerNew
    $null = Rest 'patch' (JobPath $CollectorJob) @{ properties = @{ template = $tpl } }
}
$changedAt = (Get-Date).ToUniversalTime()
function Wait-Job($job) { $x = $null; for ($i = 1; $i -le 18; $i++) { Start-Sleep -Seconds 10; $x = Get-Job $job; if ($x.properties.provisioningState -in @('Succeeded', 'Failed')) { break } }; return $x }
$c2 = Wait-Job $CollectorJob
$bad = JobProblem $c2 @($WorkerNew) $CollectorClient 'id-vr-prod-ledger-collector' $CollectorPins 'Schedule' ''
Say "collector provisioning=$($c2.properties.provisioningState); only the image changed=$(SameButImage $c2 $collector); approved workload=$(-not $bad)"
if ($c2.properties.provisioningState -cne 'Succeeded' -or $bad -or -not (SameButImage $c2 $collector)) { Stop-Here 'the collector read-back differs' }
$ck = Run-Check $CollectorJob $c2.properties.template.containers[0] @('python', '-c', $CollectorCheck, 'collector') 'R184P11N'
$p = $ck.report
Say "collector check $($ck.execution) status=$($ck.status): $(if ($p) { $p | ConvertTo-Json -Compress } else { 'no report line' })"
$ckOk = ((Bound $ck 'collector' $CollectorClient) -and (@(Prop $p 'roles') -join ',') -ceq 'Ledger.Collect' -and (Prop $p 'writer') -ceq 'protocol and inventory ok' `
         -and (@(Prop $p 'readNames') -join ',') -ceq 'team-fal-billing-read,team-fal-requests-read')
if (-not $ckOk) { Stop-Here 'the collector check did not pass' }
# two scheduled runs on the new image must publish cleanly; their diagnostic lines are recorded (missing ones do not stop the rollout)
Say 'waiting for two scheduled collector runs on the new image (2-4 minutes)'
$good = [ordered]@{}; $diagSeen = 0
for ($i = 1; $i -le 24 -and $good.Count -lt 2; $i++) {
    Start-Sleep -Seconds 15
    foreach ($e in @(Executions $CollectorJob | Where-Object { $_.name -cne $ck.execution -and $_.name -cne $pr.execution -and $_.status -in $Terminal -and -not $good.Contains($_.name) })) {
        if (([datetime]$e.start).ToUniversalTime() -le $changedAt) { continue }
        $lt = Exec-Log $CollectorJob $e.name $c2.properties.template.containers[0].name
        $rl = @($lt -split "`n" | Where-Object { $_ -match '\{.*"job": "collector".*\}' }) | Select-Object -Last 1
        if (-not $rl) { continue }
        $rep = $null; try { $rep = ($rl -replace '^[^{]*', '').Trim() | ConvertFrom-Json } catch { $rep = $null }
        if (-not $rep) { continue }
        if ($e.status -cne 'Succeeded' -or $rep.PSObject.Properties['halted'] -or $rep.PSObject.Properties['refused']) { Stop-Here "scheduled collector run $($e.name) did not publish cleanly ($($e.status))" }
        if ($rep.PSObject.Properties['skipped']) { continue }
        if (-not $rep.PSObject.Properties['recorded'] -or [int]$rep.recorded -lt 1) { Stop-Here "scheduled collector run $($e.name) recorded nothing" }
        $d = ($lt -match 'r184\.collector_tick.*completed_tick')
        if ($d) { $diagSeen++ }
        $good[$e.name] = [ordered]@{ recorded = [int]$rep.recorded; rows = [int]$rep.rows; completedTickLogged = $d }
        Say "  $($e.name): recorded $($rep.recorded) of $($rep.rows) rows; completed-tick diagnostic logged=$d"
    }
}
if ($good.Count -lt 2) { Stop-Here 'two clean scheduled collector runs were not seen within 6 minutes' }
$receipt.collector = [ordered]@{ image = $WorkerNew; trigger = 'Schedule'; cron = '* * * * *'; check = [ordered]@{ execution = $ck.execution; status = $ck.status; line = $ck.line; ok = $ckOk }; runs = $good; diagnosticsSeen = $diagSeen }
$null = Save-Receipt 'IN_PROGRESS'

# ------------------------------------------------------------------ 5 lane
Say '== 5/5 lane =='
$s5 = Ledger-State 'before the lane change'
if (-not (Same-State $s5)) { Stop-Here 'the stop version or collector epoch changed during the rollout; the lane is not changed' }
if ($laneState -eq 'old') {
    $l1 = Get-Job $LaneJob
    if ((SnapOf $l1) -cne (SnapOf $lane)) { Stop-Here 'the lane changed since phase 1' }
    if (@(Executions $LaneJob | Where-Object { $_.status -notin $Terminal }).Count) { Stop-Here 'a lane execution is in flight' }
    $rb = "az containerapp job update -g $Rt -n $LaneJob --subscription $SubId --image $LaneOld --set-env-vars LEDGER_DEPLOYMENT_IMAGE_DIGEST=$LaneOldDigest   (only while there is no activation)"
    $receipt.rollback += $rb; $null = Save-Receipt 'IN_PROGRESS'; Say "ROLLBACK: $rb"
    $tpl = Copy-Deep $lane.properties.template; $tpl.containers[0].image = $WorkerNew
    $dEnv = @($tpl.containers[0].env | Where-Object { $_.name -ceq 'LEDGER_DEPLOYMENT_IMAGE_DIGEST' })
    if ($dEnv.Count -ne 1) { Stop-Here 'the lane deployment digest setting is missing' }
    $dEnv[0].value = $WorkerDigest
    $null = Rest 'patch' (JobPath $LaneJob) @{ properties = @{ template = $tpl } }
}
$l2 = Wait-Job $LaneJob
$bad = Lane-Problem $l2
$only = SameButImage $l2 $lane @('LEDGER_DEPLOYMENT_IMAGE_DIGEST')
$dig = EnvVal (EnvMap $l2.properties.template.containers[0].env) 'LEDGER_DEPLOYMENT_IMAGE_DIGEST'
Say "lane provisioning=$($l2.properties.provisioningState); only image and deployment digest changed=$only; digest ok=$($dig -ceq $WorkerDigest); approved workload=$(-not $bad)"
if ($l2.properties.provisioningState -cne 'Succeeded' -or $bad -or -not $only -or $dig -cne $WorkerDigest -or $l2.properties.template.containers[0].image -cne $WorkerNew) { Stop-Here 'the lane read-back differs' }
$lk = Run-Check $LaneJob $l2.properties.template.containers[0] @('python', '-c', $LaneCheck, 'lane') 'R184P11N'
$p = $lk.report
Say "lane check $($lk.execution) status=$($lk.status): $(if ($p) { $p | ConvertTo-Json -Compress } else { 'no report line' })"
$lkOk = ((Bound $lk 'lane' $LaneClient) -and (@(Prop $p 'roles') -join ',') -ceq 'Ledger.DispatchLong' -and (Prop $p 'writer') -ceq 'protocol and inventory ok' `
         -and (Prop $p 'renderName') -ceq 'team-fal-render' -and (Prop $p 'deploymentDigest') -ceq $WorkerDigest)
if (-not $lkOk) { Stop-Here 'the lane check did not pass' }
$receipt.lane = [ordered]@{ image = $WorkerNew; deploymentDigest = $WorkerDigest; trigger = 'Manual'; check = [ordered]@{ execution = $lk.execution; status = $lk.status; line = $lk.line; ok = $lkOk } }

$s9 = Ledger-State 'after the rollout'
$receipt.stateAfter = $s9
if (-not (Same-State $s9)) { Stop-Here 'the stop version or collector epoch changed during the rollout' }
$rs = Save-Receipt 'PASS'
Say "receipt $(Split-Path $Rp -Leaf) sha256=$rs"
if ($diagSeen -lt 2) { Say 'NOTE: the collector diagnostics were not seen in its logs. The rollout is good; tell Claude before activating.' }
Say "RESULT: PASS - all five on f5a1888; stops still latched, no activation. Tell Claude 'done'."
} catch { Say "ERROR: $($_.Exception.Message)"; if ($Phase2) { try { $null = Save-Receipt "ERROR: $($_.Exception.Message)" } catch {} }
          foreach ($x in @($receipt.rollback)) { Say "  rollback available: $x" }; Say "RESULT: STOPPED at an error. Tell Claude 'done'."; exit 2 }
