#Requires -Version 7.5
<#
R258: take the four Fal entries out of use that today's app does not need. One program, three changes, each on its own day and
each with ADMIN's own approval of exactly this file, its plan file and their hashes.

DEFAULT IS A DRY RUN. It reads, says what it would do, writes a plan file with its SHA-256, and changes nothing:
  pwsh -File .\old_entries.ps1 -Step rights                                   1. take away the last four read rights
  pwsh -File .\old_entries.ps1 -Step off    -RightsReceipt <file>             2. switch the four entries off
  pwsh -File .\old_entries.ps1 -Step delete -RightsReceipt <file> -OffReceipt <file>
                                            3. delete them, at the earliest a full day after they were switched off
The way back is a plan of its own, made from the facts of that day and approved like any other:
  pwsh -File .\old_entries.ps1 -Step <same> -Undo -Receipt <receipt of that change>
The change itself, in either direction:
  ... -Step <same> [-Undo] -Apply -Plan <file> -Sha256 <its reviewed hash> -LogWorkspace <ID of the log workspace> -NobodyElse

Right before every single change, and once more at the end, this program asks the ledger itself: it starts one short run of the
balance reader's job with the text of check.py (next to this file, its hash is written below) in place of the job's own work, checks that
exactly this text and the job's own image ran, and reads its one line from the log. Both stops must be set, nothing open, no key
change under way, and the number of the stop must be the same from the first look to the last: so nobody has resumed in between.
Before each deletion the three jobs also say when each present key last really worked.
The long look at everything comes first, then the ledger's word, then a short last look at the one entry; the ledger's word may be at most ten
minutes old when the change is sent. After the change the ledger is asked again: stopped, by the same stop, means nobody resumed meanwhile.
-NobodyElse: ADMIN is the only one who works on this subscription while this runs. He presses no Start, Stop or Resume, starts no other script and
none of the three old jobs, changes nothing in Azure, and lets nobody else do so. One lock file on this PC keeps our own scripts apart.
-PersonMayRead <object ID>: a person whose right lets him read values. Without being named here by ADMIN such a person stops the dry run.

What holds for every change, in both directions:
  - All facts are read again right before EACH single change and must be those of the reviewed plan, except for what this run itself
    has changed already. Anything else: stop.
  - Any program, active older revision or run under way that names one of the four, or that would use an old name because its own
    setting is missing: stop. Any other resource that holds the identity of an old reader: stop.
  - Any other reader than the four known ones, and any condition on their rights: stop.
  - Each single change has a file of its own that is new and on the disk before it is sent. It is sent once, and read back.
  - A missing or unclear answer stops the run. Nothing is repeated or taken back by itself.
What it can never touch: any other entry. The four names are written here, and the entries in use are checked to be there, on,
and readable by their own job. It never reads a value, never opens the vault's network, and never ends a key at Fal.

Limits, said plainly:
  - Rights in force are read whole, and rights that somebody could still turn on for himself ("eligible") too; one that could read a
    value stops it. Both are asked for at each of the eight entries and everywhere above it, through every page of the answer. If Azure refuses
    the second question, also for lack of a licence, it is not known, and this program stops. Any access delegated to another tenant stops it.
    Who belongs to a group it cannot see, so any group that can read a value stops it. Who may GIVE rights is listed.
    What runs as an old reader comes from Azure's own list for that identity (a preview of Microsoft's), compared with the list of all
    resources and with each program's own definition; if they differ or one is not whole, it stops. A resource that shows no identity stops
    it too, unless its kind is on a list in this file, with its source, of kinds that cannot have one, or the resource itself, asked directly,
    shows none in a whole answer; each one that is passed over is printed and stands in the plan
    (the entries of our own vault are not; they run as nobody).
    It cannot see the assignments of Azure Blueprints: they lie at the subscription, not in the list of resources.
    So "no reader is left" means: no right of any of these kinds. It is not a promise about what somebody may be given tomorrow.
  - From outside the vault's network only the present version of an entry can be switched off. Step 3 needs the vault's own address,
    lists every version with its state, and stops if it is not reachable or if any older version is still on. ADMIN switches such a
    version off himself first, with its own approval; this program names it and does not do it.
  - Everything the ledger says needs the keys' part of 5.5 to be switched on and set up. Without it this program changes nothing.
  - Azure's list of job runs has hidden new runs before (a fault that Microsoft confirmed in June 2026). Right before each change the
    list of the balance reader's job must show the run that this program started a moment ago, else it stops. For the three old jobs
    that proof is not possible, because nobody may start them: there the list, their start by hand only, and -NobodyElse have to do.
  - The older vault kv-v43-7adb5497afca is not part of this.
#>
param([Parameter(Mandatory)][ValidateSet('rights', 'off', 'delete')][string]$Step, [switch]$Apply, [switch]$Undo, [string]$Plan, [string]$Sha256, [string]$LogWorkspace, [switch]$NobodyElse,
      [string]$Receipt, [string]$RightsReceipt, [string]$OffReceipt, [string]$PersonMayRead)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
