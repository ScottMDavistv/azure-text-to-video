<#
R184 P13b - INSTALL HAPPYWAN SUPPORT (source 65c8657, images from P13a). Five stages, in this order:
  1 ledger writer (image + three new shapes)   2 API (new revision at 0% -> probe -> 100%)   3 Studio
  4 collector (image + the same shapes)        5 adopter (image)
WHAT CHANGES: those five images, and LEDGER_SHAPES on the writer and collector (the three Wan 2.6 entries stay byte for byte, three HappyWan
  entries are added). NOT TOUCHED: the lane (its image is bound to the activation), settlement, every key, identity, permission,
  schedule, other setting, the activation, both stops, and the recorded scope. No ledger command that writes, no render, no spend.
THIS DOES NOT ENABLE HAPPYWAN: the ledger still approves only Wan 2.6 until Scott changes the approved models and activates a new key.
SAFETY GATE (before the first change, during and after): the settlement identity reads the ledger. BOTH STOPS MUST BE SET (rev 2, WorkSpace H2):
  Scott presses "Stop the ledger" in Studio first; this script never sets or clears a stop, and refuses while either is open. Also: no
  plan in progress, nothing held or unmatched, no bill anomaly, no conflict; stops, stop version, collector epoch, activation and posted total must not change. The lane must be Manual and
  idle, so nothing can be sent even if someone approved a plan. WHILE THIS RUNS: do not use Studio.
PHASE 1 (read-only): the P13a receipt; every app and job equals the baselines saved by the approved P11n, P11q and P12b runs.
PHASE 2: each stage re-reads its resource, saves its exact rollback BEFORE the change, changes it, reads it back and proves it.
  The first problem stops the script; later stages are not touched. A re-run is safe: a stage already done is verified, not redone.
Built from the approved p11n_rollout.ps1 and p12b_api_download.ps1. Receipt r184-p13b-receipt-<utc>.json, log r184-p13b-log-<utc>.txt.
Run:  pwsh -ExecutionPolicy Bypass -File .\p13b_rollout.ps1   [-CheckOnly]
#>
param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rt = 'rg-textvideo-r4-window'; $ArmApi = '2024-03-01'
$Prod = 'acrv437adb5497afca'; $ProdReg = "$Prod.azurecr.io"
$Commit = '65c865767b47ac4c0110a48d6df7706b201f22b2'; $Short = '65c8657'
$PageSha = '04ca606b411f0e6330279596740f86f216e97bb6512d520e7a5920b98ac7192b'; $GatewaySha = '099b8017a90ab017bbc9be8a781b6ea602d649fa87ec40a1750e8a5ca394dfe4'
$Repos = [ordered]@{ writer = 'v43/1e5950bf27ef/ledger-writer'; api = 'v43/1e5950bf27ef/api'; worker = 'v43/1e5950bf27ef/worker'; studio = 'v43/bc54864a6f2a/studio' }
$ShapesOld = '{"wan26-720p-10s":{"allowed":{"aspect_ratio":"string","duration":"string","enable_prompt_expansion":"boolean","enable_safety_checker":"boolean","multi_shots":"boolean","prompt":"string","resolution":"string"},"billing":{"aspect_ratio":"16:9","duration":"10","resolution":"720p"},"endpoint":"wan/v2.6/text-to-video","unit":"second","units":10},"wan26-720p-15s":{"allowed":{"aspect_ratio":"string","duration":"string","enable_prompt_expansion":"boolean","enable_safety_checker":"boolean","multi_shots":"boolean","prompt":"string","resolution":"string"},"billing":{"aspect_ratio":"16:9","duration":"15","resolution":"720p"},"endpoint":"wan/v2.6/text-to-video","unit":"second","units":15},"wan26-720p-5s":{"allowed":{"aspect_ratio":"string","duration":"string","enable_prompt_expansion":"boolean","enable_safety_checker":"boolean","multi_shots":"boolean","prompt":"string","resolution":"string"},"billing":{"aspect_ratio":"16:9","duration":"5","resolution":"720p"},"endpoint":"wan/v2.6/text-to-video","unit":"second","units":5}}'
$ShapesNew = '{"happywan-720p-10s":{"allowed":{"aspect_ratio":"string","audio":"boolean","duration":{"max":10,"min":10,"type":"integer"},"enable_safety_checker":"boolean","prompt":"string","resolution":"string"},"billing":{"aspect_ratio":"16:9","duration":10,"resolution":"720p"},"endpoint":"alibaba/happy-wan/text-to-video","unit":"second","units":10},"happywan-720p-15s":{"allowed":{"aspect_ratio":"string","audio":"boolean","duration":{"max":15,"min":15,"type":"integer"},"enable_safety_checker":"boolean","prompt":"string","resolution":"string"},"billing":{"aspect_ratio":"16:9","duration":15,"resolution":"720p"},"endpoint":"alibaba/happy-wan/text-to-video","unit":"second","units":15},"happywan-720p-5s":{"allowed":{"aspect_ratio":"string","audio":"boolean","duration":{"max":5,"min":5,"type":"integer"},"enable_safety_checker":"boolean","prompt":"string","resolution":"string"},"billing":{"aspect_ratio":"16:9","duration":5,"resolution":"720p"},"endpoint":"alibaba/happy-wan/text-to-video","unit":"second","units":5},"wan26-720p-10s":{"allowed":{"aspect_ratio":"string","duration":"string","enable_prompt_expansion":"boolean","enable_safety_checker":"boolean","multi_shots":"boolean","prompt":"string","resolution":"string"},"billing":{"aspect_ratio":"16:9","duration":"10","resolution":"720p"},"endpoint":"wan/v2.6/text-to-video","unit":"second","units":10},"wan26-720p-15s":{"allowed":{"aspect_ratio":"string","duration":"string","enable_prompt_expansion":"boolean","enable_safety_checker":"boolean","multi_shots":"boolean","prompt":"string","resolution":"string"},"billing":{"aspect_ratio":"16:9","duration":"15","resolution":"720p"},"endpoint":"wan/v2.6/text-to-video","unit":"second","units":15},"wan26-720p-5s":{"allowed":{"aspect_ratio":"string","duration":"string","enable_prompt_expansion":"boolean","enable_safety_checker":"boolean","multi_shots":"boolean","prompt":"string","resolution":"string"},"billing":{"aspect_ratio":"16:9","duration":"5","resolution":"720p"},"endpoint":"wan/v2.6/text-to-video","unit":"second","units":5}}'
$ShapeNames = @('happywan-720p-10s', 'happywan-720p-15s', 'happywan-720p-5s', 'wan26-720p-10s', 'wan26-720p-15s', 'wan26-720p-5s')
$Targets = [ordered]@{
    writer = @{ kind = 'app'; name = 'ca-vr-prod-ledger-writer'; image = 'writer'; command = ''; shapes = $true; new = ''
        old = 'acrv437adb5497afca.azurecr.io/v43/1e5950bf27ef/ledger-writer@sha256:9fa9c4cba5dd9af24a3e864d1b9d0e506c008b96abb234ce2a6496f3f6051aef'; oldRev = 'ca-vr-prod-ledger-writer--r184-f5a1888'; newRev = 'ca-vr-prod-ledger-writer--r184-65c8657' }
    api = @{ kind = 'app'; name = 'ca-textvideo-api-v44-pilot'; image = 'api'; command = ''; shapes = $false; new = ''
        old = 'acrv437adb5497afca.azurecr.io/v43/1e5950bf27ef/api@sha256:da67bb3ca255bbfa70821a4295f0a72b01165caed62f2272749dfdc70c41e7ba'; oldRev = 'ca-textvideo-api-v44-pilot--r184-d62ba23'; newRev = 'ca-textvideo-api-v44-pilot--r184-65c8657' }
    studio = @{ kind = 'app'; name = 'ca-textvideo-studio-v44-pilot'; image = 'studio'; command = ''; shapes = $false; new = ''
        old = 'acrv437adb5497afca.azurecr.io/v43/bc54864a6f2a/studio@sha256:f29720e5300317ac53a11a01e8316b1af1a8013edeed6d409ef6465d45819641'; oldRev = 'ca-textvideo-studio-v44-pilot--r184-f5a1888'; newRev = 'ca-textvideo-studio-v44-pilot--r184-65c8657' }
    collector = @{ kind = 'job'; name = 'job-r184-collector'; image = 'worker'; command = 'python ledger_jobs_main.py collector'; shapes = $true; new = ''
        old = 'acrv437adb5497afca.azurecr.io/v43/1e5950bf27ef/worker@sha256:480793dabb3445a60e1277f8a47dd994eae7dbb1495e7084c3b994ea3306c003' }
    adopter = @{ kind = 'job'; name = 'job-r184-adopter'; image = 'worker'; command = 'python ledger_adopter_main.py'; shapes = $false; new = ''
        old = 'acrv437adb5497afca.azurecr.io/v43/1e5950bf27ef/worker@sha256:ca8ed7b55e76583a07a94c0105d5ca7398296d5b4670f78186bc480d58d9b39c' }
}
$BaseFiles = [ordered]@{ 'r184-p11n-baseline-f5a1888.json' = 'ce710aa920f5e50d8ab36c1b86cd1654f9c6099259056db9bfdc9d5540441776'
    'r184-p11q-baseline-adopter.json' = '77b172149e6b401bfdec1c394aa61c828afa21b21bb5036e3d56650620335044'
    'r184-p11q-baseline-settlement.json' = '88f32f336f942a21868326630b45ba071e971432f5037410c4b3eb9d08065dee' }
