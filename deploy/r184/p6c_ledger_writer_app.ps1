<#
R184 deployment P6c - the ledger writer Container App, on the SYNTHETIC rehearsal ledger first.
Draft 2026-12-19 (Scott chose "Synthetic S table first").

Creates ca-vr-prod-ledger-writer in cae-textvideo-priv:
  - image: the P5b Production reference (by digest) of v43/1e5950bf27ef/ledger-writer;
  - identity: id-vr-prod-ledger-writer only (also used to pull the image and read the tag secret);
  - ingress: INTERNAL only (reachable only inside the environment), port 8080, HTTPS-only;
  - one replica (min 1, max 1), 0.5 vCPU / 1 GiB; readiness and liveness probes on /healthz;
  - settings: the pinned writer configuration below. No Fal key, no Fal access of any kind.
    LEDGER_INVENTORY has ONE entry: account synthetic-r184-rehearsal, environment prod,
    table LvCapS184 (inventory digest 837e2baf72387cbe7a0305de0d0fa07175fdf5042efd6988b9e2e26c2ef274f5).
    LEDGER_OWNER_OIDS = the signed-in user's object id (must be scott@smdlcc.com).
    LEDGER_TAG_SECRET = Key Vault reference to the pinned ledger-tag-secret version from P6b.
Nothing else changes: no API, Studio, job, table, grant or Fal change.

DEFAULT IS A DRY RUN (read-only): checks both receipts, the environment, the identity, the registry
grant from P6a, that the app does not exist yet, and writes the exact app definition it would use to
r184-p6c-app-<utc>.json so you can see it.
With -Apply: creates the app from that definition, waits up to 6 minutes for the revision to be
Running and Healthy, reads it back and writes a receipt. If it does not come up healthy the app is
left in place (it can serve nothing: no caller has a token path to it yet) and the result is CHECK.

Run:  pwsh -ExecutionPolicy Bypass -File .\p6c_ledger_writer_app.ps1 -P5bReceipt .\r184-p5b-receipt-<utc>.json -P6bReceipt .\r184-p6b-receipt-<utc>.json
      ... -Apply
#>
param([Parameter(Mandatory = $true)][string]$P5bReceipt, [Parameter(Mandatory = $true)][string]$P6bReceipt, [switch]$Apply)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubId   = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'
$Tenant  = '773e9051-c546-4b75-9432-90f4f8242660'
$Rt      = 'rg-textvideo-r4-window'
$EnvName = 'cae-textvideo-priv'
$App     = 'ca-vr-prod-ledger-writer'
$Writer  = 'id-vr-prod-ledger-writer'
$WriterClientId = '8b81bbc9-0802-46e1-a419-7745137a75c2'
$Registry = 'acrv437adb5497afca.azurecr.io'
$Repo    = 'v43/1e5950bf27ef/ledger-writer'
$Owner   = 'scott@smdlcc.com'
$Audience = 'api://b84822b9-6591-453f-ab57-3732c37f0af0'
$Studio  = '6d5e9e96-8be6-445c-9176-3b67d020612c'
$Account = 'synthetic-r184-rehearsal'
$EnvironmentName = 'prod'
$InventoryDigest = '837e2baf72387cbe7a0305de0d0fa07175fdf5042efd6988b9e2e26c2ef274f5'
$Inventory = '[{"account":"synthetic-r184-rehearsal","audience":"api://b84822b9-6591-453f-ab57-3732c37f0af0","environment":"prod","identity":"8b81bbc9-0802-46e1-a419-7745137a75c2","storageAccount":"stvrprod41fbffdc","synthetic":true,"table":"LvCapS184"}]'
$Roles   = '{"Ledger.AdoptLong":["56fae55f-8e0e-42bd-82d3-115f1da698a5"],"Ledger.Api":["7d8095ae-422d-4a7e-817b-23be11f340ad"],"Ledger.Collect":["08b45755-2534-468f-a069-817841dc0dcf"],"Ledger.DispatchLong":["717995b0-f9bb-4c62-a8c2-1f4648122303"],"Ledger.Settle":["68074071-ffc0-477a-9d7b-20bd95b39151"]}'
$Shapes  = '{"wan26-720p-10s":{"allowed":{"aspect_ratio":"string","duration":"string","enable_prompt_expansion":"boolean","enable_safety_checker":"boolean","multi_shots":"boolean","prompt":"string","resolution":"string"},"billing":{"aspect_ratio":"16:9","duration":"10","resolution":"720p"},"endpoint":"wan/v2.6/text-to-video","unit":"second","units":10},"wan26-720p-15s":{"allowed":{"aspect_ratio":"string","duration":"string","enable_prompt_expansion":"boolean","enable_safety_checker":"boolean","multi_shots":"boolean","prompt":"string","resolution":"string"},"billing":{"aspect_ratio":"16:9","duration":"15","resolution":"720p"},"endpoint":"wan/v2.6/text-to-video","unit":"second","units":15},"wan26-720p-5s":{"allowed":{"aspect_ratio":"string","duration":"string","enable_prompt_expansion":"boolean","enable_safety_checker":"boolean","multi_shots":"boolean","prompt":"string","resolution":"string"},"billing":{"aspect_ratio":"16:9","duration":"5","resolution":"720p"},"endpoint":"wan/v2.6/text-to-video","unit":"second","units":5}}'

