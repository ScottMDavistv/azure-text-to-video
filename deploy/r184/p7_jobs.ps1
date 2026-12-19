<#
R184 deployment P7 - adopter access, the four R184 jobs, and one check-only run of each.
Draft 2026-12-19. ONE script (Scott: "one script, pause, auto-log").

Everything printed is also written to r184-p7-log-<utc>.txt in this folder (Claude reads it directly).

PHASE 1 - CHECKS (read-only, always runs):
  - subscription, signed-in owner, the P5b and P6c receipts (SHA-256), the writer app Healthy;
  - reads the LIVE 5.2.2 settings it reuses (from the three 5.2.2 jobs; the closed API carries none):
    the quote table (V52_LONG_VIDEO_LEDGER_TABLE, must be LvLedgerS522 for the rehearsal), the storage
    account, the archive container (V50_LONG_VIDEO_CONTAINER) and the 5.2.2 settlement identity;
  - quote-policy limits are Scott's 12-19 choice (no live resource carries them; P9's API must match):
    120 s total, 12 shots, concurrency 1, 1200 cents;
  - finds the existing no-delete Blob writer custom role and checks its actions (read + write, no delete);
  - checks the four jobs do not exist yet; builds the four job definitions and saves them as files.
  Then it PAUSES. Send Claude the word "ready"; after Claude has read the log, type APPLY to continue
  (anything else stops here, with nothing changed).

PHASE 2 - APPLY (stops at the first failure):
  P7a  adopter (id-vr-prod-lv-adopter) gets:
         - Storage Table Data Reader on the 5.2.2 quote table only;
         - the no-delete Blob writer role on the archive container only.
  P7b  creates four Container Apps jobs in cae-textvideo-priv, all MANUAL trigger (no schedule),
       replica retry 0, parallelism 1, worker image v43/1e5950bf27ef/worker@sha256:c990cd68...:
         job-r184-collector   (id-vr-prod-ledger-collector)  python ledger_jobs_main.py collector    timeout 225 s
         job-r184-lane-long   (id-vr-prod-lane-long)         python ledger_worker_main.py           timeout 540 s
         job-r184-settlement  (id-vr-prod-ledger-settle)     python ledger_jobs_main.py settlement   timeout 300 s
         job-r184-adopter     (id-vr-prod-lv-adopter)        python ledger_adopter_main.py          timeout 1800 s
       All point at the writer on the SYNTHETIC rehearsal ledger. The lane worker has NO render-key
       version setting, so it cannot read a render key and the ledger refuses any send binding.
       Nothing starts these jobs automatically.
  P7c  starts each job ONCE with a check-only command instead of its real one. The check validates the
       job's settings, gets its own token for the writer (reports its one ledger role) and confirms the
       writer's protocol and inventory digest. No Fal call, no ledger command, no storage read or write.
       Waits for each execution (up to 5 min) and records Succeeded/Failed.
  Writes r184-p7-receipt-<utc>.json (+ .sha256).

