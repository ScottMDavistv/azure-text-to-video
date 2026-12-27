<#
R184 P11k8 - MOVE THE R184 COLLECTOR TO THE TEAM READ KEYS AND REMOVE ITS ACCESS TO SCOTT'S PERSONAL SECRETS.
No vault window and no key handling: nothing is pasted, no value is read on this PC. No pause (Scott 12-23 12:24 MT: "build that
now"); -CheckOnly runs phase 1 alone. Built from approved P11k2 rev 3 (its move, watch, rollback and lock-safe grant removal).
State (12-23 19:23Z, P11k7 PASS): team-fal-billing-read 486156ca and team-fal-requests-read 51c9a916 hold the team read keys
(checked: enabled, current, future expiry, Fal key format, not any personal key). The collector is still pinned to the OLD team
versions inside fal-billing-read 16ab6167 / fal-requests-read d5084425; Scott rotated the team billing key, so those collector runs
now stop before reading Fal. The collector's grants on the two team secrets exist since P11k2 (12-23 10:26Z).
PHASE 1 (read-only): subscription; collector exactly the approved workload (P11k1 image, identity, ledger settings, pinned old
  versions, no name settings); team secrets current = 486156ca / 51c9a916, enabled, future expiry; the collector's effective vault
  access (direct, inherited, via groups) is EXACTLY its own four direct Secrets User grants (fal-billing-read, fal-requests-read,
  team-fal-billing-read, team-fal-requests-read); at most one resource-group lock.
PHASE 2: set the 4 settings (names = team secrets, versions = 486156ca / 51c9a916); read back (only those changed); watch EVERY
  collector run that starts in the 150 s after the change: needs >= 2 good (own execution template has the new settings; report
  recorded rows, no halt; falCalls > 0 = the billing key read THIS account; quiet_corroboration = the requests key is bound to this
  account; prices read) and 0 bad / unfinished, with a complete post-window list. Any failure = the 4 settings put back exactly,
  personal grants kept, CHECK. Only after a good watch: re-verify the exact four direct grants, delete the two personal-secret
  grants by their phase-1 assignment IDs (same lock window as before if the lock refuses), and prove the collector's access is
  exactly its own two grants on the team secrets and the lock is unchanged -> PASS.
No Fal write, no ledger command, no render, no spend; both ledger stops stay latched.
Rev 2 (review of efa4e64): full workload pins (writer URL/audience/environment, UserAssigned-only identity, no duplicate settings);
the job is re-verified right before removal and at the final read-back; PASS is a configuration result (Key Vault enforcement of a
removed assignment can take ~10 min); a rollback to the old pins is a HOLD, not a healthy collector.
Receipt r184-p11k8-receipt-<utc>.json (+ .sha256), log r184-p11k8-log-<utc>.txt.
Run:  pwsh -ExecutionPolicy Bypass -File .\p11k8_collector_move.ps1   [-CheckOnly]
#>
param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rg = 'rg-video-render-prod-foundation'; $Rt = 'rg-textvideo-r4-window'
$Vault = 'kv-vr-prod-41fbffdc'
$VaultId = "/subscriptions/$SubId/resourceGroups/$Rg/providers/Microsoft.KeyVault/vaults/$Vault"
$OwnerOid = 'd707e5a8-c225-40f3-a3c2-978ab90114b7'; $OwnerUpn = 'scott@smdlcc.com'
# pair: personal secret (grant removed), team secret (target), old pinned version, new team version, the setting names
$Pairs = @(
    [ordered]@{ personal = 'fal-billing-read'; team = 'team-fal-billing-read'; teamVersion = '16ab6167a64645f28a0c0d98bb09bcd7'; newVersion = '486156ca458c4e939d60b6c36820c641'
                versionSetting = 'STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION'; nameSetting = 'STUDIO_FAL_COLLECTOR_BILLING_SECRET_NAME' },
    [ordered]@{ personal = 'fal-requests-read'; team = 'team-fal-requests-read'; teamVersion = 'd5084425260a4511abcbbef84f679d6f'; newVersion = '51c9a916a0894fb68400eab8512734d0'
                versionSetting = 'STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_VERSION'; nameSetting = 'STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_NAME' })
$Job = 'job-r184-collector'; $CollectorClient = '23e30569-63c4-43d0-8bd7-c5541cace6f1'
$CollectorIdentity = "/subscriptions/$SubId/resourcegroups/$Rt/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-vr-prod-ledger-collector"
$Cron = '* * * * *'; $ArmApi = '2024-03-01'; $SecretApi = '2023-07-01'
$Terminal = @('Succeeded', 'Failed', 'Stopped', 'Degraded')
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p11k8-log-$Stamp.txt"
$Rp = Join-Path (Get-Location) "r184-p11k8-receipt-$Stamp.json"
function Say($m) { $line = "[{0:u}] {1}" -f (Get-Date).ToUniversalTime(), $m; Write-Host $line; Add-Content -LiteralPath $Log -Value $line -Encoding utf8 }
function Stop-Here($m) { Say "STOP: $m"; Say "RESULT: STOPPED (nothing was changed). Tell Claude 'done'."; exit 2 }

# the collector image comes from the newest P11k1 receipt that is PASS, SHA-checked, the exact step and commit, with its check
$CollectorImage = $null
foreach ($rf in @(Get-ChildItem -LiteralPath (Get-Location) -Filter 'r184-p11k1-receipt-*.json' | Sort-Object Name -Descending)) {
    $sf = "$($rf.FullName).sha256"
    if (-not (Test-Path -LiteralPath $sf)) { continue }
    if ((Get-FileHash -LiteralPath $rf.FullName -Algorithm SHA256).Hash.ToLower() -ne ((Get-Content -LiteralPath $sf -Raw).Trim() -split '\s+')[0]) { continue }
    try { $rj = Get-Content -LiteralPath $rf.FullName -Raw | ConvertFrom-Json } catch { continue }
    $img = $(if ($rj.PSObject.Properties['newImage']) { [string]$rj.newImage } else { '' })
    $chk = $(if ($rj.PSObject.Properties['check']) { $rj.check } else { $null })
    $line = $(if ($chk -and $chk.PSObject.Properties['line'] -and $chk.line) { [string]$chk.line } else { '' })
    $pc = $null
    if ($line -match 'R184P11KCHECK\s+(\{.*\})\s*$') { try { $pc = $Matches[1] | ConvertFrom-Json } catch { $pc = $null } }
    $pcOk = ($null -ne $pc -and $pc.PSObject.Properties['pass'] -and $pc.pass -is [bool] -and $pc.pass -eq $true `
             -and $pc.PSObject.Properties['job'] -and $pc.job -ceq 'collector' `
             -and $pc.PSObject.Properties['readNames'] -and (@($pc.readNames) -join ',') -ceq 'team-fal-billing-read,team-fal-requests-read' `
             -and $pc.PSObject.Properties['readNamesNow'] -and (@($pc.readNamesNow) -join ',') -ceq 'fal-billing-read,fal-requests-read' `
             -and $pc.PSObject.Properties['roles'] -and $pc.roles -is [System.Array] -and $pc.roles.Count -eq 1 -and $pc.roles[0] -ceq 'Ledger.Collect' `
             -and $pc.PSObject.Properties['writer'] -and $pc.writer -ceq 'protocol and inventory ok')
    if ($rj.step -ceq 'p11k1-collector-image' -and $rj.commit -ceq '3e1742850430cb2fc83aa85ab71d3a0acd4664e7' -and $rj.result -ceq 'PASS' `
        -and $img -match '^acrv437adb5497afca\.azurecr\.io/v43/1e5950bf27ef/worker@sha256:[0-9a-f]{64}$' `
        -and $rj.job.image -ceq $img -and $chk.ok -eq $true -and $chk.status -ceq 'Succeeded' -and $pcOk) { $CollectorImage = $img; break }
}
$Pins = [ordered]@{
    AZURE_CLIENT_ID = $CollectorClient; STUDIO_FAL_COLLECTOR_CLIENT_ID = $CollectorClient; STUDIO_FAL_VAULT_NAME = $Vault
    LEDGER_ACCOUNT_FP = 'fal-e4485d481c5bbf538b79d0fa'
    LEDGER_INVENTORY_DIGEST = 'ad570deb0db39180ca647172766cb52106989b48b8e1373e32c4e07ed676e408'
    STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION = $Pairs[0].teamVersion; STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_VERSION = $Pairs[1].teamVersion
    # review H1 (rev 2): the complete approved workload, as in P11k1 rev 2
    LEDGER_WRITER_URL = 'https://ca-vr-prod-ledger-writer.internal.livelystone-efc4330f.eastus.azurecontainerapps.io'
    LEDGER_WRITER_AUDIENCE = 'api://b84822b9-6591-453f-ab57-3732c37f0af0'; LEDGER_ENVIRONMENT = 'prod' }
$ChangeSettings = @($Pairs | ForEach-Object { $_.versionSetting; $_.nameSetting })
function Az-Json([string[]]$A, [switch]$AllowFail) {
    if ($A[0] -notin @('rest', 'ad') -and $A -notcontains '--subscription') { $A = @($A + @('--subscription', $SubId)) }   # 'az ad' takes no --subscription
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --output json --only-show-errors 2>$errFile; $code = $LASTEXITCODE
          $err = Get-Content -Raw -Path $errFile -ErrorAction SilentlyContinue }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { if ($AllowFail) { return [pscustomobject]@{ failed = $true; error = "$err" } }
                       throw "az $($A[0..([Math]::Min(3,$A.Count-1))] -join ' ') failed: $(([string]$err).Trim().Split("`n")[0])" }
    $t = ($out | Out-String).Trim(); if (-not $t) { return $null }; return ($t | ConvertFrom-Json)
}
function Failed($r) { return ($null -ne $r -and $r.PSObject.Properties.Name -contains 'failed') }
function AzArray([string[]]$A) {
    # a genuine JSON array ("[]" valid); null, blank or malformed output throws
    if ($A[0] -notin @('rest', 'ad') -and $A -notcontains '--subscription') { $A = @($A + @('--subscription', $SubId)) }
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --output json --only-show-errors 2>$errFile; $code = $LASTEXITCODE }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { throw "az $($A[0..([Math]::Min(3,$A.Count-1))] -join ' ') failed" }
    $t = ($out | Out-String).Trim()
    if (-not $t.StartsWith('[')) { throw "az $($A[0..([Math]::Min(3,$A.Count-1))] -join ' ') did not return a JSON array" }
    $arr = ConvertFrom-Json -InputObject $t -NoEnumerate
    if ($arr -isnot [System.Array]) { throw 'list output is not an array' }
    return ,$arr
}
function Lower($x) { return ([string]$x).ToLowerInvariant() }
function VaultState { return (Az-Json @('keyvault', 'show', '-n', $Vault, '-g', $Rg, '--query',
    '{public:properties.publicNetworkAccess,default:properties.networkAcls.defaultAction,bypass:properties.networkAcls.bypass,ips:properties.networkAcls.ipRules[].value,rbac:properties.enableRbacAuthorization}')) }