if ($Apply -and (-not $Plan -or $Sha256 -cnotmatch '^[0-9a-f]{64}$')) { throw 'a change needs -Plan and -Sha256' }
if ($Apply -and $LogWorkspace -cnotmatch '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$') { throw 'a change needs the log workspace, to read what the ledger says: -LogWorkspace' }
if ($Apply -and -not $NobodyElse) { throw 'ADMIN must have made sure of it first: -NobodyElse' }
if ($Apply -and ($Receipt -or $RightsReceipt -or $OffReceipt)) { throw 'the receipts belong to the dry run; the plan names them' }
if ($Apply -and $PersonMayRead) { throw 'the plan names the persons' }
if ($PersonMayRead -and @($PersonMayRead -split ',' | Where-Object { $_ -cnotmatch '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$' }).Count) { throw '-PersonMayRead takes object IDs, with a comma between two' }
if (-not $Apply -and ($Plan -or $Sha256 -or $LogWorkspace -or $NobodyElse)) { throw 'a dry run takes no plan' }
if (-not $Apply -and $Undo -and (-not $Receipt -or $RightsReceipt -or $OffReceipt)) { throw 'the way back needs -Receipt' }
if (-not $Apply -and -not $Undo) {
    if ($Receipt) { throw '-Receipt belongs to -Undo' }
    if ($Step -cne 'rights' -and -not $RightsReceipt) { throw 'step rights comes first: -RightsReceipt' }
    if ($Step -ceq 'delete' -and -not $OffReceipt) { throw 'step off comes first: -OffReceipt' }
}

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
$CheckSha = '83112d7c502240931fc67f486220f968916a05be5b14d7aef7e917c8f23648d4'                                            # check.py, next to this file
$Asked = [ordered]@{ 'job-r184-collector' = @('billing', 'requests'); 'job-r184-adopter' = @('clip'); 'job-r184-lane-long' = @('render') }
$AtMost = [TimeSpan]::FromMinutes(10)                               # so old may the ledger's word be when a change is sent, every read in between included
$Persons = @($PersonMayRead -split ',' | Where-Object { $_ } | Sort-Object -Unique)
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
    try { $r = ConvertFrom-Json -InputObject $t -AsHashtable -NoEnumerate -DateKind String } catch { throw "az $($A[0]): the answer could not be read" }
    if ($r -is [array]) { return , $r }                               # PowerShell would take a list apart
    return $r
}
# The same file for every script of 5.5 that changes something: as long as one of them runs, no other one can begin
function Hold-Lock {
    $at = $(if ($env:R258_TEST -ceq '1') { Join-Path (Get-Location) 'maintenance.lock' } else { Join-Path ([Environment]::GetFolderPath('UserProfile')) '.azure-text-to-video-maintenance.lock' })
    try { $script:Lock = [System.IO.FileStream]::new($at, [System.IO.FileMode]::OpenOrCreate, [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::None) } catch { throw 'another script of ours is at work; nothing was sent' }
}
function List([string[]]$A) { $r = Ask-Az $A; if ($r -isnot [array]) { throw "az $($A[0..1] -join ' '): no list was answered" }; return , $r }
function Get-Arm([string]$Path, [string]$Api) {
    $r = Ask-Az @('rest', '--method', 'get', '--url', "$Arm$Path`?api-version=$Api")
    if ($r -isnot [System.Collections.IDictionary]) { throw 'an unreadable answer of Azure' }
    return $r
}
# every page of an answer, each from Azure's own address. The address and the filter go as files: they hold characters that a batch file would take apart
function Get-Pages([string]$Path, [string]$Api, $More, [string]$How = 'get') {
    $f = [System.IO.Path]::GetTempFileName(); $all = @(); $seen = @{}
    try {
        $q = [ordered]@{ 'api-version' = $Api }; if ($More) { foreach ($k in $More.Keys) { $q[$k] = $More[$k] } }
        [System.IO.File]::WriteAllText($f, (ConvertTo-Json -InputObject $q -Compress))
        $r = Ask-Az @('rest', '--method', $How, '--url', "$Arm$Path", '--uri-parameters', "@$f")
        while ($true) {
            if ($r -isnot [System.Collections.IDictionary] -or $r['value'] -isnot [array]) { throw 'an unreadable answer of Azure' }
            $all += $r['value']; $script:Total = $r['totalCount']
            if (-not (Has $r 'nextLink')) { break }
            $next = [string]$r['nextLink']
            if (-not $next.StartsWith("$Arm/", [StringComparison]::Ordinal) -or $seen.ContainsKey($next) -or $seen.Count -ge 50) { throw 'a list of Azure is not complete' }
            $seen[$next] = $true; [System.IO.File]::WriteAllText($f, $next)
            if ($How -cne 'get') { Short-Nap }
            $r = Ask-Az @('rest', '--method', $How, '--url', "@$f")
        }
    } finally { Remove-Item $f -ErrorAction SilentlyContinue }
    return , $all
}
function When([string]$s) { return [DateTimeOffset]::Parse($s, [cultureinfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::AssumeUniversal) }
# the same content always gives the same text: every table sorted by name, lists as they are
function Sorted($v) {
    if ($v -is [System.Collections.IDictionary]) { $o = [ordered]@{}; foreach ($k in @($v.Keys | Sort-Object -CaseSensitive)) { $o[$k] = Sorted $v[$k] }; return $o }
    if ($v -is [array]) { return , @(foreach ($x in $v) { Sorted $x }) }
    return $v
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
function Allows($All, [string]$Yes, [string]$No, [string[]]$What) {
    foreach ($w in $What) { foreach ($g in $All) { if (@($g[$Yes] | Where-Object { $_ -and $w -like $_ }).Count -and -not @($g[$No] | Where-Object { $_ -and $w -like $_ }).Count) { return $true } } }
    return $false
}
function Can([string]$Role, [string]$What) {
    # what the role may do decides, never its name: 'read' a value, or 'give' rights to others
    if (-not $script:Roles.ContainsKey($Role)) {
        # one single answer of Azure gives both: what the role may do, and the fingerprint of it
        $d = (Get-Arm $Role '2022-04-01')['properties']
        if ($d -isnot [System.Collections.IDictionary] -or $d['permissions'] -isnot [array] -or -not $d['permissions'].Count) { throw 'a role could not be read' }
        foreach ($g in $d['permissions']) { foreach ($k in @('actions', 'notActions', 'dataActions', 'notDataActions')) { if ($g -isnot [System.Collections.IDictionary] -or -not $g.Contains($k) -or $g[$k] -isnot [array]) { throw 'a role could not be read whole' } } }
        $give = @('Microsoft.Authorization/roleAssignments/write', 'Microsoft.Authorization/elevateAccess/Action', 'Microsoft.KeyVault/vaults/write', 'Microsoft.KeyVault/vaults/accessPolicies/write')
        $script:Roles[$Role] = @{ sha = (Sha-Of $d); read = (Allows $d['permissions'] 'dataActions' 'notDataActions' @('Microsoft.KeyVault/vaults/secrets/getSecret/action', 'Microsoft.KeyVault/vaults/secrets/backup/action')); give = (Allows $d['permissions'] 'actions' 'notActions' $give) }
    }
    return $script:Roles[$Role][$What]
}
function Sha-Of($d) { return [System.Convert]::ToHexString([System.Security.Cryptography.SHA256]::HashData([System.Text.Encoding]::UTF8.GetBytes((ConvertTo-Json -InputObject (Sorted $d) -Depth 40 -Compress)))).ToLowerInvariant() }
function Read-Eligible([string]$Scope) {
    # rights at this entry or above it that somebody could turn on for himself. A refusal is no answer, also one for lack of a licence: rights
    # with an end date can go on after a licence has ended (Microsoft)
    try { return , (Get-Pages "$Scope/providers/Microsoft.Authorization/roleEligibilityScheduleInstances" '2020-10-01' ([ordered]@{ '$filter' = 'atScope()' })) }
    catch { throw "the rights that can still be turned on could not be read whole for $(($Scope -split '/')[-1]), so it is not known who could read it; stop and report. A licence that is missing is no proof that there are none" }
}
function Read-Delegated {
    # access that another company or tenant was given (Azure Lighthouse). Azure does not show it among the rights. Any such access stops it
    foreach ($at in @("/subscriptions/$SubId", "/subscriptions/$SubId/resourceGroups/$Rg")) {
        try { $d = Get-Pages "$at/providers/Microsoft.ManagedServices/registrationAssignments" '2022-10-01' $null } catch { throw 'it could not be read whole whether access was delegated to somebody outside; stop and report' }
        if ($d.Count) { throw 'access to this subscription was delegated to somebody outside (Azure Lighthouse); clear that up first. Stop and report' }
    }
}
# Azure takes one such question a second
function Short-Nap { Start-Sleep -Milliseconds $(if ($env:R258_TEST -ceq '1') { 0 } else { 1500 }) }
# Azure's own list, from the side of the identity, of every resource that runs as it. It names a resource also where the list of resources
# shows no identity. It only reads, although Azure wants it asked with "post"
function Read-Holders([string]$IdentityId) {
    Short-Nap
    try { $l = Get-Pages "$IdentityId/listAssociatedResources" '2021-09-30-preview' $null 'post' } catch { throw "it could not be read whole what runs as $(($IdentityId -split '/')[-1]); so it is not known. Stop and report" }
    if ($script:Total -isnot [long] -or $script:Total -ne $l.Count -or @($l | Where-Object { -not (Has $_ 'id') -or -not (Has $_ 'type') }).Count) { throw "the list of what runs as $(($IdentityId -split '/')[-1]) is not whole; stop and report" }
    return , $l
}
# Microsoft names these kinds as ones that the list above may leave out. What lies inside them can run as somebody without showing it: always a stop
$Unlisted = @('microsoft.servicefabric/', 'microsoft.blueprint/', 'microsoft.machinelearningservices/')
# A resource that shows no identity is passed over only if its kind stands in one of these two lists. Any other kind stops the script.
# Sources, both read on January 1, 2027: (a) Microsoft, "Managed identities support", the table of resource types,
# learn.microsoft.com/entra/identity/managed-identities-azure-resources/managed-identities-status; (b) Microsoft's own definitions of every
# version of every kind, github.com/Azure/bicep-types-az, generated/index.json.
# 1. No version of (b), previews included, knows an identity for it
$Never = @('Microsoft.AlertsManagement/smartDetectorAlertRules', 'Microsoft.Insights/activityLogAlerts', 'Microsoft.Insights/components', 'Microsoft.KeyVault/vaults/secrets', 'Microsoft.ManagedIdentity/userAssignedIdentities', 'Microsoft.Network/loadBalancers',
           'Microsoft.Network/natGateways', 'Microsoft.Network/networkInterfaces', 'Microsoft.Network/networkSecurityGroups', 'Microsoft.Network/networkWatchers', 'Microsoft.Network/privateDnsZones',
           'Microsoft.Network/privateDnsZones/virtualNetworkLinks', 'Microsoft.Network/privateEndpoints', 'Microsoft.Network/publicIPAddresses', 'Microsoft.Network/routeTables', 'Microsoft.Network/virtualNetworks',
           'Microsoft.OperationsManagement/solutions', 'Microsoft.Portal/dashboards')
# 2. It can have an identity. That the list shows none proves nothing, and Azure's list for an identity is a preview. So each such resource is
# asked itself, in exactly this version, which knows an identity; what it answers counts. For the last two only a preview knows one. All but the
# two alert rules and these two stand in (a) too
$AskItself = [ordered]@{
    'Microsoft.App/containerApps' = '2026-01-01'; 'Microsoft.App/jobs' = '2026-01-01'; 'Microsoft.App/managedEnvironments' = '2026-01-01'; 'Microsoft.CognitiveServices/accounts' = '2026-05-01'
    'Microsoft.ContainerRegistry/registries' = '2025-11-01'; 'Microsoft.Insights/metricAlerts' = '2026-01-01'; 'Microsoft.Insights/scheduledQueryRules' = '2026-03-01'
    'Microsoft.OperationalInsights/workspaces' = '2026-03-01'; 'Microsoft.Storage/storageAccounts' = '2026-06-01'; 'Microsoft.KeyVault/vaults' = '2026-10-01-preview'; 'Microsoft.Insights/actionGroups' = '2024-10-01-preview' }
# What a whole answer of each kind holds, beside id, type, name, location and properties. A word with a dot before it stands in properties. These are fields that (b) marks
# as always there or as written by Azure itself. ``identity`` is optional in (b) for all eleven, and Microsoft's own sample of a whole answer
# of a storage account has none (learn.microsoft.com/rest/api/storagerp/storage-accounts/get-properties, "StorageAccountGetProperties"). So in
# a whole answer, and only there, a missing identity means that there is none
$Whole = [ordered]@{
    'Microsoft.App/containerApps' = '.provisioningState .configuration .template'; 'Microsoft.App/jobs' = '.provisioningState .environmentId .configuration .template'
    'Microsoft.App/managedEnvironments' = '.provisioningState .defaultDomain'; 'Microsoft.CognitiveServices/accounts' = 'kind sku .provisioningState .endpoint'
    'Microsoft.ContainerRegistry/registries' = 'sku .provisioningState .loginServer'; 'Microsoft.Insights/metricAlerts' = '.severity .enabled .scopes .evaluationFrequency .criteria'
    'Microsoft.Insights/scheduledQueryRules' = '.enabled .scopes .criteria'; 'Microsoft.OperationalInsights/workspaces' = '.provisioningState .customerId'
    'Microsoft.Storage/storageAccounts' = 'kind sku .provisioningState .creationTime .primaryEndpoints'; 'Microsoft.KeyVault/vaults' = '.tenantId .sku .vaultUri'; 'Microsoft.Insights/actionGroups' = '.groupShortName .enabled' }
# the resource's own, whole answer: it must be about exactly this resource and this kind, and hold everything that such an answer holds
function Ask-Itself($Row, [string]$Kind, [string]$Name) {
    $d = Get-Arm $Row['id'] $AskItself[$Kind]
    if (-not (Has $d 'id') -or (Norm $d['id']) -cne (Norm $Row['id']) -or [string]$d['type'] -ine $Kind) { throw "the answer of $Name is not about exactly this resource; stop and report" }
    $miss = @($(foreach ($w in @('name', 'location', 'properties') + $Whole[$Kind].Split(' ')) { if (-not $(if ($w[0] -ceq [char]'.') { Has $d['properties'] $w.Substring(1) } else { Has $d $w })) { $w } }))
    if ($d['properties'] -isnot [System.Collections.IDictionary] -or [string]$d['name'] -ine ([string]$Row['id'] -split '/')[-1] -or $miss.Count) { throw "the answer of $Name, a $Kind, is not whole$(if ($miss.Count) { ": $($miss[0]) is missing" }); stop and report" }
    return $d
}
# the user-assigned identities that a resource shows. An identity that is shown only in part is not passed over
function Users-Of($Doc, [string]$Name) {
    if (-not (Has $Doc 'identity')) { return , @() }
    $i = $Doc['identity']; $map = $(if ($i -is [System.Collections.IDictionary]) { $i['userAssignedIdentities'] }); $type = $(if ((Has $i 'type')) { ([string]$i['type']) -replace ' ', '' })
    $u = @($(if ($map -is [System.Collections.IDictionary]) { $map.Keys | ForEach-Object { Norm $_ } | Sort-Object }))
    # one of Azure's four words, and with it exactly the map that belongs to it
    if ($type -inotin @('None', 'SystemAssigned', 'UserAssigned', 'SystemAssigned,UserAssigned') -or ($null -ne $map -and $map -isnot [System.Collections.IDictionary]) -or ($type -like '*UserAssigned') -ne [bool]$u.Count) { throw "$Name does not show its identity whole; stop and report" }
    return , $u
}
# every attribute of a right as Azure shows it. One that is missing, or one that this program does not know, is not passed over
$Kept = @('condition', 'conditionVersion', 'delegatedManagedIdentityResourceId', 'description', 'id', 'name', 'principalId', 'principalType', 'roleDefinitionId', 'scope', 'type')
$Server = @('createdBy', 'createdOn', 'updatedBy', 'updatedOn')     # Azure writes these four itself
$Derived = @('principalName', 'roleDefinitionName', 'resourceGroup')  # az adds these names; they are no part of the right
function Whole-Right($x) {
    foreach ($k in $x.Keys) { if ($k -cnotin ($Kept + $Server + $Derived)) { throw "a right has an attribute that this program does not know ($k); stop and report" } }
    foreach ($k in $Kept + $Server) { if (-not $x.Contains($k)) { throw "a right does not show its $k; stop and report" } }
    foreach ($k in @('id', 'name', 'principalId', 'principalType', 'roleDefinitionId', 'scope', 'type')) { if (-not (Has $x $k)) { throw "a right does not show its $k; stop and report" } }
    $o = [ordered]@{}; foreach ($k in $Kept) { $o[$k] = $x[$k] }; return $o
}
$script:Started = @{}                                                # job -> the last run that this program itself started there
function Def-Of($w) {
    # exactly this program: the resource, its identity, its configuration and its whole template
    return Sha-Of ([ordered]@{ id = (Norm $w['id']); identity = $(if (Has $w 'identity') { @($w['identity']['type']) + @($(if (Has $w['identity'] 'userAssignedIdentities') { $w['identity']['userAssignedIdentities'].Keys | ForEach-Object { Norm $_ } | Sort-Object })) } else { '' }); configuration = $w['properties']['configuration']; template = $w['properties']['template'] })
}
function Read-Facts {
    $script:Roles = @{}; $script:JobIds = @{}                        # nothing is remembered from an earlier look
    $sub = Ask-Az @('account', 'show', '--subscription', $SubId)
    if ($sub['id'] -cne $SubId) { throw 'another subscription' }
    $v = (Get-Arm $VaultId '2023-07-01')['properties']
    $days = $v['softDeleteRetentionInDays']
    if ($days -isnot [ValueType] -or $days -lt 7) { throw 'the vault does not say how long deleted entries are kept; stop and report' }
    if ($v['enableRbacAuthorization'] -ne $true -or $v['enableSoftDelete'] -ne $true) { throw 'the vault does not use roles and soft delete; stop and report' }

    $ids = @{}; $who = @{}                                                       # the identity behind each principal
    foreach ($r in (List @('resource', 'list', '--subscription', $SubId, '--resource-type', 'Microsoft.ManagedIdentity/userAssignedIdentities'))) {
        $i = Get-Arm $r['id'] '2023-01-31'
        if ($i['properties']['principalId'] -cnotmatch $Guid) { throw 'an identity could not be read' }
        $who[$i['properties']['principalId']] = $r['name']; $ids[(Norm $r['id'])] = $i['properties']['principalId']
    }
    # each old reader is one exact resource with one exact principal, not only a name
    $readers = [ordered]@{}
    foreach ($w in @(@($Old.Values) + @($InUse.Values) | Sort-Object -Unique)) {
        $m = @($ids.Keys | Where-Object { ($_ -split '/')[-1] -ceq $w })
        if ($m.Count -ne 1) { throw "there is not exactly one identity named $w; stop and report" }
        $readers[$w] = [ordered]@{ id = $m[0]; principalId = $ids[$m[0]] }
    }
    $entries = [ordered]@{}; $rights = [ordered]@{}; $wide = @{}
    foreach ($n in @($Old.Keys) + @($InUse.Keys)) {
        try { $entries[$n] = Read-Entry $n } catch { if ($Step -ceq 'delete' -and $Old.Contains($n) -and (Is-Gone $n)) { $entries[$n] = $null } else { throw } }
        $rights[$n] = @()
        $here = Norm "$VaultId/secrets/$n"
        foreach ($x in (List @('role', 'assignment', 'list', '--scope', "$VaultId/secrets/$n", '--subscription', $SubId, '--include-inherited'))) {
            if ($x -isnot [System.Collections.IDictionary] -or -not (Has $x 'id') -or -not (Has $x 'scope') -or -not (Has $x 'principalId') -or -not (Has $x 'principalType') -or -not (Has $x 'roleDefinitionId')) { throw 'an incomplete right' }
            $name = $(if ($who.ContainsKey([string]$x['principalId'])) { $who[[string]$x['principalId']] } else { 'not one of our identities' })
            # what the role may do decides, at the entry itself as well as above it
            $row = [ordered]@{ id = $x['id']; principalId = $x['principalId']; principalType = $x['principalType']; identity = $name; role = ([string]$x['roleDefinitionId'] -split '/')[-1]; roleName = $x['roleDefinitionName']; scope = $x['scope']
                               condition = [string]$x['condition']; roleSha = (Can ([string]$x['roleDefinitionId']) 'sha'); reads = (Can ([string]$x['roleDefinitionId']) 'read'); gives = (Can ([string]$x['roleDefinitionId']) 'give') }
            if ((Norm $x['scope']) -ceq $here) { $row['whole'] = Whole-Right $x; $rights[$n] += $row }
            elseif (-not $here.StartsWith((Norm $x['scope']) + '/') -and (Norm $x['scope']) -cne '' -and -not (Norm $x['scope']).StartsWith('/providers/microsoft.management/managementgroups/')) { throw 'a right of another place was answered' }
            elseif ($row['reads'] -or $row['gives']) { $wide[[string]$x['id']] = $row }      # whole rows; a condition is never taken as an excuse
        }
        # a person who can read is a reader too. He counts only if ADMIN has named exactly him in the plan
        foreach ($y in @($rights[$n]) + @($wide.Values)) {
            if (-not $y['reads'] -or $y['principalType'] -cne 'User') { continue }
            if ($script:People -cnotcontains $y['principalId']) { throw "a person ($($y['principalId'])) can read values of $n; stop and report. If that is right, name him: -PersonMayRead" }
        }
        $rights[$n] = @($rights[$n] | Sort-Object { $_['id'] })
    }
    # with a right on the whole vault a program could read the old entries without a right on them. A group can hold programs
    $others = @($wide.Values | Where-Object { $_['reads'] -and $_['principalType'] -cne 'User' } | ForEach-Object { "$($_['roleName']) for $($_['principalType']) $($_['identity'])" } | Sort-Object -Unique)
    if ($others.Count) { throw "somebody else than a person can read values from a wider scope ($($others -join '; ')); stop and report" }
    Read-Delegated
    $el = @{}; foreach ($n in @($Old.Keys) + @($InUse.Keys)) { foreach ($x in (Read-Eligible "$VaultId/secrets/$n")) { if (-not (Has $x 'id') -or -not (Has $x 'properties')) { throw 'an incomplete right that can still be turned on' }; $el[[string]$x['id']] = $x['properties'] } }
    $could = @($el.Values | ForEach-Object {
            if (-not (Has $_ 'roleDefinitionId') -or -not (Has $_ 'principalId') -or -not (Has $_ 'scope')) { throw 'an incomplete right that can still be turned on' }
            [ordered]@{ role = [string]$_['roleDefinitionId']; principalId = $_['principalId']; principalType = [string]$_['principalType']; scope = $_['scope']; condition = [string]$_['condition']
                        reads = (Can ([string]$_['roleDefinitionId']) 'read'); gives = (Can ([string]$_['roleDefinitionId']) 'give') } } | Sort-Object { "$($_['scope']) $($_['principalId']) $($_['role'])" })
    if (@($could | Where-Object { $_['reads'] }).Count) { throw 'somebody could still turn on a right to read values; stop and report' }
    $wider = @($wide.Keys | Sort-Object | ForEach-Object { $wide[$_] })
    foreach ($n in $InUse.Keys) {
        if (@($rights[$n] | Where-Object { $_['principalId'] -cne $readers[$InUse[$n]]['principalId'] -and $_['principalType'] -cne 'User' -and $_['reads'] }).Count) { throw "$n has another reader than its own job; stop and report" }
        if ($entries[$n]['enabled'] -ne $true) { throw "$n is in use and not switched on; stop and report" }
        if (-not @($rights[$n] | Where-Object { $_['principalId'] -ceq $readers[$InUse[$n]]['principalId'] -and $_['role'] -ceq $Reader -and -not $_['condition'] }).Count) { throw "$n : its own job cannot read it, or only under a condition; stop and report" }
    }

    # every resource of the subscription that runs as one of the old readers must be a program that is looked at below
    $holders = @{}; foreach ($w in @($Old.Values | Sort-Object -Unique)) { $holders[$readers[$w]['id']] = $w }; $seenHere = @{}; $silent = @(); $unknown = @()
    foreach ($h in @($holders.Keys | Sort-Object)) {
        foreach ($x in (Read-Holders $h)) {
            if ($x['type'] -inotin @('Microsoft.App/containerApps', 'Microsoft.App/jobs')) { throw "$(($x['id'] -split '/')[-1]), a $($x['type']), runs as an old reader; stop and report" }
            $seenHere[(Norm $x['id'])] = @($seenHere[(Norm $x['id'])] | Where-Object { $_ }) + $h
        }
    }
    foreach ($r in (List @('resource', 'list', '--subscription', $SubId))) {
        if (-not (Has $r 'id') -or -not (Has $r 'type')) { throw 'an incomplete resource' }
        $kind = [string]$r['type']; $called = ([string]$r['id'] -split '/')[-1]
        if (@($Unlisted | Where-Object { $kind.StartsWith($_, [StringComparison]::OrdinalIgnoreCase) }).Count) { $unknown += "$called, a ${kind}: Microsoft says that Azure's list may leave this kind out"; continue }
        $users = Users-Of $r $called
        if (-not (Has $r 'identity')) {
            # no word about an identity is not "none". Either its kind cannot have one, or the resource says it itself. Each such resource stands in the plan
            if ((Norm $r['id']).StartsWith((Norm "$VaultId/secrets") + '/')) { continue }               # an entry of the vault runs as nobody
            if ($AskItself.Contains($kind)) { $users = Users-Of (Ask-Itself $r $kind $called) $called }
            elseif ($kind -inotin $Never) { $unknown += "$called, a ${kind}: this kind is not on the script's list"; continue }
            $silent += [ordered]@{ id = (Norm $r['id']); kind = $kind }
        }
        foreach ($k in $users) {
            if ($holders.ContainsKey($k)) {
                if ($kind -inotin @('Microsoft.App/containerApps', 'Microsoft.App/jobs')) { throw "$called, a $kind, runs as an old reader; stop and report" }
                if (@($seenHere[(Norm $r['id'])]) -cnotcontains $k) { throw "Azure's two lists do not agree about $called; stop and report" }
            }
        }
    }
    if ($unknown.Count) {
        foreach ($x in $unknown) { Write-Host "  STOP, not known under which identity it runs: $x" }
        throw "it is not known under which identity $($unknown.Count) resource(s) run; they are named above. Stop and report"
    }
    $programs = [ordered]@{}; $found = @{}; $exact = [ordered]@{}; $oldRuns = [ordered]@{}; $looked = @{}
    foreach ($type in @('Microsoft.App/containerApps', 'Microsoft.App/jobs')) {
        foreach ($r in (List @('resource', 'list', '--subscription', $SubId, '--resource-type', $type))) {
            $name = [string]$r['name']
            $whole = Get-Arm $r['id'] '2024-03-01'; $p = $whole['properties']
            # the program's own definition says it too
            $own = Users-Of $whole $name; $own = @($own | Where-Object { $holders.ContainsKey($_) })
            if (($own -join ',') -cne (@($seenHere[(Norm $r['id'])] | Where-Object { $_ } | Sort-Object) -join ',')) { throw "$name runs under another identity than Azure's list says; stop and report" }
            if ($script:JobIds.ContainsKey($name)) { throw "two programs are named $name; stop and report" }
            $script:JobIds[$name] = [string]$r['id']
            if (-not (Has $p 'template') -or -not (Has $p['template'] 'containers')) { throw "$name : its definition could not be read" }
            $cfg = $p['configuration']
            if (Has $cfg 'secrets') { foreach ($s in $cfg['secrets']) { if (Has $s 'keyVaultUrl') { foreach ($n in $Old.Keys) { if (([string]$s['keyVaultUrl'] -split '/') -ccontains $n -and ([string]$s['keyVaultUrl']).Contains("//$Vault.")) { throw "$name still uses $n" } } } } }
            $uses = @(); $templates = @($p['template']); $looked[(Norm $r['id'])] = $true
            $runs = $null
            if ($type -ceq 'Microsoft.App/jobs') {                  # a run that is under way keeps the settings it was started with
                $runs = Get-Arm "$($r['id'])/executions" '2024-03-01'
                if ($runs['value'] -isnot [array] -or (Has $runs 'nextLink')) { throw "$name : its list of runs is not complete" }
                if ($script:Started.ContainsKey($name) -and @($runs['value'] | ForEach-Object { $_['name'] }) -cnotcontains $script:Started[$name]) { throw "Azure's list of the runs of $name hides the run that this program started; so it proves nothing. Stop and report" }
                foreach ($x in $runs['value']) {
                    if (-not (Has $x 'properties') -or -not (Has $x['properties'] 'status')) { throw "$name : a run could not be read" }
                    if ($x['properties']['status'] -cin @('Succeeded', 'Failed', 'Stopped')) { continue }
                    if ($OldJobs -ccontains $name) { throw "$name has a run that is not over" }
                    if (-not (Has $x['properties'] 'template') -or -not (Has $x['properties']['template'] 'containers')) { throw "$name : a run under way does not show its settings" }
                    $templates += $x['properties']['template']
                }
            }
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
                if ($e.ContainsKey('STUDIO_FAL_ADOPTER_SECRET_VERSION')) { $uses += 'fal-adopter-read' }       # its entry's name is in the program
            } }
            if ($OldJobs -ccontains $name) {
                $found[$name] = $true
                if ($cfg['triggerType'] -cne 'Manual') { throw "$name can start by itself" }
                $oldRuns[$name] = @($runs['value'] | ForEach-Object { [string]$_['name'] } | Sort-Object)          # a run more than in the plan stops everything
            }
            if ($uses.Count) { $programs[$name] = @($uses | Sort-Object -Unique) }
            if ($uses.Count -or $seenHere.ContainsKey((Norm $r['id'])) -or $OldJobs -ccontains $name) {
                # exactly this program: its images and the fingerprint of its whole definition
                $exact[$name] = [ordered]@{ images = @($p['template']['containers'] | ForEach-Object { [string]$_['image'] }); definition = (Def-Of $whole) }
            }
        }
    }
    foreach ($id in $seenHere.Keys) { if (-not $looked.ContainsKey($id)) { throw 'a program that runs as an old reader was not looked at; stop and report' } }
    foreach ($n in $InUse.Keys) { if (-not @($programs.Values | Where-Object { $_ -ccontains $n }).Count) { throw "no program names $n; stop and report" } }
    return [ordered]@{ entries = $entries; rights = $rights; readers = $readers; eligible = $could; oldRuns = $oldRuns; programs = $programs; exact = $exact; withoutIdentity = @($silent | Sort-Object { $_['id'] }); oldJobsThatExist = @($found.Keys | Sort-Object); wider = $wider; keptDaysAfterDeletion = [int]$days }
}
# a right is given back only while its role still means what it meant when the right was taken
function Same-Meaning($Right) {
    $script:Roles = @{}
    if ((Can ([string]$Right['whole']['roleDefinitionId']) 'sha') -cne [string]$Right['roleSha'] -or -not $Right['roleSha']) { throw 'the role of this right means something else than when the right was taken; it was not given back. Stop and report' }
}
function Text($d) { return ($d | ConvertTo-Json -Depth 12 -Compress) }
function Save($Path, $Doc) { $Doc | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath $Path -Encoding utf8NoBOM; return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant() }
function Load([string]$File, [string]$Kind, [string]$Of, [string]$Hash) {
    $bytes = [System.IO.File]::ReadAllBytes((Resolve-Path -LiteralPath $File).Path)
    $is = [System.Convert]::ToHexString([System.Security.Cryptography.SHA256]::HashData($bytes)).ToLowerInvariant()
    if ($Hash -and $is -cne $Hash) { throw 'the file is not the approved one' }
    $d = [System.Text.Encoding]::UTF8.GetString($bytes) | ConvertFrom-Json -AsHashtable -DateKind String
    if ($d['kind'] -cne $Kind -or $d['step'] -cne $Of -or $d['vault'] -cne $VaultId) { throw "the file is not a $Kind of step $Of" }
    $d['sha256'] = $is
    return $d
}
# a change before this one counts only as a whole: its receipt says so at the end, and for each of the four
function Load-Pass([string]$File, [string]$Of) {
    $d = Load $File 'receipt' $Of ''
    $names = (@($d['todo'] | ForEach-Object { [string]$_['entry'] } | Sort-Object) -join ',')
    if ($names -cne (@($Old.Keys | Sort-Object) -join ',')) { throw "the receipt of step $Of is not about exactly the four entries" }
    if ($d['result'] -cne 'PASS' -or @($d['todo']).Count -ne 4 -or @($d['todo'] | Where-Object { $_['state'] -cnotin @('done', 'already so') }).Count) { throw "step $Of did not end well; its receipt does not count" }
    return $d
}
function Note-Change([string]$Path, $Doc) {
    # what is about to be sent, in a file that must be new and is on the disk first
    $bytes = [System.Text.Encoding]::UTF8.GetBytes(($Doc | ConvertTo-Json -Depth 12))
    $s = [System.IO.FileStream]::new($Path, [System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::Write)
    try { $s.Write($bytes, 0, $bytes.Length); $s.Flush($true) } finally { $s.Dispose() }
    (Get-Item -LiteralPath $Path).IsReadOnly = $true
}
function Nap { Start-Sleep -Milliseconds $(if ($env:R258_TEST -ceq '1') { 10 } else { 15000 }) }
# One short run of one of our jobs, with the text of check.py in place of its own work. Its line counts only if exactly that ran
function Ask-Job([string]$Job, [string[]]$Words, [string]$Check) {
    $id = $script:JobIds[$Job]; if (-not $id) { throw "$Job was not found" }
    $w = Get-Arm $id '2024-03-01'
    if (-not $script:current['exact'].Contains($Job) -or (Def-Of $w) -cne $script:current['exact'][$Job]['definition']) { throw "$Job is not the reviewed one; stop and report" }
    if (@($w['properties']['template']['containers']).Count -ne 1) { throw "$Job has not exactly one container; stop and report" }
    $c = $w['properties']['template']['containers'][0]
    $c['command'] = @('python', '-c', $script:CheckText) + $Words; foreach ($k in @('args', 'probes')) { if ($c.Contains($k)) { $c.Remove($k) } }
    $f = [System.IO.Path]::GetTempFileName()
    try {
        ConvertTo-Json -InputObject ([ordered]@{ containers = @($c) }) -Depth 40 | Set-Content -LiteralPath $f -Encoding utf8NoBOM
        $run = [string](Ask-Az @('rest', '--method', 'post', '--url', "$Arm$id/start`?api-version=2024-03-01", '--headers', 'Content-Type=application/json', '--body', "@$f"))['name']
        if ($run -cnotmatch '^[a-z0-9-]{2,80}$') { throw 'the check was started, but Azure gave no name for it' }
        foreach ($i in 1..40) { $x = (Get-Arm "$id/executions/$run" '2024-03-01')['properties']; if ($x['status'] -cin @('Succeeded', 'Failed', 'Stopped')) { break }; Nap }
        if ($x['status'] -cne 'Succeeded') { throw "the check in $Job ended as $($x['status'])" }
        # Azure's list of runs has hidden new runs before (Microsoft, June 2026). It counts only while it shows this one
        foreach ($i in 1..12) { $shown = @((Get-Arm "$id/executions" '2024-03-01')['value'] | ForEach-Object { $_['name'] }) -ccontains $run; if ($shown) { break }; Nap }
        if (-not $shown) { throw "Azure's list of the runs of $Job does not show the run that was just started; so it cannot prove that nothing is at work. Stop and report" }
        $script:Started[$Job] = $run
        # exactly the reviewed job ran: image, command, settings, size, everything. Only what Azure left empty may be added
        $ranAll = @($x['template']['containers'])
        if ($ranAll.Count -ne 1 -or (Has $x['template'] 'initContainers')) { throw "the check in $Job did not run as the reviewed job" }
        $ran = [ordered]@{}; foreach ($k in $ranAll[0].Keys) { if (Has $ranAll[0] $k) { $ran[$k] = $ranAll[0][$k] } }
        $want = [ordered]@{}; foreach ($k in $c.Keys) { if (Has $c $k) { $want[$k] = $c[$k] } }
        if ((Text (Sorted $ran)) -cne (Text (Sorted $want))) { throw "the check in $Job did not run what was asked for" }
        # the run's own log first; the log store can be minutes late
        $mine = { param($all) , @($all | ForEach-Object { $i = ([string]$_).IndexOf('R55CHECK {'); if ($i -ge 0) { ([string]$_).Substring($i).Trim() } } | Sort-Object -Unique) }
        $lines = @(); $errFile = [System.IO.Path]::GetTempFileName()
        try { $own = & az containerapp job logs show -g $Rg -n $Job --execution $run --container ([string]$c['name']) --tail 100 --format text --subscription $SubId 2>$errFile; if ($LASTEXITCODE -eq 0) { $lines = & $mine @($own) } } finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
        if (-not @($lines).Count) {
            $ask = "ContainerAppConsoleLogs_CL | where ContainerGroupName_s startswith '$run-' | project t=TimeGenerated, l=Log_s | order by t asc"
            ConvertTo-Json -InputObject ([ordered]@{ query = $ask }) | Set-Content -LiteralPath $f -Encoding utf8NoBOM
            foreach ($i in 1..40) {
                $t = (Ask-Az @('rest', '--method', 'post', '--url', "https://api.loganalytics.io/v1/workspaces/$LogWorkspace/query", '--resource', 'https://api.loganalytics.io', '--headers', 'Content-Type=application/json', '--body', "@$f"))['tables']
                if ($t -isnot [array] -or $t.Count -ne 1) { throw 'the log gave no whole answer' }
                $at = [array]::IndexOf(@($t[0]['columns'] | ForEach-Object { $_['name'] }), 'l'); if ($at -lt 0) { throw 'the log gave no whole answer' }
                $lines = & $mine @(foreach ($r in $t[0]['rows']) { [string]$r[$at] })
                if (@($lines).Count) { break }; Nap
            }
        }
    } finally { Remove-Item $f -ErrorAction SilentlyContinue }
    if (@($lines).Count -ne 1) { throw "the check in $Job left not exactly one report" }
    $d = @($lines)[0].Substring(9) | ConvertFrom-Json -AsHashtable -DateKind String
    if ($d['check'] -cne $Check -or $d['run'] -cne $run -or $d['pass'] -ne $true) { throw "the check in $Job does not say yes; stop and report. Nothing more was changed" }
    return $d
}
function Check-Stops {
    $d = Ask-Job 'job-r184-collector' @('stops') 'keys-stops'
    if ($d['admissionStopped'] -ne $true -or $d['dispatchStopped'] -ne $true -or $d['planOpen'] -ne $false -or $d['idle'] -ne $true -or $d['keyFence'] -cne '' -or $d['stopVersion'] -isnot [long]) { throw 'the ledger is not stopped, or something is still open' }
    if ([DateTimeOffset]::UtcNow - (When $d['asOf']) -gt $AtMost -or (When $d['asOf']) -gt [DateTimeOffset]::UtcNow.AddMinutes(2)) { throw 'the ledger''s word came too late; nothing more was changed' }
    $script:Word = When $d['asOf']
    if ($null -eq $script:StopVersion) { $script:StopVersion = $d['stopVersion'] } elseif ($script:StopVersion -ne $d['stopVersion']) { throw 'the ledger was resumed or stopped anew meanwhile; stop and report. Nothing more was changed' }
    return $d
}
# Each present key has really worked since the old entries were switched off: billing and requests in a whole run of the balance reader,
# the clip key with a saved clip, the render key with a shot that Fal took, that was saved and that was billed
function Check-Uses([DateTimeOffset]$Since, $Facts) {
    $all = [ordered]@{}
    foreach ($job in $Asked.Keys) {
        $d = Ask-Job $job (@('used') + $Asked[$job]) 'keys-used'
        foreach ($p in $Asked[$job]) {
            $u = $d[$p]; $n = @{ render = 'teams-fal-happy-render'; billing = 'team-fal-billing-read'; requests = 'team-fal-requests-read'; clip = 'fal-adopter-read' }[$p]
            if ($u -isnot [System.Collections.IDictionary] -or $u['confirmed'] -ne $true -or $u['version'] -cne $Facts['entries'][$n]['version']) { throw "the $p key in use is not confirmed by its own job; stop and report" }
            # the six facts of the one use that did the work: which, in which run of which job, under which identity, with which key
            foreach ($k in @('use', 'execution', 'job', 'identity', 'evidence', 'keyIdFp')) { if (-not (Has $u $k) -or $u[$k] -isnot [string] -or -not $u[$k].Trim()) { throw "it is not known which run worked with the $p key; stop and report" } }
            $own = $Facts['readers'][$InUse[$n]]['principalId']
            if ($u['use'] -cnotmatch '^[0-9a-f]{32}$' -or $u['keyIdFp'] -cnotmatch '^[0-9a-f]{64}$' -or (Norm $u['job']) -cne (Norm $script:JobIds[$job]) -or $u['execution'] -cnotmatch ('^' + [regex]::Escape($job) + '-[a-z0-9]{1,20}$') -or $u['identity'] -cne $own) { throw "the work of the $p key was not done by a run of its own job; stop and report" }
            if (-not (Has $u 'workedAt') -or (When $u['workedAt']) -le $Since) { throw "the $p key has not really worked since the old entries were switched off; stop and report" }
            $all[$p] = $u
        }
    }
    return $all
}
# the facts without one entry: what no change of that entry may move
function Others($f, [string]$Name) {
    $c = (Text $f) | ConvertFrom-Json -AsHashtable -DateKind String
    if ($Name) { $c['entries'][$Name] = $null; $c['rights'][$Name] = $null }
    return Text (Sorted $c)
}
function Versions([string]$Name) {
    # the vault's own side, every version with its state; never a value
    $l = List @('keyvault', 'secret', 'list-versions', '--vault-name', $Vault, '--name', $Name, '--query', '[].[id,attributes.enabled]')
    if (-not $l.Count) { throw "$Name : no version was listed" }
    return , @($l | ForEach-Object { $v = ([string]$_[0] -split '/')[-1]; if ($v -cnotmatch '^[0-9a-f]{32}$' -or $_[1] -isnot [bool]) { throw "$Name : a version could not be read" }; [ordered]@{ version = $v; enabled = $_[1] } } | Sort-Object { $_['version'] })
}
function Is-Gone([string]$Name) {
    # absent is believed only when the vault itself lists the entry as deleted
    return ((List @('keyvault', 'secret', 'list-deleted', '--vault-name', $Vault, '--query', '[].name')) -ccontains $Name)
}
function Deleted-Row([string]$Name) {
    # the day until which the vault can bring it back, or nothing
    foreach ($x in (List @('keyvault', 'secret', 'list-deleted', '--vault-name', $Vault, '--query', '[].[name,recoveryId,scheduledPurgeDate]'))) {
        if ($x -is [array] -and $x.Count -eq 3 -and $x[0] -ceq $Name -and $x[1] -and $x[2] -and (When $x[2]) -gt [DateTimeOffset]::UtcNow) { return [string]$x[2] }
    }
    return $null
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

$kind = $(if ($Undo) { 'undo-plan' } else { 'plan' })
Write-Host "Step: $Step. Direction: $(if ($Undo) { 'back' } else { 'forward' }). Mode: $(if ($Apply) { 'APPLY' } else { 'DRY RUN, nothing changes' })"
$file = $(if ($Apply) { Load $Plan $kind $Step $Sha256 } else { $null })
if ($Apply) {
    if ([DateTime]::UtcNow - [DateTime]::ParseExact($file['at'], 'yyyyMMddTHHmmssfffZ', [cultureinfo]::InvariantCulture, 'AssumeUniversal,AdjustToUniversal') -gt [TimeSpan]::FromHours(24)) { throw 'the plan is more than a day old; make a new one' }
    $script:CheckText = [System.IO.File]::ReadAllText((Join-Path $PSScriptRoot 'check.py')).Replace("`r`n", "`n")
    if ([System.Convert]::ToHexString([System.Security.Cryptography.SHA256]::HashData([System.Text.Encoding]::UTF8.GetBytes($script:CheckText))).ToLowerInvariant() -cne $CheckSha) { throw 'check.py is not the approved one' }
}
$script:StopVersion = $null; $script:Word = $null
$script:People = $(if ($Apply) { @($file['persons']) } else { $Persons })
if ($Apply) { Hold-Lock }
$before = [ordered]@{}                                                # the receipts this plan stands on, by hash
$done = $null; $offAt = $null
if (-not $Apply) {
    if ($Undo) { $done = Load $Receipt 'receipt' $Step ''; $before['undoes'] = $done['sha256'] }
    if ($RightsReceipt) { $first = Load-Pass $RightsReceipt 'rights'; $before['rights'] = $first['sha256'] }
    if ($OffReceipt) { $o = Load-Pass $OffReceipt 'off'; if ($o['before']['rights'] -cne $before['rights']) { throw 'the receipt of step off does not stand on this receipt of step rights' }; $before['off'] = $o['sha256']; $offAt = When $o['endedAt'] }
} else { $before = $file['before']; if ($file['offEndedAt']) { $offAt = When $file['offEndedAt'] } }
$facts = Read-Facts
# the programs as they were approved in step 1, not only as they are today
if (-not $Apply -and $RightsReceipt) {
    foreach ($k in $Asked.Keys) { if (-not $facts['exact'].Contains($k) -or -not $first['facts']['exact'].Contains($k) -or (Text (Sorted $facts['exact'][$k])) -cne (Text (Sorted $first['facts']['exact'][$k]))) { throw "$k is another program than the one approved in step rights; begin again with step rights" } }
}

# What this step would do, from the facts alone
$todo = @()
if ($Undo -and -not $Apply) {
    foreach ($t in $done['todo']) {
        $n = $t['entry']; Only-Old $n
        if ($t['state'] -cin @('already so', 'planned')) { continue }  # that run did not change it
        if ($t['state'] -cne 'done') { throw "$n : the receipt does not say how that change ended; stop and report" }
        $e = $facts['entries'][$n]; $r = @($facts['rights'][$n])
        if ($Step -ceq 'rights') {
            if ($r.Count) { throw "$n has a reader again; stop and report" }
            Same-Meaning $t['right']
            $todo += [ordered]@{ entry = $n; what = "give the read right back to $($t['right']['identity'])"; right = $t['right']; state = 'planned' }
        } elseif ($Step -ceq 'off') {
            if ($null -eq $e -or $e['enabled'] -or $e['version'] -cne $t['version']) { throw "$n is not as that change left it; stop and report" }
            $todo += [ordered]@{ entry = $n; what = 'switch on again'; version = $t['version']; state = 'planned' }
        } else {
            if ($null -ne $e) { throw "$n is there; it is not deleted" }
            $todo += [ordered]@{ entry = $n; what = 'recover, still switched off'; version = $t['version']; versions = $t['versions']; state = 'planned' }
        }
    }
    if (-not $todo.Count) { throw 'that receipt changed nothing' }
}
if (-not $Undo) { foreach ($n in $Old.Keys) {
    $r = @($facts['rights'][$n])
    if ($Step -ceq 'rights') {
        if ($r.Count -ne 1 -or $r[0]['identity'] -cne $Old[$n] -or $r[0]['role'] -cne $Reader -or $r[0]['principalType'] -cne 'ServicePrincipal' -or $r[0]['principalId'] -cne $facts['readers'][$Old[$n]]['principalId'] -or $r[0]['condition'] -or (Has $r[0]['whole'] 'conditionVersion') -or (Has $r[0]['whole'] 'delegatedManagedIdentityResourceId')) { throw "$n : its readers are not exactly the known one; stop and report" }
        $todo += [ordered]@{ entry = $n; what = "take the read right of $($Old[$n])"; right = $r[0]; state = 'planned' }
    } else {
        if ($r.Count) { throw "$n can still be read; step rights comes first" }
        if ($Step -ceq 'off') { $todo += [ordered]@{ entry = $n; what = 'switch off'; version = $facts['entries'][$n]['version']; state = $(if ($facts['entries'][$n]['enabled']) { 'planned' } else { 'already so' }) } }
        else {
            if ($facts['entries'][$n]['enabled']) { throw "$n is still on; step off comes first" }
            $a = (Get-Arm "$VaultId/secrets/$n" '2023-07-01')['properties']['attributes']
            if (-not (Has $a 'updated') -or [DateTimeOffset]::UtcNow - [DateTimeOffset]::FromUnixTimeSeconds([long]$a['updated']) -lt [TimeSpan]::FromHours(24) -or [DateTimeOffset]::UtcNow - $offAt -lt [TimeSpan]::FromHours(24)) { throw "$n was switched off less than a full day ago" }
            $todo += [ordered]@{ entry = $n; what = 'delete'; version = $facts['entries'][$n]['version']; versions = (Versions $n); state = 'planned' }
        }
    }
} }
if ($Step -ceq 'delete' -and -not $Undo) {
    foreach ($t in $todo) { foreach ($v in $t['versions']) { if ($v['enabled']) { throw "$($t['entry']) has an older version that is still on ($($v['version'])); it must be switched off first" } } }
}
foreach ($n in $facts['programs'].Keys) { Write-Host "  uses: $n -> $($facts['programs'][$n] -join ', ')" }
if (-not $Apply) { foreach ($x in $facts['withoutIdentity']) { Write-Host "  shows no identity: $(($x['id'] -split '/')[-1]), a $($x['kind'])" } }
foreach ($x in $script:People) { Write-Host "  PERSON who can read values, named by ADMIN: $x" }
foreach ($x in $facts['wider']) { Write-Host "  wider right: $($x['roleName']) for $($x['principalType']) $($x['principalId']) at $($x['scope']); reads values: $($x['reads']); may give rights: $($x['gives'])" }
if (-not $Apply) {
    foreach ($t in $todo) { Write-Host "  would: $($t['entry']): $($t['what']) ($($t['state']))" }
    $path = Join-Path (Get-Location) "r258-$Step-$kind-$Stamp.json"
    $h = Save $path ([ordered]@{ kind = $kind; step = $Step; vault = $VaultId; at = $Stamp; before = $before; persons = @($script:People); offEndedAt = $(if ($offAt) { $offAt.ToString('o') } else { '' }); facts = $facts; todo = $todo })
    Write-Host "Plan: $path"; Write-Host "SHA-256: $h"; Write-Host 'DONE, nothing was changed'
    return
}
if ((Others $file['facts'] '') -cne (Others $facts '')) { throw 'something differs from the reviewed plan; nothing was changed. Make a new plan' }
if (-not $Undo -and (Text (Sorted @($todo))) -cne (Text (Sorted @($file['todo'])))) { throw 'the changes differ from the reviewed plan; nothing was changed. Make a new plan' }
$todo = @($file['todo'])
foreach ($t in $todo) { Only-Old $t['entry'] }
if ($Step -ceq 'delete') {
    # the vault's own side: names only. Not reachable from here means stop, before anything is sent
    $seen = List @('keyvault', 'secret', $(if ($Undo) { 'list-deleted' } else { 'list' }), '--vault-name', $Vault, '--query', '[].name')
    foreach ($t in $todo) { if ($seen -cnotcontains $t['entry']) { throw "$($t['entry']) was not found in the vault's own list; nothing was changed" } }
}

$log = [ordered]@{ kind = $(if ($Undo) { 'undo-receipt' } else { 'receipt' }); step = $Step; vault = $VaultId; at = $Stamp; from = $Sha256; before = $before; persons = @($script:People); stops = @(); uses = @(); facts = $facts; todo = $todo; result = 'NOT COMPLETE'; endedAt = '' }
$path = Join-Path (Get-Location) "r258-$Step-$($log['kind'])-$Stamp.json"
$current = $facts; $last = ''; $number = 0
# the whole right as it was: every attribute but the four that Azure writes itself, and the same meaning of its role
function Same-Right($a, $b) { return (Text (Sorted $a['whole'])) -ceq (Text (Sorted $b['whole'])) -and [string]$a['roleSha'] -ceq [string]$b['roleSha'] -and [string]$a['identity'] -ceq [string]$b['identity'] }
# the short last look, after the ledger's word: this one entry with its rights, and no new run of an old job
function Last-Look([string]$Name) {
    $e = $script:current['entries'][$Name]
    if ($null -ne $e -and (Text (Read-Entry $Name)) -cne (Text $e)) { throw "$Name changed in the last minutes; nothing more was changed" }
    # each right with every attribute, and what its role means right now: nothing is remembered from the long look
    $script:Roles = @{}
    $is = @(List @('role', 'assignment', 'list', '--scope', "$VaultId/secrets/$Name", '--subscription', $SubId) | ForEach-Object { $_ } | Where-Object { (Norm $_['scope']) -ceq (Norm "$VaultId/secrets/$Name") } | ForEach-Object { [ordered]@{ whole = (Whole-Right $_); roleSha = (Can ([string]$_['roleDefinitionId']) 'sha') } } | Sort-Object { $_['whole']['id'] })
    $was = @($script:current['rights'][$Name] | ForEach-Object { [ordered]@{ whole = $_['whole']; roleSha = $_['roleSha'] } } | Sort-Object { $_['whole']['id'] })
    if ((Text (Sorted $is)) -cne (Text (Sorted $was))) { throw "$Name : its rights, or what their role means, changed in the last minutes; nothing more was changed" }
    foreach ($j in $OldJobs) {
        if (-not $script:JobIds.ContainsKey($j)) { continue }
        $runs = Get-Arm "$($script:JobIds[$j])/executions" '2024-03-01'
        if ($runs['value'] -isnot [array] -or (Has $runs 'nextLink') -or (@($runs['value'] | ForEach-Object { [string]$_['name'] } | Sort-Object) -join ',') -cne (@($script:current['oldRuns'][$j]) -join ',')) { throw "$j was started in the last minutes, or its runs cannot be read; nothing more was changed" }
    }
}
# everything once more, right now: only the entry that was changed last may differ, and only as its own read-back showed
function Check-Now {
    $fresh = Read-Facts
    if ((Others $fresh $script:last) -cne (Others $script:current $script:last)) { throw 'something else changed meanwhile; stop and report. Nothing more was changed' }
    if ($script:last) {
        $r = @($fresh['rights'][$script:last]).Count; $e = $fresh['entries'][$script:last]; $was = $script:current['entries'][$script:last]
        $good = $(switch ($Step) {
            'rights' { $r -eq [int][bool]$Undo -and (Text $e) -ceq (Text $was) -and (-not $Undo -or (Same-Right @($fresh['rights'][$script:last])[0] $script:Lasts['right'])) }
            'off' { $r -eq 0 -and $e['enabled'] -eq [bool]$Undo -and $e['version'] -ceq $was['version'] }
            'delete' { $r -eq 0 -and $(if ($Undo) { $null -ne $e -and -not $e['enabled'] -and $e['version'] -ceq $script:Lasts['version'] -and (Text (Versions $script:last)) -ceq (Text @($script:Lasts['versions'])) } else { $null -eq $e }) } })
        if (-not $good) { throw "$($script:last) is no longer as this run left it; stop and report. Nothing more was changed" }
    }
    $script:current = $fresh
}
try {
    foreach ($t in $todo) {
        $n = $t['entry']
        if ($t['state'] -ceq 'already so') { continue }
        $number++
        Note-Change (Join-Path (Get-Location) "r258-$Step-change-$Stamp-$number.json") ([ordered]@{ kind = 'about to change'; number = $number; from = $Sha256; at = [DateTime]::UtcNow.ToString('o'); change = $t })
        if ($Step -ceq 'delete' -and -not $Undo) { $log['uses'] += (Check-Uses $offAt $current) }
        Check-Now                                                      # the long look at everything comes first
        $log['stops'] += (Check-Stops)                                 # then the ledger's word, then the short look at this one entry
        Last-Look $n
        if ($Undo -and $Step -ceq 'rights') { Same-Meaning $t['right'] }
        if ($Step -ceq 'delete') {
            if (-not $Undo) { if ((Text (Versions $n)) -cne (Text @($t['versions']))) { throw "$n : its versions are not those of the plan; nothing more was changed" } }
            elseif ($null -eq (Deleted-Row $n)) { throw "$n cannot be recovered any more, as the vault says; stop and report" }
        }
        $t['state'] = 'sent, end not known'; Save $path $log | Out-Null
        if ([DateTimeOffset]::UtcNow - $script:Word -gt $AtMost) { $t['state'] = 'planned'; throw 'more than ten minutes have passed since the ledger''s word; nothing more was changed. Begin again' }
        $good = $false
        switch ($Step) {
            'rights' {
                $right = $t['right']
                if (-not $Undo) { Ask-Az @('role', 'assignment', 'delete', '--ids', $right['id'], '--subscription', $SubId) | Out-Null }
                else {
                    # the same right under its old ID, with every attribute that it had
                    $f = [System.IO.Path]::GetTempFileName(); $had = $right['whole']; $give = [ordered]@{}
                    foreach ($k in @('roleDefinitionId', 'principalId', 'principalType', 'description', 'condition', 'conditionVersion', 'delegatedManagedIdentityResourceId')) { if (Has $had $k) { $give[$k] = $had[$k] } }
                    try { ConvertTo-Json -InputObject ([ordered]@{ properties = $give }) -Depth 5 | Set-Content -LiteralPath $f -Encoding utf8NoBOM
                        Ask-Az @('rest', '--method', 'put', '--url', "$Arm$($had['id'])`?api-version=2022-04-01", '--headers', 'Content-Type=application/json', '--body', "@$f") | Out-Null } finally { Remove-Item $f -ErrorAction SilentlyContinue }
                }
                foreach ($i in 1..12) {                                # Azure can show the old list for some seconds. Only the reading is repeated
                    $here = @(List @('role', 'assignment', 'list', '--scope', "$VaultId/secrets/$n", '--subscription', $SubId) | ForEach-Object { $_ } | Where-Object { (Norm $_['scope']) -ceq (Norm "$VaultId/secrets/$n") })
                    $good = $(if (-not $Undo) { $here.Count -eq 0 } else { $here.Count -eq 1 -and (Text (Sorted (Whole-Right $here[0]))) -ceq (Text (Sorted $right['whole'])) })
                    if ($good) { break }
                    Start-Sleep -Seconds $(if ($env:R258_TEST -ceq '1') { 0 } else { 5 })
                }
            }
            'off' { Set-Entry $n ([bool]$Undo); $e = Read-Entry $n; $good = ($e['enabled'] -eq [bool]$Undo -and $e['version'] -ceq $t['version']) }
            'delete' {
                Ask-Az @('keyvault', 'secret', $(if ($Undo) { 'recover' } else { 'delete' }), '--vault-name', $Vault, '--name', $n, '--query', 'id') | Out-Null
                foreach ($i in 1..12) {                                # the vault needs some seconds
                    if ($Undo) { $good = (List @('keyvault', 'secret', 'list', '--vault-name', $Vault, '--query', '[].name')) -ccontains $n }
                    else {
                        # deleted, and really recoverable: the vault names the way back and the day until which it works
                        $until = Deleted-Row $n
                        $good = $null -ne $until -and (When $until) -gt [DateTimeOffset]::UtcNow.AddDays($facts['keptDaysAfterDeletion'] - 1)
                        if ($good) { $t['recoverableUntil'] = $until }
                    }
                    if ($good) { break }
                    Start-Sleep -Seconds $(if ($env:R258_TEST -ceq '1') { 0 } else { 5 })
                }
                if ($good -and $Undo) {
                    foreach ($i in 1..12) { try { $good = (Text (Versions $n)) -ceq (Text @($t['versions'])); if ($good) { break } } catch { $good = $false }; Start-Sleep -Seconds $(if ($env:R258_TEST -ceq '1') { 0 } else { 5 }) }
                }
            }
        }
        if (-not $good) { $t['state'] = 'different after the change'; throw "$n : the read-back does not match; stop and report, do not repeat" }
        $t['state'] = 'done'; $last = $n; $script:Lasts = $t; Write-Host "  $n : done and read back"
        $log['stops'] += (Check-Stops)                                 # asked again after the change: still stopped, and by the same stop
    }
    Check-Now                                                          # the whole picture at the end
    $log['stops'] += (Check-Stops)                                     # and the ledger is still stopped, by the same stop
    foreach ($t in $todo) { Last-Look $t['entry'] }
    if ($Undo) { $end = Read-Facts; foreach ($t in $todo) { if ($t['state'] -cne 'done') { continue }; $n = $t['entry']
            if ($Step -ceq 'rights' -and (@($end['rights'][$n]).Count -ne 1 -or -not (Same-Right @($end['rights'][$n])[0] $t['right']))) { throw "$n : the right is not the whole one that was taken" }
            if ($Step -ceq 'delete' -and (Text (Versions $n)) -cne (Text @($t['versions']))) { throw "$n : not every version came back as it was" } } }
    $log['result'] = 'PASS'
} finally { if ($script:Lock) { $script:Lock.Dispose() }; $log['endedAt'] = [DateTime]::UtcNow.ToString('o'); Write-Host "Receipt: $path"; Write-Host "SHA-256: $(Save $path $log)" }
Write-Host 'DONE'
if ($Step -ceq 'delete' -and -not $Undo) { Write-Host "Deleted entries can be recovered for $($facts['keptDaysAfterDeletion']) days. ADMIN ends the old keys in Fal himself; that is final." }
