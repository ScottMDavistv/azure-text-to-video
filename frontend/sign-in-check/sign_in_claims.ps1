<#
R208: let Microsoft put the time of the sign-in and its methods into the access tokens of our two APIs.

DEFAULT IS A DRY RUN: it reads, prints what it would change, and changes nothing.
  pwsh -File .\sign_in_claims.ps1             (dry run)
  pwsh -File .\sign_in_claims.ps1 -Apply      (only after ADMIN approved exactly this)
  pwsh -File .\sign_in_claims.ps1 -Undo       (takes the two entries out again; separate approval)

With -Apply it adds two optional claims for ACCESS tokens, "auth_time" and "amr", to two app registrations:
  a5a09b74-... (Studio API) and b84822b9-... (ledger writer).
Every other optional claim stays as it is. No permission, role, secret, redirect address, user or policy changes, and no
Azure resource is touched. Today's programs ignore the two claims.
#>
param([switch]$Apply, [switch]$Undo)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
if ($Apply -and $Undo) { throw 'Use -Apply or -Undo, not both' }

$Tenant = '773e9051-c546-4b75-9432-90f4f8242660'
$Apps   = [ordered]@{ 'Studio API' = 'a5a09b74-aead-455f-9de7-9b844c8a8465'; 'Ledger writer' = 'b84822b9-6591-453f-ab57-3732c37f0af0' }
$Claims = @('auth_time', 'amr')

function Az-Json([string[]]$A) {
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --output json --only-show-errors 2>$errFile; $code = $LASTEXITCODE
          $err = Get-Content -Raw -Path $errFile -ErrorAction SilentlyContinue }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { throw "az $($A[0]) failed: $err" }
    $t = ($out | Out-String).Trim()
    if (-not $t) { return $null }
    return ($t | ConvertFrom-Json -AsHashtable)
}
function Read-App([string]$AppId) {
    # on Windows az is a batch file: no brackets, quotes or "&" may be in an argument
    $a = Az-Json @('ad', 'app', 'show', '--id', $AppId)
    if ($null -eq $a -or $a['appId'] -cne $AppId) { throw "app $AppId not found" }
    if ($a['api']['requestedAccessTokenVersion'] -ne 2) { throw "app $AppId does not use version 2 access tokens; stop and report" }
    return $a
}
function Lists($App) {
    $o = @{ idToken = @(); accessToken = @(); saml2Token = @() }
    if ($null -ne $App['optionalClaims']) {
        foreach ($k in @('idToken', 'accessToken', 'saml2Token')) { if ($App['optionalClaims'][$k]) { $o[$k] = @($App['optionalClaims'][$k]) } }
    }
    return $o
}
# Every claim of all three lists, whole, in one fixed order: two texts are equal only if nothing at all differs.
function Whole($L) {
    return (@(foreach ($k in @('accessToken', 'idToken', 'saml2Token')) {
        foreach ($c in @($L[$k])) {
            $f = [ordered]@{}
            foreach ($n in @($c.Keys | Sort-Object)) { $f[$n] = $(if ($c[$n] -is [array]) { ,@($c[$n] | Sort-Object) } else { $c[$n] }) }
            "$k " + ($f | ConvertTo-Json -Depth 10 -Compress)
        }
    }) | Sort-Object) -join "`n"
}
function Names($L) { return (@($L['accessToken'] | ForEach-Object { $_['name'] }) | Sort-Object) -join ',' }

$acct = Az-Json @('account', 'show')
if ($acct['tenantId'] -cne $Tenant) { throw 'the Azure CLI is signed in to another tenant' }
Write-Host "Mode: $(if ($Apply) { 'APPLY' } elseif ($Undo) { 'UNDO' } else { 'DRY RUN, nothing changes' })"

foreach ($name in $Apps.Keys) {
    $app = Read-App $Apps[$name]
    $now = Lists $app
    $keep = @($now['accessToken'] | Where-Object { $_['name'] -notin $Claims })
    $want = @{ idToken = $now['idToken']; saml2Token = $now['saml2Token']; accessToken = $keep }
    if (-not $Undo) {
        foreach ($c in $Claims) {
            $have = @($now['accessToken'] | Where-Object { $_['name'] -ceq $c })
            $want['accessToken'] += $(if ($have.Count) { $have[0] } else { @{ name = $c; source = $null; essential = $false; additionalProperties = @() } })
        }
    }
    Write-Host "$name : ID-token claims $(@($now['idToken']).Count), SAML claims $(@($now['saml2Token']).Count), both stay as they are"
    Write-Host "$name : access-token claims now [$(Names $now)], wanted [$(Names $want)]"
    if ((Whole $now) -ceq (Whole $want)) { Write-Host '  already so'; continue }
    if (-not ($Apply -or $Undo)) { continue }
    $f = [System.IO.Path]::GetTempFileName()
    try {
        @{ optionalClaims = $want } | ConvertTo-Json -Depth 10 | Set-Content -Path $f -Encoding utf8NoBOM
        Az-Json @('rest', '--method', 'patch', '--url', "https://graph.microsoft.com/v1.0/applications/$($app['id'])", '--headers', 'Content-Type=application/json', '--body', "@$f") | Out-Null
    } finally { Remove-Item $f -ErrorAction SilentlyContinue }
    $after = Lists (Read-App $Apps[$name])
    if ((Whole $after) -cne (Whole $want)) { throw "$name : read-back does not match; stop and report, do not repeat" }
    Write-Host '  changed and read back'
}
Write-Host 'DONE'