function Az-Json([string[]]$A, [switch]$AllowFail) {
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --output json --only-show-errors 2>$errFile; $code = $LASTEXITCODE
          $err = Get-Content -Raw -Path $errFile -ErrorAction SilentlyContinue }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { if ($AllowFail) { return [pscustomobject]@{ failed = $true; error = $err } }
                       throw "az $($A[0..([Math]::Min(3,$A.Count-1))] -join ' ') failed: $err" }
    $t = ($out | Out-String).Trim(); if (-not $t) { return $null }; return ($t | ConvertFrom-Json)
}
function Receipt($path) {
    if (-not (Test-Path -LiteralPath $path) -or -not (Test-Path -LiteralPath "$path.sha256")) { throw "HOLD: missing $path or its .sha256. Nothing changed." }
    $want = ((Get-Content -LiteralPath "$path.sha256" -Raw).Trim() -split '\s+')[0]
    $got = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLower()
    if ($want -ne $got) { throw "HOLD: $path SHA-256 differs. Nothing changed." }
    return [ordered]@{ json = (Get-Content -LiteralPath $path -Raw | ConvertFrom-Json); sha256 = $got }
}

# ---- checks (read-only) ----------------------------------------------------------------------------
$acct = Az-Json @('account', 'show', '--query', '{sub:id,user:user.name}')
if ($acct.sub -ne $SubId) { throw "Wrong subscription $($acct.sub). Nothing changed." }
$me = Az-Json @('ad', 'signed-in-user', 'show', '--query', '{id:id,upn:userPrincipalName}')
if ($me.upn -ne $Owner) { throw "HOLD: signed in as $($me.upn), not $Owner. Nothing changed." }

$r5 = Receipt $P5bReceipt
if ($r5.json.step -ne 'P5b' -or $r5.json.result -ne 'PASS' -or -not $r5.json.images.writer.imported) { throw 'HOLD: not a P5b PASS receipt. Nothing changed.' }
$image = [string]$r5.json.images.writer.ref
if ($image -notmatch ('^' + [regex]::Escape("$Registry/$Repo") + '@sha256:[0-9a-f]{64}$')) { throw "HOLD: unexpected writer image $image. Nothing changed." }
$r6 = Receipt $P6bReceipt
if ($r6.json.kind -ne 'r184-p6b-writer-tag-secret' -or $r6.json.error -or -not $r6.json.writerGrant -or -not $r6.json.secret.id) { throw 'HOLD: not a complete P6b receipt. Nothing changed.' }
$secretId = [string]$r6.json.secret.id
if ($secretId -notmatch '^https://kv-vr-prod-41fbffdc\.vault\.azure\.net/secrets/ledger-tag-secret/[0-9a-f]{32}$') { throw "HOLD: unexpected secret id $secretId. Nothing changed." }

