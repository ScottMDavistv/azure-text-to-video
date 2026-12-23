<#
R184 P11l - WRITER ONLY: rebuild the ledger writer from f1087d9 and roll it out (R184.ATT-WINDOW, Scott 12-23 "Code fix").
Activation and Resume now accept the collector generation the key-policy attestation names for up to 10 minutes (at most
15 generations behind), as long as every later generation has complete reconciled evidence (first activation: the same balance),
the latest generation is a finished run of the current collector claim and fresh (<= 2 min), and no request or bill
reported since the baseline is unbound (ChatGPT APPROVED f1087d9 after 3 rounds). Before, the attested generation had to be
the latest one, which left the owner ~30-60 s to Preview and Confirm. Only fal_capacity_ledger.py differs from the running
writer's source (761c698). Settings, identity, ingress, other apps: unchanged. Same steps and guards as the approved P11g.
No pause (lighter flow); -CheckOnly runs phase 1 alone.
Run:  pwsh -ExecutionPolicy Bypass -File .\p11l_writer_attest_window.ps1   [-CheckOnly]
#>
param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rt = 'rg-textvideo-r4-window'
$Stg = 'acrtextvideo1794671698'; $StgReg = "$Stg.azurecr.io"
$StgId = "/subscriptions/$SubId/resourceGroups/rg-textvideo-dev/providers/Microsoft.ContainerRegistry/registries/$Stg"
$Prod = 'acrv437adb5497afca'; $ProdReg = "$Prod.azurecr.io"
$Commit = 'f1087d997216321fa0b1a97d4b186f2ac43ff053'; $Tag = 'r184-f1087d9'; $Repo = 'v43/1e5950bf27ef/ledger-writer'
$WheelSha = '85907a07f5af16dd47d358b2752999180ab855f88df56bf13221e90252dec1d4'
$TarName = 'r184-p11l-context-f1087d9.tar'; $TarSha = '79efda3e47cc52258df3a5014e2a24ff30978e2ec351107854b5f02e865552e6'
$SmokeName = 'p11l_image_smoke_f1087d9.py'; $SmokeSha = 'e7b021b2b7b7bd1093d917e02977551e947c9785b75a7c0b1a170ae69778b91b'
$WriterApp = 'ca-vr-prod-ledger-writer'
$WriterUrl = 'https://ca-vr-prod-ledger-writer.internal.livelystone-efc4330f.eastus.azurecontainerapps.io'
$WriterNowImage = "$ProdReg/v43/1e5950bf27ef/ledger-writer@sha256:2cb965fc986f3bf83b2280cdb620ca7ea26ec81592ebf83460d6fa874345e77d"
$WriterNowRev = "$WriterApp--r184-761c698"; $NewSuffix = 'r184-f1087d9'; $NewRev = "$WriterApp--$NewSuffix"
$NewAccount = 'fal-e4485d481c5bbf538b79d0fa'
$NewDigest = 'ad570deb0db39180ca647172766cb52106989b48b8e1373e32c4e07ed676e408'
$NewInventory = '[{"account":"fal-e4485d481c5bbf538b79d0fa","audience":"api://b84822b9-6591-453f-ab57-3732c37f0af0","environment":"prod","identity":"8b81bbc9-0802-46e1-a419-7745137a75c2","storageAccount":"stvrprod41fbffdc","synthetic":false,"table":"LvCapF184"}]'
$CheckJob = 'job-r184-collector'
# review H (P11l): the check-only run uses the exact approved collector workload (P11k8 / P11k9 state)
$CollectorImage = "$ProdReg/v43/1e5950bf27ef/worker@sha256:179aa1440e9b22e8bcb184ee32464f1ec5f4065c772be09103ea87dfeb27b540"
$CollectorClient = '23e30569-63c4-43d0-8bd7-c5541cace6f1'
$CollectorIdentity = "/subscriptions/$SubId/resourcegroups/$Rt/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-vr-prod-ledger-collector"
$CollectorPins = [ordered]@{ AZURE_CLIENT_ID = $CollectorClient; LEDGER_ACCOUNT_FP = $NewAccount; LEDGER_INVENTORY_DIGEST = $NewDigest
    LEDGER_WRITER_URL = $WriterUrl; LEDGER_WRITER_AUDIENCE = 'api://b84822b9-6591-453f-ab57-3732c37f0af0'; LEDGER_ENVIRONMENT = 'prod' }