function IsClosed($s) { return ($null -ne $s -and $s.public -eq 'Disabled' -and $s.default -eq 'Deny' -and $s.bypass -eq 'None' -and $s.rbac -eq $true -and @($s.ips | Where-Object { $_ }).Count -eq 0) }
function SecretMeta($name) {
    # management plane: works while the vault is private and never returns a value. No '&' in this URL (az.cmd safe).
    $v = Az-Json @('rest', '--method', 'get', '--url', "https://management.azure.com$VaultId/secrets/${name}?api-version=$SecretApi", '--query',
        '{uri:properties.secretUriWithVersion,enabled:properties.attributes.enabled,created:properties.attributes.created,expires:properties.attributes.exp}') -AllowFail
    if (Failed $v) {
        if ([string]$v.error -match 'NotFound|SecretNotFound|was not found') { return $null }
        throw "could not read the metadata of $name"
    }
    if ($null -eq $v -or ([string]$v.uri -split '/')[-1] -notmatch '^[0-9a-f]{32}$') { throw "unexpected metadata for $name" }
    return [ordered]@{ version = ([string]$v.uri -split '/')[-1]; enabled = $v.enabled
                       created = [DateTimeOffset]::FromUnixTimeSeconds([long]$v.created).UtcDateTime
                       expires = $(if ($null -ne $v.expires) { [DateTimeOffset]::FromUnixTimeSeconds([long]$v.expires).UtcDateTime } else { $null }) }
}
function Versions($name) {
    # DATA plane, only inside the window (Officer role + this PC's IP): version metadata only, never a value
    $l = AzArray @('keyvault', 'secret', 'list-versions', '--vault-name', $Vault, '--name', $name, '--query',
                   '[].{id:id,created:attributes.created,expires:attributes.expires,enabled:attributes.enabled}')
    $out = @()
    foreach ($x in $l) {
        $vid = ([string]$x.id -split '/')[-1]
        if ($vid -notmatch '^[0-9a-f]{32}$' -or -not $x.created) { throw "unexpected version metadata for $name" }
        $out += [ordered]@{ version = $vid; created = ([datetime]$x.created).ToUniversalTime(); enabled = ($x.enabled -eq $true)
                            expires = $(if ($x.expires) { ([datetime]$x.expires).ToUniversalTime() } else { $null }) }
    }
    return ,$out
}
function SameExpiry($a, $b) {
    # review H3: the copy carries the source version's expiry (portal date picker: same day is enough); none <-> none
    if ($null -eq $a -or $null -eq $b) { return ($null -eq $a -and $null -eq $b) }
    return ([math]::Abs(($a - $b).TotalHours) -le 24)
}
function EnvVal($envList, $n) { $e = @($envList | Where-Object { $_ -and $_.name -eq $n }); if ($e.Count -eq 1 -and $e[0].PSObject.Properties['value']) { return [string]$e[0].value }; return $null }
function EnvHas($envList, $n) { return (@($envList | Where-Object { $_ -and $_.name -eq $n }).Count -gt 0) }
$JobPath = "/subscriptions/$SubId/resourceGroups/$Rt/providers/Microsoft.App/jobs/$Job"
function JobGet { return (Az-Json @('rest', '--method', 'get', '--url', "https://management.azure.com$JobPath`?api-version=$ArmApi")) }
function JobProblem($j, [hashtable]$Expect) {
    # $Expect: setting -> value for the read-key settings (versions and, after the pin, names); absent names must be absent
    $cfg = $j.properties.configuration; $c = @($j.properties.template.containers)
    $liveCron = $(if ($cfg.PSObject.Properties['scheduleTriggerConfig'] -and $cfg.scheduleTriggerConfig) { [string]$cfg.scheduleTriggerConfig.cronExpression } else { '' })
    if ($cfg.triggerType -ne 'Schedule' -or $liveCron -cne $Cron) { return 'schedule' }
    if ($c.Count -ne 1 -or $c[0].image -cne $CollectorImage) { return 'container or image' }
    if ([string]$j.identity.type -cne 'UserAssigned') { return 'identity type' }       # review H1 (rev 2)
    $envNames = @($c[0].env | Where-Object { $_ } | ForEach-Object { [string]$_.name })
    if (@($envNames | Sort-Object -Unique).Count -ne $envNames.Count) { return 'duplicate settings' }
    $ids = @($j.identity.userAssignedIdentities.PSObject.Properties.Name)
    if ($ids.Count -ne 1 -or (Lower $ids[0]) -ne (Lower $CollectorIdentity) -or [string]$j.identity.userAssignedIdentities.($ids[0]).clientId -ne $CollectorClient) { return 'identity' }
    foreach ($n in $Pins.Keys) { if ($n -notin $ChangeSettings -and (EnvVal $c[0].env $n) -cne $Pins[$n]) { return "setting $n" } }
    foreach ($n in $ChangeSettings) {
        if ($Expect.ContainsKey($n)) { if ((EnvVal $c[0].env $n) -cne $Expect[$n]) { return "setting $n" } }
        elseif (EnvHas $c[0].env $n) { return "setting $n present" }
    }
    foreach ($n in @('STUDIO_FAL_RENDER_SECRET_VERSION', 'STUDIO_FAL_RENDER_SECRET_NAME')) { if (EnvHas $c[0].env $n) { return "render setting $n" } }
    return $null
}
function JobSnap($j, [switch]$WithoutChange) {
    $copy = [ordered]@{ template = $j.properties.template; configuration = $j.properties.configuration; identity = $j.identity }
    $p = $copy | ConvertTo-Json -Depth 40 | ConvertFrom-Json
    if ($WithoutChange) { $p.template.containers[0].env = @($p.template.containers[0].env | Where-Object { $_.name -notin $ChangeSettings }) }
    return ($p | ConvertTo-Json -Depth 40 -Compress)
}
function VaultRelated($scope) {
    $raw = Lower $scope
    if ($raw -eq '/' -or $raw.StartsWith('/providers/microsoft.management/managementgroups')) { return $true }
    $s = $raw.TrimEnd('/'); $v = Lower $VaultId
    if (-not $s) { return $false }
    return ($v -eq $s -or $v.StartsWith("$s/") -or $s.StartsWith("$v/"))
}
function RoleList($assignee) {
    $arr = AzArray @('role', 'assignment', 'list', '--assignee', $assignee, '--all', '--include-inherited', '--query',
                     '[].{id:id,name:name,scope:scope,role:roleDefinitionName,principalId:principalId}')
    foreach ($x in $arr) { if ($null -eq $x -or -not $x.PSObject.Properties['scope'] -or -not $x.scope -or -not $x.id -or -not $x.principalId) { throw 'malformed role assignment' } }
    return ,$arr
}
function RolesFor($sp) {
    # direct, inherited and group-derived (transitive) vault-related assignments; fails closed
    $all = [System.Collections.Generic.List[object]]::new()
    foreach ($x in (RoleList $sp)) { $all.Add($x) }
    $g = Az-Json @('rest', '--method', 'post', '--url', "https://graph.microsoft.com/v1.0/servicePrincipals/$sp/getMemberGroups",
                   '--headers', 'Content-Type=application/json', '--body', '{"securityEnabledOnly":false}')
    if ($null -eq $g -or -not $g.PSObject.Properties['value'] -or $g.value -isnot [System.Array]) { throw 'could not read the identity''s group memberships as an array' }
    foreach ($id in @($g.value)) {
        if ($id -isnot [string] -or $id -notmatch '^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$') { throw 'malformed group membership' }
        foreach ($x in (RoleList $id)) { $all.Add($x) }
    }
    $script:GroupCount = @($g.value).Count
    return @($all | Where-Object { VaultRelated $_.scope })
}
# review H2: the signature includes WHO holds each assignment (the collector itself, or a group), so a group-derived or
# ancestor assignment can never pass for the collector's own direct grant
function RoleSig($roles) { return (@($roles | ForEach-Object { "$($_.role)@$(Lower ([string]$_.scope).TrimEnd('/'))@$(Lower $_.principalId)" } | Sort-Object) -join ';') }
function ExpectSig([string[]]$secrets, [string]$holder) { return (@($secrets | ForEach-Object { "Key Vault Secrets User@$(Lower "$VaultId/secrets/$_")@$(Lower $holder)" } | Sort-Object) -join ';') }
function IdSig($roles) { return (@($roles | ForEach-Object { Lower $_.id } | Sort-Object) -join ';') }
# review H4 (abc6b56): AzArray returns the array as ONE pipeline object (",$arr"); callers assign it and use its own Count,
# never @(AzArray ...) (that would count an empty list as 1) and never pipe a function's array output directly.
function OfficerCount { $l = AzArray @('role', 'assignment', 'list', '--scope', $VaultId, '--assignee', $OwnerOid, '--role', 'Key Vault Secrets Officer', '--query', '[].id'); return $l.Count }
function LockSet { $l = AzArray @('lock', 'list', '-g', $Rg, '--query', '[].{id:id,name:name,level:level,notes:notes}'); return ,$l }
function AssignCount($name) { $l = AzArray @('role', 'assignment', 'list', '--scope', $VaultId, '--query', "[?name=='$name'].id"); return $l.Count }
function LockSig($set) { return (@($set | Sort-Object id | ForEach-Object { "$(Lower $_.id)|$($_.level)|$($_.notes)" }) -join ';') }
function Save-Receipt($result) {
    $receipt.result = $result
    $receipt | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath $Rp -Encoding utf8NoBOM
    $rs = (Get-FileHash -LiteralPath $Rp -Algorithm SHA256).Hash.ToLower()
    "$rs  $(Split-Path $Rp -Leaf)" | Set-Content -LiteralPath "$Rp.sha256" -Encoding ascii
    return $rs
}
function SetEnv([string[]]$kv) { Az-Json (@('containerapp', 'job', 'update', '-g', $Rt, '-n', $Job, '--set-env-vars') + $kv + @('--query', 'id')) | Out-Null }
function Report($name, $ctr) {
    for ($i = 1; $i -le 4; $i++) {
        $lt = (& az containerapp job logs show -g $Rt -n $Job --subscription $SubId --execution $name --container $ctr --tail 40 --format text --only-show-errors 2>$null | Out-String)
        $line = @($lt -split "`n" | Where-Object { $_ -match '"job":\s*"collector"' }) | Select-Object -Last 1
        if ($line) { $t = $line.Trim(); try { return @{ line = $t; doc = (($t -replace '^[^{]*', '') | ConvertFrom-Json) } } catch { return @{ line = $t; doc = $null } } }
        Start-Sleep -Seconds 15
    }
    return @{ line = $null; doc = $null }
}
function GoodRun($doc) {
    # review H1: positive evidence that BOTH new credentials worked for THIS account. In ledger_evidence_source.rows():
    #  - falCalls is only reported after the billing key's account/billing read returned this account's fingerprint
    #    (another account's key returns early without diagnostics);
    #  - quiet_corroboration is only reported after the requests key proved it reads this account (_requests_key_bound);
    #  - listPriced comes from price reads made with the requests key.
    # Anything unread, unpriced, late or unverified is not good.
    if (-not $doc) { return $false }
    $names = @($doc.PSObject.Properties.Name)
    if ($names -notcontains 'recorded' -or $names -notcontains 'rows' -or ($names | Where-Object { $_ -in @('halted', 'refused', 'skipped') })) { return $false }
    if ($doc.recorded -isnot [long] -and $doc.recorded -isnot [int]) { return $false }
    if ([long]$doc.recorded -lt 1 -or [long]$doc.rows -ne [long]$doc.recorded) { return $false }
    if ($names -notcontains 'source' -or -not $doc.source) { return $false }
    $src = $doc.source; $sn = @($src.PSObject.Properties.Name)
    if ($sn -notcontains 'falCalls' -or [long]$src.falCalls -le 0) { return $false }
    if ($sn -notcontains 'quiet_corroboration' -or -not $src.quiet_corroboration) { return $false }
    if ($sn -notcontains 'listPriced' -or @($src.listPriced).Count -lt 1) { return $false }
    if ($sn | Where-Object { $_ -in @('unread', 'unpriced', 'late', 'requests_key') }) { return $false }
    return $true
}
function ExecUsesNew($name, [hashtable]$expect) {
    # review H1: proof that the execution ran with the new name and version settings (its own template, not the job's)
    $envs = Az-Json @('containerapp', 'job', 'execution', 'show', '-g', $Rt, '-n', $Job, '--job-execution-name', $name, '--query', 'properties.template.containers[0].env') -AllowFail
    if ((Failed $envs) -or $null -eq $envs) { return $false }
    foreach ($k in $expect.Keys) { if ((EnvVal $envs $k) -cne $expect[$k]) { return $false } }
    return $true
}
function Watch($since, [hashtable]$expect, $ctr) {
    # review H1 (rev 2/3): grade EVERY execution that starts in the 150 s after $since. Execution lists are read as genuine
    # JSON arrays; every run ID ever seen in the window is kept. PASS needs a successful, complete list read taken AFTER the
    # window closed (+30 s) in which every in-window run is finished and graded, >= 2 good and 0 bad. Timeout, an unreadable
    # list or evidence, or any unfinished run = not ok. Exceptions are the caller's to route through the settings rollback.
    $until = $since.AddSeconds(150); $graded = @{}; $seen = @{}; $runs = @(); $good = 0; $bad = 0; $t0 = Get-Date
    $finalOk = $false; $listFailures = 0
    while (((Get-Date) - $t0).TotalSeconds -lt 420) {
        Start-Sleep -Seconds 5
        $readAt = (Get-Date).ToUniversalTime()
        try { $list = AzArray @('containerapp', 'job', 'execution', 'list', '-g', $Rt, '-n', $Job, '--query',
                  '[].{name:name,status:properties.status,start:properties.startTime,end:properties.endTime}') }
        catch { $listFailures++; continue }
        $mine = @()
        foreach ($x in $list) {
            if ($null -eq $x -or -not $x.name -or -not $x.start) { throw 'malformed execution list' }
            $st = [datetime]::Parse($x.start).ToUniversalTime()
            if ($st -gt $since -and $st -le $until) { $mine += $x; $seen[$x.name] = $true }
        }
        foreach ($k in @($seen.Keys)) { if (@($mine | Where-Object { $_.name -eq $k }).Count -ne 1) { throw "run $k vanished from the execution list" } }
        foreach ($e in @($mine | Sort-Object { [datetime]::Parse($_.start) })) {
            if ($graded.ContainsKey($e.name) -or $e.status -notin $Terminal -or -not $e.end) { continue }
            $graded[$e.name] = $true
            $usesNew = ExecUsesNew $e.name $expect
            $rep = $(if ($e.status -eq 'Succeeded') { Report $e.name $ctr } else { @{ line = $null; doc = $null } })
            $ok = ($e.status -eq 'Succeeded' -and $usesNew -and (GoodRun $rep.doc))
            if ($ok) { $good++ } else { $bad++ }
            Say "run $($e.name) status=$($e.status) start=$($e.start) new settings=$usesNew good=$ok"
            if ($rep.line) { Say "    $($rep.line)" }
            $runs += [ordered]@{ execution = $e.name; status = $e.status; start = $e.start; usesNewSettings = $usesNew; report = $rep.line; good = $ok }
        }
        if ($bad -gt 0) { break }
        $ungraded = @($seen.Keys | Where-Object { -not $graded.ContainsKey($_) })
        if ($readAt -gt $until.AddSeconds(30) -and $ungraded.Count -eq 0) { $finalOk = $true; break }      # complete, post-window read
    }
    $pending = @($seen.Keys | Where-Object { -not $graded.ContainsKey($_) })
    return @{ good = $good; bad = $bad; pending = $pending; runs = $runs; seen = @($seen.Keys); listFailures = $listFailures; finalListComplete = $finalOk
              ok = ($finalOk -and $good -ge 2 -and $bad -eq 0 -and $pending.Count -eq 0 -and $graded.Count -eq $seen.Count) }
}
function RemoveGrant($id) {
    # review H4: delete one exact assignment; if the resource-group lock blocks it, the same lock window as the Officer
    # cleanup (whole lock set compared first, restore command recorded first, lock always restored and read back)
    $del = Az-Json @('role', 'assignment', 'delete', '--ids', $id) -AllowFail
    if (-not (Failed $del)) { return 'removed' }
    if ($locks0.Count -ne 1) { throw 'old grant delete refused' }
    $lk = $locks0[0]
    if ((LockSig (LockSet)) -cne (LockSig $locks0)) { throw 'the resource-group lock is not exactly the one recorded in phase 1' }
    $restoreCmd = "az lock create -g $Rg -n $($lk.name) --lock-type $($lk.level)"
    if ($lk.notes) { $restoreCmd += ' --notes "' + [string]$lk.notes + '"' }
    if ($receipt.rollback -notcontains $restoreCmd) { $receipt.rollback += @($restoreCmd) }
    $script:lockRestoreNeeded = $true
    $null = Save-Receipt 'IN_PROGRESS (lock window for an old grant)'
    $result = $null
    try {
        Az-Json @('lock', 'delete', '--ids', $lk.id) -AllowFail | Out-Null
        Az-Json @('role', 'assignment', 'delete', '--ids', $id) | Out-Null
        $result = 'removed (lock window)'
    } finally {
        $lsNow = LockSet
        if (@($lsNow | Where-Object { $_.id -eq $lk.id }).Count -eq 0) {
            $a = @('lock', 'create', '-g', $Rg, '-n', $lk.name, '--lock-type', $lk.level)
            if ($lk.notes) { $a += @('--notes', $lk.notes) }
            Az-Json $a | Out-Null
        }
        if ((LockSig (LockSet)) -cne (LockSig $locks0)) { throw 'the resource-group lock was not restored exactly' }
    }
    return $result
}


