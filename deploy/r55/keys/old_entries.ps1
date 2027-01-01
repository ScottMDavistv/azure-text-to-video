#Requires -Version 7
<#
R258: take the four Fal entries out of use that today's app does not need. One program, three changes, each on its own day and
with ADMIN's own approval of exactly this file, the plan file and their hashes.

DEFAULT IS A DRY RUN. It reads, says what it would do, writes a plan file with its SHA-256, and changes nothing:
  pwsh -File .\old_entries.ps1 -Step rights      1. take away the last four read rights
  pwsh -File .\old_entries.ps1 -Step off         2. switch the four entries off
  pwsh -File .\old_entries.ps1 -Step delete      3. delete them, at the earliest a full day after they were switched off
The change itself:   ... -Step <same> -Apply -Plan <file> -Sha256 <its reviewed hash> -LedgerStopped
The way back:        ... -Step <same> -Undo  -Plan <receipt of that change> -Sha256 <its hash>

-LedgerStopped: ADMIN has looked in Studio; both stops of the ledger are set and no video is being built. This program
cannot see that and does not claim to.

What holds for every change:
  - All facts are read again and must be exactly those of the reviewed plan. Anything else: stop, nothing is changed.
  - Any program that names one of the four, or that would use an old name because its own setting is missing: stop.
  - Any other reader than the four known ones: stop.
  - Each single change is written into the receipt before it is sent, is sent once, and is read back.
  - A missing or unclear answer stops the run. Nothing is repeated or taken back by itself.
What it can never touch: any other entry. The four names are written here, and the entries in use are checked to be there, on,
and readable by their own job. It never reads a value, never opens the vault's network, and never ends a key at Fal.

Limits: from outside the vault's network only the present version of an entry can be switched off; an older version stays as it
is, but nobody has a right to read it after step 1, and step 3 removes all. Step 3 needs the vault's own address: if it is
not reachable, the program stops and changes nothing. The older vault kv-v43-7adb5497afca is not part of this.
#>
param([Parameter(Mandatory)][ValidateSet('rights', 'off', 'delete')][string]$Step, [switch]$Apply, [switch]$Undo, [string]$Plan, [string]$Sha256, [switch]$LedgerStopped)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
if ($Apply -and $Undo) { throw 'Use -Apply or -Undo, not both' }
if (($Apply -or $Undo) -and (-not $Plan -or $Sha256 -cnotmatch '^[0-9a-f]{64}$')) { throw 'a change needs -Plan and -Sha256' }
if (-not ($Apply -or $Undo) -and ($Plan -or $Sha256)) { throw 'a dry run takes no file' }
if ($Apply -and -not $LedgerStopped) { throw 'ADMIN must have looked in Studio first: -LedgerStopped' }

$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rg = 'rg-video-render-prod-foundation'; $Vault = 'kv-vr-prod-41fbffdc'
$Arm = 'https://management.azure.com'
$VaultId = "/subscriptions/$SubId/resourceGroups/$Rg/providers/Microsoft.KeyVault/vaults/$Vault"
$Old = [ordered]@{ 'fal-render' = 'id-v501-prod-render'; 'fal-billing-read' = 'id-v501-prod-settlement'; 'fal-requests-read' = 'id-v501-prod-settlement'; 'team-fal-render' = 'id-vr-prod-lane-long' }
$InUse = [ordered]@{ 'teams-fal-happy-render' = 'id-vr-prod-lane-long'; 'team-fal-billing-read' = 'id-vr-prod-ledger-collector'; 'team-fal-requests-read' = 'id-vr-prod-ledger-collector'; 'fal-adopter-read' = 'id-vr-prod-lv-adopter' }
$Reader = '4633458b-17de-408a-b874-0445c86b69e6'                # Azure's built-in role "Key Vault Secrets User"
# The names a program uses by itself when its own setting is missing. The three 5.0.1 jobs have no settings at all.
$Needs = [ordered]@{ 'STUDIO_FAL_RENDER_SECRET_VERSION' = 'STUDIO_FAL_RENDER_SECRET_NAME'; 'STUDIO_FAL_BILLING_SECRET_VERSION' = 'STUDIO_FAL_BILLING_SECRET_NAME'; 'STUDIO_FAL_REQUESTS_SECRET_VERSION' = 'STUDIO_FAL_REQUESTS_SECRET_NAME'
                     'STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION' = 'STUDIO_FAL_COLLECTOR_BILLING_SECRET_NAME'; 'STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_VERSION' = 'STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_NAME' }