$idObj = Az-Json @('identity', 'show', '-g', $Rt, '-n', $Writer, '--query', '{id:id,clientId:clientId,principalId:principalId}')
if ($idObj.clientId -ne $WriterClientId) { throw "HOLD: $Writer clientId is $($idObj.clientId). Nothing changed." }
$envObj = Az-Json @('containerapp', 'env', 'show', '-g', $Rt, '-n', $EnvName, '--query', '{id:id,location:location,internal:properties.vnetConfiguration.internal}')
$regId = Az-Json @('acr', 'show', '-n', 'acrv437adb5497afca', '--query', 'id')
$pull = @(Az-Json @('role', 'assignment', 'list', '--scope', $regId, '--assignee', $idObj.principalId, '--role', 'Container Registry Repository Reader', '--query', '[].condition'))
if ($pull.Count -ne 1 -or -not ([string]$pull[0]).Contains("'$Repo'")) { throw "HOLD: $Writer has no pull grant for $Repo (run P6a first). Nothing changed." }
$exists = Az-Json @('containerapp', 'show', '-g', $Rt, '-n', $App, '--query', 'id') -AllowFail
if (-not ($exists -and $exists.PSObject.Properties.Name -contains 'failed')) { throw "HOLD: $App already exists. Nothing changed." }
Write-Host "Image   $image"
Write-Host "Secret  $secretId"
Write-Host "Env     $($envObj.id) internal=$($envObj.internal)"
Write-Host "Owner   $($me.upn) $($me.id)"

# ---- the app definition -----------------------------------------------------------------------------
$envVars = @(
    @{ name = 'LEDGER_WRITER_AUTOSTART'; value = '1' }
    @{ name = 'AZURE_CLIENT_ID'; value = $WriterClientId }
    @{ name = 'LEDGER_TENANT_ID'; value = $Tenant }
    @{ name = 'LEDGER_AUDIENCE'; value = $Audience }
    @{ name = 'LEDGER_ROLE_OIDS'; value = $Roles }
    @{ name = 'LEDGER_OWNER_OIDS'; value = (ConvertTo-Json @($me.id) -Compress) }
    @{ name = 'LEDGER_STUDIO_CLIENT_ID'; value = $Studio }
    @{ name = 'LEDGER_ACCOUNT_FP'; value = $Account }
    @{ name = 'LEDGER_ENVIRONMENT'; value = $EnvironmentName }
    @{ name = 'LEDGER_INVENTORY'; value = $Inventory }
    @{ name = 'LEDGER_SHAPES'; value = $Shapes }
    @{ name = 'LEDGER_TAG_SECRET'; secretRef = 'ledger-tag-secret' }
)
$probe = @{ httpGet = @{ path = '/healthz'; port = 8080 }; initialDelaySeconds = 5; periodSeconds = 15; timeoutSeconds = 3; failureThreshold = 3 }
$def = [ordered]@{
    location = $envObj.location
    identity = @{ type = 'UserAssigned'; userAssignedIdentities = @{ ($idObj.id) = @{} } }
    properties = [ordered]@{
        managedEnvironmentId = $envObj.id
        configuration = [ordered]@{
            activeRevisionsMode = 'Single'
            ingress = [ordered]@{ external = $false; targetPort = 8080; transport = 'http'; allowInsecure = $false
                                  traffic = @(@{ latestRevision = $true; weight = 100 }) }
            registries = @(@{ server = $Registry; identity = $idObj.id })
            secrets = @(@{ name = 'ledger-tag-secret'; keyVaultUrl = $secretId; identity = $idObj.id })
        }
        template = [ordered]@{
            revisionSuffix = 'r184-1e5950b'
            containers = @([ordered]@{ name = 'ledger-writer'; image = $image; resources = @{ cpu = 0.5; memory = '1Gi' }; env = $envVars
                                       probes = @(($probe + @{ type = 'Readiness' }), ($probe + @{ type = 'Liveness' })) })
            scale = @{ minReplicas = 1; maxReplicas = 1 }
        }
    }
}
$stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$defPath = Join-Path (Get-Location) "r184-p6c-app-$stamp.json"
$def | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath $defPath -Encoding utf8NoBOM
$defSha = (Get-FileHash -LiteralPath $defPath -Algorithm SHA256).Hash.ToLower()
Write-Host "App definition: $defPath (sha256 $defSha)"
if (-not $Apply) { Write-Host "`nDRY RUN: nothing was changed. Review the definition file, then re-run with -Apply after approval."; return }

