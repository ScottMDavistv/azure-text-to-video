<#
R184 P11n - ROLLOUT of the closeout images (P11m, source f5a1888) to Production, before any activation:
  1 ledger writer   2 API (new revision at 0% -> probe -> 100%)   3 Studio   4 collector   5 lane (image + its deployment digest)
Only images change (plus the lane's own LEDGER_DEPLOYMENT_IMAGE_DIGEST). No setting, identity, grant, key, schedule, ledger command,
Fal call from this script, activation, Resume or render. Settlement, adopter, one-clip and personal secrets are not touched.

SAFETY GATE: before the first change, before the lane change and at the end, the settlement identity reads the ledger (read-only).
It must report BOTH stops latched, NO activation, baseline set, no exposure; the stop version and epoch must not change.
It must also show no open bill anomaly and no open conflict. Zero known totals are not a full provider reconciliation.
(An activation is bound to the lane image: a later lane change would need a new render key. So this runs before activation.)

Rev 2 (12-24 reviews): strict execution lists; anomalies and conflicts must be zero; the approved state is saved once as a baseline
file and every read-back, also on a re-run, is compared with it; two full collector evidence cycles are required.
WHILE THIS RUNS: do not use Studio > Ledger setup (no activation check, activation or Resume).

PHASE 1 (read-only): the exact P11m receipt and image digests of the 12-24 build; registry private; every app and job is exactly the approved workload, on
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
$PageSha = '461a06bfb68e74759f904db6a54699fa5d22886ea399ffa91045e215662d8674'; $GatewaySha = '3a5785f3df168b7a744a6c3a5a2b3ba8d96d65a9961527fd83eb9f957cd18624'
# the 12-24 build (P11m), checked file by file by Claude: contexts, manifests, smoke results and digests
$P11mName = 'r184-p11m-receipt-20261224T170834Z.json'; $P11mSha = '3f5e3a2834f1261adb9c1cde7450b39f250cd0dbecfc90f2c7d5564d44e88292'
$P11mImages = [ordered]@{
    writer = 'acrv437adb5497afca.azurecr.io/v43/1e5950bf27ef/ledger-writer@sha256:9fa9c4cba5dd9af24a3e864d1b9d0e506c008b96abb234ce2a6496f3f6051aef'
    api = 'acrv437adb5497afca.azurecr.io/v43/1e5950bf27ef/api@sha256:5606dfa109d823316c55654d107cc874fea20b0d9ff23e1d455250da2b0f5673'
    worker = 'acrv437adb5497afca.azurecr.io/v43/1e5950bf27ef/worker@sha256:480793dabb3445a60e1277f8a47dd994eae7dbb1495e7084c3b994ea3306c003'
    studio = 'acrv437adb5497afca.azurecr.io/v43/bc54864a6f2a/studio@sha256:f29720e5300317ac53a11a01e8316b1af1a8013edeed6d409ef6465d45819641' }
$Account = 'fal-e4485d481c5bbf538b79d0fa'
$InvDigest = 'ad570deb0db39180ca647172766cb52106989b48b8e1373e32c4e07ed676e408'
$Inventory = '[{"account":"fal-e4485d481c5bbf538b79d0fa","audience":"api://b84822b9-6591-453f-ab57-3732c37f0af0","environment":"prod","identity":"8b81bbc9-0802-46e1-a419-7745137a75c2","storageAccount":"stvrprod41fbffdc","synthetic":false,"table":"LvCapF184"}]'
$WriterUrl = 'https://ca-vr-prod-ledger-writer.internal.livelystone-efc4330f.eastus.azurecontainerapps.io'
$WriterAud = 'api://b84822b9-6591-453f-ab57-3732c37f0af0'
$StudioUrl = 'https://ca-textvideo-studio-v44-pilot.livelystone-efc4330f.eastus.azurecontainerapps.io'
$Project = '2f5544c3-264e-42d4-8efc-89dd73a22f16'
$Vault = 'kv-vr-prod-41fbffdc'
$WriterApp = 'ca-vr-prod-ledger-writer'; $ApiApp = 'ca-textvideo-api-v44-pilot'; $StudioApp = 'ca-textvideo-studio-v44-pilot'
$CollectorJob = 'job-r184-collector'; $CollectorContainer = 'r184'; $LaneJob = 'job-r184-lane-long'; $SettleJob = 'job-r184-settlement'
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
    LEDGER_WRITER_AUDIENCE = $WriterAud; LEDGER_PROTOCOL = '3'; LEDGER_ENVIRONMENT = 'prod' }
$CollectorPins = [ordered]@{ AZURE_CLIENT_ID = $CollectorClient; STUDIO_FAL_COLLECTOR_CLIENT_ID = $CollectorClient; STUDIO_FAL_VAULT_NAME = $Vault
    STUDIO_FAL_COLLECTOR_BILLING_SECRET_NAME = 'team-fal-billing-read'; STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION = '486156ca458c4e939d60b6c36820c641'
    STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_NAME = 'team-fal-requests-read'; STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_VERSION = '51c9a916a0894fb68400eab8512734d0' }
