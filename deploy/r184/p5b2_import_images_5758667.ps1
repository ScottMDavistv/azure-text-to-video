<#
R184 deployment P5b2 - copy the REBUILT worker and API images (P5a2, commit 5758667) into the private
PRODUCTION registry. The writer image is unchanged.
Draft 2026-12-19. Same pattern as 0111/0281 (proven 12-13 and 12-16).

Reads the staging digests from the P5a receipt (checked against its .sha256). Holds if the receipt is
not a P5a PASS for commit 1e5950b, the subscription is wrong, or the Production registry is not in its
private state (public Disabled, trusted-services bypass None, admin and anonymous pull off).

DEFAULT IS A DRY RUN (read-only): verifies the receipt, re-reads each staging digest and reads the
Production registry state. The Production registry's contents cannot be read from this PC while it is
private, so "never overwrite" is enforced by az acr import itself (no --force: it refuses an existing tag).
With -Apply:
  1. sets the Production registry bypass to AzureServices (public access stays Disabled, firewall Deny,
     no IP rules, no secrets);
  2. az acr import BY DIGEST for writer, worker and api (up to 6 x 30 s while the setting applies);
  3. ALWAYS restores the bypass to None (finally block) and reads the registry back;
  4. writes a receipt r184-p5b2-receipt-<utc>.json (+ .sha256) with the Production image references
     (by digest, which import keeps unchanged) for P6/P7/P9. The first pull by each identity in P6/P7
     proves the image is there.
No app, job, identity or permission change. No image is run.

Run:  pwsh -ExecutionPolicy Bypass -File .\p5b2_import_images_5758667.ps1 -Receipt .\r184-p5a2-receipt-<utc>.json          (dry run)
      pwsh -ExecutionPolicy Bypass -File .\p5b2_import_images_5758667.ps1 -Receipt .\r184-p5a2-receipt-<utc>.json -Apply
#>
param([Parameter(Mandatory = $true)][string]$Receipt, [switch]$Apply)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$SubId  = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'
$StgId  = "/subscriptions/$SubId/resourceGroups/rg-textvideo-dev/providers/Microsoft.ContainerRegistry/registries/acrtextvideo1794671698"
$Stg    = 'acrtextvideo1794671698'
$Prod   = 'acrv437adb5497afca'; $Rt = 'rg-textvideo-r4-window'
$Commit = '575866754a40e90405463de626c2032273ff060b'
$Roles  = @('worker', 'api')

function Step($m) { Write-Host ("[{0:u}] {1}" -f (Get-Date).ToUniversalTime(), $m) }
function Hold($m) { Step "HOLD: $m"; exit 2 }
function RegState {
    $j = az acr show -n $Prod -g $Rt --subscription $SubId --only-show-errors `
        --query "{public:publicNetworkAccess, bypass:networkRuleBypassOptions, action:networkRuleSet.defaultAction, ipRules:networkRuleSet.ipRules, admin:adminUserEnabled, anonymous:anonymousPullEnabled}" -o json
    if ($LASTEXITCODE -ne 0) { return $null }
    return (($j -join "`n") | ConvertFrom-Json)
}
function IsPrivate($s) { return ($s -and $s.public -eq 'Disabled' -and $s.bypass -eq 'None' -and $s.admin -eq $false -and $s.anonymous -eq $false) }
function Show($label, $s) { Step ("{0}: public={1} bypass={2} action={3} ipRules={4} admin={5} anonymous={6}" -f $label, $s.public, $s.bypass, $s.action, @($s.ipRules).Count, $s.admin, $s.anonymous) }
function Digest-Of($reg, $repo, $tagOrDigest) {
    $d = az acr manifest show-metadata -r $reg --name "${repo}$tagOrDigest" --subscription $SubId --only-show-errors --query digest -o tsv 2>$null
    if ($LASTEXITCODE -ne 0) { return $null }; return $d
}

Step ("== P5b start ({0}) ==" -f ($(if ($Apply) { 'APPLY' } else { 'DRY RUN' })))
$sub = az account show --query id -o tsv
if ($LASTEXITCODE -ne 0 -or $sub -ne $SubId) { Hold "wrong subscription ($sub). Nothing changed." }