# ---- apply ------------------------------------------------------------------------------------------
Az-Json @('containerapp', 'create', '-g', $Rt, '-n', $App, '--yaml', $defPath, '--query', 'id') | Out-Null
Write-Host "Created $App; waiting for the revision (up to 6 minutes)..."
$rev = $null
for ($n = 1; $n -le 24; $n++) {
    Start-Sleep -Seconds 15
    $rev = Az-Json @('containerapp', 'revision', 'list', '-g', $Rt, '-n', $App, '--query',
                     '[0].{name:name,health:properties.healthState,running:properties.runningState,provisioning:properties.provisioningState,replicas:properties.replicas}') -AllowFail
    if ($rev -and -not ($rev.PSObject.Properties.Name -contains 'failed')) {
        Write-Host ("  {0}: provisioning={1} running={2} health={3} replicas={4}" -f $rev.name, $rev.provisioning, $rev.running, $rev.health, $rev.replicas)
        if ($rev.health -eq 'Healthy' -and $rev.running -in @('Running', 'RunningAtMaxScale')) { break }
        if ($rev.provisioning -eq 'Failed') { break }
    }
}
$show = Az-Json @('containerapp', 'show', '-g', $Rt, '-n', $App, '--query',
    '{fqdn:properties.configuration.ingress.fqdn,external:properties.configuration.ingress.external,image:properties.template.containers[0].image,latest:properties.latestRevisionName,provisioning:properties.provisioningState,identity:identity.userAssignedIdentities}')
$ok = ($rev -and $rev.health -eq 'Healthy' -and $show.external -eq $false -and $show.image -eq $image)
$rb = [ordered]@{ kind = 'r184-p6c-ledger-writer-app'; utc = (Get-Date).ToUniversalTime().ToString('o'); app = $App
                  definition = (Split-Path $defPath -Leaf); definitionSha256 = $defSha; p5bReceiptSha256 = $r5.sha256; p6bReceiptSha256 = $r6.sha256
                  image = $image; inventoryDigest = $InventoryDigest; ownerOid = $me.id; revision = $rev; app_ = $show
                  result = $(if ($ok) { 'PASS' } else { 'CHECK' })
                  rollback = "az containerapp delete -g $Rt -n $App --yes  (needs Scott's approval; nothing depends on it yet)" }
$path = Join-Path (Get-Location) "r184-p6c-receipt-$stamp.json"
$rb | ConvertTo-Json -Depth 10 | Set-Content -Path $path -Encoding utf8NoBOM
$hash = (Get-FileHash -Algorithm SHA256 -Path $path).Hash.ToLower()
"$hash  $(Split-Path $path -Leaf)" | Set-Content -Path "$path.sha256" -Encoding ascii
Write-Host "FQDN (internal only): $($show.fqdn)"
Write-Host "Receipt: $path"
Write-Host "SHA-256: $hash"
if ($ok) { Write-Host 'RESULT: PASS - ledger writer running, healthy, internal only, on the synthetic rehearsal ledger.'; exit 0 }
Write-Host 'RESULT: CHECK - the writer is not healthy yet (or a read-back differs). Send me this output.'
exit 1
