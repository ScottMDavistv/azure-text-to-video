#Requires -Version 7
<#
R208: let Microsoft put the time of the sign-in and its methods into the access tokens of our two APIs.

DEFAULT IS A DRY RUN: it reads, prints what it would change, writes the baseline file next to where it is started, and
changes nothing in Microsoft's directory. Each of the other two needs ADMIN's own approval of exactly this file and hash.
  pwsh -File .\sign_in_claims.ps1
  pwsh -File .\sign_in_claims.ps1 -Apply -Baseline <file of the dry run> -Sha256 <its reviewed hash> -NobodyElse
  pwsh -File .\sign_in_claims.ps1 -Undo  -Receipt  <file of -Apply>      -Sha256 <its hash> -NobodyElse

-NobodyElse: ADMIN has made sure that nobody else, and no other program, changes these two app registrations while this runs. The
program cannot see that and does not claim to.

-Apply adds two optional claims for ACCESS tokens, "auth_time" and "amr", to two app registrations:
  a5a09b74-... (Studio API) and b84822b9-... (ledger writer).
Every other optional claim stays as it is. No permission, role, secret, redirect address, user or policy changes, and no
Azure resource is touched. Today's programs ignore the two claims.

Microsoft's write replaces all three lists at once. So:
  - every read must show all three lists, each claim complete; otherwise nothing is written. A fourth list, for Kerberos tickets, may be
    there only if it is empty;
  - -Apply writes only while both apps are exactly as in the reviewed baseline. Right before EACH write BOTH are read again: the one
    that is next must be as decided, the other as this run has left it. After the last write both are read once more, as a pair;
  - before each write a new file of its own says what is about to be sent; it is never written over. The receipt says what was
    there before, what is there after and what this run added, and is saved before each write too;
  - -Undo takes out only what that receipt added, and only while the app is exactly as the receipt left it;
  - a write without a clear answer stays "end not known": nothing more is written, and its receipt cannot be used for -Undo;
  - if anything differs: stop and report. Nothing is repaired or repeated by itself.
Microsoft offers no write that is refused when somebody else changed the app in the same second, and none that changes two apps at
once: between the two writes one app has the new claims and the other has not. That is harmless, and -Undo goes the same way. NOBODY ELSE MAY CHANGE
THESE TWO APP REGISTRATIONS WHILE THIS RUNS.
#>
param([switch]$Apply, [switch]$Undo, [string]$Baseline, [string]$Receipt, [string]$Sha256, [switch]$NobodyElse)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
if ($Apply -and $Undo) { throw 'Use -Apply or -Undo, not both' }
if ($Apply -and (-not $Baseline -or $Receipt)) { throw '-Apply needs -Baseline and -Sha256' }
if ($Undo -and (-not $Receipt -or $Baseline)) { throw '-Undo needs -Receipt and -Sha256' }
if (($Apply -or $Undo) -and $Sha256 -cnotmatch '^[0-9a-f]{64}$') { throw '-Sha256 must be the 64 characters of the approved file' }
if (($Apply -or $Undo) -and -not $NobodyElse) { throw 'ADMIN must have made sure of it first: -NobodyElse' }
if (-not ($Apply -or $Undo) -and ($Baseline -or $Receipt -or $Sha256 -or $NobodyElse)) { throw 'A dry run takes no file' }