# ---- receipt ---------------------------------------------------------------------------------------
if (-not (Test-Path -LiteralPath $Receipt)) { Hold "missing $Receipt" }
$shaFile = "$Receipt.sha256"
if (-not (Test-Path -LiteralPath $shaFile)) { Hold "missing $shaFile" }
$want = ((Get-Content -LiteralPath $shaFile -Raw).Trim() -split '\s+')[0]
$got = (Get-FileHash -LiteralPath $Receipt -Algorithm SHA256).Hash.ToLower()
if ($want -ne $got) { Hold "receipt SHA-256 differs ($got vs $want)" }
$r = Get-Content -LiteralPath $Receipt -Raw | ConvertFrom-Json
if ($r.step -ne 'P5a2' -or $r.commit -ne $Commit -or $r.production -ne 'untouched') { Hold 'not a P5a2 receipt for 5758667' }
$plan = [ordered]@{}
foreach ($k in $Roles) {
    $p = $r.pushed.$k
    if (-not $p -or $p.digest -notmatch '^sha256:[0-9a-f]{64}$') { Hold "receipt has no digest for $k" }
    $now = Digest-Of $Stg $p.repo ":$($p.tag)"
    Step "staging $($p.repo):$($p.tag) receipt=$($p.digest) now=$now"
    if ($now -ne $p.digest) { Hold "staging tag for $k moved or is unreadable. Nothing changed." }
    $plan[$k] = $p
}
$s0 = RegState; Show 'before' $s0
if (-not (IsPrivate $s0)) { Hold 'Production registry is not in its private state. Nothing changed.' }
if (-not $Apply) { Write-Host 'RESULT: DRY RUN PASS - receipt and staging digests verified, Production registry private. Re-run with -Apply.'; exit 0 }

# ---- 1-3. window, import, always restore ------------------------------------------------------------
$done = [ordered]@{}
try {
    Step 'set bypass -> AzureServices (temporary)'
    az acr update -n $Prod -g $Rt --subscription $SubId --allow-trusted-services true --only-show-errors -o none
    if ($LASTEXITCODE -ne 0) { throw 'could not set the bypass; no import attempted' }
    foreach ($k in $plan.Keys) {
        $p = $plan[$k]; $ok = $false
        for ($n = 1; $n -le 6 -and -not $ok; $n++) {
            Step "import $k attempt $n : $($p.repo)@$($p.digest) -> $($p.repo):$($p.tag)"
            az acr import --name $Prod -g $Rt --subscription $SubId --registry $StgId --source "$($p.repo)@$($p.digest)" `
                --image "$($p.repo):$($p.tag)" --only-show-errors
            if ($LASTEXITCODE -eq 0) { $ok = $true; Step "import $k accepted" } else { Start-Sleep -Seconds 30 }
        }
        if (-not $ok) { throw "import failed for $k" }
        $done[$k] = $true
    }
} catch {
    Step "ERROR: $($_.Exception.Message)"
} finally {
    Step 'restore bypass -> None (always)'
    az acr update -n $Prod -g $Rt --subscription $SubId --allow-trusted-services false --only-show-errors -o none
    Step "restore exit=$LASTEXITCODE"
}
Start-Sleep -Seconds 10
$s1 = RegState; Show 'after' $s1
if (-not (IsPrivate $s1)) { Write-Host 'RESULT: CHECK - REGISTRY NOT BACK TO PRIVATE STATE. Send me this output now.'; exit 1 }

# ---- 4. readback and receipt -----------------------------------------------------------------------
$images = [ordered]@{}; $allOk = $true
foreach ($k in $plan.Keys) {
    $p = $plan[$k]
    $imported = $done.Contains($k)
    if (-not $imported) { $allOk = $false }
    Step "production $($p.repo)@$($p.digest) imported=$imported"
    $images[$k] = [ordered]@{ ref = "$Prod.azurecr.io/$($p.repo)@$($p.digest)"; tag = $p.tag; imported = $imported }
}
$utc = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$out = [ordered]@{ step = 'P5b2'; utc = $utc; commit = $Commit; p5aReceipt = (Split-Path $Receipt -Leaf); p5aReceiptSha256 = $got
                   registryBefore = $s0; registryAfter = $s1; images = $images; result = $(if ($allOk) { 'PASS' } else { 'CHECK' }) }
$rp = Join-Path $PSScriptRoot "r184-p5b2-receipt-$utc.json"
$out | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $rp -Encoding utf8
$rs = (Get-FileHash -LiteralPath $rp -Algorithm SHA256).Hash.ToLower()
"$rs  $(Split-Path $rp -Leaf)" | Set-Content -LiteralPath "$rp.sha256" -Encoding ascii
Step "receipt $(Split-Path $rp -Leaf) sha256=$rs"
if ($allOk) { Write-Host 'RESULT: PASS - rebuilt worker and API imported into Production by digest; registry back to private.'; exit 0 }
Write-Host 'RESULT: CHECK - not every image imported; registry is back to private. Send me this output.'
exit 1