$LaneJob = 'job-r184-lane-long'; $LaneImage = 'acrv437adb5497afca.azurecr.io/v43/1e5950bf27ef/worker@sha256:480793dabb3445a60e1277f8a47dd994eae7dbb1495e7084c3b994ea3306c003'
$SettleJob = 'job-r184-settlement'; $SettleImage = 'acrv437adb5497afca.azurecr.io/v43/1e5950bf27ef/worker@sha256:ca8ed7b55e76583a07a94c0105d5ca7398296d5b4670f78186bc480d58d9b39c'
$CollectorJob = 'job-r184-collector'; $CollectorContainer = 'r184'
$CollectorClient = '23e30569-63c4-43d0-8bd7-c5541cace6f1'; $SettleClient = '950483f7-b61d-411c-96a9-4a57c4a293b2'; $AdopterClient = '1dcba9f4-416b-4229-be7b-f3831791233f'
$Account = 'fal-e4485d481c5bbf538b79d0fa'; $InvDigest = 'ad570deb0db39180ca647172766cb52106989b48b8e1373e32c4e07ed676e408'
$WriterUrl = 'https://ca-vr-prod-ledger-writer.internal.livelystone-efc4330f.eastus.azurecontainerapps.io'
$StudioUrl = 'https://ca-textvideo-studio-v44-pilot.livelystone-efc4330f.eastus.azurecontainerapps.io'; $Project = '2f5544c3-264e-42d4-8efc-89dd73a22f16'
$LedgerPins = [ordered]@{ LEDGER_ACCOUNT_FP = $Account }
$Added = [ordered]@{ ENABLE_V50_LONG_VIDEO_EXPORT = 'true'; V50_LONG_VIDEO_CONTAINER = 'long-video-pilot'; V50_LONG_VIDEO_EXPORT_MAX_BYTES = '419430400'
    # P12a's receipt, copied from the adopter run job-r184-adopter-29971660 (15:40:33Z), never from the current blob
    R184_FINAL_RECEIPTS = '{"abe00d66-9f74-4402-a09f-736f07fd4e86":{"projectId":"2f5544c3-264e-42d4-8efc-89dd73a22f16","blobKey":"long-videos/2f5544c3-264e-42d4-8efc-89dd73a22f16/abe00d66-9f74-4402-a09f-736f07fd4e86/final.mp4","blobEtag":"\"0x8DF636693F655DC\"","sizeBytes":1330567,"sha256":"f33614ad7b11e1acce065f03ef98b915865eab18508bbfd1a5a2146386569ef2"}}' }