$OldJobs = @('job-v501-prod-render', 'job-v501-prod-settlement', 'job-r51-api-probe')
$Stamp = [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfffZ')
$Guid = '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$'

function Ask-Az([string[]]$A) {
    # on Windows az is a batch file: no brackets, quotes, "&" or "%" may be in an argument
    foreach ($x in $A) { if ($x -match '[()&|<>^%"'']') { throw 'an argument that az cannot take on Windows; nothing was sent' } }
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --output json --only-show-errors 2>$errFile; $code = $LASTEXITCODE }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { throw "az $($A[0..([Math]::Min(2, $A.Count - 1))] -join ' ') failed (exit $code; its text is not printed)" }
    $t = ($out | Out-String).Trim()
    if (-not $t) { return $null }
    try { $r = ConvertFrom-Json -InputObject $t -AsHashtable -NoEnumerate } catch { throw "az $($A[0]): the answer could not be read" }
    if ($r -is [array]) { return , $r }                               # PowerShell would take a list apart
    return $r
}
function List([string[]]$A) { $r = Ask-Az $A; if ($r -isnot [array]) { throw "az $($A[0..1] -join ' '): no list was answered" }; return , $r }
function Get-Arm([string]$Path, [string]$Api) {
    $r = Ask-Az @('rest', '--method', 'get', '--url', "$Arm$Path`?api-version=$Api")
    if ($r -isnot [System.Collections.IDictionary]) { throw 'an unreadable answer of Azure' }
    return $r
}
function Norm($s) { return ([string]$s).TrimEnd('/').ToLowerInvariant() }
function Has($d, [string]$k) { return ($d -is [System.Collections.IDictionary] -and $d.Contains($k) -and $null -ne $d[$k]) }