Run:  pwsh -ExecutionPolicy Bypass -File .\p7_jobs.ps1 -P5bReceipt .\r184-p5b-receipt-20261219T174039Z.json -P6cReceipt .\r184-p6c-receipt-20261219T184558Z.json
#>
param([Parameter(Mandatory = $true)][string]$P5bReceipt, [Parameter(Mandatory = $true)][string]$P6cReceipt)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubId   = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'
$Rt      = 'rg-textvideo-r4-window'
$RgData  = 'rg-video-render-prod-foundation'
$EnvName = 'cae-textvideo-priv'
$Owner   = 'scott@smdlcc.com'
$Registry = 'acrv437adb5497afca.azurecr.io'
$WriterApp = 'ca-vr-prod-ledger-writer'
$Api     = 'ca-textvideo-api-v44-pilot'
$Asm     = 'job-v501-prod-assembly'
$Settle522 = 'job-v501-prod-settlement'
$Vault   = 'kv-vr-prod-41fbffdc'
$Audience = 'api://b84822b9-6591-453f-ab57-3732c37f0af0'
$Account = 'synthetic-r184-rehearsal'
$EnvironmentName = 'prod'
$InventoryDigest = '837e2baf72387cbe7a0305de0d0fa07175fdf5042efd6988b9e2e26c2ef274f5'
$Inventory = '[{"account":"synthetic-r184-rehearsal","audience":"api://b84822b9-6591-453f-ab57-3732c37f0af0","environment":"prod","identity":"8b81bbc9-0802-46e1-a419-7745137a75c2","storageAccount":"stvrprod41fbffdc","synthetic":true,"table":"LvCapS184"}]'
$Shapes  = '{"wan26-720p-10s":{"allowed":{"aspect_ratio":"string","duration":"string","enable_prompt_expansion":"boolean","enable_safety_checker":"boolean","multi_shots":"boolean","prompt":"string","resolution":"string"},"billing":{"aspect_ratio":"16:9","duration":"10","resolution":"720p"},"endpoint":"wan/v2.6/text-to-video","unit":"second","units":10},"wan26-720p-15s":{"allowed":{"aspect_ratio":"string","duration":"string","enable_prompt_expansion":"boolean","enable_safety_checker":"boolean","multi_shots":"boolean","prompt":"string","resolution":"string"},"billing":{"aspect_ratio":"16:9","duration":"15","resolution":"720p"},"endpoint":"wan/v2.6/text-to-video","unit":"second","units":15},"wan26-720p-5s":{"allowed":{"aspect_ratio":"string","duration":"string","enable_prompt_expansion":"boolean","enable_safety_checker":"boolean","multi_shots":"boolean","prompt":"string","resolution":"string"},"billing":{"aspect_ratio":"16:9","duration":"5","resolution":"720p"},"endpoint":"wan/v2.6/text-to-video","unit":"second","units":5}}'
$Ids = [ordered]@{
    collector = @{ name = 'id-vr-prod-ledger-collector'; clientId = '23e30569-63c4-43d0-8bd7-c5541cace6f1' }
    lane      = @{ name = 'id-vr-prod-lane-long';        clientId = 'ce476182-84be-499c-a3a5-2666fd02a3f6' }
    settle    = @{ name = 'id-vr-prod-ledger-settle';    clientId = '950483f7-b61d-411c-96a9-4a57c4a293b2' }
    adopter   = @{ name = 'id-vr-prod-lv-adopter';       clientId = '1dcba9f4-416b-4229-be7b-f3831791233f' }
}
$Versions = @{ billing = '16ab6167a64645f28a0c0d98bb09bcd7'; requests = '3fde559579374871859666a57933a84a'; adopter = 'b3519687e28e410bb34a822332d74350' }
$Policy  = [ordered]@{ V50_LONG_VIDEO_MAX_TOTAL_SECONDS = '120'; V50_LONG_VIDEO_MAX_SHOTS = '12'
                       V50_LONG_VIDEO_MAX_CONCURRENCY = '1'; V50_LONG_VIDEO_MAX_CENTS = '1200' }      # Scott 12-19
$QuoteTableExpected = 'LvLedgerS522'                                                                # rehearsal (Scott 12-19)