$Terminal = @('Succeeded', 'Failed', 'Stopped', 'Degraded')
$script:Unpriced = @(); $script:ListPriced = @()
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p13b-log-$Stamp.txt"; $Rp = Join-Path (Get-Location) "r184-p13b-receipt-$Stamp.json"
$receipt = [ordered]@{ step = 'p13b-rollout'; utc = $Stamp; commit = $Commit; rollback = @() }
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
function Mask($o, [string[]]$AlsoEnv = @()) {
    # template (image, revision suffix and named settings masked), configuration (traffic list removed: checked by Api-State) and identity
    $t = Copy-Deep $o.properties.template; $c = Copy-Deep $o.properties.configuration
    $t.containers[0].image = 'x'
    $t.PSObject.Properties.Remove('revisionSuffix')
    foreach ($e in @($t.containers[0].env | Where-Object { $_ -and $AlsoEnv -contains $_.name })) { $e.value = 'x' }
    if ($c.PSObject.Properties['ingress'] -and $c.ingress) { $c.ingress.PSObject.Properties.Remove('traffic') }
    return (Snap @($t, $c, $o.identity))
}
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
    if (-not (IsInt (Prop $rep 'recorded')) -or -not (IsInt (Prop $rep 'rows')) -or $rep.recorded -lt 4 -or $rep.rows -lt $rep.recorded) { return @{ kind = 'incomplete'; why = 'too few rows were recorded' } }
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
    if ((Prop $rc 'read_status') -cne 'read' -or -not (IsInt (Prop $rc 'requests')) -or -not (IsInt (Prop $rc 'bills')) -or $rc.requests -lt 0 -or $rc.requests -ne $rc.bills) { return @{ kind = 'incomplete'; why = "reconciliation $(Prop $rc 'read_status') with $(Prop $rc 'requests') requests and $(Prop $rc 'bills') bills" } }
    $src = Prop $rep 'source'; $script:Unpriced = @(Prop $src 'unpriced' | Where-Object { $_ }); $script:ListPriced = @(Prop $src 'listPriced' | Where-Object { $_ })
    if (@($script:Unpriced | Where-Object { $_ -like 'wan26-*' }).Count) { return @{ kind = 'incomplete'; why = 'a Wan 2.6 price is missing' } }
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
            Say "  ${id}: complete cycle, generation $($v.generation), reconciliation read, every request billed ($($streak.Count))"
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
print("R184P13B " + json.dumps(out, sort_keys=True))
sys.exit(0 if out["pass"] else 1)
'@
$StateProg = $head.Replace("    client = connect(os.environ)`n", "    import ledger_client, time`n    ledger_client.REQUEST_TIMEOUT_SECONDS = 60.0`n    client = connect(os.environ)`n") + @'
    def read(kind):
        # read-only; waits longer than usual and tries up to 5 times
        for n in range(5):
            o = client.read(kind)
            if o.kind == "committed":
                return o.result
            time.sleep(3)
        raise RuntimeError("read")
    a, act, fence = read("account"), read("activation"), read("fence")
    out["plan"] = "none" if fence is None else str(fence.get("approvalId"))
    out["account"] = client.account
    out["activation"] = "none" if act is None else str(act.get("state")) + " " + str(act.get("vaultVersion"))
    for k in ("admissionStopped", "dispatchStopped", "baselineSet", "collectorEpoch", "stopVersion", "exposureNano", "unmatchedNano", "postedNano",
              "openBillAnomalies", "openConflicts"):
        out[k] = a[k]
'@ + $tail
$CollectorCheck = $head + @'
    import ledger_jobs_main, r184_observability
    ledger_jobs_main.validate_collector_settings(os.environ)
    import studio_vault_credentials as v
    out["readNames"] = [n for n, _ in v._read_secrets(os.environ, v._COLLECTOR)]
    out["shapes"] = sorted(json.loads(os.environ["LEDGER_SHAPES"]))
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
r = call("GET", base + f"/projects/{P}/long-video/quotes/{Q}/export"); out["export"] = [r[0], code(r)]
r = call("POST", base + f"/projects/{P}/jobs"); out["job_create"] = [r[0], code(r)]
w = call("GET", writer + "/healthz"); wd = w[1] if isinstance(w[1], dict) else {}
out["writer"] = [w[0], wd.get("ok") is True, wd.get("inventory") == digest, wd.get("protocol") == 3]
out["pass"] = (out["health"] == 200 and out["export"] == [401, "identity_required"] and all(out[n] == [401, "identity_required", True] for n in ("setup_preview", "setup_status", "setup_stop"))
               and out["quote_preview"][:2] == [401, "identity_required"] and out["job_create"] == [503, "studio_intake_paused"]
               and out["writer"] == [200, True, True, True])
print("R184P13B " + json.dumps(out, sort_keys=True))
sys.exit(0 if out["pass"] else 1)
'@
$AdopterCheck = $head + @'
    import ledger_adopter, happywan_media, r184_observability
    out["fileCheck"] = ledger_adopter.media_check("happywan-720p", None) is happywan_media.validate_happywan
    out["tools"] = all(os.access(p, os.X_OK) for p in ("/usr/bin/ffmpeg", "/usr/bin/ffprobe"))