$ArmApi = '2024-03-01'
$SingleTypes = @('application/vnd.oci.image.manifest.v1+json', 'application/vnd.docker.distribution.manifest.v2+json')
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p11l-log-$Stamp.txt"
$receipt = [ordered]@{ step = 'p11l-writer-attest-window'; utc = $Stamp; commit = $Commit; rollback = @() }
$Phase2 = $false
function Say($m) { $line = "[{0:u}] {1}" -f (Get-Date).ToUniversalTime(), $m; Write-Host $line; Add-Content -LiteralPath $Log -Value $line -Encoding utf8 }
function Save-Receipt($result) {
    $receipt.result = $result
    $rp = Join-Path (Get-Location) "r184-p11l-receipt-$Stamp.json"
    $receipt | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath $rp -Encoding utf8NoBOM
    $rs = (Get-FileHash -LiteralPath $rp -Algorithm SHA256).Hash.ToLower()
    "$rs  $(Split-Path $rp -Leaf)" | Set-Content -LiteralPath "$rp.sha256" -Encoding ascii
    return $rs
}
function Stop-Here($m) { Say "STOP: $m"; try { docker logout $StgReg 2>$null | Out-Null } catch {}
    if ($Phase2) { try { $null = Save-Receipt "STOPPED: $m" } catch {} }; Say "RESULT: STOPPED. Tell Claude 'done'."; exit 2 }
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
$AppPath = "/subscriptions/$SubId/resourceGroups/$Rt/providers/Microsoft.App/containerApps/$WriterApp"
$JobPath = "/subscriptions/$SubId/resourceGroups/$Rt/providers/Microsoft.App/jobs/$CheckJob"
function CollectorProblem($j) {
    $c = @($j.properties.template.containers)
    if ($c.Count -ne 1 -or $c[0].image -cne $CollectorImage) { return 'container or image' }
    $cfg = $j.properties.configuration
    $cron = $(if ($cfg.PSObject.Properties['scheduleTriggerConfig'] -and $cfg.scheduleTriggerConfig) { [string]$cfg.scheduleTriggerConfig.cronExpression } else { '' })
    if ($cfg.triggerType -cne 'Schedule' -or $cron -cne '* * * * *') { return 'schedule' }
    if ([string]$j.identity.type -cne 'UserAssigned') { return 'identity type' }
    $ids = @($j.identity.userAssignedIdentities.PSObject.Properties.Name)
    if ($ids.Count -ne 1 -or $ids[0].ToLowerInvariant() -ne $CollectorIdentity.ToLowerInvariant() -or [string]$j.identity.userAssignedIdentities.($ids[0]).clientId -ne $CollectorClient) { return 'identity' }
    $m = EnvMap $c[0].env
    if (@($c[0].env | Where-Object { $_ }).Count -ne $m.Count) { return 'duplicate settings' }
    foreach ($n in $CollectorPins.Keys) { if ((EnvVal $m $n) -cne $CollectorPins[$n]) { return "setting $n" } }
    return $null
}

$check = @'
import base64, json, os, sys
out = {"job": "collector", "execution": os.environ.get("CONTAINER_APP_JOB_EXECUTION_NAME", ""), "clientId": os.environ.get("AZURE_CLIENT_ID", "")}
try:
    from ledger_identity import LedgerSettings, connect, managed_identity_credential, require_managed_identity_backend
    require_managed_identity_backend(os.environ)
    s = LedgerSettings(os.environ)
    out["account"] = os.environ["LEDGER_ACCOUNT_FP"]; out["inventoryDigest"] = os.environ["LEDGER_INVENTORY_DIGEST"]
    tok = managed_identity_credential(s.client_id, os.environ).get_token(s.audience + "/.default").token
    out["roles"] = json.loads(base64.urlsafe_b64decode(tok.split(".")[1] + "==")).get("roles")
    connect(os.environ)
    out["writer"] = "protocol and inventory ok"
    out["pass"] = True
except Exception as exc:
    out["pass"], out["error"] = False, type(exc).__name__[:40]
print("R184P11LCHECK " + json.dumps(out, sort_keys=True))
sys.exit(0 if out["pass"] else 1)
'@