function Read-Entry([string]$Name, [string]$Id) {
    # The management side shows names, versions and dates, never a value
    $all = Get-Arm "$VaultId/secrets/$Name" '2023-07-01'
    if ($all['name'] -cne $Name -or -not (Has $all 'properties') -or -not (Has $all['properties'] 'attributes')) { throw "$Name : not complete" }
    $ver = ([string]$all['properties']['secretUriWithVersion'] -split '/')[-1]; $on = $all['properties']['attributes']['enabled']
    if ($ver -cnotmatch '^[0-9a-f]{32}$' -or $on -isnot [bool]) { throw "$Name : not complete" }
    return [ordered]@{ version = $ver; enabled = $on }
}
$script:Roles = @{}
function Can-Read([string]$Role) {
    # what the role may do decides, never its name
    if (-not $script:Roles.ContainsKey($Role)) {
        $p = (Get-Arm $Role '2022-04-01')['properties']['permissions']; $read = 'Microsoft.KeyVault/vaults/secrets/getSecret/action'
        if ($p -isnot [array]) { throw 'a role could not be read' }
        $script:Roles[$Role] = [bool]@($p | Where-Object { $g = $_; @($g['dataActions'] | Where-Object { $_ -and $read -like $_ }).Count -and -not @($g['notDataActions'] | Where-Object { $_ -and $read -like $_ }).Count }).Count
    }
    return $script:Roles[$Role]
}
function Read-Facts {
    $sub = Ask-Az @('account', 'show', '--subscription', $SubId)
    if ($sub['id'] -cne $SubId) { throw 'another subscription' }
    $v = (Get-Arm $VaultId '2023-07-01')['properties']
    if ($v['enableRbacAuthorization'] -ne $true -or $v['enableSoftDelete'] -ne $true) { throw 'the vault does not use roles and soft delete; stop and report' }

    $who = @{}                                                       # the identity behind each principal
    foreach ($r in (List @('resource', 'list', '--subscription', $SubId, '--resource-type', 'Microsoft.ManagedIdentity/userAssignedIdentities'))) {
        $i = Get-Arm $r['id'] '2023-01-31'
        if ($i['properties']['principalId'] -cnotmatch $Guid) { throw 'an identity could not be read' }
        $who[$i['properties']['principalId']] = $r['name']
    }
    $entries = [ordered]@{}; $rights = [ordered]@{}; $wide = @()
    foreach ($n in @($Old.Keys) + @($InUse.Keys)) {
        try { $entries[$n] = Read-Entry $n } catch { if ($Step -ceq 'delete' -and $Undo -and $Old.Contains($n)) { $entries[$n] = $null } else { throw } }
        $rights[$n] = @()
        $here = Norm "$VaultId/secrets/$n"
        foreach ($x in (List @('role', 'assignment', 'list', '--scope', "$VaultId/secrets/$n", '--subscription', $SubId, '--include-inherited'))) {
            if (-not (Has $x 'id') -or -not (Has $x 'scope') -or -not (Has $x 'principalId') -or -not (Has $x 'roleDefinitionId')) { throw 'an incomplete right' }
            $name = $(if ($who.ContainsKey([string]$x['principalId'])) { $who[[string]$x['principalId']] } else { 'not one of our identities' })
            $row = [ordered]@{ id = $x['id']; principalId = $x['principalId']; principalType = $x['principalType']; identity = $name; role = ([string]$x['roleDefinitionId'] -split '/')[-1] }
            if ((Norm $x['scope']) -ceq $here) { $rights[$n] += $row }
            elseif (Can-Read ([string]$x['roleDefinitionId'])) { $wide += "$($x['roleDefinitionName']) at a wider scope for $($row['principalType'])" }
        }
        $rights[$n] = @($rights[$n] | Sort-Object { $_['id'] })
    }
    # with a right on the whole vault a program could read the old entries without a right on them. A group can hold programs
    $others = @($wide | Where-Object { $_ -notlike '* for User' } | Sort-Object -Unique)
    if ($others.Count) { throw "somebody else than a person can read values from a wider scope ($($others -join '; ')); stop and report" }
    foreach ($n in $InUse.Keys) {
        if ($entries[$n]['enabled'] -ne $true) { throw "$n is in use and not switched on; stop and report" }
        if (-not @($rights[$n] | Where-Object { $_['identity'] -ceq $InUse[$n] -and $_['role'] -ceq $Reader }).Count) { throw "$n : its own job cannot read it; stop and report" }
    }

    $programs = [ordered]@{}; $found = @{}
    foreach ($type in @('Microsoft.App/containerApps', 'Microsoft.App/jobs')) {
        foreach ($r in (List @('resource', 'list', '--subscription', $SubId, '--resource-type', $type))) {
            $name = [string]$r['name']
            $p = (Get-Arm $r['id'] '2024-03-01')['properties']
            if (-not (Has $p 'template') -or -not (Has $p['template'] 'containers')) { throw "$name : its definition could not be read" }
            $cfg = $p['configuration']
            if (Has $cfg 'secrets') { foreach ($s in $cfg['secrets']) { if (Has $s 'keyVaultUrl') { foreach ($n in $Old.Keys) { if (([string]$s['keyVaultUrl'] -split '/') -ccontains $n -and ([string]$s['keyVaultUrl']).Contains("//$Vault.")) { throw "$name still uses $n" } } } } }
            $uses = @(); $templates = @($p['template'])
            if ($type -ceq 'Microsoft.App/containerApps') {        # an older revision can still run, with its own settings
                $revs = Get-Arm "$($r['id'])/revisions" '2024-03-01'
                if ($revs['value'] -isnot [array] -or (Has $revs 'nextLink')) { throw "$name : its list of revisions is not complete" }
                foreach ($v in $revs['value']) {
                    if (-not (Has $v 'properties') -or $v['properties']['active'] -isnot [bool]) { throw "$name : a revision could not be read" }
                    if ($v['properties']['active']) { if (-not (Has $v['properties'] 'template') -or -not (Has $v['properties']['template'] 'containers')) { throw "$name : a revision could not be read" }; $templates += $v['properties']['template'] }
                }
            }
            foreach ($t in $templates) { foreach ($c in @($t['containers']) + @($(if (Has $t 'initContainers') { $t['initContainers'] }))) {
                if ($null -eq $c) { continue }
                $e = @{}; if (Has $c 'env') { foreach ($x in $c['env']) { $e[[string]$x['name']] = $(if (Has $x 'value') { [string]$x['value'] } else { '' }) } }
                if ($e.ContainsKey('STUDIO_FAL_VAULT_NAME') -and $e['STUDIO_FAL_VAULT_NAME'] -cne $Vault) { continue }       # the older vault
                foreach ($k in $e.Keys) { if ($Old.Contains($e[$k])) { throw "$name still names $($e[$k])" } }
                foreach ($k in $Needs.Keys) { if ($e.ContainsKey($k)) { if (-not $e.ContainsKey($Needs[$k]) -or -not $InUse.Contains($e[$Needs[$k]])) { throw "$name has no present name in $($Needs[$k]) and would use an old entry" }; $uses += $e[$Needs[$k]] } }
            } }
            if ($OldJobs -ccontains $name) {
                $found[$name] = $true
                if ($cfg['triggerType'] -cne 'Manual') { throw "$name can start by itself" }
                $runs = Get-Arm "$($r['id'])/executions" '2024-03-01'
                if ($runs['value'] -isnot [array] -or (Has $runs 'nextLink')) { throw "$name : its list of runs is not complete" }
                if (@($runs['value'] | Where-Object { $_['properties']['status'] -cnotin @('Succeeded', 'Failed', 'Stopped') }).Count) { throw "$name has a run that is not over" }
            }
            if ($uses.Count) { $programs[$name] = @($uses | Sort-Object -Unique) }
        }
    }
    foreach ($n in $InUse.Keys) { if ($n -cne 'fal-adopter-read' -and -not @($programs.Values | Where-Object { $_ -ccontains $n }).Count) { throw "no program names $n; stop and report" } }
    return [ordered]@{ entries = $entries; rights = $rights; programs = $programs; oldJobsThatExist = @($found.Keys | Sort-Object); people = @($wide | Sort-Object -Unique) }
}
function Text($d) { return ($d | ConvertTo-Json -Depth 12 -Compress) }
function Save($Path, $Doc) { $Doc | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath $Path -Encoding utf8NoBOM; return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant() }
function Load([string]$Kind) {
    $bytes = [System.IO.File]::ReadAllBytes((Resolve-Path -LiteralPath $Plan).Path)
    if ([System.Convert]::ToHexString([System.Security.Cryptography.SHA256]::HashData($bytes)).ToLowerInvariant() -cne $Sha256) { throw 'the file is not the approved one' }
    $d = [System.Text.Encoding]::UTF8.GetString($bytes) | ConvertFrom-Json -AsHashtable -DateKind String
    if ($d['kind'] -cne $Kind -or $d['step'] -cne $Step -or $d['vault'] -cne $VaultId) { throw "the file is not a $Kind of this step" }
    return $d
}
function Only-Old([string]$Name) { if (-not $Old.Contains($Name)) { throw 'not one of the four; nothing was sent' } }
function Set-Entry([string]$Name, [bool]$On) {
    Only-Old $Name
    $f = [System.IO.Path]::GetTempFileName()
    try {
        @{ properties = @{ attributes = @{ enabled = $On } } } | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $f -Encoding utf8NoBOM
        Ask-Az @('rest', '--method', 'patch', '--url', "$Arm$VaultId/secrets/$Name`?api-version=2023-07-01", '--headers', 'Content-Type=application/json', '--body', "@$f") | Out-Null
    } finally { Remove-Item $f -ErrorAction SilentlyContinue }
}