'@ + $tail
function Shapes-Of($o) { $r = @($o.properties.template.containers[0].env | Where-Object { $_ -and $_.name -ceq 'LEDGER_SHAPES' }); if ($r.Count -ne 1) { return '' }; return [string](Prop $r[0] 'value') }
function Back-To-Old($k, $o) {
    # the resource as it was approved: new image and new shapes replaced by the old ones; nothing else is touched, so any other difference shows
    $x = Copy-Deep $o; $c = $x.properties.template.containers[0]
    if ([string]$c.image -ceq $Targets[$k].new) { $c.image = $Targets[$k].old }
    if ($Targets[$k].shapes -and (Shapes-Of $x) -ceq $ShapesNew) { @($c.env | Where-Object { $_.name -ceq 'LEDGER_SHAPES' })[0].value = $ShapesOld }
    return $x
}
function NonTrigger($j) {
    $c = Copy-Deep $j.properties.configuration
    foreach ($n in @('triggerType', 'manualTriggerConfig', 'scheduleTriggerConfig')) { $c.PSObject.Properties.Remove($n) }
    return (Snap @($j.properties.template, $c, $j.identity))
}
function Every5($j) {
    $c = $j.properties.configuration; $s = Prop $c 'scheduleTriggerConfig'
    return ($c.triggerType -ceq 'Schedule' -and $s -and $s.cronExpression -ceq '*/5 * * * *' -and [int]$s.parallelism -eq 1 -and [int]$s.replicaCompletionCount -eq 1)
}
function Same-Approved($k, $o) {
    # everything except image, revision name, traffic and shapes equals the approved baseline saved by P11n / P11q (P12b's four settings on the API)
    $x = Back-To-Old $k $o
    if ($k -ceq 'adopter') { return ([string]$x.properties.template.containers[0].image -ceq $Targets[$k].old -and (Every5 $x) -and (NonTrigger $x) -ceq [string]$BaseAdopter.nonTrigger) }
    if ($k -ceq 'api') {
        foreach ($n in $Added.Keys) { $r = @($x.properties.template.containers[0].env | Where-Object { $_.name -ceq $n }); if ($r.Count -ne 1 -or [string](Prop $r[0] 'value') -cne $Added[$n]) { return $false } }
        $x.properties.template.containers[0].env = @($x.properties.template.containers[0].env | Where-Object { @($Added.Keys) -cnotcontains [string]$_.name }) }
    return ((Mask $x) -ceq [string]$Baseline.$k)
}
function State-Of($k, $o) {
    # old | staged (API only) | new | the problem
    $d = $Targets[$k]; $im = [string]$o.properties.template.containers[0].image; $sh = $(if ($d.shapes) { Shapes-Of $o } else { '' })
    $isOld = ($im -ceq $d.old -and (-not $d.shapes -or $sh -ceq $ShapesOld)); $isNew = ($im -ceq $d.new -and (-not $d.shapes -or $sh -ceq $ShapesNew))
    if (-not $isOld -and -not $isNew) { return "unexpected image or shapes ($im)" }
    if ($d.kind -ceq 'job') { return $(if ($isNew) { 'new' } else { 'old' }) }
    $rev = [string]$o.properties.latestRevisionName; $mode = [string]$o.properties.configuration.activeRevisionsMode
    if ($rev -cne $(if ($isNew) { $d.newRev } else { $d.oldRev })) { return "unexpected revision $rev" }
    $tr = @($o.properties.configuration.ingress.traffic); $live = @($tr | Where-Object { [int](Prop $_ 'weight') -gt 0 })
    if ($k -cne 'api') { if ($mode -cne 'Single') { return "revision mode $mode" }; return $(if ($isNew) { 'new' } else { 'old' }) }
    if ($mode -cne 'Multiple' -or $live.Count -ne 1 -or [int]$live[0].weight -ne 100 -or @($tr | Where-Object { Prop $_ 'latestRevision' }).Count) { return 'API mode or traffic' }
    $on = [string](Prop $live[0] 'revisionName')
    if ($isOld -and $on -ceq $d.oldRev) { return 'old' }
    if ($isNew -and $on -ceq $d.oldRev) { return 'staged' }
    if ($isNew -and $on -ceq $d.newRev) { return 'new' }
    return "API traffic on $on"
}
function Read-One($k) { if ($Targets[$k].kind -ceq 'app') { return (Get-App $Targets[$k].name) }; return (Get-Job $Targets[$k].name) }
function Problem($k, $o, [string[]]$allowed) {
    $s = State-Of $k $o; if ($allowed -cnotcontains $s) { return $s }
    $cmd = [string]$Targets[$k].command; $t = TemplateProblem $o.properties.template $cmd; if ($t) { return $t }
    if (-not (Same-Approved $k $o)) { return 'something other than the image and the approved shapes differs from the approved baseline' }
    return $null
}
function Live-Problem($k) {
    # read again now: state new, baseline equal, healthy; the running revision's own template is the app's
    $o = Read-One $k; $b = Problem $k $o @('new'); if ($b) { return $b }
    if ($Targets[$k].kind -ceq 'job') { if ($o.properties.provisioningState -cne 'Succeeded') { return "provisioning $($o.properties.provisioningState)" }; return $null }
    return (Revision-Problem $k $o)
}
function Revision-Problem($k, $o) {
    $v = Az-Json @('containerapp', 'revision', 'show', '-g', $Rt, '-n', $Targets[$k].name, '--revision', $Targets[$k].newRev, '--query', '{health:properties.healthState,provisioning:properties.provisioningState,active:properties.active,template:properties.template}')
    if ((Prop $v 'health') -cne 'Healthy' -or (Prop $v 'provisioning') -cne 'Provisioned' -or (Prop $v 'active') -isnot [bool] -or -not $v.active) { return 'the revision is not healthy and active' }
    if ((TemplateKey $v.template) -cne (TemplateKey $o.properties.template)) { return "the revision's own image or settings are not the app's" }
    return $null
}
function Lane-Problem {
    # never changed here: exactly the activated image, settings and Manual trigger, and nothing running
    $j = Get-Job $LaneJob; $c = $j.properties.template.containers[0]
    if ([string]$c.image -cne $LaneImage -or (EnvVal (EnvMap $c.env) 'LEDGER_DEPLOYMENT_IMAGE_DIGEST') -cne ($LaneImage -split '@')[1] -or (Mask $j @('LEDGER_DEPLOYMENT_IMAGE_DIGEST')) -cne [string]$Baseline.lane) { return 'the lane is not the approved workload' }
    if ([string]$j.properties.configuration.triggerType -cne 'Manual') { return 'the lane is not Manual' }
    $o = @(Open-Runs $LaneJob); if ($o.Count) { return "lane run $($o[0].name) is $($o[0].status) without a confirmed end" }
    return $null
}
function Settle-Problem($j) {
    if ([string]$j.properties.template.containers[0].image -cne $SettleImage -or -not (Every5 $j) -or (NonTrigger $j) -cne [string]$BaseSettle.nonTrigger) { return 'the settlement job is not the approved workload' }
    return $null
}
function Ledger-State($why) {
    # read-only, as settlement: no plan in progress, nothing held, unmatched or in conflict
    $sj = Get-Job $SettleJob; $b = Settle-Problem $sj; if ($b) { Stop-Here $b }
    $r = Run-Check $SettleJob $sj.properties.template.containers[0] @('python', '-c', $StateProg, 'ledger-state') 'R184P13B'; $p = $r.report
    Say "ledger ($why) $($r.execution) status=$($r.status): $(if ($p) { $p | ConvertTo-Json -Compress } else { 'no report line' })"
    if (-not (Bound $r 'ledger-state' $SettleClient) -or (Prop $p 'account') -cne $Account) { Stop-Here "the ledger could not be read ($why)" }
    if ((Prop $p 'plan') -cne 'none') { Stop-Here "a plan is in progress ($(Prop $p 'plan')); nothing is changed now" }
    foreach ($n in @('admissionStopped', 'dispatchStopped')) { if ((Prop $p $n) -isnot [bool] -or -not $p.$n) { Stop-Here "the ledger is not stopped (${why}: $n is not true). Scott presses 'Stop the ledger' in Studio > Ledger setup first; this script never changes a stop" } }
    if ((Prop $p 'baselineSet') -isnot [bool] -or -not $p.baselineSet) { Stop-Here 'the baseline is not set' }
    if ([string](Prop $p 'exposureNano') -cne '0' -or [string](Prop $p 'unmatchedNano') -cne '0') { Stop-Here "money is held or unmatched (held $(Prop $p 'exposureNano'), unmatched $(Prop $p 'unmatchedNano'))" }
    foreach ($n in @('openBillAnomalies', 'openConflicts')) { if (-not (IsInt (Prop $p $n)) -or $p.$n -ne 0) { Stop-Here "$n is $(Prop $p $n)" } }
    foreach ($n in @('stopVersion', 'collectorEpoch')) { if (-not (IsInt (Prop $p $n))) { Stop-Here "$n is unreadable" } }
    return [ordered]@{ execution = $r.execution; stopVersion = [int]$p.stopVersion; epoch = [int]$p.collectorEpoch; activation = [string]$p.activation; admissionStopped = $p.admissionStopped; dispatchStopped = $p.dispatchStopped; postedNano = [string]$p.postedNano }
}
function Same-State($a, $b) { foreach ($n in @('stopVersion', 'epoch', 'activation', 'admissionStopped', 'dispatchStopped', 'postedNano')) { if ($a[$n] -cne $b[$n]) { return $n } }; return $null }
function Wait-Job($job) { $x = $null; for ($i = 1; $i -le 18; $i++) { Start-Sleep -Seconds 10; $x = Get-Job $job; if ($x.properties.provisioningState -in @('Succeeded', 'Failed')) { break } }; return $x }
function Change($k) {
    # re-read, save the exact rollback, send the same template with only the image (and the shapes where they apply) replaced
    $d = $Targets[$k]; $cur = Read-One $k
    if ((SnapOf $cur) -cne (SnapOf $Seen[$k])) { Stop-Here "$($d.name) changed since phase 1" }
    $path = $(if ($d.kind -ceq 'app') { AppPath $d.name } else { JobPath $d.name })
    $undo = Copy-Deep $cur.properties.template; $tpl = Copy-Deep $cur.properties.template
    if ($d.kind -ceq 'app') { foreach ($p in @(@($undo, "r184-back-$($Stamp.ToLower())"), @($tpl, "r184-$Short"))) { if ($p[0].PSObject.Properties['revisionSuffix']) { $p[0].revisionSuffix = $p[1] } else { $p[0] | Add-Member -NotePropertyName revisionSuffix -NotePropertyValue $p[1] } } }
    if ($k -cne 'api') {                                                                    # the API goes back by traffic alone
        $f = Join-Path (Get-Location) "r184-p13b-rollback-$k-$Stamp.json"
        @{ properties = @{ template = $undo } } | ConvertTo-Json -Depth 40 | Set-Content -LiteralPath $f -Encoding utf8NoBOM
        $rb = "az rest --method patch --url `"https://management.azure.com${path}?api-version=$ArmApi`" --body `"@$f`""
        $receipt.rollback += $rb; $null = Save-Receipt 'IN_PROGRESS'; Say "ROLLBACK (do not run unless told): $rb" }
    $tpl.containers[0].image = $d.new
    if ($d.shapes) { @($tpl.containers[0].env | Where-Object { $_.name -ceq 'LEDGER_SHAPES' })[0].value = $ShapesNew }
    $null = Rest 'patch' $path @{ properties = @{ template = $tpl } }
    Say "$($d.name): change requested"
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
try {
# ================================================================== PHASE 1 (read-only)
Say "== P13b PHASE 1 (read-only). Log: $Log =="
if ((az account show --subscription $SubId --query id -o tsv) -ne $SubId) { Stop-Here 'cannot read the Video Render subscription' }
foreach ($b in $BaseFiles.Keys) { $f = Join-Path (Get-Location) $b
    if (-not (Test-Path -LiteralPath $f) -or (Get-FileHash -LiteralPath $f -Algorithm SHA256).Hash.ToLower() -cne $BaseFiles[$b]) { Stop-Here "the approved baseline $b is missing or changed" } }
$Baseline = Get-Content -LiteralPath (Join-Path (Get-Location) 'r184-p11n-baseline-f5a1888.json') -Raw | ConvertFrom-Json
$BaseAdopter = Get-Content -LiteralPath (Join-Path (Get-Location) 'r184-p11q-baseline-adopter.json') -Raw | ConvertFrom-Json
$BaseSettle = Get-Content -LiteralPath (Join-Path (Get-Location) 'r184-p11q-baseline-settlement.json') -Raw | ConvertFrom-Json
# the images: the one PASS receipt of P13a for this commit, with the tested, pushed and imported digests all equal
$rf = @(Get-ChildItem -LiteralPath (Get-Location) -Filter 'r184-p13a-receipt-*.json' | Where-Object { try { $x = Get-Content -LiteralPath $_.FullName -Raw | ConvertFrom-Json; $x.step -ceq 'p13a-images' -and $x.commit -ceq $Commit -and $x.result -ceq 'PASS' } catch { $false } })
if ($rf.Count -ne 1) { Stop-Here "there must be exactly one P13a PASS receipt for $Short (found $($rf.Count))" }
$rh = (Get-FileHash -LiteralPath $rf[0].FullName -Algorithm SHA256).Hash.ToLower()
if (-not (Test-Path -LiteralPath "$($rf[0].FullName).sha256") -or $rh -cne ((Get-Content -LiteralPath "$($rf[0].FullName).sha256" -Raw).Trim() -split '\s+')[0]) { Stop-Here 'the P13a receipt does not match its hash' }
$rm = Get-Content -LiteralPath $rf[0].FullName -Raw | ConvertFrom-Json; $img = [ordered]@{}
foreach ($k in $Repos.Keys) {
    $dg = [string]$rm.built.$k.imageId
    if ($dg -cnotmatch '^sha256:[0-9a-f]{64}$' -or [string]$rm.staging.$k.digest -cne $dg -or [string]$rm.production.$k -cne "$ProdReg/$($Repos[$k])@$dg") { Stop-Here "the P13a $k image is not one proven digest" }
    if ($k -cne 'studio') { $sm = $null; try { $sm = [string]$rm.built.$k.smoke | ConvertFrom-Json } catch { $sm = $null }
        if (-not $sm -or (Prop $sm 'pass') -isnot [bool] -or -not $sm.pass -or (Prop $sm 'role') -cne $k -or @($sm.checks.PSObject.Properties | Where-Object { $_.Value -isnot [bool] -or -not $_.Value }).Count) { Stop-Here "the P13a $k smoke test is not a full pass" } }
    $img[$k] = "$ProdReg/$($Repos[$k])@$dg"
}
if ([string]$rm.built.studio.smoke -cne "page $PageSha gateway $GatewaySha") { Stop-Here 'the P13a Studio file hashes are not the reviewed ones' }
foreach ($k in $Targets.Keys) { $Targets[$k].new = $img[$Targets[$k].image] }
$receipt.p13a = [ordered]@{ receipt = $rf[0].Name; sha256 = $rh; images = $img }
Say "images: $($rf[0].Name), tested, pushed and imported digests equal"
if (-not (IsPrivate (RegState))) { Stop-Here 'the Production registry is not private' }
$Seen = [ordered]@{}; $was = [ordered]@{}
foreach ($k in $Targets.Keys) {
    $o = Read-One $k; $b = Problem $k $o @($(if ($k -ceq 'api') { 'old', 'staged', 'new' } else { 'old', 'new' }))
    if ($b) { Stop-Here "$($Targets[$k].name): $b" }
    $Seen[$k] = $o; $was[$k] = State-Of $k $o; Say "$($Targets[$k].name): $($was[$k]), equals the approved baseline"
}
$b = Settle-Problem (Get-Job $SettleJob); if ($b) { Stop-Here $b }
$b = Lane-Problem; if ($b) { Stop-Here $b }
Say 'settlement: approved, every 5 minutes. Lane: approved image and settings, Manual, idle (never changed here)'
foreach ($r0 in @(Get-ChildItem -LiteralPath (Get-Location) -Filter 'r184-p13b-receipt-*.json' | Sort-Object Name)) {         # carry earlier runs' rollback commands
    try { $rj = Get-Content -LiteralPath $r0.FullName -Raw | ConvertFrom-Json; if ($rj.commit -ceq $Commit) { foreach ($x in @($rj.rollback)) { if ($x -and $receipt.rollback -cnotcontains $x) { $receipt.rollback += [string]$x } } } } catch {} }
Say "PLAN: $(@($Targets.Keys | ForEach-Object { "$_ $($was[$_]) -> new" }) -join '; ')"
if ($CheckOnly) { Say 'PHASE 1 PASS (check only). Nothing changed.'; exit 0 }
Say 'PHASE 1 PASS. Continuing (no key, no spend). About 20-30 minutes.'

# ================================================================== PHASE 2
$Phase2 = $true; $null = Save-Receipt 'IN_PROGRESS'
$state0 = Ledger-State 'before any change'; $receipt.stateBefore = $state0

Say '== 1/5 writer =='
if ($was.writer -ceq 'old') { Change 'writer' }
$null = Wait-Revision $Targets.writer.name $Targets.writer.newRev
$b = Live-Problem 'writer'; if ($b) { Stop-Here "the writer: $b" }
$s1 = Ledger-State 'through the new writer'
$n = Same-State $state0 $s1; if ($n) { Stop-Here "$n changed while the writer was replaced" }
$receipt.writer = [ordered]@{ revision = $Targets.writer.newRev; image = $Targets.writer.new; state = $s1 }; $null = Save-Receipt 'IN_PROGRESS'
Say 'writer: new image and the three HappyWan shapes; ledger state unchanged'

Say '== 2/5 API =='
if ($was.api -ceq 'old') { Change 'api' }
$st = Wait-Revision $Targets.api.name $Targets.api.newRev
$a = Read-One 'api'; $b = Problem 'api' $a @($(if ($was.api -ceq 'new') { 'new' } else { 'staged' })); if (-not $b) { $b = Revision-Problem 'api' $a }
if ($b) { Stop-Here "the new API revision: $b (not promoted by this run)" }
if ([string](Prop $st 'fqdn') -notmatch "^$([regex]::Escape($Targets.api.newRev))\.") { Stop-Here 'the new API revision has no address of its own' }
$base = "https://$($st.fqdn)"
$co = Read-One 'collector'; $b = Problem 'collector' $co @('old', 'new'); if ($b) { Stop-Here "the collector, whose image runs the probe: $b" }
$cmd = @('python', '-c', $Probe, $base, $WriterUrl, $InvDigest); $pim = [string]$co.properties.template.containers[0].image
$pr = Run-Check $CollectorJob ([pscustomobject]@{ name = $CollectorContainer; image = $pim; env = @() }) $cmd 'R184P13B'; $pp = $pr.report             # the probe gets no settings at all
Say "probe $($pr.execution) status=$($pr.status): $(if ($pp) { $pp | ConvertTo-Json -Compress } else { 'no report line' })"
$receipt.probe = [ordered]@{ execution = $pr.execution; status = $pr.status; line = $pr.line; image = $pim }
if ($pr.status -cne 'Succeeded') { Stop-Here 'the probe run did not succeed (the API is not promoted)' }
$own = Exec-Template $CollectorJob $pr.execution
$wantRun = [pscustomobject]@{ containers = @([pscustomobject]@{ name = $CollectorContainer; image = $pim; command = $cmd; env = @() }) }
if (-not $own -or (TemplateKey $own) -cne (TemplateKey $wantRun)) { Stop-Here "the probe run's own image, command or settings are not exactly what was asked for (not promoted)" }
$b = Probe-Problem $pp $pr.execution $base; if ($b) { Stop-Here "the probe did not prove the new API revision: $b (not promoted)" }
if ($was.api -cne 'new') {
    $a = Read-One 'api'; $b = Problem 'api' $a @('staged'); if (-not $b) { $b = Revision-Problem 'api' $a }; if ($b) { Stop-Here "right before the switch: $b; not promoted" }
    $rb = "az containerapp ingress traffic set -g $Rt -n $($Targets.api.name) --subscription $SubId --revision-weight $($Targets.api.oldRev)=100 $($Targets.api.newRev)=0"
    $receipt.rollback += $rb; $null = Save-Receipt 'IN_PROGRESS'; Say "ROLLBACK (do not run unless told): $rb"
    $null = Az-Json @('containerapp', 'ingress', 'traffic', 'set', '-g', $Rt, '-n', $Targets.api.name, '--revision-weight', "$($Targets.api.newRev)=100", "$($Targets.api.oldRev)=0")
}
$b = Live-Problem 'api'; if ($b) { Stop-Here "the API after the switch: $b" }
$receipt.api = [ordered]@{ revision = $Targets.api.newRev; image = $Targets.api.new; traffic = 100 }; $null = Save-Receipt 'IN_PROGRESS'
Say 'API: probe proven, traffic 100% on the new revision'

Say '== 3/5 Studio =='
if ($was.studio -ceq 'old') { Change 'studio' }
$null = Wait-Revision $Targets.studio.name $Targets.studio.newRev
$page = $null; $hz = $null; $unsigned = $null; $echo = $false; $trace = '00000000-0000-4000-8000-0000000000b1'
for ($i = 1; $i -le 9 -and $page -cne $PageSha; $i++) {
    Start-Sleep -Seconds 10
    try { $resp = Invoke-WebRequest -Uri "$StudioUrl/" -UseBasicParsing -TimeoutSec 20
          $page = [System.BitConverter]::ToString([System.Security.Cryptography.SHA256]::Create().ComputeHash($resp.RawContentStream.ToArray())).Replace('-', '').ToLower()
          $hz = [int](Invoke-WebRequest -Uri "$StudioUrl/healthz" -UseBasicParsing -TimeoutSec 20).StatusCode } catch { $page = 'error' }
}
try { $u = Invoke-WebRequest -Uri "$StudioUrl/projects/$Project/ledger/setup" -Method Get -Headers @{ 'X-Video-Trace-Id' = $trace } -MaximumRedirection 0 -UseBasicParsing -TimeoutSec 30 -SkipHttpErrorCheck
      $unsigned = [int]$u.StatusCode; $echo = ((@($u.Headers['X-Video-Trace-Id']) -join ',') -ceq $trace) } catch { $unsigned = 'error' }
$b = Live-Problem 'studio'
Say "Studio: $(if ($b) { $b } else { 'new, healthy' }); page ok=$($page -ceq $PageSha); /healthz $hz; unsigned setup $unsigned; request ID echoed=$echo"
$receipt.studio = [ordered]@{ revision = $Targets.studio.newRev; image = $Targets.studio.new; page = $page; healthz = $hz; unsignedSetup = $unsigned; requestIdEchoed = $echo }
if ($b -or $page -cne $PageSha -or $hz -ne 200 -or $unsigned -ne 401 -or -not $echo) { Stop-Here 'the Studio read-back differs' }
$null = Save-Receipt 'IN_PROGRESS'

Say '== 4/5 collector =='
if ($was.collector -ceq 'old') { Change 'collector' }
$c2 = Wait-Job $CollectorJob
$b = Live-Problem 'collector'; if ($b) { Stop-Here "the collector: $b" }
$ck = Run-Check $CollectorJob $c2.properties.template.containers[0] @('python', '-c', $CollectorCheck, 'collector') 'R184P13B'; $p = $ck.report
Say "collector check $($ck.execution) status=$($ck.status): $(if ($p) { $p | ConvertTo-Json -Compress } else { 'no report line' })"
if (-not (Bound $ck 'collector' $CollectorClient) -or (@(Prop $p 'roles') -join ',') -cne 'Ledger.Collect' -or (Prop $p 'writer') -cne 'protocol and inventory ok' -or (@(Prop $p 'readNames') -join ',') -cne 'team-fal-billing-read,team-fal-requests-read' `
    -or (@(Prop $p 'shapes') -join ',') -cne ($ShapeNames -join ',')) { Stop-Here 'the collector check did not pass' }
Say 'waiting for two complete scheduled collector cycles in a row on the new image (3-10 minutes)'
$good = Watch-Collector 2 15 $c2.properties.template $state0.epoch @([string]$ck.execution, [string]$pr.execution)
$b = Live-Problem 'collector'; if ($b) { Stop-Here "the collector changed while it was watched: $b" }
$noPrice = @($script:Unpriced | Where-Object { $_ -like 'happywan-*' })
Say "prices in the last cycle: $(if ($noPrice.Count) { "NO PRICE YET for $($noPrice -join ', ')" } else { 'all six shapes are priced' })"
$receipt.collector = [ordered]@{ image = $Targets.collector.new; check = $ck.line; runs = $good; unpriced = @($script:Unpriced); listPriced = @($script:ListPriced) }; $null = Save-Receipt 'IN_PROGRESS'

Say '== 5/5 adopter =='
if ($was.adopter -ceq 'old') {
    $s5 = Ledger-State 'before the adopter change'; $n = Same-State $state0 $s5; if ($n) { Stop-Here "$n changed during the rollout" }
    if (@(Executions $Targets.adopter.name | Where-Object { [string]$_.status -in @('Running', 'Processing', 'Unknown') }).Count) { Start-Sleep -Seconds 60 }
    Change 'adopter' }
$d2 = Wait-Job $Targets.adopter.name; $since = (Get-Date).ToUniversalTime()
$b = Live-Problem 'adopter'; if ($b) { Stop-Here "the adopter: $b" }
$ak = Run-Check $Targets.adopter.name $d2.properties.template.containers[0] @('python', '-c', $AdopterCheck, 'adopter') 'R184P13B'; $p = $ak.report
Say "adopter check $($ak.execution) status=$($ak.status): $(if ($p) { $p | ConvertTo-Json -Compress } else { 'no report line' })"
if (-not (Bound $ak 'adopter' $AdopterClient) -or (@(Prop $p 'roles') -join ',') -cne 'Ledger.AdoptLong' -or (Prop $p 'fileCheck') -isnot [bool] -or -not $p.fileCheck -or (Prop $p 'tools') -isnot [bool] -or -not $p.tools) { Stop-Here 'the adopter check did not pass' }
$seenRun = $null; $done = @{}
for ($i = 1; $i -le 72 -and -not $seenRun; $i++) {
    Start-Sleep -Seconds 10
    if ($i % 6 -eq 0) { Say "  ... waiting for the adopter's own 5-minute run ($([int]($i / 6)) min)" }
    foreach ($x in @(Executions $Targets.adopter.name | Where-Object { (When $_.start) -gt $since -and (Is-Scheduled $Targets.adopter.name $_) -and -not $done.ContainsKey([string]$_.name) -and [string]$_.status -in $Terminal })) {
        $own = Exec-Template $Targets.adopter.name ([string]$x.name); if (-not $own) { continue }
        if ((TemplateKey $own) -cne (TemplateKey $d2.properties.template)) { Stop-Here "adopter run $($x.name) did not use the approved image and settings" }
        if ([string]$x.status -cne 'Succeeded') { $done[[string]$x.name] = 1; Say "  $($x.name) ended as $($x.status); waiting for the next one"; continue }
        $ln = @((Exec-Log $Targets.adopter.name ([string]$x.name) @($own.containers)[0].name) -split "`n" | Where-Object { $_ -match '\{.*"job": "adopter".*\}' })
        if ($ln.Count -ne 1) { continue }
        $rep = $null; try { $rep = ($ln[0] -replace '^[^{]*', '').Trim() | ConvertFrom-Json } catch { $rep = $null }
        if ((Prop $rep 'idle') -isnot [bool] -or -not $rep.idle) { Stop-Here "adopter run $($x.name) was not idle: $($ln[0].Trim())" }
        $seenRun = [string]$x.name } }
if (-not $seenRun) { Stop-Here 'no complete idle adopter run on the new image was seen in 12 minutes' }
Say "adopter: $seenRun ran on the new image and was idle"
$receipt.adopter = [ordered]@{ image = $Targets.adopter.new; check = $ak.line; run = $seenRun }; $null = Save-Receipt 'IN_PROGRESS'

$s9 = Ledger-State 'after the rollout'; $receipt.stateAfter = $s9
$n = Same-State $state0 $s9; if ($n) { Stop-Here "$n changed during the rollout" }
foreach ($k in $Targets.Keys) { $b = Live-Problem $k; if ($b) { Stop-Here "final check: $($Targets[$k].name): $b" } }
$b = Settle-Problem (Get-Job $SettleJob); if ($b) { Stop-Here "final check: $b" }
$b = Lane-Problem; if ($b) { Stop-Here "final check: $b" }
if (-not (IsPrivate (RegState))) { Stop-Here 'final check: the Production registry is not private' }
$receipt.finalCheck = 'all five re-read: exact images, shapes, revisions, traffic and approved settings; lane and settlement unchanged; both stops still set; no plan in progress'
$rs = Save-Receipt 'PASS'
Say "receipt $(Split-Path $Rp -Leaf) sha256=$rs"
Say "RESULT: PASS - HappyWan support is installed, both stops still set$(if ($noPrice.Count) { ', but HappyWan HAS NO PRICE YET' }). Nothing was rendered or spent. Tell Claude 'done'."
} catch { Say "ERROR: $($_.Exception.Message)"; if ($Phase2) { try { $null = Save-Receipt "ERROR: $($_.Exception.Message)" } catch {} }
          foreach ($x in @($receipt.rollback)) { Say "  rollback available: $x" }; Say "RESULT: STOPPED at an error. Nothing was rendered or spent. Tell Claude 'done'."; exit 2 }