try {
Say "== P11l PHASE 1 (read-only). Log: $Log =="
if ((az account show --subscription $SubId --query id -o tsv) -ne $SubId) { Stop-Here 'cannot read the Video Render subscription' }
$eng = docker version --format '{{.Server.Os}}/{{.Server.Arch}}' 2>$null
if ($LASTEXITCODE -ne 0 -or $eng -ne 'linux/amd64') { Stop-Here "Docker Desktop is not running a linux/amd64 engine ($eng)" }
foreach ($f in @(@($TarName, $TarSha), @($SmokeName, $SmokeSha))) {
    $p = Join-Path $PSScriptRoot $f[0]
    if (-not (Test-Path -LiteralPath $p)) { Stop-Here "missing $p" }
    $h = (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLower()
    Say "sha256 $($f[0]) = $h"
    if ($h -ne $f[1]) { Stop-Here "SHA-256 differs for $($f[0])" }
}
$null = az acr repository show -n $Stg --image "${Repo}:$Tag" --subscription $SubId --only-show-errors -o none 2>$null
if ($LASTEXITCODE -eq 0) { Stop-Here "staging already has ${Repo}:$Tag" }
$s0 = RegState
Say "Production registry: public=$($s0.public) bypass=$($s0.bypass) admin=$($s0.admin) anonymous=$($s0.anonymous)"
if (-not (IsPrivate $s0)) { Stop-Here 'Production registry is not private' }
$writer = Rest 'get' $AppPath $null
$snap0 = Snap @($writer.properties.template, $writer.properties.configuration)
$env0 = Copy-Deep $writer.properties.template.containers[0].env
$wc = @($writer.properties.template.containers)
$we = EnvMap $wc[0].env
$ing = $writer.properties.configuration.ingress
$ok = ($writer.properties.configuration.activeRevisionsMode -eq 'Single' -and $wc.Count -eq 1 -and $wc[0].image -eq $WriterNowImage `
       -and $writer.properties.latestRevisionName -eq $WriterNowRev -and (EnvVal $we 'LEDGER_ACCOUNT_FP') -ceq $NewAccount `
       -and (EnvVal $we 'LEDGER_INVENTORY') -ceq $NewInventory -and -not $we.Contains('LEDGER_INIT_ACCOUNT') `
       -and "https://$($ing.fqdn)" -ceq $WriterUrl -and $ing.external -eq $false)
Say "writer $($writer.properties.latestRevisionName): image $($wc[0].image); real ledger, no init flag, internal ingress = $ok"
if (-not $ok) { Stop-Here 'the writer is not in the expected P11g state' }
$job = Rest 'get' $JobPath $null
$jc = $job.properties.template.containers[0]
if ($job.properties.configuration.triggerType -ne 'Schedule') { Stop-Here 'unexpected collector trigger type' }
$cbad = CollectorProblem $job
if ($cbad) { Stop-Here "the collector job is not the approved workload ($cbad)" }
$snapJob = Snap @($job.properties.template, $job.identity)
$snapWriterId = Snap $writer.identity
$receipt.writerBefore = [ordered]@{ image = $wc[0].image; revision = $writer.properties.latestRevisionName }
if ($CheckOnly) { Say 'PHASE 1 PASS (check only). Nothing changed.'; exit 0 }
Say 'PHASE 1 PASS. Continuing (no pause, Scott 12-22).'
$Phase2 = $true

# build
$ctx = Join-Path $PSScriptRoot 'build-p11l-f1087d9'
if (Test-Path -LiteralPath $ctx) { Stop-Here "$ctx already exists; move it away first" }
New-Item -ItemType Directory -Path $ctx | Out-Null
tar -xf (Join-Path $PSScriptRoot $TarName) -C $ctx
if ($LASTEXITCODE -ne 0) { Stop-Here 'could not extract the context' }
$bad = 0; $n = 0
foreach ($line in Get-Content -LiteralPath (Join-Path $ctx 'MANIFEST.sha256')) {
    $hh, $f = $line -split '\s+', 2
    $f = $f.TrimStart('*'); if ($f.StartsWith('./')) { $f = $f.Substring(2) }
    $n++
    if ((Get-FileHash -LiteralPath (Join-Path $ctx $f) -Algorithm SHA256).Hash.ToLower() -ne $hh) { $bad++; Say "  manifest mismatch: $f" }
}
$src = (Get-Content -LiteralPath (Join-Path $ctx 'SOURCE_COMMIT') -Raw).Trim()
$wh = (Get-FileHash -LiteralPath (Join-Path $ctx 'v501_wheelhouse.tar') -Algorithm SHA256).Hash.ToLower()
Say "manifest files=$n mismatches=$bad source=$src wheelhouse=$wh"
if ($bad -ne 0 -or $n -eq 0 -or $src -ne $Commit -or $wh -ne $WheelSha) { Stop-Here 'context contents differ' }
$local = 'r184-writer:local-f1087d9'
docker build --platform linux/amd64 --pull --provenance=false --sbom=false --build-arg "V501_WHEELHOUSE_SHA256=$WheelSha" `
    -f (Join-Path $ctx 'Dockerfile.writer') -t $local $ctx
if ($LASTEXITCODE -ne 0) { Stop-Here 'docker build failed (nothing pushed)' }
$imgId = (docker image inspect $local --format '{{.Id}}')
$smokeOut = Get-Content -LiteralPath (Join-Path $PSScriptRoot $SmokeName) -Raw | docker run -i --rm --platform linux/amd64 --network none `
    -e LEDGER_WRITER_AUTOSTART=0 --entrypoint python $local - writer
$code = $LASTEXITCODE
Say "local $local = $imgId; smoke: $(($smokeOut | Out-String).Trim())"
if ($code -ne 0) { Stop-Here 'smoke failed (nothing pushed)' }
az acr login -n $Stg --subscription $SubId --only-show-errors
if ($LASTEXITCODE -ne 0) { Stop-Here 'staging sign-in failed (nothing pushed)' }
$ref = "${StgReg}/${Repo}:$Tag"
if (Remote $ref) { Stop-Here "$ref appeared since the check" }
docker image tag $local $ref
docker image push $ref
if ($LASTEXITCODE -ne 0) { Stop-Here "push failed: $ref" }
$r = Remote $ref
docker logout $StgReg | Out-Null
Say "staging $ref -> $($r.digest) ($($r.media))"
if (-not $r -or $r.digest -ne $imgId -or $SingleTypes -notcontains $r.media) { Stop-Here 'staging digest is not the tested single image manifest' }
$receipt.build = [ordered]@{ localImageId = $imgId; stagingDigest = $r.digest; smoke = ($smokeOut | Out-String).Trim() }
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

# roll out (image only)
$cur = Rest 'get' $AppPath $null
$same = ((Snap @($cur.properties.template, $cur.properties.configuration)) -ceq $snap0 -and (Snap $cur.identity) -ceq $snapWriterId)   # review H: identity too
Say "re-read before mutation: writer unchanged since phase 1 = $same"
if (-not $same) { Stop-Here 'the writer changed since phase 1; not updating it' }
$rb = "writer: PATCH image back to $WriterNowImage (settings unchanged)"
$receipt.rollback += $rb
$null = Save-Receipt 'IN_PROGRESS'
Say "ROLLBACK: $rb"
$tpl = Copy-Deep $writer.properties.template
$tpl.containers[0].image = $NewImage
if ($tpl.PSObject.Properties['revisionSuffix']) { $tpl.revisionSuffix = $NewSuffix } else { $tpl | Add-Member -NotePropertyName revisionSuffix -NotePropertyValue $NewSuffix }
$null = Rest 'patch' $AppPath @{ properties = @{ template = $tpl } }
$st = $null
for ($i = 1; $i -le 36; $i++) {
    Start-Sleep -Seconds 10
    $st = Az-Json @('containerapp', 'revision', 'show', '-g', $Rt, '-n', $WriterApp, '--revision', $NewRev, '--query',
        '{health:properties.healthState,provisioning:properties.provisioningState}') -AllowFail
    if (Failed $st) { $st = $null; continue }
    if (($st.health -eq 'Healthy' -and $st.provisioning -eq 'Provisioned') -or $st.provisioning -eq 'Failed') { break }
}
$after = Rest 'get' $AppPath $null
$tplA = Copy-Deep $after.properties.template; $tplB = Copy-Deep $writer.properties.template
$tplA.containers[0].image = 'x'; $tplB.containers[0].image = 'x'
foreach ($t in @($tplA, $tplB)) { if ($t.PSObject.Properties['revisionSuffix']) { $t.revisionSuffix = 'x' } }
$onlyImage = ((Snap $tplA) -ceq (Snap $tplB)) -and ((Snap $after.properties.configuration) -ceq (Snap $writer.properties.configuration)) `
             -and ((Snap $after.identity) -ceq $snapWriterId)          # review H: writer identity unchanged too
$hs = $(if ($st) { $st.health } else { 'unknown' })
Say "writer $NewRev health=$hs; image ok=$($after.properties.template.containers[0].image -eq $NewImage); only the image changed=$onlyImage; latest=$($after.properties.latestRevisionName)"
if (-not $st -or $st.health -ne 'Healthy' -or $after.properties.template.containers[0].image -ne $NewImage -or -not $onlyImage -or $after.properties.latestRevisionName -ne $NewRev) {
    Stop-Here "writer read-back differs. Roll back: $rb" }
$receipt.writer = [ordered]@{ revision = $NewRev; image = $NewImage; health = $st.health }
$null = Save-Receipt 'IN_PROGRESS'

# check-only run through the new writer (exact approved collector workload, re-read right before)
$job2 = Rest 'get' $JobPath $null
if ((CollectorProblem $job2) -or (Snap @($job2.properties.template, $job2.identity)) -cne $snapJob) { Stop-Here "the collector job changed; the new writer is live but unchecked. Roll back if unsure: $rb" }
$envList = @($jc.env | Where-Object { $_ } | ForEach-Object { $e = [ordered]@{ name = $_.name }
             foreach ($p in @('value', 'secretRef')) { if ($_.PSObject.Properties[$p]) { $e[$p] = $_.PSObject.Properties[$p].Value } }; $e })
$body = @{ containers = @([ordered]@{ name = $jc.name; image = $jc.image; command = @('python', '-c', $check)
                                      resources = [ordered]@{ cpu = 0.5; memory = '1Gi' }; env = $envList }) }
$bf = [System.IO.Path]::GetTempFileName()
try { $body | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $bf -Encoding utf8NoBOM
      $ex = Az-Json @('rest', '--method', 'post', '--url', "https://management.azure.com$JobPath/start?api-version=$ArmApi", '--body', "@$bf") }
finally { Remove-Item $bf -ErrorAction SilentlyContinue }
$exName = [string]$ex.name; $status = $null
for ($i = 1; $i -le 30; $i++) {
    Start-Sleep -Seconds 10
    $sx = Az-Json @('containerapp', 'job', 'execution', 'show', '-g', $Rt, '-n', $CheckJob, '--job-execution-name', $exName, '--query', 'properties.status') -AllowFail
    if (-not (Failed $sx)) { $status = [string]$sx; if ($status -in @('Succeeded', 'Failed', 'Stopped', 'Degraded')) { break } }
}
$line = $null
for ($i = 1; $i -le 4 -and -not $line; $i++) {
    $lt = (& az containerapp job logs show -g $Rt -n $CheckJob --subscription $SubId --execution $exName --container $jc.name --tail 40 --format text --only-show-errors 2>$null | Out-String)
    $line = @($lt -split "`n" | Where-Object { $_ -match 'R184P11LCHECK' }) | Select-Object -Last 1
    if (-not $line) { Start-Sleep -Seconds 15 }
}
Say "check $exName status=$status"
if ($line) { Say "    $($line.Trim())" }
$pc = $null; if ($line) { try { $pc = ($line.Trim() -replace '^.*?R184P11LCHECK\s+', '') | ConvertFrom-Json } catch { $pc = $null } }
# review H: a typed, execution-bound result with the expected identity, role, account, inventory and writer handshake
$ok = ($status -eq 'Succeeded' -and $pc -and $pc.PSObject.Properties['pass'] -and $pc.pass -is [bool] -and $pc.pass -eq $true `
       -and $pc.PSObject.Properties['job'] -and $pc.job -ceq 'collector' `
       -and $pc.PSObject.Properties['execution'] -and ([string]$pc.execution -ceq $exName -or [string]$pc.execution -eq '') `
       -and $pc.PSObject.Properties['clientId'] -and $pc.clientId -ceq $CollectorClient `
       -and $pc.PSObject.Properties['account'] -and $pc.account -ceq $NewAccount `
       -and $pc.PSObject.Properties['inventoryDigest'] -and $pc.inventoryDigest -ceq $NewDigest `
       -and $pc.PSObject.Properties['roles'] -and $pc.roles -is [System.Array] -and $pc.roles.Count -eq 1 -and $pc.roles[0] -ceq 'Ledger.Collect' `
       -and $pc.PSObject.Properties['writer'] -and $pc.writer -ceq 'protocol and inventory ok')
$receipt.check = [ordered]@{ execution = $exName; status = $status; line = $(if ($line) { $line.Trim() }); ok = $ok }
$rs = Save-Receipt $(if ($ok) { 'PASS' } else { 'CHECK' })
Say "receipt r184-p11l-receipt-$Stamp.json sha256=$rs"
Say "RESULT: $(if ($ok) { 'PASS' } else { 'CHECK' }). Tell Claude 'done'."
} catch { Say "ERROR: $($_.Exception.Message)"; if ($Phase2) { try { $null = Save-Receipt "ERROR: $($_.Exception.Message)" } catch {} }; Say "RESULT: STOPPED at an error. Tell Claude 'done'."; exit 2 }