$Tenant = '773e9051-c546-4b75-9432-90f4f8242660'
$Apps   = [ordered]@{ 'Studio API' = 'a5a09b74-aead-455f-9de7-9b844c8a8465'; 'Ledger writer' = 'b84822b9-6591-453f-ab57-3732c37f0af0' }
$Claims = @('auth_time', 'amr')
$Kinds  = @('accessToken', 'idToken', 'saml2Token')
$Stamp  = [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfffZ')

function Az-Json([string[]]$A) {
    # on Windows az is a batch file: no brackets, quotes or "&" may be in an argument
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --output json --only-show-errors 2>$errFile; $code = $LASTEXITCODE }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { throw "az $($A[0]) failed (exit $code; its text is not printed)" }
    $t = ($out | Out-String).Trim()
    if (-not $t) { return $null }
    try { return ($t | ConvertFrom-Json -AsHashtable) } catch { throw "az $($A[0]): the answer could not be read" }
}
# All three lists, whole, or a stop. A list that is not in the answer is not an empty list.
function Checked-Lists($Claimed, [string]$Who) {
    $o = [ordered]@{ accessToken = @(); idToken = @(); saml2Token = @() }
    if ($null -eq $Claimed) { return $o }                         # said by Microsoft itself: this app has no optional claims
    if ($Claimed -isnot [System.Collections.IDictionary]) { throw "$Who : the optional claims are not complete; nothing is written" }
    # Seen live on Jan 1, 2027: as soon as an app has optional claims, Microsoft also shows a fourth list, for Kerberos tickets (a
    # documented preview). This script never sends it, so it must be there and empty, or not there at all; anything in it is a stop.
    if ($Claimed.Contains('kerberosTicket') -and ($Claimed['kerberosTicket'] -isnot [array] -or $Claimed['kerberosTicket'].Count -ne 0)) { throw "$Who : the list kerberosTicket is not empty; nothing is written" }
    foreach ($k in $Claimed.Keys) { if ($k -cne 'kerberosTicket' -and $k -cnotin $Kinds) { throw "$Who : an unknown list of claims; nothing is written" } }
    foreach ($k in $Kinds) {
        if (-not $Claimed.Contains($k) -or $Claimed[$k] -isnot [array]) { throw "$Who : the list $k is missing; nothing is written" }
        foreach ($c in $Claimed[$k]) {
            if ($c -isnot [System.Collections.IDictionary] -or (@($c.Keys | Sort-Object) -join ',') -cne 'additionalProperties,essential,name,source' -or
                $c['name'] -isnot [string] -or -not $c['name'] -or $c['essential'] -isnot [bool] -or $c['additionalProperties'] -isnot [array] -or
                ($null -ne $c['source'] -and $c['source'] -isnot [string])) { throw "$Who : a claim in $k is not complete; nothing is written" }
            foreach ($p in $c['additionalProperties']) { if ($p -isnot [string]) { throw "$Who : a claim in $k is not complete; nothing is written" } }
        }
        $names = @($Claimed[$k] | ForEach-Object { $_['name'] })
        if (@($names | Sort-Object -Unique).Count -ne $names.Count) { throw "$Who : a claim is twice in $k; nothing is written" }
        $o[$k] = @($Claimed[$k])
    }
    return $o
}
function Read-App([string]$Who, [string]$AppId, [string]$Id) {
    if (-not $Id) {
        $found = Az-Json @('ad', 'app', 'show', '--id', $AppId)
        if ($null -eq $found -or $found['appId'] -cne $AppId -or $found['id'] -cnotmatch '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$') { throw "$Who : app not found" }
        $Id = $found['id']
    }
    # Microsoft Graph's own record, not the command's extract of it
    $a = Az-Json @('rest', '--method', 'get', '--url', "https://graph.microsoft.com/v1.0/applications/$Id")
    if ($a -isnot [System.Collections.IDictionary] -or $a['id'] -cne $Id -or $a['appId'] -cne $AppId) { throw "$Who : another app was answered" }
    if (-not $a.Contains('optionalClaims')) { throw "$Who : the answer does not name the optional claims; nothing is written" }
    if ($a['api'] -isnot [System.Collections.IDictionary] -or $a['api']['requestedAccessTokenVersion'] -ne 2) { throw "$Who : does not use version 2 access tokens; stop and report" }
    return @{ id = $Id; lists = (Checked-Lists $a['optionalClaims'] $Who) }
}
# Every claim of all three lists, whole, in one fixed order: two texts are equal only if nothing at all differs.
function Whole($L) {
    return (@(foreach ($k in $Kinds) {
        foreach ($c in @($L[$k])) {
            $f = [ordered]@{}
            foreach ($n in @($c.Keys | Sort-Object)) { $f[$n] = $(if ($c[$n] -is [array]) { ,@($c[$n] | Sort-Object) } else { $c[$n] }) }
            "$k " + ($f | ConvertTo-Json -Depth 10 -Compress)
        }
    }) | Sort-Object) -join "`n"
}
function Names($L) { return (@($L['accessToken'] | ForEach-Object { $_['name'] }) | Sort-Object) -join ',' }
function Without($L, $Names) { return [ordered]@{ accessToken = @($L['accessToken'] | Where-Object { $_['name'] -cnotin $Names }); idToken = $L['idToken']; saml2Token = $L['saml2Token'] } }
function Save($Path, $Doc) {
    $Doc | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath $Path -Encoding utf8NoBOM
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}
function Load($Path, [string]$Kind) {
    $bytes = [System.IO.File]::ReadAllBytes((Resolve-Path -LiteralPath $Path).Path)
    $hash = [System.Convert]::ToHexString([System.Security.Cryptography.SHA256]::HashData($bytes)).ToLowerInvariant()
    if ($hash -cne $Sha256) { throw 'the file is not the approved one' }
    $d = [System.Text.Encoding]::UTF8.GetString($bytes) | ConvertFrom-Json -AsHashtable
    if ($d['kind'] -cne $Kind -or $d['tenant'] -cne $Tenant -or (@($d['apps'].Keys | Sort-Object) -join ',') -cne (@($Apps.Keys | Sort-Object) -join ',')) { throw "the file is not a $Kind of this script" }
    return $d
}
# Both apps, as a pair: each one exactly as this run has to find it now
function Check-Pair($Plan) {
    foreach ($w in $Plan.Keys) {
        $must = $(if ($Plan[$w]['state'] -cin @('changed', 'already so')) { $Plan[$w]['after'] } else { $Plan[$w]['before'] })
        if ((Whole (Read-App $w $Apps[$w] $Plan[$w]['id'])['lists']) -cne (Whole $must)) { throw "$w : somebody changed the claims meanwhile; nothing more was written. Stop and report" }
    }
}
# What is about to be sent, in a file of its own that must be new and is on the disk before the write
function Note-Write([string]$Path, $Doc) {
    $bytes = [System.Text.Encoding]::UTF8.GetBytes(($Doc | ConvertTo-Json -Depth 12))
    $s = [System.IO.FileStream]::new($Path, [System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::Write)
    try { $s.Write($bytes, 0, $bytes.Length); $s.Flush($true) } finally { $s.Dispose() }
    (Get-Item -LiteralPath $Path).IsReadOnly = $true
}
function Write-App([string]$Id, $To) {
    $f = [System.IO.Path]::GetTempFileName()
    try {
        @{ optionalClaims = $To } | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $f -Encoding utf8NoBOM
        Az-Json @('rest', '--method', 'patch', '--url', "https://graph.microsoft.com/v1.0/applications/$Id", '--headers', 'Content-Type=application/json', '--body', "@$f") | Out-Null
    } finally { Remove-Item $f -ErrorAction SilentlyContinue }
}

$acct = Az-Json @('account', 'show')
if ($null -eq $acct -or $acct['tenantId'] -cne $Tenant) { throw 'the Azure CLI is signed in to another tenant' }
$mode = $(if ($Apply) { 'APPLY' } elseif ($Undo) { 'UNDO' } else { 'DRY RUN, nothing changes' })
Write-Host "Mode: $mode"
$file = $(if ($Apply) { Load $Baseline 'baseline' } elseif ($Undo) { Load $Receipt 'receipt' } else { $null })

# 1. Read and decide everything for both apps, before the first write
$plan = [ordered]@{}
foreach ($who in $Apps.Keys) {
    $app = Read-App $who $Apps[$who] ''
    $now = $app['lists']
    $want = $now; $added = @()
    if ($Undo) {
        $old = $file['apps'][$who]
        if ($old['state'] -cnotin @('changed', 'already so')) { throw "$who : the receipt does not say how that write ended; stop and report" }
        if ($old['id'] -cne $app['id'] -or (Whole (Checked-Lists $old['after'] $who)) -cne (Whole $now)) { throw "$who : not as the receipt left it; nothing is written" }
        $want = Without $now @($old['added'])
        if ((Whole $want) -cne (Whole (Checked-Lists $old['before'] $who))) { throw "$who : the receipt contradicts itself; nothing is written" }
    } else {
        if ($Apply) {
            $old = $file['apps'][$who]
            if ($old['id'] -cne $app['id'] -or (Whole (Checked-Lists $old['before'] $who)) -cne (Whole $now)) { throw "$who : not as in the reviewed baseline; nothing is written. Make a new dry run" }
        }
        $added = @($Claims | Where-Object { $_ -cnotin @($now['accessToken'] | ForEach-Object { $_['name'] }) })
        $want = [ordered]@{ accessToken = @($now['accessToken']) + @($added | ForEach-Object { [ordered]@{ name = $_; source = $null; essential = $false; additionalProperties = @() } }); idToken = $now['idToken']; saml2Token = $now['saml2Token'] }
    }
    Write-Host "$who : ID-token claims $(@($now['idToken']).Count), SAML claims $(@($now['saml2Token']).Count), both stay as they are"
    Write-Host "$who : access-token claims now [$(Names $now)], wanted [$(Names $want)]"
    $plan[$who] = [ordered]@{ appId = $Apps[$who]; id = $app['id']; before = $now; after = $want; added = $added; state = $(if ((Whole $now) -ceq (Whole $want)) { 'already so' } else { 'planned' }) }
}
$doc = [ordered]@{ kind = $(if ($Apply) { 'receipt' } elseif ($Undo) { 'undo-receipt' } else { 'baseline' }); tenant = $Tenant; at = $Stamp; from = $Sha256; apps = $plan }
$path = Join-Path (Get-Location) "r208-claims-$($doc['kind'])-$Stamp.json"
if (-not ($Apply -or $Undo)) {
    Write-Host "Baseline: $path"
    Write-Host "SHA-256: $(Save $path $doc)"
    Write-Host 'DONE, nothing was changed'
    return
}

# 2. Write, one app after the other. The receipt is on the disk before each write
$number = 0
try {
    foreach ($who in $plan.Keys) {
        $p = $plan[$who]
        if ($p['state'] -ceq 'already so') { Write-Host "$who : already so"; continue }
        $number++
        Note-Write (Join-Path (Get-Location) "r208-claims-write-$Stamp-$number.json") ([ordered]@{ kind = 'about to write'; number = $number; from = $Sha256; at = [DateTime]::UtcNow.ToString('o'); app = $who; id = $p['id']; before = $p['before']; after = $p['after'] })
        Check-Pair $plan                                             # the last thing before the write
        $p['state'] = 'writing, end not known'
        Save $path $doc | Out-Null
        Write-App $p['id'] $p['after']
        $seen = (Read-App $who $Apps[$who] $p['id'])['lists']
        if ((Whole $seen) -cne (Whole $p['after'])) { $p['state'] = 'different after the write'; $p['seen'] = $seen; throw "$who : read-back does not match; stop and report, do not repeat" }
        $p['state'] = 'changed'
        Write-Host "$who : changed and read back"
    }
    Check-Pair $plan
    $doc['pair'] = 'both as decided, read after the last write'
    Write-Host 'Both apps read once more: as decided'
} finally {
    Write-Host "Receipt: $path"
    Write-Host "SHA-256: $(Save $path $doc)"
}
Write-Host 'DONE'