$receipt = [ordered]@{ step = 'p11k8-collector-move'; utc = $Stamp; job = $Job; rollback = @() }

# ------------------------------------------------------------------ phase 1 (read-only)
try {
Say "== P11k8 PHASE 1 (read-only). Log: $Log =="
if ((az account show --subscription $SubId --query id -o tsv) -ne $SubId) { Stop-Here 'cannot read the Video Render subscription' }
if (-not $CollectorImage) { Stop-Here 'no PASS P11k1 receipt in this folder' }
$s0 = VaultState
if (-not (IsClosed $s0)) { Stop-Here 'the vault is not private in RBAC mode with no IP rules' }
foreach ($p in $Pairs) {
    $t = SecretMeta $p.team
    if (-not $t) { Stop-Here "secret $($p.team) not found" }
    Say "$($p.team): current $($t.version) enabled=$($t.enabled) expires $(if ($t.expires) { $t.expires.ToString('yyyy-MM-dd') } else { 'none' })"
    if ($t.version -cne $p.newVersion -or $t.enabled -ne $true -or -not $t.expires -or $t.expires -le (Get-Date).ToUniversalTime().AddDays(1)) {
        Stop-Here "$($p.team) is not the checked P11k7 version $($p.newVersion.Substring(0,8)) (enabled, future expiry)" }
}
$j0 = JobGet
$expect0 = @{}; foreach ($p in $Pairs) { $expect0[$p.versionSetting] = $p.teamVersion }
$bad = JobProblem $j0 $expect0
if ($bad) { Stop-Here "the collector job is not the approved workload ($bad)" }
$Principal = [string]$j0.identity.userAssignedIdentities.(@($j0.identity.userAssignedIdentities.PSObject.Properties.Name)[0]).principalId
$Container = [string]$j0.properties.template.containers[0].name
$snap0 = JobSnap $j0
Say "$Job approved workload verified (Schedule every minute, P11k1 image $(($CollectorImage -split '@')[1].Substring(7,12))..., identity principal $Principal, old pinned versions, no name settings)"
$r0 = @(RolesFor $Principal)
Say "collector vault access (direct, inherited and via $($script:GroupCount) groups): $(RoleSig $r0)"
$want0 = ExpectSig (@($Pairs | ForEach-Object { $_.personal }) + @($Pairs | ForEach-Object { $_.team })) $Principal
if ((RoleSig $r0) -cne $want0) { Stop-Here 'the collector''s vault access is not exactly its own four direct Secrets User grants' }
$OldGrants = @($r0 | Where-Object { $_.scope -match '/secrets/fal-(billing|requests)-read/?$' } | ForEach-Object { [string]$_.id })
if ($OldGrants.Count -ne 2) { Stop-Here 'could not identify exactly the two personal-secret grants' }
$locks0 = LockSet
if ($locks0.Count -gt 1) { Stop-Here "unexpected locks on $Rg ($($locks0.Count))" }
if ($locks0.Count -eq 1 -and (Lower $locks0[0].id) -ne (Lower "/subscriptions/$SubId/resourceGroups/$Rg/providers/Microsoft.Authorization/locks/$($locks0[0].name)")) {
    Stop-Here "the lock on $Rg is not a resource-group-level lock" }
$receipt.before = [ordered]@{ collectorImage = $CollectorImage; collectorPrincipal = $Principal; collectorRoles = $r0; oldGrants = $OldGrants; locks = $locks0 }
} catch { Stop-Here "phase 1 could not complete: $($_.Exception.Message)" }
if ($CheckOnly) { Say 'PHASE 1 PASS (check only). Nothing changed.'; exit 0 }
Say 'PHASE 1 PASS.'

