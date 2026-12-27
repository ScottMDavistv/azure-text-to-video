<#
R184 P11d3 - ATTESTATIONS for one Studio activation check ID (v3 §10.3). Never renders, never sends, no Fal spend.
Use: Studio > Ledger setup > step 5 "Activation check" > Preview > Confirm, copy the check ID, then within 15 minutes:
  pwsh -ExecutionPolicy Bypass -File .\p11d3_attest.ps1 -ChallengeId <check ID>
The same script serves the later "reverify" check (step 5 again before Resume).
PHASE 1 (read-only): the check ID is 32 hex; SHA-checked PASS receipts from P11d8 (lane grant) and P11k9 (collector isolation);
  the newest P11n rollout receipt, whose typed check lines prove the lane and collector image digests; the lane job exactly the
  approved workload WITH the team-fal-render name + version P11d8 pinned, its only vault role the P11d8
  assignment, no LEDGER_ATTEST_CHALLENGE set, nothing in flight; the collector job exactly the P11k8/P11k9 configuration.
RUN 1 - render attestation: ONE lane execution (own image, identity, settings, plus LEDGER_ATTEST_CHALLENGE=<check ID>)
  whose command is a python -c wrapper that calls ONLY ledger_worker_main.attest_render_main: it reads the pinned key into
  memory only to take the key ID's fingerprint and sends attest_render - the lane/send path is not reachable from it, no
  Fal call. It must SUCCEED and print a line bound to its execution, the check ID and the lane identity: attest=attested.