$mode = $(if ($Apply) { 'APPLY' } elseif ($Undo) { 'UNDO' } else { 'DRY RUN, nothing changes' })
Write-Host "Step: $Step. Mode: $mode"
$file = $(if ($Apply) { Load 'plan' } elseif ($Undo) { Load 'receipt' } else { $null })
$facts = Read-Facts

# What this step would do, from the facts alone
$todo = @()
foreach ($n in $Old.Keys) {
    $r = @($facts['rights'][$n])
    if ($Undo) { continue }
    if ($Step -ceq 'rights') {
        if ($r.Count -ne 1 -or $r[0]['identity'] -cne $Old[$n] -or $r[0]['role'] -cne $Reader -or $r[0]['principalType'] -cne 'ServicePrincipal') { throw "$n : its readers are not exactly the known one; stop and report" }
        $todo += [ordered]@{ entry = $n; what = "take the read right of $($Old[$n])"; right = $r[0]; state = 'planned' }
    } else {
        if ($r.Count) { throw "$n can still be read; step rights comes first" }
        if ($Step -ceq 'off') { $todo += [ordered]@{ entry = $n; what = 'switch off'; version = $facts['entries'][$n]['version']; state = $(if ($facts['entries'][$n]['enabled']) { 'planned' } else { 'already so' }) } }
        else {
            if ($facts['entries'][$n]['enabled']) { throw "$n is still on; step off comes first" }
            $todo += [ordered]@{ entry = $n; what = 'delete'; version = $facts['entries'][$n]['version']; state = 'planned' }
        }
    }
}
if ($Step -ceq 'delete' -and -not $Undo) {
    foreach ($t in $todo) {
        $a = (Get-Arm "$VaultId/secrets/$($t['entry'])" '2023-07-01')['properties']['attributes']
        if (-not (Has $a 'updated') -or [DateTimeOffset]::UtcNow - [DateTimeOffset]::FromUnixTimeSeconds([long]$a['updated']) -lt [TimeSpan]::FromHours(24)) { throw "$($t['entry']) was switched off less than a full day ago" }
    }
}
foreach ($n in $facts['programs'].Keys) { Write-Host "  uses: $n -> $($facts['programs'][$n] -join ', ')" }
foreach ($x in $facts['people']) { Write-Host "  also: $x" }
if (-not ($Apply -or $Undo)) {
    foreach ($t in $todo) { Write-Host "  would: $($t['entry']): $($t['what']) ($($t['state']))" }
    $path = Join-Path (Get-Location) "r258-$Step-plan-$Stamp.json"
    $h = Save $path ([ordered]@{ kind = 'plan'; step = $Step; vault = $VaultId; at = $Stamp; facts = $facts; todo = $todo })
    Write-Host "Plan: $path"; Write-Host "SHA-256: $h"; Write-Host 'DONE, nothing was changed'
    return
}
if ($Apply) {
    if ([DateTime]::UtcNow - [DateTime]::ParseExact($file['at'], 'yyyyMMddTHHmmssfffZ', [cultureinfo]::InvariantCulture, 'AssumeUniversal,AdjustToUniversal') -gt [TimeSpan]::FromHours(24)) { throw 'the plan is more than a day old; make a new one' }
    if ((Text $file['facts']) -cne (Text (Text $facts | ConvertFrom-Json -AsHashtable))) { throw 'something differs from the reviewed plan; nothing was changed. Make a new plan' }
} else {
    $todo = @(foreach ($t in $file['todo']) { if ($t['state'] -ceq 'done') { $t['state'] = 'planned'; $t } elseif ($t['state'] -cnotin @('already so', 'planned')) { throw "$($t['entry']): the receipt does not say how that change ended; stop and report" } })
}
if ($Step -ceq 'delete') {
    # the vault's own side: names only. Not reachable from here means stop, before anything is sent
    $seen = List @('keyvault', 'secret', $(if ($Undo) { 'list-deleted' } else { 'list' }), '--vault-name', $Vault, '--query', '[].name')
    foreach ($t in $todo) { if ($seen -cnotcontains $t['entry']) { throw "$($t['entry']) was not found in the vault's own list; nothing was changed" } }
}