# ------------------------------------------------------------------ phase 2: move the collector
$moved = $false; $oldRemoved = $false; $watch = $null; $rolledBack = $null; $errorText = $null; $script:lockRestoreNeeded = $false
try {
    $j1 = JobGet
    if ((JobSnap $j1) -cne $snap0) { throw 'the collector job changed since phase 1' }
    if ((IdSig (RolesFor $Principal)) -cne (IdSig $r0)) { throw 'the collector''s vault access changed since phase 1' }
    $settingsNew = @(); $settingsOld = @()
    foreach ($p in $Pairs) { $settingsNew += @("$($p.nameSetting)=$($p.team)", "$($p.versionSetting)=$($p.newVersion)"); $settingsOld += "$($p.versionSetting)=$($p.teamVersion)" }
    $receipt.rollback += @("az containerapp job update -g $Rt -n $Job --remove-env-vars $(@($Pairs | ForEach-Object { $_.nameSetting }) -join ' ') --set-env-vars $($settingsOld -join ' ')")
    $expect2 = @{}; foreach ($p in $Pairs) { $expect2[$p.nameSetting] = $p.team; $expect2[$p.versionSetting] = $p.newVersion }
    $receipt.pin = [ordered]@{ settings = $settingsNew }
    $null = Save-Receipt 'IN_PROGRESS (settings change)'
    # from the settings change on, ANY failure (update, read-back, watch) takes the same verified rollback
    $watch = @{ ok = $false; good = 0; bad = 0; pending = @() }
    try {
        SetEnv $settingsNew
        $pinAt = (Get-Date).ToUniversalTime()
        $receipt.pin.at = $pinAt.ToString('o')
        $j2 = JobGet
        $bad2 = JobProblem $j2 $expect2
        $only = ((JobSnap $j2 -WithoutChange) -ceq (JobSnap $j1 -WithoutChange))
        Say "collector settings: team names and versions set and workload unchanged = $(-not $bad2) $(if ($bad2) { "($bad2)" }); only those 4 settings changed = $only"
        if ($bad2 -or -not $only) { throw 'the collector read-back differs after the settings change' }
        $null = Save-Receipt 'IN_PROGRESS (watching the collector on the team secrets)'
        $watch = Watch ($pinAt.AddSeconds(20)) $expect2 $Container       # every run that starts 20-170 s after the change
    } catch { $watch = @{ ok = $false; error = $_.Exception.Message; good = $watch.good; bad = $watch.bad; pending = @($watch.pending) } }
    $receipt.watch = $watch
    Say "watch: good=$($watch.good) bad=$($watch.bad) unfinished=$(@($watch.pending).Count) complete final list=$(if ($watch.ContainsKey('finalListComplete')) { $watch.finalListComplete } else { $false })$(if ($watch.ContainsKey('error')) { " error=$($watch.error)" }) (need >= 2 good, 0 bad, 0 unfinished)"
    if (-not $watch.ok) {
        Say 'the collector did not read the team secrets cleanly: putting the 4 settings back (personal grants kept)'
        try {
            Az-Json (@('containerapp', 'job', 'update', '-g', $Rt, '-n', $Job, '--remove-env-vars') + @($Pairs | ForEach-Object { $_.nameSetting }) + @('--set-env-vars') + $settingsOld + @('--query', 'id')) | Out-Null
            $jb = JobGet
            $rolledBack = (-not (JobProblem $jb $expect0) -and (JobSnap $jb -WithoutChange) -ceq (JobSnap $j1 -WithoutChange))
        } catch { $rolledBack = $false }
        Say "settings put back exactly as in phase 1 = $rolledBack"
        throw "collector watch failed on the team secrets (HOLD: personal grants kept; settings restored = $rolledBack)"
    }
    $moved = $true
    # review H2 (rev 2): immediately before removal the job must still be exactly the verified new configuration
    $jx = JobGet
    if ((JobProblem $jx $expect2) -or (JobSnap $jx -WithoutChange) -cne (JobSnap $j1 -WithoutChange)) { throw 'the collector configuration drifted after the watch (stopped before removing grants)' }
    # the collector's access must still be exactly its own four direct grants, the personal ones with the phase-1 IDs
    $r2 = @(RolesFor $Principal)
    if ((RoleSig $r2) -cne $want0) { throw 'the collector''s vault access is not exactly the expected four direct grants' }
    foreach ($id in $OldGrants) { if (@($r2 | Where-Object { (Lower $_.id) -eq (Lower $id) -and (Lower $_.principalId) -eq (Lower $Principal) }).Count -ne 1) { throw 'a phase-1 grant is no longer the collector''s own direct grant' } }
    $receipt.rollback += @($Pairs | ForEach-Object { "re-create: az role assignment create --assignee-object-id $Principal --assignee-principal-type ServicePrincipal --role 'Key Vault Secrets User' --scope $VaultId/secrets/$($_.personal)" })
    $null = Save-Receipt 'IN_PROGRESS (removing the personal-secret grants)'
    $removal = [ordered]@{}
    foreach ($id in $OldGrants) { $removal[$id] = RemoveGrant $id }
    $receipt.oldGrantRemoval = $removal
    $r3 = @(RolesFor $Principal)
    $lockAfter = ((LockSig (LockSet)) -ceq (LockSig $locks0))
    $jz = JobGet
    $jobAfter = (-not (JobProblem $jz $expect2) -and (JobSnap $jz -WithoutChange) -ceq (JobSnap $j1 -WithoutChange))
    $oldRemoved = ((RoleSig $r3) -ceq (ExpectSig @($Pairs | ForEach-Object { $_.team }) $Principal) -and $lockAfter -and $jobAfter)
    Say "collector role assignments now: $(RoleSig $r3); exactly its own two grants on the team secrets = $oldRemoved; lock unchanged = $lockAfter; job still the verified configuration = $jobAfter"
    $receipt.collectorRolesAfter = $r3
} catch {
    $errorText = $_.Exception.Message
    Say "ERROR: $errorText"
}
# review H3 (rev 3): the qualification is part of the SHA-stamped receipt
$receipt.passScope = 'configuration'
$receipt.effectiveIsolation = 'pending'
$receipt.note = 'PASS = configuration and role-assignment state proven; Key Vault can take up to about 10 minutes to stop honouring a removed assignment; effective isolation is NOT proven by this receipt and must be confirmed separately.'
$receipt.error = $errorText; $receipt.moved = $moved; $receipt.oldGrantsRemoved = $oldRemoved; $receipt.settingsRolledBack = $rolledBack
$pass = ($moved -and $oldRemoved -and -not $errorText)
$rs = Save-Receipt $(if ($pass) { 'PASS' } else { 'CHECK' })
Say "receipt $(Split-Path $Rp -Leaf) sha256=$rs"
if ($pass) { Say "RESULT: PASS (configuration). The collector reads the team secrets; its role assignments on your personal secrets are removed (Key Vault can take ~10 min to enforce). Tell Claude 'done'." }
elseif ($rolledBack) { Say "RESULT: CHECK / HOLD - settings put back to the old pins, which use the ROTATED (dead) team billing key: the collector is NOT healthy. Tell Claude 'done'." }
else { Say "RESULT: $($receipt.result). Tell Claude 'done'." }