$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p7-log-$Stamp.txt"
function Say($m) { $line = "[{0:u}] {1}" -f (Get-Date).ToUniversalTime(), $m; Write-Host $line; Add-Content -LiteralPath $Log -Value $line -Encoding utf8 }
function Stop-Here($m) { Say "STOP: $m"; Say "RESULT: STOPPED - see above. Log: $Log"; exit 2 }
function Az-Json([string[]]$A, [switch]$AllowFail) {
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --output json --only-show-errors 2>$errFile; $code = $LASTEXITCODE
          $err = Get-Content -Raw -Path $errFile -ErrorAction SilentlyContinue }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { if ($AllowFail) { return [pscustomobject]@{ failed = $true; error = "$err" } }
                       throw "az $($A[0..([Math]::Min(3,$A.Count-1))] -join ' ') failed: $err" }
    $t = ($out | Out-String).Trim(); if (-not $t) { return $null }; return ($t | ConvertFrom-Json)
}
function Failed($r) { return ($null -ne $r -and $r.PSObject.Properties.Name -contains 'failed') }
function Receipt($path) {
    if (-not (Test-Path -LiteralPath $path) -or -not (Test-Path -LiteralPath "$path.sha256")) { Stop-Here "missing $path or its .sha256" }
    $want = ((Get-Content -LiteralPath "$path.sha256" -Raw).Trim() -split '\s+')[0]
    $got = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLower()
    if ($want -ne $got) { Stop-Here "$path SHA-256 differs" }
    return [ordered]@{ json = (Get-Content -LiteralPath $path -Raw | ConvertFrom-Json); sha256 = $got }
}
function EnvOf($list, $name) {
    $e = @($list | Where-Object { $_ -and $_.name -eq $name })
    if ($e.Count -ne 1) { return $null }
    $v = $e[0].PSObject.Properties['value']                # a secret reference has no 'value': treat as missing
    if ($null -eq $v) { return $null }; return [string]$v.Value
}
function Save-Json($obj, $file) {
    $p = Join-Path (Get-Location) $file
    $obj | ConvertTo-Json -Depth 14 | Set-Content -LiteralPath $p -Encoding utf8NoBOM
    return [ordered]@{ path = $p; sha256 = (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLower() }
}

try {
# ================================================================== PHASE 1: checks (read-only)
Say "== P7 start: PHASE 1 checks (read-only). Log: $Log =="
$acct = Az-Json @('account', 'show', '--query', '{sub:id,user:user.name}')
if ($acct.sub -ne $SubId) { Stop-Here "wrong subscription $($acct.sub)" }
$me = Az-Json @('ad', 'signed-in-user', 'show', '--query', '{id:id,upn:userPrincipalName}')
if ($me.upn -ne $Owner) { Stop-Here "signed in as $($me.upn), not $Owner" }
Say "signed in as $($me.upn)"

$r5 = Receipt $P5bReceipt
if ($r5.json.step -ne 'P5b' -or $r5.json.result -ne 'PASS') { Stop-Here 'not a P5b PASS receipt' }
$image = [string]$r5.json.images.worker.ref
if ($image -notmatch ('^' + [regex]::Escape("$Registry/v43/1e5950bf27ef/worker") + '@sha256:[0-9a-f]{64}$')) { Stop-Here "unexpected worker image $image" }
$r6 = Receipt $P6cReceipt
if ($r6.json.kind -ne 'r184-p6c-ledger-writer-app' -or $r6.json.result -ne 'PASS' -or $r6.json.inventoryDigest -ne $InventoryDigest) { Stop-Here 'not a P6c PASS receipt for this inventory' }
$writer = Az-Json @('containerapp', 'show', '-g', $Rt, '-n', $WriterApp, '--query',
    '{fqdn:properties.configuration.ingress.fqdn,external:properties.configuration.ingress.external,latest:properties.latestRevisionName}')
$rev = Az-Json @('containerapp', 'revision', 'show', '-g', $Rt, '-n', $WriterApp, '--revision', $writer.latest, '--query',
    '{health:properties.healthState,running:properties.runningState}')
Say "worker image $image"
Say "writer $($writer.fqdn) external=$($writer.external) $($writer.latest) health=$($rev.health) running=$($rev.running)"
if ($writer.external -ne $false -or $rev.health -ne 'Healthy') { Stop-Here 'the writer is not internal and Healthy' }
$WriterUrl = "https://$($writer.fqdn)"

# live 5.2.2 values
$apiEnv = @(Az-Json @('containerapp', 'show', '-g', $Rt, '-n', $Api, '--query', 'properties.template.containers[0].env'))
$storage = EnvOf $apiEnv 'AZURE_STORAGE_ACCOUNT'
$seen = [ordered]@{}
foreach ($jn in @('job-v501-prod-render', $Settle522, $Asm)) {
    $je = @(Az-Json @('containerapp', 'job', 'show', '-g', $Rt, '-n', $jn, '--query', 'properties.template.containers[0].env'))
    $seen[$jn] = [ordered]@{ table = (EnvOf $je 'V52_LONG_VIDEO_LEDGER_TABLE'); container = (EnvOf $je 'V50_LONG_VIDEO_CONTAINER'); storage = (EnvOf $je 'AZURE_STORAGE_ACCOUNT') }
    Say "live $jn : quote table=$($seen[$jn].table) container=$($seen[$jn].container) storage=$($seen[$jn].storage)"
}
$quoteTable = $seen[$Asm].table; $container = $seen[$Asm].container
$policyVals = $Policy
$settleId = Az-Json @('containerapp', 'job', 'show', '-g', $Rt, '-n', $Settle522, '--query', 'identity.userAssignedIdentities.*.clientId | [0]')
Say "live API storage=$storage; 5.2.2 settlement identity clientId=$settleId"
Say "quote policy (Scott 12-19): $(($policyVals.GetEnumerator() | ForEach-Object { "$($_.Key)=$($_.Value)" }) -join ' ')"
if ($quoteTable -ne $QuoteTableExpected -or -not $storage -or -not $container) { Stop-Here "the 5.2.2 quote table is not $QuoteTableExpected, or a value is missing" }
foreach ($v in $seen.Values) { if ($v.table -ne $quoteTable -or $v.container -ne $container -or $v.storage -ne $storage) { Stop-Here 'the three 5.2.2 jobs and the API disagree on table, container or storage' } }
if ($settleId -notmatch '^[0-9a-f-]{36}$' -or $settleId -in @($Ids.Values | ForEach-Object { $_.clientId })) { Stop-Here 'unexpected 5.2.2 settlement identity' }

$stId = Az-Json @('storage', 'account', 'show', '-g', $RgData, '-n', $storage, '--query', 'id')
$tableScope = "$stId/tableServices/default/tables/$quoteTable"
$blobScope = "$stId/blobServices/default/containers/$container"
foreach ($s in @($tableScope, $blobScope)) {
    $x = Az-Json @('resource', 'show', '--ids', $s, '--query', 'id') -AllowFail
    if (Failed $x) { Stop-Here "not found: $s" }
}
Say "quote table and archive container exist"
# Filter in PowerShell: a JMESPath filter with parentheses breaks az.cmd's argument parsing on Windows.
$blobRoles = @(Az-Json @('role', 'definition', 'list', '--custom-role-only', 'true', '--scope', $stId, '--query',
    '[].{name:roleName,id:id,data:permissions[0].dataActions}') | Where-Object { $_ -and $_.name -like '*Blob*' })
$blobRole = $null
foreach ($br in $blobRoles) {
    $data = @($br.data)
    $canRead = $data -contains 'Microsoft.Storage/storageAccounts/blobServices/containers/blobs/read'
    $canWrite = $data -contains 'Microsoft.Storage/storageAccounts/blobServices/containers/blobs/write'
    $canDelete = @($data | Where-Object { ($_ -like '*delete*') -or ($_ -like '*`*') }).Count -gt 0     # any delete or wildcard action
    Say ("custom blob role '{0}': read={1} write={2} delete-or-wildcard={3}" -f $br.name, $canRead, $canWrite, $canDelete)
    if ($canRead -and $canWrite -and -not $canDelete -and -not $blobRole) { $blobRole = $br }
}
if (-not $blobRole) { Stop-Here 'no custom blob role with read + write and no delete' }
Say "adopter blob role: $($blobRole.name)"

$envObj = Az-Json @('containerapp', 'env', 'show', '-g', $Rt, '-n', $EnvName, '--query', '{id:id,location:location}')
$idObjs = [ordered]@{}
foreach ($k in $Ids.Keys) {
    $o = Az-Json @('identity', 'show', '-g', $Rt, '-n', $Ids[$k].name, '--query', '{id:id,clientId:clientId,principalId:principalId}')
    if ($o.clientId -ne $Ids[$k].clientId) { Stop-Here "$($Ids[$k].name) clientId is $($o.clientId)" }
    $idObjs[$k] = $o
}
$adopterPid = $idObjs['adopter'].principalId

# job definitions
$common = @(
    @{ name = 'LEDGER_WRITER_URL'; value = $WriterUrl }
    @{ name = 'LEDGER_WRITER_AUDIENCE'; value = $Audience }
    @{ name = 'LEDGER_ACCOUNT_FP'; value = $Account }
    @{ name = 'LEDGER_ENVIRONMENT'; value = $EnvironmentName }
    @{ name = 'LEDGER_INVENTORY_JSON'; value = $Inventory }
    @{ name = 'LEDGER_INVENTORY_DIGEST'; value = $InventoryDigest }
    @{ name = 'LEDGER_PROTOCOL'; value = '3' }
    @{ name = 'STUDIO_FAL_VAULT_NAME'; value = $Vault }
    @{ name = 'STUDIO_FAL_RENDER_CLIENT_ID'; value = $Ids['lane'].clientId }
    @{ name = 'STUDIO_FAL_SETTLEMENT_CLIENT_ID'; value = $settleId }
    @{ name = 'STUDIO_FAL_COLLECTOR_CLIENT_ID'; value = $Ids['collector'].clientId }
    @{ name = 'STUDIO_FAL_ADOPTER_CLIENT_ID'; value = $Ids['adopter'].clientId }
)
$jobs = [ordered]@{
    collector = [ordered]@{ job = 'job-r184-collector'; id = 'collector'; command = @('python', 'ledger_jobs_main.py', 'collector'); timeout = 225; cpu = 0.5; mem = '1Gi'
        env = @(@{ name = 'LEDGER_COLLECTOR_STORAGE_ACCOUNT'; value = $storage }, @{ name = 'LEDGER_COLLECTOR_STATE_TABLE'; value = 'LvCollectorState' },
                @{ name = 'LEDGER_SHAPES'; value = $Shapes },
                @{ name = 'STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION'; value = $Versions.billing },
                @{ name = 'STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_VERSION'; value = $Versions.requests }) }
    lane = [ordered]@{ job = 'job-r184-lane-long'; id = 'lane'; command = @('python', 'ledger_worker_main.py'); timeout = 540; cpu = 0.5; mem = '1Gi'
        env = @(@{ name = 'LEDGER_LANE'; value = 'long-video' }, @{ name = 'LEDGER_PAYLOAD_STORAGE_ACCOUNT'; value = $storage },
                @{ name = 'LEDGER_PAYLOAD_TABLE'; value = 'LvShotPayloads' },
                @{ name = 'LEDGER_DEPLOYMENT_IMAGE_DIGEST'; value = ($image -split '@')[1] },
                @{ name = 'LEDGER_DEPLOYMENT_REVISION'; value = 'job-r184-lane-long' }) }
    settle = [ordered]@{ job = 'job-r184-settlement'; id = 'settle'; command = @('python', 'ledger_jobs_main.py', 'settlement'); timeout = 300; cpu = 0.5; mem = '1Gi'
        env = @() }
    adopter = [ordered]@{ job = 'job-r184-adopter'; id = 'adopter'; command = @('python', 'ledger_adopter_main.py'); timeout = 1800; cpu = 1.0; mem = '2Gi'
        env = @(@{ name = 'LV_QUOTE_STORAGE_ACCOUNT'; value = $storage }, @{ name = 'LV_QUOTE_TABLE'; value = $quoteTable },
                @{ name = 'LV_ARCHIVE_STORAGE_ACCOUNT'; value = $storage }, @{ name = 'LV_ARCHIVE_CONTAINER'; value = $container },
                @{ name = 'STUDIO_FAL_ADOPTER_SECRET_VERSION'; value = $Versions.adopter }) }
}
foreach ($p in $Policy.Keys) { $jobs['adopter'].env += @{ name = $p; value = [string]$Policy[$p] } }

$defs = [ordered]@{}
foreach ($k in $jobs.Keys) {
    $j = $jobs[$k]; $io = $idObjs[$j.id]
    $envList = @(@{ name = 'AZURE_CLIENT_ID'; value = $io.clientId }) + $common + @($j.env)
    $def = [ordered]@{
        location = $envObj.location
        identity = @{ type = 'UserAssigned'; userAssignedIdentities = @{ ($io.id) = @{} } }
        properties = [ordered]@{
            environmentId = $envObj.id
            configuration = [ordered]@{
                triggerType = 'Manual'; replicaTimeout = $j.timeout; replicaRetryLimit = 0
                manualTriggerConfig = [ordered]@{ parallelism = 1; replicaCompletionCount = 1 }
                registries = @(@{ server = $Registry; identity = $io.id })
            }
            template = [ordered]@{ containers = @([ordered]@{ name = 'r184'; image = $image; command = $j.command
                                                             resources = [ordered]@{ cpu = $j.cpu; memory = $j.mem }; env = $envList }) }
        }
    }
    $saved = Save-Json $def "r184-p7-job-$($j.job)-$Stamp.json"
    $exists = Az-Json @('containerapp', 'job', 'show', '-g', $Rt, '-n', $j.job, '--query', 'id') -AllowFail
    if (-not (Failed $exists)) { Stop-Here "$($j.job) already exists" }
    $defs[$k] = [ordered]@{ job = $j.job; file = $saved.path; sha256 = $saved.sha256; envList = $envList; identity = $io; command = $j.command }
    Say ("job {0,-20} identity {1,-28} cmd '{2}' timeout {3}s  def sha256 {4}" -f $j.job, $Ids[$j.id].name, ($j.command -join ' '), $j.timeout, $saved.sha256)
}
$names = @($defs.Values | ForEach-Object { $_.envList } | ForEach-Object { $_.name })
if (@($names | Where-Object { $_ -eq 'STUDIO_FAL_RENDER_SECRET_VERSION' }).Count -ne 0) { Stop-Here 'a job would get a render-key version' }
Say 'no job has a render-key version setting; all four are Manual, retry 0'
Say "PLAN P7a: adopter -> 'Storage Table Data Reader' on $quoteTable; '$($blobRole.name)' on container $container"
Say 'PHASE 1 PASS. Nothing has been changed.'
Say 'Send Claude the word "ready". After Claude confirms, type APPLY here to run P7a, P7b, P7c. Anything else stops.'
$answer = Read-Host 'Type APPLY to continue'
Add-Content -LiteralPath $Log -Value "operator answered: $answer" -Encoding utf8
if ($answer -cne 'APPLY') { Say 'RESULT: STOPPED BY OPERATOR - nothing was changed.'; exit 0 }

# ================================================================== PHASE 2: apply
Say '== PHASE 2 apply =='
$receipt = [ordered]@{ step = 'P7'; utc = $Stamp; worker = $image; writerUrl = $WriterUrl; inventoryDigest = $InventoryDigest
                       p5bReceiptSha256 = $r5.sha256; p6cReceiptSha256 = $r6.sha256; quoteTable = $quoteTable; archiveContainer = $container
                       storage = $storage; policy = $policyVals; settlement522ClientId = $settleId }

# ---- P7a
$grants = [ordered]@{}
foreach ($g in @(@{ role = 'Storage Table Data Reader'; scope = $tableScope }, @{ role = $blobRole.name; scope = $blobScope })) {
    $have = @(Az-Json @('role', 'assignment', 'list', '--scope', $g.scope, '--assignee', $adopterPid, '--role', $g.role, '--query', '[].name'))
    if ($have.Count -ge 1 -and $have[0]) { $grants[$g.role] = $have[0]; Say "P7a exists: $($g.role)"; continue }
    $n = Az-Json @('role', 'assignment', 'create', '--assignee-object-id', $adopterPid, '--assignee-principal-type', 'ServicePrincipal',
                   '--role', $g.role, '--scope', $g.scope, '--query', 'name')
    $grants[$g.role] = $n
    Say "P7a granted adopter '$($g.role)' on $(($g.scope -split '/')[-1]) ($n)"
}
$receipt.p7a = [ordered]@{ adopterPrincipal = $adopterPid; tableScope = $tableScope; blobScope = $blobScope; assignments = $grants }

# ---- P7b
$created = [ordered]@{}
foreach ($k in $defs.Keys) {
    $d = $defs[$k]
    Az-Json @('containerapp', 'job', 'create', '-g', $Rt, '-n', $d.job, '--yaml', $d.file, '--query', 'id') | Out-Null
    $rb = Az-Json @('containerapp', 'job', 'show', '-g', $Rt, '-n', $d.job, '--query',
        '{trigger:properties.configuration.triggerType,retry:properties.configuration.replicaRetryLimit,timeout:properties.configuration.replicaTimeout,image:properties.template.containers[0].image,provisioning:properties.provisioningState}')
    $ok = ($rb.trigger -eq 'Manual' -and $rb.retry -eq 0 -and $rb.image -eq $image)
    Say ("P7b created {0,-20} trigger={1} retry={2} timeout={3} provisioning={4} ok={5}" -f $d.job, $rb.trigger, $rb.retry, $rb.timeout, $rb.provisioning, $ok)
    $created[$d.job] = [ordered]@{ definitionSha256 = $d.sha256; readback = $rb; ok = $ok }
    if (-not $ok) { $receipt.p7b = $created; throw "read-back differs for $($d.job)" }
}
$receipt.p7b = $created

# ---- P7c: check-only executions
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
    out["settings"] = "ok"
    tok = managed_identity_credential(s.client_id, os.environ).get_token(s.audience + "/.default").token
    claims = json.loads(base64.urlsafe_b64decode(tok.split(".")[1] + "=="))
    out["roles"], out["oid"] = claims.get("roles"), claims.get("oid")
    connect(os.environ)
    out["writer"] = "protocol and inventory ok"
    out["pass"] = True
except Exception as exc:
    out["pass"], out["error"] = False, type(exc).__name__ + ": " + str(exc)[:200]
print("R184CHECK " + json.dumps(out, sort_keys=True))
sys.exit(0 if out["pass"] else 1)
'@
$checks = [ordered]@{}
$allOk = $true
foreach ($k in $defs.Keys) {
    $d = $defs[$k]
    $jobId = Az-Json @('containerapp', 'job', 'show', '-g', $Rt, '-n', $d.job, '--query', 'id')
    $body = @{ containers = @([ordered]@{ name = 'r184'; image = $image; command = @('python', '-c', $check, $k)
                                          resources = [ordered]@{ cpu = 0.5; memory = '1Gi' }; env = $d.envList }) }
    $bf = [System.IO.Path]::GetTempFileName()
    try { $body | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $bf -Encoding utf8NoBOM
          $ex = Az-Json @('rest', '--method', 'post', '--url', "https://management.azure.com$jobId/start?api-version=2024-03-01", '--body', "@$bf") }
    finally { Remove-Item $bf -ErrorAction SilentlyContinue }
    $exName = [string]$ex.name
    Say "P7c started check-only execution of $($d.job): $exName"
    $status = $null
    for ($n = 1; $n -le 30; $n++) {
        Start-Sleep -Seconds 10
        $status = Az-Json @('containerapp', 'job', 'execution', 'show', '-g', $Rt, '-n', $d.job, '--job-execution-name', $exName, '--query', 'properties.status') -AllowFail
        if (Failed $status) { $status = $null; continue }
        if ($status -in @('Succeeded', 'Failed', 'Stopped', 'Degraded')) { break }
    }
    $logs = Az-Json @('containerapp', 'job', 'logs', 'show', '-g', $Rt, '-n', $d.job, '--execution', $exName, '--container', 'r184', '--tail', '20', '--format', 'text') -AllowFail
    $logText = if (Failed $logs) { "(logs not available from the CLI yet: $(([string]$logs.error).Trim().Split("`n")[0]))" } else { ($logs | Out-String).Trim() }
    $line = @($logText -split "`n" | Where-Object { $_ -match 'R184CHECK' }) | Select-Object -Last 1
    Say "P7c $($d.job): status=$status"
    if ($line) { Say "    $($line.Trim())" } else { Say "    $logText" }
    $okc = ($status -eq 'Succeeded')
    if (-not $okc) { $allOk = $false }
    $checks[$d.job] = [ordered]@{ execution = $exName; status = $status; checkLine = $(if ($line) { $line.Trim() }); ok = $okc }
}
$receipt.p7c = $checks
$receipt.result = $(if ($allOk) { 'PASS' } else { 'CHECK' })
$receipt.rollback = @('az containerapp job delete -g rg-textvideo-r4-window -n <job> --yes (each of the four)',
                      'az role assignment delete --ids <each P7a assignment>')
$saved = Save-Json $receipt "r184-p7-receipt-$Stamp.json"
"$($saved.sha256)  $(Split-Path $saved.path -Leaf)" | Set-Content -LiteralPath "$($saved.path).sha256" -Encoding ascii
Say "receipt $(Split-Path $saved.path -Leaf) sha256=$($saved.sha256)"
if ($allOk) { Say 'RESULT: PASS - adopter access granted, four R184 jobs created (manual only), each check-only run Succeeded.'; exit 0 }
Say 'RESULT: CHECK - jobs created, but a check-only run did not succeed. Tell Claude; the log has the details.'
exit 1
} catch {
    Say "ERROR: $($_.Exception.Message)"
    Say "RESULT: STOPPED at an error. Log: $Log"
    exit 2
}