RUN 2 - key-policy attestation: ONE collector execution whose python -c wrapper calls only
  ledger_jobs_main.collector_attest_entry for the check ID (Fal key list via the team billing read key, attest_key_policy).
  Must print attest=attested (attested_key_not_found = the render key is not in the team's key list: STOP and tell Claude).
Nothing on either job is changed (start-time overrides only). Run 2 is skipped if run 1 did not attest.
Receipt r184-p11d3-receipt-<utc>.json (+ .sha256), log r184-p11d3-log-<utc>.txt.
#>
param([Parameter(Mandatory = $true)][string]$ChallengeId)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rg = 'rg-video-render-prod-foundation'; $Rt = 'rg-textvideo-r4-window'
$Vault = 'kv-vr-prod-41fbffdc'
$VaultId = "/subscriptions/$SubId/resourceGroups/$Rg/providers/Microsoft.KeyVault/vaults/$Vault"
$Secret = 'team-fal-render'; $SecretScope = "$VaultId/secrets/$Secret"     # rev 5: 'fal-render' holds Scott's personal key - never touched
$OwnerOid = 'd707e5a8-c225-40f3-a3c2-978ab90114b7'; $OwnerUpn = 'scott@smdlcc.com'      # LEDGER_OWNER_OIDS (P6c)
$Lane = 'job-r184-lane-long'; $LaneClient = 'ce476182-84be-499c-a3a5-2666fd02a3f6'
$LaneIdentity = "/subscriptions/$SubId/resourcegroups/$Rt/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-vr-prod-lane-long"
# P11d3: BOTH images come from the newest SHA-checked PASS P11n rollout receipt for f5a1888, and only if its own typed check
# lines (job, execution, identity, role, writer, digest) prove them; without one the script stops before anything starts.
$Commit = 'f5a188809ffe03e8523f6fba08d390b5d2ac31eb'
$CollectorId = '23e30569-63c4-43d0-8bd7-c5541cace6f1'
$LaneImage = $null; $CollectorImage = $null; $RolloutName = $null; $RolloutSha = $null; $RolloutState = $null
function Has($o, [string[]]$names) { foreach ($n in $names) { if ($null -eq $o -or -not $o.PSObject.Properties[$n]) { return $false } }; return $true }
function CheckLine($part, $jobWord, $client, $role) {
    # the parsed check report if it is a bound PASS for that job and identity, else $null
    if (-not (Has $part @('image', 'trigger', 'check')) -or -not (Has $part.check @('ok', 'status', 'line', 'execution'))) { return $null }
    if ($part.check.ok -isnot [bool] -or -not $part.check.ok -or $part.check.status -cne 'Succeeded') { return $null }
    $q = $null
    if ([string]$part.check.line -match 'R184P11N\s+(\{.*\})\s*$') { try { $q = $Matches[1] | ConvertFrom-Json } catch { $q = $null } }
    if (-not (Has $q @('pass', 'job', 'execution', 'clientId', 'roles', 'writer'))) { return $null }
    if ($q.pass -isnot [bool] -or -not $q.pass -or $q.job -cne $jobWord -or $q.execution -cne $part.check.execution -or $q.clientId -cne $client `
        -or $q.roles -isnot [System.Array] -or $q.roles.Count -ne 1 -or $q.roles[0] -cne $role -or $q.writer -cne 'protocol and inventory ok') { return $null }
    return $q
}
foreach ($rf in @(Get-ChildItem -LiteralPath (Get-Location) -Filter 'r184-p11n-receipt-*.json' | Sort-Object Name -Descending)) {
    $sf = "$($rf.FullName).sha256"
    if (-not (Test-Path -LiteralPath $sf)) { continue }
    $rh = (Get-FileHash -LiteralPath $rf.FullName -Algorithm SHA256).Hash.ToLower()
    if ($rh -ne ((Get-Content -LiteralPath $sf -Raw).Trim() -split '\s+')[0]) { continue }
    try { $rj = Get-Content -LiteralPath $rf.FullName -Raw | ConvertFrom-Json } catch { continue }
    if (-not (Has $rj @('step', 'commit', 'result', 'lane', 'collector', 'p11m', 'stateAfter')) -or $rj.step -cne 'p11n-rollout' -or $rj.commit -cne $Commit -or $rj.result -cne 'PASS') { continue }
    $img = [string]$rj.lane.image
    $dg = $(if ($img -cmatch '^acrv437adb5497afca\.azurecr\.io/v43/1e5950bf27ef/worker@(sha256:[0-9a-f]{64})$') { $Matches[1] } else { '' })
    $lq = CheckLine $rj.lane 'lane' $LaneClient 'Ledger.DispatchLong'
    $cq = CheckLine $rj.collector 'collector' $CollectorId 'Ledger.Collect'
    if ($dg -and [string]$rj.collector.image -ceq $img -and [string]$rj.p11m.images.worker -ceq $img -and $rj.lane.trigger -ceq 'Manual' -and $rj.collector.trigger -ceq 'Schedule' `
        -and $rj.lane.deploymentDigest -ceq $dg -and (Has $lq @('renderName', 'deploymentDigest')) -and $lq.renderName -ceq 'team-fal-render' -and $lq.deploymentDigest -ceq $dg `
        -and (Has $cq @('readNames')) -and (@($cq.readNames) -join ',') -ceq 'team-fal-billing-read,team-fal-requests-read') {
        $LaneImage = $img; $CollectorImage = $img; $RolloutName = $rf.Name; $RolloutSha = $rh; $RolloutState = $rj.stateAfter
    }
    break                                          # only the NEWEST PASS receipt counts; never fall back to an older one
}
$LaneDigest = $(if ($LaneImage) { ($LaneImage -split '@')[1] } else { '' })
$LanePins = [ordered]@{
    AZURE_CLIENT_ID = $LaneClient; STUDIO_FAL_RENDER_CLIENT_ID = $LaneClient; STUDIO_FAL_VAULT_NAME = $Vault
    LEDGER_LANE = 'long-video'; LEDGER_ACCOUNT_FP = 'fal-e4485d481c5bbf538b79d0fa'
    LEDGER_INVENTORY_DIGEST = 'ad570deb0db39180ca647172766cb52106989b48b8e1373e32c4e07ed676e408'
    LEDGER_DEPLOYMENT_IMAGE_DIGEST = $LaneDigest
    LEDGER_WRITER_URL = 'https://ca-vr-prod-ledger-writer.internal.livelystone-efc4330f.eastus.azurecontainerapps.io'
    LEDGER_WRITER_AUDIENCE = 'api://b84822b9-6591-453f-ab57-3732c37f0af0'; LEDGER_ENVIRONMENT = 'prod' }
$OtherJobs = @('job-r184-collector', 'job-r184-settlement', 'job-r184-adopter')
$Setting = 'STUDIO_FAL_RENDER_SECRET_VERSION'; $NameSetting = 'STUDIO_FAL_RENDER_SECRET_NAME'; $MaxDays = 31; $ArmApi = '2024-03-01'
$Terminal = @('Succeeded', 'Failed', 'Stopped', 'Degraded')
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p11d3-log-$Stamp.txt"
$Rp = Join-Path (Get-Location) "r184-p11d3-receipt-$Stamp.json"
function Say($m) { $line = "[{0:u}] {1}" -f (Get-Date).ToUniversalTime(), $m; Write-Host $line; Add-Content -LiteralPath $Log -Value $line -Encoding utf8 }
function Stop-Here($m) { Say "STOP: $m"; Say "RESULT: STOPPED (nothing was changed). Tell Claude 'done'."; exit 2 }
function Az-Json([string[]]$A, [switch]$AllowFail) {
    if ($A[0] -notin @('rest', 'ad') -and $A -notcontains '--subscription') { $A = @($A + @('--subscription', $SubId)) }   # 'az ad' takes no --subscription
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --output json --only-show-errors 2>$errFile; $code = $LASTEXITCODE
          $err = Get-Content -Raw -Path $errFile -ErrorAction SilentlyContinue }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { if ($AllowFail) { return [pscustomobject]@{ failed = $true; error = "$err" } }
                       throw "az $($A[0..([Math]::Min(3,$A.Count-1))] -join ' ') failed: $err" }
    $t = ($out | Out-String).Trim(); if (-not $t) { return $null }; return ($t | ConvertFrom-Json)
}
function Failed($r) { return ($null -ne $r -and $r.PSObject.Properties.Name -contains 'failed') }
function VaultState { return (Az-Json @('keyvault', 'show', '-n', $Vault, '-g', $Rg, '--query',
    '{public:properties.publicNetworkAccess,default:properties.networkAcls.defaultAction,bypass:properties.networkAcls.bypass,ips:properties.networkAcls.ipRules[].value,rbac:properties.enableRbacAuthorization}')) }
function IsClosed($s) { return ($null -ne $s -and $s.public -eq 'Disabled' -and $s.default -eq 'Deny' -and $s.bypass -eq 'None' -and $s.rbac -eq $true -and @($s.ips | Where-Object { $_ }).Count -eq 0) }
function SecretMeta {
    # Management plane: works while the vault is private and never returns a value.
    $v = Az-Json @('rest', '--method', 'get', '--url', "https://management.azure.com$SecretScope`?api-version=2023-07-01", '--query',
        '{uri:properties.secretUriWithVersion,enabled:properties.attributes.enabled,created:properties.attributes.created,expires:properties.attributes.exp}') -AllowFail
    if (Failed $v) {
        if ([string]$v.error -match 'NotFound|SecretNotFound|was not found') { return $null }
        throw "could not read $Secret metadata: $(([string]$v.error).Trim().Split("`n")[0])"
    }
    return $v
}
function EnvVal($envList, $n) { $e = @($envList | Where-Object { $_ -and $_.name -eq $n }); if ($e.Count -eq 1 -and $e[0].PSObject.Properties['value']) { return [string]$e[0].value }; return $null }
function JobGet($name) { return (Az-Json @('rest', '--method', 'get', '--url', "https://management.azure.com/subscriptions/$SubId/resourceGroups/$Rt/providers/Microsoft.App/jobs/${name}?api-version=$ArmApi")) }
function Lower($x) { return ([string]$x).ToLowerInvariant() }
function VaultRelated($scope) {
    # a scope that contains the vault (subscription, resource group, the vault itself) or lies inside it (secrets)
    $raw = Lower $scope
    if ($raw -eq '/' -or $raw.StartsWith('/providers/microsoft.management/managementgroups')) { return $true }   # tenant root / management group
    $s = $raw.TrimEnd('/'); $v = Lower $VaultId
    if (-not $s) { return $false }
    return ($s -eq '/' -or $v -eq $s -or $v.StartsWith("$s/") -or $s.StartsWith("$v/"))
}
function AzArray([string[]]$A) {
    # review H: the CLI output must be a genuine JSON array ("[]" is valid); null, blank or malformed output throws
    if ($A[0] -notin @('rest', 'ad') -and $A -notcontains '--subscription') { $A = @($A + @('--subscription', $SubId)) }   # P11d8 review H: Production subscription pin
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --output json --only-show-errors 2>$errFile; $code = $LASTEXITCODE
          $err = Get-Content -Raw -Path $errFile -ErrorAction SilentlyContinue }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { throw "az $($A[0..([Math]::Min(3,$A.Count-1))] -join ' ') failed: $err" }
    $t = ($out | Out-String).Trim()
    if (-not $t.StartsWith('[')) { throw "az $($A[0..([Math]::Min(3,$A.Count-1))] -join ' ') did not return a JSON array" }
    $arr = ConvertFrom-Json -InputObject $t -NoEnumerate
    if ($arr -isnot [System.Array]) { throw 'role list is not an array' }
    return ,$arr
}
function RoleList($assignee) {
    $arr = AzArray @('role', 'assignment', 'list', '--assignee', $assignee, '--all', '--include-inherited', '--subscription', $SubId,
                     '--query', '[].{id:id,name:name,scope:scope,role:roleDefinitionName,principalId:principalId}')
    foreach ($x in $arr) { if ($null -eq $x -or -not $x.PSObject.Properties['scope'] -or -not $x.scope -or -not $x.id -or -not $x.principalId) { throw 'malformed role assignment' } }
    return ,$arr
}
function RolesFor($principal) {
    # direct and ancestor-scope assignments of the principal, plus those of EVERY group it belongs to (transitively).
    # Fails closed: unreadable, null or malformed membership or role lists throw; the caller treats that as a stop.
    $all = [System.Collections.Generic.List[object]]::new()
    foreach ($x in (RoleList $principal)) { $all.Add($x) }
    $g = Az-Json @('rest', '--method', 'post', '--url', "https://graph.microsoft.com/v1.0/servicePrincipals/$principal/getMemberGroups",
                   '--headers', 'Content-Type=application/json', '--body', '{"securityEnabledOnly":false}')
    if ($null -eq $g -or -not $g.PSObject.Properties['value'] -or $g.value -isnot [System.Array]) {
        throw 'could not read the identity''s group memberships as an array' }        # {"value":[]} is an empty array; null is not
    $groups = @($g.value)
    foreach ($id in $groups) {
        if ($id -isnot [string] -or $id -notmatch '^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$') { throw 'malformed group membership' }
        foreach ($x in (RoleList $id)) { $all.Add($x) }
    }
    $script:LaneGroups = $groups
    return @($all | Where-Object { VaultRelated $_.scope })
}
function OfficerCount { return @(Az-Json @('role', 'assignment', 'list', '--scope', $VaultId, '--assignee', $OwnerOid, '--role', 'Key Vault Secrets Officer', '--query', '[].id') | Where-Object { $_ }).Count }
function InFlight($job) {
    # review H (P11d8): an unreadable or malformed execution list throws - it is never treated as "no executions"
    $l = AzArray @('containerapp', 'job', 'execution', 'list', '-g', $Rt, '-n', $job, '--query', '[].{name:name,status:properties.status}')
    foreach ($x in $l) { if ($null -eq $x -or -not $x.PSObject.Properties['status'] -or -not $x.status -or -not $x.name) { throw 'malformed execution list' } }
    $busy = [System.Collections.Generic.List[object]]::new()
    foreach ($x in $l) { if ([string]$x.status -notin $Terminal) { $busy.Add($x) } }
    return $busy.ToArray()
}
function LaneProblem($lj) {
    $c = @($lj.properties.template.containers)
    $ids = @($lj.identity.userAssignedIdentities.PSObject.Properties.Name)
    if ($lj.properties.configuration.triggerType -ne 'Manual' -or $c.Count -ne 1 -or $c[0].image -cne $LaneImage) { return 'trigger, container or image' }
    if ((@($c[0].command) -join ' ') -cne 'python ledger_worker_main.py') { return 'command' }
    if ($ids.Count -ne 1 -or (Lower $ids[0]) -ne (Lower $LaneIdentity) -or [string]$lj.identity.userAssignedIdentities.($ids[0]).clientId -ne $LaneClient) { return 'identity' }
    foreach ($n in $LanePins.Keys) { if ((EnvVal $c[0].env $n) -cne $LanePins[$n]) { return "setting $n" } }
    return $null
}
function LaneSnap($lj, [switch]$WithoutSetting) {
    $copy = [ordered]@{ template = $lj.properties.template; configuration = $lj.properties.configuration; identity = $lj.identity }
    $p = $copy | ConvertTo-Json -Depth 40 | ConvertFrom-Json
    if ($WithoutSetting) { $p.template.containers[0].env = @($p.template.containers[0].env | Where-Object { $_.name -notin @($Setting, $NameSetting) }) }
    return ($p | ConvertTo-Json -Depth 40 -Compress)
}
function LockSet { return @(Az-Json @('lock', 'list', '-g', $Rg, '--query', '[].{id:id,name:name,level:level,notes:notes}') | Where-Object { $_ }) }
function LockSig($set) { return (@($set | Sort-Object id | ForEach-Object { "$(Lower $_.id)|$($_.level)|$($_.notes)" }) -join ';') }
function Save-Receipt($result) {
    $receipt.result = $result
    $receipt | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $Rp -Encoding utf8NoBOM
    $rs = (Get-FileHash -LiteralPath $Rp -Algorithm SHA256).Hash.ToLower()
    "$rs  $(Split-Path $Rp -Leaf)" | Set-Content -LiteralPath "$Rp.sha256" -Encoding ascii
    return $rs
}



$receipt = [ordered]@{ step = 'p11d3-attest'; utc = $Stamp; challengeId = $ChallengeId; lane = $Lane; noSend = $true }
$Collector = 'job-r184-collector'; $CollectorClient = '23e30569-63c4-43d0-8bd7-c5541cace6f1'
$CollectorIdentity = "/subscriptions/$SubId/resourcegroups/$Rt/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-vr-prod-ledger-collector"
$CollectorPins = [ordered]@{ AZURE_CLIENT_ID = $CollectorClient; STUDIO_FAL_COLLECTOR_CLIENT_ID = $CollectorClient; STUDIO_FAL_VAULT_NAME = $Vault
    LEDGER_ACCOUNT_FP = 'fal-e4485d481c5bbf538b79d0fa'; LEDGER_ENVIRONMENT = 'prod'
    STUDIO_FAL_COLLECTOR_BILLING_SECRET_NAME = 'team-fal-billing-read'; STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION = '486156ca458c4e939d60b6c36820c641'
    STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_NAME = 'team-fal-requests-read'; STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_VERSION = '51c9a916a0894fb68400eab8512734d0'
    LEDGER_WRITER_URL = $LanePins['LEDGER_WRITER_URL']; LEDGER_WRITER_AUDIENCE = $LanePins['LEDGER_WRITER_AUDIENCE'] }
$AttestSetting = 'LEDGER_ATTEST_CHALLENGE'
$CollectorPins['LEDGER_INVENTORY_DIGEST'] = 'ad570deb0db39180ca647172766cb52106989b48b8e1373e32c4e07ed676e408'   # review H (rev 2)
# review H (rev 2): both runs are python -c wrappers that call ONLY the attestation function (the lane's run_lane path
# is never reachable) and print one typed, execution- and challenge-bound line with fixed words only (no raw errors)
$LaneProg = @'
import json, os, re
out = {"job": "lane-attest", "execution": os.environ.get("CONTAINER_APP_JOB_EXECUTION_NAME", ""),
       "challenge": os.environ.get("LEDGER_ATTEST_CHALLENGE", ""), "clientId": os.environ.get("AZURE_CLIENT_ID", "")}
try:
    cid = os.environ["LEDGER_ATTEST_CHALLENGE"]
    if not re.fullmatch(r"[0-9a-f]{32}", cid):
        raise ValueError("challenge")
    import ledger_worker_main as m
    from ledger_identity import connect
    from studio_vault_credentials import read_render_key
    client = connect(os.environ)
    res = m.attest_render_main(client, os.environ.get("LEDGER_LANE", ""), cid,
                               lambda: read_render_key(env=os.environ), os.environ)
    out["attest"] = res if re.fullmatch(r"[a-z_:]{1,60}", str(res)) else "unexpected"
except Exception as exc:
    out["error"] = type(exc).__name__[:40]
print("R184P11D3 " + json.dumps(out, sort_keys=True))
'@
$CollectorProg = @'
import io, json, os, re, sys
cid = sys.argv[1] if len(sys.argv) > 1 else ""
out = {"job": "collector-attest", "execution": os.environ.get("CONTAINER_APP_JOB_EXECUTION_NAME", ""),
       "challenge": cid, "clientId": os.environ.get("AZURE_CLIENT_ID", "")}
try:
    if not re.fullmatch(r"[0-9a-f]{32}", cid):
        raise ValueError("challenge")
    import ledger_jobs_main as j
    buf = io.StringIO()
    out["rc"] = int(j.collector_attest_entry(os.environ, [cid], out=buf))
    line = json.loads(buf.getvalue().strip().splitlines()[-1])
    for k in ("attest", "halted"):
        if k in line:
            out[k] = line[k] if re.fullmatch(r"[a-z_: ]{1,60}", str(line[k])) else "unexpected"
    if "refused" in line:
        out["refused"] = "yes"
except Exception as exc:
    out["error"] = type(exc).__name__[:40]
print("R184P11D3 " + json.dumps(out, sort_keys=True))
'@
function Receipt-Of($pattern, $step) {
    # newest SHA-checked receipt of that exact step with result PASS; returns @(json, name, sha) or $null
    foreach ($rf in @(Get-ChildItem -LiteralPath (Get-Location) -Filter $pattern | Sort-Object Name -Descending)) {
        $sf = "$($rf.FullName).sha256"; if (-not (Test-Path -LiteralPath $sf)) { continue }
        $h = (Get-FileHash -LiteralPath $rf.FullName -Algorithm SHA256).Hash.ToLower()
        if ($h -ne ((Get-Content -LiteralPath $sf -Raw).Trim() -split '\s+')[0]) { continue }
        try { $rj = Get-Content -LiteralPath $rf.FullName -Raw | ConvertFrom-Json } catch { continue }
        if ($rj.step -ceq $step -and $rj.result -ceq 'PASS') { return ,@($rj, $rf.Name, $h) }
    }
    return $null
}
function CollectorProblem($j) {
    $c = @($j.properties.template.containers)
    if ($j.properties.configuration.triggerType -ne 'Schedule' -or $c.Count -ne 1 -or $c[0].image -cne $CollectorImage) { return 'trigger, container or image' }
    $cfg = $j.properties.configuration
    $cron = $(if ($cfg.PSObject.Properties['scheduleTriggerConfig'] -and $cfg.scheduleTriggerConfig) { [string]$cfg.scheduleTriggerConfig.cronExpression } else { '' })
    if ($cfg.triggerType -cne 'Schedule' -or $cron -cne '* * * * *') { return 'schedule' }
    if ([string]$j.identity.type -cne 'UserAssigned') { return 'identity type' }
    $ids = @($j.identity.userAssignedIdentities.PSObject.Properties.Name)
    if ($ids.Count -ne 1 -or (Lower $ids[0]) -ne (Lower $CollectorIdentity) -or [string]$j.identity.userAssignedIdentities.($ids[0]).clientId -ne $CollectorClient) { return 'identity' }
    $names = @($c[0].env | Where-Object { $_ } | ForEach-Object { [string]$_.name })
    if (@($names | Sort-Object -Unique).Count -ne $names.Count) { return 'duplicate settings' }
    foreach ($n in $CollectorPins.Keys) { if ((EnvVal $c[0].env $n) -cne $CollectorPins[$n]) { return "setting $n" } }
    foreach ($n in @($Setting, $NameSetting, $AttestSetting)) { if (@($c[0].env | Where-Object { $_ -and $_.name -eq $n }).Count) { return "setting $n present" } }
    return $null
}
function EnvCopy($c, [hashtable]$add) {
    $l = @($c.env | Where-Object { $_ } | ForEach-Object { $e = [ordered]@{ name = $_.name }
          foreach ($p in @('value', 'secretRef')) { if ($_.PSObject.Properties[$p]) { $e[$p] = $_.PSObject.Properties[$p].Value } }; $e })
    foreach ($k in $add.Keys) { $l += [ordered]@{ name = $k; value = $add[$k] } }
    return ,$l
}
function Start-Run($job, $c, $command, $envList) {
    $body = @{ containers = @([ordered]@{ name = $c.name; image = $c.image; command = $command
                                          resources = [ordered]@{ cpu = [double]$c.resources.cpu; memory = [string]$c.resources.memory }; env = $envList }) }
    $bf = [System.IO.Path]::GetTempFileName()
    try { $body | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $bf -Encoding utf8NoBOM
          $ex = Az-Json @('rest', '--method', 'post', '--url', "https://management.azure.com/subscriptions/$SubId/resourceGroups/$Rt/providers/Microsoft.App/jobs/$job/start?api-version=$ArmApi", '--body', "@$bf") }
    finally { Remove-Item $bf -ErrorAction SilentlyContinue }
    $name = [string]$ex.name; if (-not $name) { throw "$job start returned no execution name" }
    return $name
}
function Wait-Line($job, $exName, $container, $pattern) {
    $status = $null
    for ($i = 1; $i -le 30; $i++) {
        Start-Sleep -Seconds 10
        $sx = Az-Json @('containerapp', 'job', 'execution', 'show', '-g', $Rt, '-n', $job, '--job-execution-name', $exName, '--query', 'properties.status') -AllowFail
        if (-not (Failed $sx)) { $status = [string]$sx; if ($status -in $Terminal) { break } }
    }
    $line = $null
    for ($i = 1; $i -le 8 -and -not $line; $i++) {
        $lt = (& az containerapp job logs show -g $Rt -n $job --subscription $SubId --execution $exName --container $container --tail 60 --format text --only-show-errors 2>$null | Out-String)
        $line = @($lt -split "`n" | Where-Object { $_ -match $pattern }) | Select-Object -Last 1
        if (-not $line) { Start-Sleep -Seconds 10 }
    }
    $obj = $null; if ($line -and $line -match 'R184P11D3\s+(\{.*\})\s*$') { try { $obj = $Matches[1] | ConvertFrom-Json } catch { $obj = $null } }
    return [ordered]@{ status = $status; report = $obj }
}

function Typed($w, $job, $exName, $client) {
    # review H (rev 2): the run is evidence only if it SUCCEEDED and its own line names this execution, this
    # challenge and the expected identity; returns the attest word, or a fixed reason
    if ($w.status -cne 'Succeeded') { return "execution not succeeded ($($w.status))" }
    $r = $w.report
    if (-not $r) { return 'no report line' }
    foreach ($k in @('job', 'execution', 'challenge', 'clientId')) { if (-not $r.PSObject.Properties[$k]) { return "report lacks $k" } }
    if ($r.job -cne $job -or $r.challenge -cne $ChallengeId -or $r.clientId -cne $client) { return 'report is not for this job, check ID or identity' }
    if ([string]$r.execution -and $r.execution -cne $exName) { return 'report is from another execution' }
    if ($r.PSObject.Properties['error']) { return "failed ($($r.error))" }
    if (-not $r.PSObject.Properties['attest']) { return 'no attestation result' }
    return [string]$r.attest
}
function CollectorPrincipal($j) { return [string]$j.identity.userAssignedIdentities.(@($j.identity.userAssignedIdentities.PSObject.Properties.Name)[0]).principalId }
function CollectorRolesOk($principal) {
    $r = @(RolesFor $principal)
    $want = @('team-fal-billing-read', 'team-fal-requests-read' | ForEach-Object { Lower "$VaultId/secrets/$_" }) | Sort-Object
    $have = @($r | ForEach-Object { if ($_.role -ceq 'Key Vault Secrets User' -and (Lower $_.principalId) -eq (Lower $principal)) { Lower ([string]$_.scope).TrimEnd('/') } else { 'OTHER' } }) | Sort-Object
    return (($have -join ';') -ceq ($want -join ';'))
}
function LaneRolesOk($principal) {
    # the P11d8 validation: exactly one vault-related assignment, the P11d8 one, held DIRECTLY by the lane identity
    $r = @(RolesFor $principal)
    return ($r.Count -eq 1 -and (Lower $r[0].name) -eq (Lower $GrantName) -and (Lower ([string]$r[0].scope).TrimEnd('/')) -eq (Lower $SecretScope) `
            -and $r[0].role -ceq 'Key Vault Secrets User' -and (Lower $r[0].principalId) -eq (Lower $principal))
}
function LaneIdentityOk($lj) {
    # the P11d8 checks: UserAssigned only, exactly the lane identity, unambiguous settings
    if ([string]$lj.identity.type -cne 'UserAssigned') { return $false }
    $names = @($lj.properties.template.containers[0].env | Where-Object { $_ } | ForEach-Object { [string]$_.name })
    return (@($names | Sort-Object -Unique).Count -eq $names.Count)
}
function CollectorSnap($j) { return (@($j.properties.template, $j.properties.configuration, $j.identity) | ConvertTo-Json -Depth 40 -Compress) }

# ------------------------------------------------------------------ phase 1 (read-only)
Say "== P11d3 attestations for check $ChallengeId (no render, no send). Log: $Log =="
try {
if ($ChallengeId -notmatch '^[0-9a-f]{32}$') { Stop-Here 'the check ID must be the 32-character ID Studio shows' }
if ((az account show --subscription $SubId --query id -o tsv) -ne $SubId) { Stop-Here 'cannot read the Video Render subscription' }
if (-not $LaneImage) { Stop-Here 'the newest P11n rollout receipt in this folder does not prove the lane and collector images' }
Say "P11n PASS ${RolloutName}: lane and collector on $LaneImage"
$d8 = Receipt-Of 'r184-p11d8-receipt-*.json' 'p11d8-render-grant'
$k9 = Receipt-Of 'r184-p11k9-receipt-*.json' 'p11k9-isolation-check'
if (-not $d8) { Stop-Here 'no SHA-checked PASS P11d8 receipt' }
if (-not $k9) { Stop-Here 'no SHA-checked PASS P11k9 receipt' }
$RenderVersion = [string]$d8[0].before.secretVersion
$GrantName = [string]@($d8[0].grant.roles)[0].name
if ($RenderVersion -notmatch '^[0-9a-f]{32}$' -or $GrantName -notmatch '^[0-9a-f-]{36}$') { Stop-Here 'the P11d8 receipt lacks the pinned version or the grant' }
$receipt.evidence = [ordered]@{ p11n = $RolloutName; p11nSha = $RolloutSha; image = $LaneImage; p11d8 = $d8[1]; p11d8Sha = $d8[2]; p11k9 = $k9[1]; p11k9Sha = $k9[2] }
Say "P11d8 PASS $($d8[1]) (team-fal-render $($RenderVersion.Substring(0,8)), grant $GrantName); P11k9 PASS $($k9[1])"
$lj = JobGet $Lane
$bad = LaneProblem $lj
if ($bad) { Stop-Here "the lane job is not the P11n workload ($bad)" }
if (-not (LaneIdentityOk $lj)) { Stop-Here 'the lane identity type is not UserAssigned only, or its settings are ambiguous' }
$lc = $lj.properties.template.containers[0]
if ((EnvVal $lc.env $NameSetting) -cne $Secret -or (EnvVal $lc.env $Setting) -cne $RenderVersion) { Stop-Here 'the lane is not pinned to team-fal-render at the P11d8 version' }
if (@($lc.env | Where-Object { $_ -and $_.name -eq $AttestSetting }).Count) { Stop-Here "the lane job itself has $AttestSetting set" }
$LanePrincipal = [string]$lj.identity.userAssignedIdentities.(@($lj.identity.userAssignedIdentities.PSObject.Properties.Name)[0]).principalId
if (-not (LaneRolesOk $LanePrincipal)) { Stop-Here 'the lane''s vault access is not exactly the P11d8 grant' }
if (@(InFlight $Lane).Count) { Stop-Here 'a lane execution is in flight' }
Say "lane: approved workload, pinned to $Secret, only the P11d8 grant, idle"
$cj = JobGet $Collector
$bad = CollectorProblem $cj
if ($bad) { Stop-Here "the collector job is not the P11n workload with the P11k8 settings ($bad)" }
$cc = $cj.properties.template.containers[0]
$CollectorPrincipalId = CollectorPrincipal $cj
if (-not (CollectorRolesOk $CollectorPrincipalId)) { Stop-Here 'the collector''s vault access is not exactly its two team grants' }
$snapC = CollectorSnap $cj
Say 'collector: P11k8 configuration (team read secrets, inventory), exactly its two team grants'
} catch { Stop-Here "phase 1 could not complete: $($_.Exception.Message)" }
Say 'PHASE 1 PASS.'

# ------------------------------------------------------------------ run 1: render attestation (lane, attest mode only)
$r1 = $null; $r2 = $null; $err = $null
try {
    $envLane = EnvCopy $lc @{ $AttestSetting = $ChallengeId }
    if (@($envLane | Where-Object { $_.name -eq $AttestSetting -and $_.value -ceq $ChallengeId }).Count -ne 1) { throw 'the attest setting is not in the start request' }
    $lj2 = JobGet $Lane
    if ((LaneSnap $lj2) -cne (LaneSnap $lj) -or (LaneProblem $lj2) -or -not (LaneIdentityOk $lj2)) { throw 'the lane job changed since phase 1' }
    if (@(InFlight $Lane).Count) { throw 'a lane execution is in flight' }
    if (-not (LaneRolesOk $LanePrincipal)) { throw 'the lane''s vault access changed' }
    $ex1 = Start-Run $Lane $lc @('python', '-c', $LaneProg) $envLane
    Say "render attestation: lane execution $ex1 started (attestation function only)"
    $w1 = Wait-Line $Lane $ex1 $lc.name 'R184P11D3'
    $att1 = Typed $w1 'lane-attest' $ex1 $LaneClient
    $r1 = [ordered]@{ execution = $ex1; status = $w1.status; attest = $att1 }
    Say "render attestation: status=$($w1.status) attest=$att1"
    if ($att1 -cne 'attested') { throw "render attestation not recorded ($att1)" }

    # -------------------------------------------------------------- run 2: key-policy attestation (collector)
    $cj2 = JobGet $Collector
    if ((CollectorProblem $cj2) -or (CollectorSnap $cj2) -cne $snapC) { throw 'the collector job changed (template, schedule/configuration or identity)' }
    if (-not (CollectorRolesOk $CollectorPrincipalId)) { throw 'the collector''s vault access changed' }
    $ex2 = Start-Run $Collector $cc @('python', '-c', $CollectorProg, $ChallengeId) (EnvCopy $cc @{})
    Say "key-policy attestation: collector execution $ex2 started (attestation function only)"
    $w2 = Wait-Line $Collector $ex2 $cc.name 'R184P11D3'
    $att2 = Typed $w2 'collector-attest' $ex2 $CollectorClient
    $r2 = [ordered]@{ execution = $ex2; status = $w2.status; attest = $att2 }
    Say "key-policy attestation: status=$($w2.status) attest=$att2"
    if ($att2 -cne 'attested') { throw "key-policy attestation not recorded ($att2)" }
} catch { $err = $_.Exception.Message; Say "ERROR: $err" }
$after = $null
try { $cj3 = JobGet $Collector
      $lj3 = JobGet $Lane
      $after = ((LaneSnap $lj3) -ceq (LaneSnap $lj) -and (LaneIdentityOk $lj3) -and (LaneRolesOk $LanePrincipal) -and -not (CollectorProblem $cj3) `
                -and (CollectorSnap $cj3) -ceq $snapC `
                -and (CollectorRolesOk $CollectorPrincipalId)) } catch { $after = $false }
Say "lane and collector jobs and their vault access unchanged = $after"
$receipt.render = $r1; $receipt.keyPolicy = $r2; $receipt.error = $err; $receipt.jobsUnchanged = $after
$ok = (-not $err -and $after -and $r1 -and $r2)
$rs = Save-Receipt $(if ($ok) { 'PASS' } else { 'CHECK' })
Say "receipt $(Split-Path $Rp -Leaf) sha256=$rs"
if ($ok) { Say "RESULT: PASS - both attestations recorded for check $ChallengeId. Nothing was sent. Continue in Studio (record the activation / Resume), then tell Claude 'done'." }
else { Say "RESULT: CHECK - not proven (see above); nothing was sent. In Studio the check's status shows which attestations the ledger holds; do not record the activation. Tell Claude 'done'." }