$receipt = [ordered]@{ kind = $(if ($Apply) { 'receipt' } else { 'undo-receipt' }); step = $Step; vault = $VaultId; at = $Stamp; from = $Sha256; facts = $facts; todo = $todo }
$path = Join-Path (Get-Location) "r258-$Step-$($receipt['kind'])-$Stamp.json"
try {
    foreach ($t in $todo) {
        $n = $t['entry']; Only-Old $n
        if ($t['state'] -ceq 'already so') { continue }
        $t['state'] = 'sent, end not known'; Save $path $receipt | Out-Null
        switch ($Step) {
            'rights' {
                $right = $t['right']
                if ($Apply) { Ask-Az @('role', 'assignment', 'delete', '--ids', $right['id'], '--subscription', $SubId) | Out-Null }
                else { Ask-Az @('role', 'assignment', 'create', '--assignee-object-id', $right['principalId'], '--assignee-principal-type', 'ServicePrincipal', '--role', $right['role'], '--scope', "$VaultId/secrets/$n", '--subscription', $SubId) | Out-Null }
                foreach ($i in 1..12) {                                # Azure can show the old list for some seconds. Only the reading is repeated
                    $here = @(List @('role', 'assignment', 'list', '--scope', "$VaultId/secrets/$n", '--subscription', $SubId) | ForEach-Object { $_ } | Where-Object { (Norm $_['scope']) -ceq (Norm "$VaultId/secrets/$n") })
                    $good = $(if ($Apply) { $here.Count -eq 0 } else { $here.Count -eq 1 -and $here[0]['principalId'] -ceq $right['principalId'] })
                    if ($good) { break }
                    Start-Sleep -Seconds $(if ($env:R258_TEST -ceq '1') { 0 } else { 5 })
                }
            }
            'off' { Set-Entry $n ([bool]$Undo); $e = Read-Entry $n; $good = ($e['enabled'] -eq [bool]$Undo -and $e['version'] -ceq $t['version']) }
            'delete' {
                Ask-Az @('keyvault', 'secret', $(if ($Undo) { 'recover' } else { 'delete' }), '--vault-name', $Vault, '--name', $n, '--query', 'id') | Out-Null
                $gone = $false
                foreach ($i in 1..12) {                                # the vault needs some seconds
                    $names = List @('keyvault', 'secret', $(if ($Undo) { 'list' } else { 'list-deleted' }), '--vault-name', $Vault, '--query', '[].name')
                    if ($names -ccontains $n) { $gone = $true; break }
                    Start-Sleep -Seconds $(if ($env:R258_TEST -ceq '1') { 0 } else { 5 })
                }
                $good = $gone
            }
        }
        if (-not $good) { $t['state'] = 'different after the change'; throw "$n : the read-back does not match; stop and report, do not repeat" }
        $t['state'] = 'done'; Write-Host "  $n : done and read back"
    }
    # the entries in use are untouched: the same facts as before, for them
    foreach ($n in $InUse.Keys) { if ((Text (Read-Entry $n)) -cne (Text $facts['entries'][$n])) { throw "$n changed meanwhile; stop and report" } }
} finally { Write-Host "Receipt: $path"; Write-Host "SHA-256: $(Save $path $receipt)" }
Write-Host 'DONE'
if ($Step -ceq 'delete' -and $Apply) { Write-Host 'Deleted entries can be recovered for 90 days. ADMIN ends the old keys in Fal himself; that is final.' }