$LanePins = [ordered]@{ AZURE_CLIENT_ID = $LaneClient; STUDIO_FAL_RENDER_CLIENT_ID = $LaneClient; STUDIO_FAL_VAULT_NAME = $Vault; LEDGER_LANE = 'long-video'
    STUDIO_FAL_RENDER_SECRET_NAME = 'team-fal-render'; STUDIO_FAL_RENDER_SECRET_VERSION = '5875841b00db4efbbea20e6e1b63aa1f' }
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
function Mask($o, [string[]]$AlsoEnv = @()) {
    # template (image, revision suffix and named settings masked), configuration (traffic list removed: checked by Api-State) and identity
    $t = Copy-Deep $o.properties.template; $c = Copy-Deep $o.properties.configuration
    $t.containers[0].image = 'x'
    $t.PSObject.Properties.Remove('revisionSuffix')
    foreach ($e in @($t.containers[0].env | Where-Object { $_ -and $AlsoEnv -contains $_.name })) { $e.value = 'x' }
    if ($c.PSObject.Properties['ingress'] -and $c.ingress) { $c.ingress.PSObject.Properties.Remove('traffic') }
    return (Snap @($t, $c, $o.identity))
}
function As-Approved($k, $o) { return ((Mask $o @($(if ($k -eq 'lane') { 'LEDGER_DEPLOYMENT_IMAGE_DIGEST' }))) -ceq [string]$Approved.$k) }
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
function AzArray([string[]]$A) {
    # the CLI output must be a genuine JSON array ("[]" is valid); null, blank or malformed output throws, it never means "none"
    if ($A -notcontains '--subscription') { $A = @($A + @('--subscription', $SubId)) }
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --output json --only-show-errors 2>$errFile; $code = $LASTEXITCODE
          $err = Get-Content -Raw -Path $errFile -ErrorAction SilentlyContinue }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { throw "az $($A[0..3] -join ' ') failed: $err" }
    $t = ($out | Out-String).Trim()
    if (-not $t.StartsWith('[')) { throw "az $($A[0..3] -join ' ') did not return a JSON array" }
    $arr = ConvertFrom-Json -InputObject $t -NoEnumerate
    if ($arr -isnot [System.Array]) { throw 'the list is not an array' }
    return ,$arr
}
function Executions($job) {
    # every row needs a name, a known status and a start time; anything else throws
    $l = AzArray @('containerapp', 'job', 'execution', 'list', '-g', $Rt, '-n', $job, '--query', '[].{name:name,status:properties.status,start:properties.startTime,end:properties.endTime}')
    $names = @{}
    foreach ($x in $l) {
        if ($null -eq $x -or -not $x.PSObject.Properties['name'] -or -not $x.name -or -not $x.PSObject.Properties['status'] -or [string]$x.status -notin @('Running', 'Processing', 'Unknown', 'Succeeded', 'Failed', 'Stopped', 'Degraded')) { throw "malformed execution list for $job" }
        if ($names.ContainsKey([string]$x.name)) { throw "execution $($x.name) is listed twice for $job" }; $names[[string]$x.name] = 1
        if (-not $x.PSObject.Properties['start'] -or -not $x.start) { if ([string]$x.status -in $Terminal) { throw "malformed execution list for $job" } }
    }
    return @($l)
}
function When($v) { if ($null -eq $v -or "$v" -eq '') { return $null }; try { return ([datetime]$v).ToUniversalTime() } catch { return $null } }
function Settled($x) {
    # positively finished: Succeeded, Failed or Stopped WITH a valid end time. Degraded, Unknown, Running, Processing or no end time is not.
    if ([string]$x.status -notin @('Succeeded', 'Failed', 'Stopped')) { return $false }
    $s = When $x.start; $e = When (Prop $x 'end')
    return ($null -ne $s -and $null -ne $e -and $e -ge $s)
}
function Fail-Limit($job) {
    # minutes after which this job's run can no longer be alive: twice its own time limit (all tries), at least 15
    $c = (Get-Job $job).properties.configuration; $t = Prop $c 'replicaTimeout'; $n = Prop $c 'replicaRetryLimit'
    if (-not (IsInt $t) -or -not (IsInt $n) -or $t -lt 1 -or $n -lt 0) { throw "the time limit of $job cannot be read" }
    return [Math]::Max(15, [Math]::Ceiling(2 * $t * ($n + 1) / 60))
}
function Ended-Failure($job, $x, $limit) {
    # Azure never gives a Failed run an end time (12-24: all 12 Failed runs of the four jobs, back to 12-19). Such a run counts as ended only
    # with proof: exactly Failed with no end time, started longer ago than the job's limit, the same on an exact read, and no replica left.
    if ([string]$x.status -cne 'Failed' -or $null -eq (When $x.start) -or "$(Prop $x 'end')" -ne '') { return $false }
    if ((When $x.start) -gt (Get-Date).ToUniversalTime().AddMinutes(-1 * $limit)) { return $false }
    $y = Az-Json @('containerapp', 'job', 'execution', 'show', '-g', $Rt, '-n', $job, '--job-execution-name', [string]$x.name, '--query', '{name:name,status:properties.status,start:properties.startTime,end:properties.endTime}')
    if ([string](Prop $y 'name') -cne [string]$x.name -or [string](Prop $y 'status') -cne 'Failed' -or "$(Prop $y 'end')" -ne '' -or (When (Prop $y 'start')) -ne (When $x.start)) { return $false }
    return ((AzArray @('containerapp', 'job', 'replica', 'list', '-g', $Rt, '-n', $job, '--execution', [string]$x.name)).Count -eq 0)
}
function Open-Runs($job) {
    # every run that is not proven to have ended
    $open = @(Executions $job | Where-Object { -not (Settled $_) })
    if (-not $open.Count) { return @() }
    $limit = Fail-Limit $job
    return @($open | Where-Object { -not (Ended-Failure $job $_ $limit) })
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
function Is-Scheduled($job, $x) {
    # Azure names a scheduled run <job>-<minutes since 1970>; a run started by hand gets a random ending
    if ([string]$x.name -cnotmatch "^$([regex]::Escape($job))-(\d{8,9})$") { return $false }
    $at = [DateTimeOffset]::FromUnixTimeSeconds(60 * [long]$Matches[1]).UtcDateTime; $s = When $x.start
    return ($null -ne $s -and $s -ge $at.AddMinutes(-1) -and $s -le $at.AddMinutes(10))
}
function IsInt($v) { return ($v -is [int] -or $v -is [long]) }
function Collector-Evidence([string]$text) {
    # one finished run's log -> @{ kind = none | halted | skipped | incomplete | clean; why; epoch; generation; claim }
    $ln = @($text -split "`n" | Where-Object { $_ -match '\{.*"job": "collector".*\}' }) | Select-Object -Last 1
    if (-not $ln) { return @{ kind = 'none'; why = 'no report line' } }
    $rep = $null; try { $rep = ($ln -replace '^[^{]*', '').Trim() | ConvertFrom-Json } catch { $rep = $null }
    if (-not $rep) { return @{ kind = 'none'; why = 'unreadable report line' } }
    if (@('halted', 'refused' | Where-Object { $rep.PSObject.Properties[$_] }).Count) { return @{ kind = 'halted'; why = 'the run halted or was refused' } }
    if ($rep.PSObject.Properties['skipped']) { return @{ kind = 'skipped'; why = 'another run held the claim' } }
    if (-not (IsInt (Prop $rep 'recorded')) -or -not (IsInt (Prop $rep 'rows')) -or $rep.rows -lt 4 -or $rep.recorded -ne $rep.rows) { return @{ kind = 'incomplete'; why = 'not every row was recorded' } }
    $ev = [System.Collections.Generic.List[object]]::new()
    foreach ($l in ($text -split "`n")) { if ($l -match '(\{"event":"r184\.collector_tick".*\})\s*$') { try { $ev.Add(($Matches[1] | ConvertFrom-Json)) } catch { return @{ kind = 'incomplete'; why = 'unreadable diagnostic line' } } } }
    $byStage = @{}
    foreach ($stage in @('observation', 'reconciliation', 'completed_tick')) {
        $m = @($ev | Where-Object { (Prop $_ 'stage') -ceq $stage })
        if ($m.Count -ne 1) { return @{ kind = 'incomplete'; why = "$($m.Count) $stage lines" } }
        $byStage[$stage] = $m[0]
    }
    $ob = $byStage['observation']; $rc = $byStage['reconciliation']; $tk = $byStage['completed_tick']
    foreach ($e in @($ob, $rc, $tk)) {
        foreach ($n in @('epoch', 'generation', 'claim')) { if (-not (IsInt (Prop $e $n)) -or (Prop $e $n) -lt 1 -or (Prop $e $n) -ne (Prop $tk $n)) { return @{ kind = 'incomplete'; why = "$n missing or not the same in all three lines" } } }
        if ((Prop $e 'account_fp') -cne $LedgerPins['LEDGER_ACCOUNT_FP'] -or (Prop $e 'environment') -cne 'prod') { return @{ kind = 'incomplete'; why = 'another account or environment' } }
    }
    $yes = { param($v) $v -is [bool] -and $v }
    if (-not (& $yes (Prop $ob 'observation_ok')) -or -not (& $yes (Prop $tk 'tick_committed')) -or -not (& $yes (Prop $tk 'tags_read'))) { return @{ kind = 'incomplete'; why = 'observation, tags or final tick not good' } }
    if ((Prop $rc 'read_status') -cne 'read' -or -not (IsInt (Prop $rc 'requests')) -or -not (IsInt (Prop $rc 'bills')) -or $rc.requests -ne 0 -or $rc.bills -ne 0) { return @{ kind = 'incomplete'; why = "reconciliation $(Prop $rc 'read_status') with $(Prop $rc 'requests') requests and $(Prop $rc 'bills') bills" } }
    return @{ kind = 'clean'; why = ''; epoch = [long]$tk.epoch; generation = [long]$tk.generation; claim = [long]$tk.claim }
}
function Watch-Collector([int]$Need, [int]$Minutes, $WantTemplate, [int]$WantEpoch, [string[]]$CheckIds = @()) {
    # Watches forward, because finished runs' logs disappear within minutes. Every run that starts from now on is graded in start order;
    # an unfinished earlier run holds the later ones. Only a scheduled run (by name and time) with exactly the approved template counts, and generations must follow one by one.
    # A failed or halted run throws. Any other run, or incomplete evidence, starts the count again. When the count is reached, the time is
    # fixed as the boundary: everything that started up to then must be graded on a list read at least 90 seconds later. Every run ever seen
    # is remembered; while one of them is missing from a list, nothing is counted and the watch cannot pass.
    $since = (Get-Date).ToUniversalTime(); $want = TemplateKey $WantTemplate
    # failures from before this watch are history, once each is proven ended; anything else unfinished from before still holds the count
    $limit = Fail-Limit $CollectorJob; $history = @{}
    foreach ($x in @(Executions $CollectorJob | Where-Object { $CheckIds -cnotcontains [string]$_.name -and [string]$_.status -ceq 'Failed' -and -not (Settled $_) -and (When $_.start) -le $since })) {
        if (-not (Ended-Failure $CollectorJob $x $limit)) { throw "collector run $($x.name) failed shortly before this watch and is not yet proven ended; a re-run in $limit minutes is safe" }
        $history[[string]$x.name] = 1 }
    if ($history.Count) { Say "  $($history.Count) old failed runs are proven ended and are not part of this watch" }
    $tries = @{}; $graded = @{}; $streak = [ordered]@{}; $lastGen = [long]0; $bound = $null; $known = @{}
    for ($i = 1; $i -le ($Minutes * 6); $i++) {
        Start-Sleep -Seconds 10
        if ($i % 6 -eq 0) { Say "  ... watching the collector ($([int]($i / 6)) min, $($streak.Count) clean in a row, $Need needed)" }
        $asOf = (Get-Date).ToUniversalTime()
        $all = @(Executions $CollectorJob | Where-Object { $CheckIds -cnotcontains [string]$_.name -and -not $history.ContainsKey([string]$_.name) })
        foreach ($x in $all) { $s = When $x.start; if ($null -eq $s -or $s -gt $since -or -not (Settled $x)) { $known[[string]$x.name] = 1 } }
        $here = @($all | ForEach-Object { [string]$_.name }); $gone = @($known.Keys | Where-Object { $here -cnotcontains $_ })
        if ($gone.Count) { Say "  run $($gone[0]) is missing from Azure's list; waiting for a complete list"; $bound = $null; continue }
        $rows = @($all | Where-Object { -not $graded.ContainsKey([string]$_.name) })
        foreach ($x in $rows) {                                                                    # a failure that is already visible ends the watch at once
            if ([string]$x.status -in @('Failed', 'Stopped', 'Degraded')) { $s = When $x.start; $e = When (Prop $x 'end')
                if ($null -eq $s -or $s -gt $since -or ($null -ne $e -and $e -gt $since)) { throw "collector run $($x.name) ended as $($x.status)" } } }
        $rows = @($rows | Where-Object { $s = When $_.start; $null -eq $s -or $s -gt $since -or -not (Settled $_) } | Sort-Object { $s = When $_.start; if ($null -eq $s) { [datetime]::MinValue } else { $s } }, { [string]$_.name })
        $held = $false
        foreach ($x in $rows) {
            $id = [string]$x.name
            if (-not (Settled $x)) { $held = $true; break }
            $own = Exec-Template $CollectorJob $id
            $v = $(if (-not $own) { @{ kind = 'none'; why = 'its own template could not be read' } }
                   elseif (-not (Is-Scheduled $CollectorJob $x)) { @{ kind = 'other'; why = 'not a scheduled run and not one of this script''s checks' } }
                   elseif ((TemplateKey $own) -cne $want) { @{ kind = 'other'; why = 'its image, command or settings are not the approved ones' } }
                   else { Collector-Evidence (Exec-Log $CollectorJob $id $CollectorContainer) })
            if ($v.kind -eq 'none') { $tries[$id] = 1 + [int]$tries[$id]; if ($tries[$id] -lt 5) { $held = $true; break } }    # the log can lag the status; later runs wait
            $graded[$id] = 1
            if ($v.kind -eq 'halted') { throw "scheduled collector run $id failed ($($v.why))" }
            if ($v.kind -ne 'clean') { Say "  ${id}: not counted ($($v.why)); starting the count again"; $streak = [ordered]@{}; $bound = $null; continue }
            if ($v.epoch -ne $WantEpoch) { throw "the collector epoch is $($v.epoch), not $WantEpoch" }
            if ($v.generation -le $lastGen) { throw "generation $($v.generation) does not follow $lastGen" }
            if ($streak.Count -and $v.generation -ne $lastGen + 1) { Say "  ${id}: generation $($v.generation) does not directly follow $lastGen; the count starts here"; $streak = [ordered]@{}; $bound = $null }
            $lastGen = $v.generation
            $streak[$id] = [ordered]@{ epoch = $v.epoch; generation = $v.generation; claim = $v.claim; image = [string]@($own.containers)[0].image; start = (When $x.start).ToString('u') }
            Say "  ${id}: complete cycle, generation $($v.generation), reconciliation read, 0 requests, 0 bills ($($streak.Count))"
        }
        if ($streak.Count -lt $Need) { continue }
        if ($null -eq $bound) { $bound = $asOf; continue }
        if ($asOf -lt $bound.AddSeconds(90)) { continue }
        $left = @($rows | Where-Object { $s = When $_.start; -not $graded.ContainsKey([string]$_.name) -and ($null -eq $s -or $s -le $bound) })
        if ($left.Count -eq 0) { return $streak }
    }
    throw "$Need complete collector cycles in a row, with every run up to that point accounted for, were not seen in $Minutes minutes"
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
$StateProg = $head.Replace("    client = connect(os.environ)`n", "    import ledger_client, time`n    ledger_client.REQUEST_TIMEOUT_SECONDS = 60.0`n    client = connect(os.environ)`n") + @'
    def read(kind):
        # read-only; the old writer can need more than the usual 10 s, so wait longer and try up to 5 times
        for n in range(5):
            o = client.read(kind)
            if o.kind == "committed":
                return o.result
            time.sleep(3)
        raise RuntimeError("read")
    a, act = read("account"), read("activation")
    out["account"] = client.account
    out["activation"] = "none" if act is None else str(act.get("state"))
    for k in ("admissionStopped", "dispatchStopped", "baselineSet", "collectorEpoch", "stopVersion", "exposureNano", "unmatchedNano", "postedNano",
              "openBillAnomalies", "openConflicts"):
        out[k] = a[k]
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
             -and [string](Prop $p 'exposureNano') -ceq '0' -and [string](Prop $p 'unmatchedNano') -ceq '0' -and [string](Prop $p 'postedNano') -ceq '0' `
             -and (Prop $p 'account') -ceq $Account -and (Prop $p 'writer') -ceq 'protocol and inventory ok' `
             -and (IsInt (Prop $p 'openBillAnomalies')) -and $p.openBillAnomalies -eq 0 -and (IsInt (Prop $p 'openConflicts')) -and $p.openConflicts -eq 0 `
             -and (IsInt (Prop $p 'stopVersion')) -and $p.stopVersion -ge 0 -and (IsInt (Prop $p 'collectorEpoch')) -and $p.collectorEpoch -ge 1)
    if (-not $safe) { Stop-Here "the ledger is not proven safe ($why): both stops latched, no activation, baseline set, zero known totals, no bill anomaly and no conflict are required" }
    return [ordered]@{ execution = $r.execution; stopVersion = [int]$p.stopVersion; epoch = [int]$p.collectorEpoch; activation = 'none'; stopsLatched = $true }
}

try {
# ================================================================== PHASE 1 (read-only)
Say "== P11n PHASE 1 (read-only). Log: $Log =="
if ((az account show --subscription $SubId --query id -o tsv) -ne $SubId) { Stop-Here 'cannot read the Video Render subscription' }
$mf = Join-Path (Get-Location) $P11mName
if (-not (Test-Path -LiteralPath $mf) -or (Get-FileHash -LiteralPath $mf -Algorithm SHA256).Hash.ToLower() -cne $P11mSha) { Stop-Here "the P11m receipt of the reviewed build is missing or changed ($P11mName)" }
$rm = Get-Content -LiteralPath $mf -Raw | ConvertFrom-Json
if ($rm.step -cne 'p11m-images' -or $rm.result -cne 'PASS' -or $rm.commit -cne $Commit) { Stop-Here 'the P11m receipt is not a PASS for f5a1888' }
$img = $rm.production
foreach ($k in $P11mImages.Keys) {
    $dg = ([string]$P11mImages[$k] -split '@')[1]
    if ([string]$img.$k -cne $P11mImages[$k] -or [string]$rm.built.$k.imageId -cne $dg -or [string]$rm.staging.$k.digest -cne $dg) { Stop-Here "the P11m $k image is not the reviewed one" }
    if ($k -ne 'studio') { $sm = $null; try { $sm = [string]$rm.built.$k.smoke | ConvertFrom-Json } catch { $sm = $null }
        if (-not $sm -or (Prop $sm 'pass') -isnot [bool] -or -not $sm.pass -or (Prop $sm 'role') -cne $k -or @($sm.checks.PSObject.Properties | Where-Object { $_.Value -isnot [bool] -or -not $_.Value }).Count) { Stop-Here "the P11m $k smoke test is not a full pass" } }
}
if ([string]$rm.built.studio.smoke -cne "page $PageSha gateway $GatewaySha") { Stop-Here 'the P11m Studio file hashes are not the reviewed ones' }
$WriterNew = [string]$img.writer; $ApiNew = [string]$img.api; $WorkerNew = [string]$img.worker; $StudioNew = [string]$img.studio
$WorkerDigest = ($WorkerNew -split '@')[1]; $LaneOldDigest = ($LaneOld -split '@')[1]
$WriterNewRev = "$WriterApp--$Suffix"; $ApiNewRev = "$ApiApp--$Suffix"
$receipt.p11m = [ordered]@{ receipt = $P11mName; sha256 = $P11mSha; images = $img }
Say "P11m PASS $P11mName, the reviewed build"
if (-not (IsPrivate (RegState))) { Stop-Here 'the Production registry is not private' }

$writer = Get-App $WriterApp
$wc = @($writer.properties.template.containers); $we = EnvMap $wc[0].env; $ing = $writer.properties.configuration.ingress
$writerState = $(if ($wc[0].image -ceq $WriterOld -and $writer.properties.latestRevisionName -ceq $WriterOldRev) { 'old' }
                 elseif ($wc[0].image -ceq $WriterNew -and $writer.properties.latestRevisionName -ceq $WriterNewRev) { 'new' } else { 'unexpected' })
$wOk = ($writerState -ne 'unexpected' -and $writer.properties.configuration.activeRevisionsMode -ceq 'Single' -and $wc.Count -eq 1 -and (EnvVal $we 'AZURE_CLIENT_ID') -ceq $WriterClient `
        -and (EnvVal $we 'LEDGER_ACCOUNT_FP') -ceq $Account -and (EnvVal $we 'LEDGER_INVENTORY') -ceq $Inventory -and -not $we.Contains('LEDGER_INIT_ACCOUNT') `
        -and "https://$($ing.fqdn)" -ceq $WriterUrl -and $ing.external -eq $false)
Say "writer: $writerState, approved configuration=$wOk"
function Has-Client($app, $client) { return ($app.PSObject.Properties['identity'] -and $app.identity -and $app.identity.PSObject.Properties['userAssignedIdentities'] -and @($app.identity.userAssignedIdentities.PSObject.Properties | ForEach-Object { [string](Prop $_.Value 'clientId') }) -ccontains $client) }
$tp = TemplateProblem $writer.properties.template; if ($tp) { Stop-Here "the writer template is not the approved one ($tp)" }
if (-not (Has-Client $writer $WriterClient)) { Stop-Here 'the writer does not hold its approved identity' }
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
$tp = TemplateProblem $api.properties.template; if ($tp) { Stop-Here "the API template is not the approved one ($tp)" }
$ae = EnvMap $api.properties.template.containers[0].env
$aBad = @($ApiPins.Keys | Where-Object { (EnvVal $ae $_) -cne $ApiPins[$_] }) + @($ApiForbidden | Where-Object { $ae.Contains($_) })
Say "API: $apiState, settings not as approved: $(if ($aBad.Count) { $aBad -join ',' } else { 'none' })"
if ($apiState -notin @('old', 'staged', 'new') -or $aBad.Count -ne 0 -or -not (Has-Client $api $ApiPins.AZURE_CLIENT_ID)) { Stop-Here 'the API is not in the expected state' }

$studio = Get-App $StudioApp
$tp = TemplateProblem $studio.properties.template; if ($tp) { Stop-Here "the Studio template is not the approved one ($tp)" }
$sc = @($studio.properties.template.containers); $se = EnvMap $sc[0].env
$studioState = $(if ($sc[0].image -ceq $StudioOld) { 'old' } elseif ($sc[0].image -ceq $StudioNew -and $studio.properties.latestRevisionName -ceq "$StudioApp--$Suffix") { 'new' } else { 'unexpected' })
$sOk = ($studioState -ne 'unexpected' -and $sc.Count -eq 1 -and (EnvVal $se 'STUDIO_DURABLE_MODE') -ceq 'owner-synthetic' -and (EnvVal $se 'STUDIO_ENABLE_R184_LEDGER') -ceq 'true' -and (EnvVal $se 'STUDIO_ENABLE_R184_SETUP') -ceq 'true' -and @($ApiForbidden | Where-Object { $se.Contains($_) }).Count -eq 0)
Say "Studio: $studioState, approved configuration=$sOk"
if (-not $sOk) { Stop-Here "Studio is not in the expected state ($($sc[0].image))" }

$collector = Get-Job $CollectorJob
$bad = JobProblem $collector @($CollectorOld, $WorkerNew) $CollectorClient 'id-vr-prod-ledger-collector' $CollectorPins 'Schedule' 'python ledger_jobs_main.py collector'
if (-not $bad) { $ce = EnvMap $collector.properties.template.containers[0].env; foreach ($n in @('STUDIO_FAL_RENDER_SECRET_NAME', 'STUDIO_FAL_RENDER_SECRET_VERSION')) { if ($ce.Contains($n)) { $bad = "setting $n present" } } }
if ($bad) { Stop-Here "the collector is not the approved workload ($bad)" }
$collectorState = $(if ($collector.properties.template.containers[0].image -ceq $WorkerNew) { 'new' } else { 'old' })
# before anything changes: Azure's record of recent scheduled runs must be readable and match a job configuration exactly, or step 4 could never be proven
$cx = @(Executions $CollectorJob)
$fl = Fail-Limit $CollectorJob
$old = @($cx | Where-Object { -not (Settled $_) -and ($null -eq (When $_.start) -or (When $_.start) -lt (Get-Date).ToUniversalTime().AddMinutes(-15)) })
$ended = @($old | Where-Object { Ended-Failure $CollectorJob $_ $fl }); $endedNames = @($ended | ForEach-Object { [string]$_.name })
$old = @($old | Where-Object { $endedNames -cnotcontains [string]$_.name })
Say "collector history: $($ended.Count) old failed runs, each proven ended (no replica left)"
if ($old.Count) { Stop-Here "collector run $($old[0].name) has been $($old[0].status) without a confirmed end for over 15 minutes, and is not proven ended" }
$recent = @($cx | Where-Object { (Settled $_) -and (Is-Scheduled $CollectorJob $_) } | Sort-Object { When $_.start } -Descending | Select-Object -First 5)
$same = @($recent | Where-Object { $o = Exec-Template $CollectorJob ([string]$_.name); $o -and (TemplateKey $o) -ceq (TemplateKey $collector.properties.template) })
if ($same.Count -eq 0) { Stop-Here "none of the last $($recent.Count) scheduled collector runs can be matched to the job's image and settings" }
Say "collector: $collectorState, every minute, approved workload; run records match it ($($same.Count) of the last $($recent.Count))"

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
$lo = @(Open-Runs $LaneJob); if ($lo.Count) { Stop-Here "lane execution $($lo[0].name) is $($lo[0].status) without a confirmed end" }
Say "lane: $laneState, Manual, idle, approved workload"
function Rollout-Problem {
    # all five, re-read now: exact image, live revision and traffic, health, approved workload, and nothing but the image changed
    $w = Get-App $WriterApp
    if ([string]$w.properties.template.containers[0].image -cne $WriterNew -or $w.properties.latestRevisionName -cne $WriterNewRev -or $w.properties.configuration.activeRevisionsMode -cne 'Single' -or -not (As-Approved 'writer' $w)) { return 'the writer is not the rolled-out one' }
    $x = Get-App $ApiApp
    if ((Api-State $x) -cne 'new' -or -not (As-Approved 'api' $x)) { return "the API is not the rolled-out one ($(Api-State $x))" }
    $x = Get-App $StudioApp
    if ([string]$x.properties.template.containers[0].image -cne $StudioNew -or $x.properties.latestRevisionName -cne "$StudioApp--$Suffix" -or $x.properties.configuration.activeRevisionsMode -cne 'Single' -or -not (As-Approved 'studio' $x)) { return 'Studio is not the rolled-out one' }
    foreach ($p in @(@($WriterApp, $WriterNewRev), @($ApiApp, $ApiNewRev), @($StudioApp, "$StudioApp--$Suffix"))) {
        $v = Az-Json @('containerapp', 'revision', 'show', '-g', $Rt, '-n', $p[0], '--revision', $p[1], '--query', '{health:properties.healthState,provisioning:properties.provisioningState}')
        if ((Prop $v 'health') -cne 'Healthy' -or (Prop $v 'provisioning') -cne 'Provisioned') { return "revision $($p[1]) is not healthy" } }
    $x = Get-Job $CollectorJob
    $b = JobProblem $x @($WorkerNew) $CollectorClient 'id-vr-prod-ledger-collector' $CollectorPins 'Schedule' 'python ledger_jobs_main.py collector'
    if ($b -or -not (As-Approved 'collector' $x) -or $x.properties.provisioningState -cne 'Succeeded') { return "the collector is not the rolled-out one ($b)" }
    $x = Get-Job $LaneJob; $b = Lane-Problem $x
    if ($b -or [string]$x.properties.template.containers[0].image -cne $WorkerNew -or -not (As-Approved 'lane' $x) -or $x.properties.provisioningState -cne 'Succeeded') { return "the lane is not the rolled-out one ($b)" }
    return $null
}
# the approved state: saved once, while everything is still on its old image; a re-run compares with that file, never with what it finds
$BaseFile = Join-Path (Get-Location) 'r184-p11n-baseline-f5a1888.json'
$now = [ordered]@{ commit = $Commit; writer = (Mask $writer); api = (Mask $api); studio = (Mask $studio); collector = (Mask $collector); lane = (Mask $lane @('LEDGER_DEPLOYMENT_IMAGE_DIGEST')) }
$allOld = (@(@($writerState, $apiState, $studioState, $collectorState, $laneState) | Where-Object { $_ -ne 'old' }).Count -eq 0)
$haveBase = ((Test-Path -LiteralPath $BaseFile) -or (Test-Path -LiteralPath "$BaseFile.sha256"))
if ($allOld -and -not $haveBase) { $Approved = [pscustomobject]$now }
else {
    if (-not (Test-Path -LiteralPath $BaseFile) -or -not (Test-Path -LiteralPath "$BaseFile.sha256") -or (Get-FileHash -LiteralPath $BaseFile -Algorithm SHA256).Hash.ToLower() -ne ((Get-Content -LiteralPath "$BaseFile.sha256" -Raw).Trim() -split '\s+')[0]) {
        Stop-Here 'the approved baseline file is missing, incomplete or changed' }
    $Approved = Get-Content -LiteralPath $BaseFile -Raw | ConvertFrom-Json
    if ($Approved.commit -cne $Commit) { Stop-Here 'the baseline file is for another release' }
    foreach ($k in @('writer', 'api', 'studio', 'collector', 'lane')) { if ($now[$k] -cne [string]$Approved.$k) { Stop-Here "$k differs from the approved baseline in more than its image" } }
    Say 're-run: everything except images still equals the saved approved baseline'
}
foreach ($rf in @(Get-ChildItem -LiteralPath (Get-Location) -Filter 'r184-p11n-receipt-*.json' | Sort-Object Name)) {         # carry earlier runs' rollback commands
    try { $rj = Get-Content -LiteralPath $rf.FullName -Raw | ConvertFrom-Json; if ($rj.commit -ceq $Commit) { foreach ($x in @($rj.rollback)) { if ($x -and $receipt.rollback -cnotcontains $x) { $receipt.rollback += [string]$x } } } } catch {} }
Say "PLAN: writer $writerState -> new; API $apiState -> new; Studio $studioState -> new; collector $collectorState -> new; lane $laneState -> new"
if ($CheckOnly) { Say 'PHASE 1 PASS (check only). Nothing changed.'; exit 0 }
Say 'PHASE 1 PASS. Continuing (no pause: no key, no spend). About 15-20 minutes.'

# ================================================================== PHASE 2
$Phase2 = $true
if (-not $haveBase) { [pscustomobject]$now | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $BaseFile -Encoding utf8NoBOM; "$((Get-FileHash -LiteralPath $BaseFile -Algorithm SHA256).Hash.ToLower())  $(Split-Path $BaseFile -Leaf)" | Set-Content -LiteralPath "$BaseFile.sha256" -Encoding ascii }
$receipt.baselineSha256 = (Get-FileHash -LiteralPath $BaseFile -Algorithm SHA256).Hash.ToLower()
$null = Save-Receipt 'IN_PROGRESS'
Say 'Until this ends: do not start an activation check, activation or Resume in Studio.'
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
$ok = ($st -and $st.health -ceq 'Healthy' -and $w2.properties.template.containers[0].image -ceq $WriterNew -and $w2.properties.latestRevisionName -ceq $WriterNewRev -and (As-Approved 'writer' $w2))
Say "writer $WriterNewRev health=$(if ($st) { $st.health } else { 'unknown' }); only the image changed=$(As-Approved 'writer' $w2)"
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
$ok = ($st -and $st.health -ceq 'Healthy' -and (Api-State $a2) -ceq $want -and (As-Approved 'api' $a2))
Say "$ApiNewRev health=$(if ($st) { $st.health } else { 'unknown' }); state=$(Api-State $a2); only the image changed=$(As-Approved 'api' $a2)"
if (-not $ok) { Stop-Here 'the new API revision is not as expected (it is not promoted by this run)' }
$cj = Get-Job $CollectorJob
if (JobProblem $cj @($CollectorOld, $WorkerNew) $CollectorClient 'id-vr-prod-ledger-collector' $CollectorPins 'Schedule' 'python ledger_jobs_main.py collector') { Stop-Here 'the collector job changed' }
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
    $ap = Get-App $ApiApp
    if ((Api-State $ap) -cne 'staged' -or -not (As-Approved 'api' $ap)) { Stop-Here 'the API traffic, settings or identity changed during the probe; not promoting' }
    $rb = "az containerapp ingress traffic set -g $Rt -n $ApiApp --subscription $SubId --revision-weight $ApiOldRev=100 $ApiNewRev=0"
    $receipt.rollback += $rb; $null = Save-Receipt 'IN_PROGRESS'; Say "ROLLBACK: $rb"
    $null = Az-Json @('containerapp', 'ingress', 'traffic', 'set', '-g', $Rt, '-n', $ApiApp, '--revision-weight', "$ApiNewRev=100", "$ApiOldRev=0")
}
$a3 = Get-App $ApiApp
if ((Api-State $a3) -cne 'new' -or -not (As-Approved 'api' $a3)) { Stop-Here "API read-back after the traffic switch differs ($(Api-State $a3))" }
Say "API traffic 100% on $ApiNewRev"
$receipt.api = [ordered]@{ revision = $ApiNewRev; image = $ApiNew; health = $st.health }
$null = Save-Receipt 'IN_PROGRESS'

# ------------------------------------------------------------------ 3 Studio
Say '== 3/5 Studio =='
if ($studioState -eq 'old') {
    if ((SnapOf (Get-App $StudioApp)) -cne (SnapOf $studio)) { Stop-Here 'Studio changed since phase 1' }
    $rb = "az containerapp update -g $Rt -n $StudioApp --subscription $SubId --image $StudioOld --revision-suffix r184-a63b44d-rb"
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
$ok = ($st -and $st.health -ceq 'Healthy' -and $s3.properties.template.containers[0].image -ceq $StudioNew -and $s3.properties.latestRevisionName -ceq $rev -and (As-Approved 'studio' $s3) `
       -and $page -ceq $PageSha -and $hz -eq 200 -and $unsigned -eq 401 -and $echo)
Say "Studio $rev health=$(if ($st) { $st.health } else { 'unknown' }); only the image changed=$(As-Approved 'studio' $s3); page ok=$($page -ceq $PageSha); /healthz $hz; unsigned setup $unsigned; request ID echoed=$echo"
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
function Wait-Job($job) { $x = $null; for ($i = 1; $i -le 18; $i++) { Start-Sleep -Seconds 10; $x = Get-Job $job; if ($x.properties.provisioningState -in @('Succeeded', 'Failed')) { break } }; return $x }
$c2 = Wait-Job $CollectorJob
$bad = JobProblem $c2 @($WorkerNew) $CollectorClient 'id-vr-prod-ledger-collector' $CollectorPins 'Schedule' 'python ledger_jobs_main.py collector'
Say "collector provisioning=$($c2.properties.provisioningState); only the image changed=$(As-Approved 'collector' $c2); approved workload=$(-not $bad)"
if ($c2.properties.provisioningState -cne 'Succeeded' -or $bad -or -not (As-Approved 'collector' $c2)) { Stop-Here 'the collector read-back differs' }
$ck = Run-Check $CollectorJob $c2.properties.template.containers[0] @('python', '-c', $CollectorCheck, 'collector') 'R184P11N'
$p = $ck.report
Say "collector check $($ck.execution) status=$($ck.status): $(if ($p) { $p | ConvertTo-Json -Compress } else { 'no report line' })"
$ckOk = ((Bound $ck 'collector' $CollectorClient) -and (@(Prop $p 'roles') -join ',') -ceq 'Ledger.Collect' -and (Prop $p 'writer') -ceq 'protocol and inventory ok' `
         -and (@(Prop $p 'readNames') -join ',') -ceq 'team-fal-billing-read,team-fal-requests-read')
if (-not $ckOk) { Stop-Here 'the collector check did not pass' }
Say 'waiting for two complete scheduled collector cycles in a row on the new image (2-10 minutes)'
$good = Watch-Collector 2 15 $c2.properties.template $state0.epoch @([string]$ck.execution, [string]$pr.execution)
$c3 = Get-Job $CollectorJob
if ([string]$c3.properties.template.containers[0].image -cne $WorkerNew -or -not (As-Approved 'collector' $c3)) { Stop-Here 'the collector changed while it was watched' }
$receipt.collector = [ordered]@{ image = $WorkerNew; trigger = 'Schedule'; cron = '* * * * *'; check = [ordered]@{ execution = $ck.execution; status = $ck.status; line = $ck.line; ok = $ckOk }; runs = $good }
$null = Save-Receipt 'IN_PROGRESS'

# ------------------------------------------------------------------ 5 lane
Say '== 5/5 lane =='
$s5 = Ledger-State 'before the lane change'
if (-not (Same-State $s5)) { Stop-Here 'the stop version or collector epoch changed during the rollout; the lane is not changed. If only the epoch moved (an interrupted collector run), a re-run is safe' }
if ($laneState -eq 'old') {
    $l1 = Get-Job $LaneJob
    if ((SnapOf $l1) -cne (SnapOf $lane)) { Stop-Here 'the lane changed since phase 1' }
    $lo = @(Open-Runs $LaneJob); if ($lo.Count) { Stop-Here "lane execution $($lo[0].name) is $($lo[0].status) without a confirmed end" }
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
$only = As-Approved 'lane' $l2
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
$fp = Rollout-Problem
if ($fp) { Stop-Here "final check: $fp" }
$receipt.finalCheck = 'all five re-read: exact images, live revisions, traffic, health, identities and approved settings'
Say 'final check: all five re-read and exactly as rolled out'
$rs = Save-Receipt 'PASS'
Say "receipt $(Split-Path $Rp -Leaf) sha256=$rs"
Say "RESULT: PASS - all five on f5a1888; stops still latched, no activation. Tell Claude 'done'."
} catch { Say "ERROR: $($_.Exception.Message)"; if ($Phase2) { try { $null = Save-Receipt "ERROR: $($_.Exception.Message)" } catch {} }
          foreach ($x in @($receipt.rollback)) { Say "  rollback available: $x" }; Say "RESULT: STOPPED at an error. Tell Claude 'done'."; exit 2 }
