<#
Release 5.5 (R243, R256, R219): builds ONE image, Studio's way back, and puts it into the Production registry. Nothing is installed by it.
Made after the approved p26a_images.ps1 of 5.4.4, for Studio alone. What is built stands in studio-build.json beside this file.

  pwsh -File .\build_studio.ps1            looks only: the files, Docker, the free name, the private registry
  pwsh -File .\build_studio.ps1 -Build -NobodyElse
                                           builds, tries the image without a network, pushes it to staging, copies it into Production by digest,
                                           and waits until Azure's own log says what became of every opening and closing (up to 40 minutes)
  pwsh -File .\build_studio.ps1 -Settle -NobodyElse
                                           after a run that was interrupted or ended as NOT SETTLED: finds out the same, closes the registry if it is
                                           open, builds and copies nothing. -Evidence: as in ../README.md, "An open question"

NO app, job, setting, identity or right is changed. The Production registry lets Azure's own services in for the copy, about a minute, and is read
back as private, also after an error or Ctrl+C, but not if the window is closed or the PC goes off. Every opening and closing is written down before
it is sent (only a closing also goes out if that fails; then there is no PASS), with a number that Azure's activity log keeps, among the notes of the rollouts (.r55-rollout). One look that says "private" does not
prove that an opening without an answer is over. So while one of them is open there is no PASS, no other build, and no rollout starts either.
The manifest's digest comes from staging; it has to be the image that was tried here. Then Production's own copy, asked for by its name there, is
copied back to staging under a second name: only if it has the same digest does Production hold exactly this image at the intended place. ADMIN's
account needs the right to read that one path in the Production registry for it.
Run it before plan 0 begins, or between two rollouts whose evidence is finished. Never during one, also not between two stages, nor after a stop: the
lock does not notice that, and the rollout could then never finish, because Azure's log shows something that it did not send. -NobodyElse is ADMIN's
word for exactly this: no rollout is unfinished, and nobody else changes anything until the script ends. Needs beside it: studio-back.tar, r55-versions.json, studio_reads.py. Cost: storage of one image, a few cents a month.
It stops at the first failure. Only the copies and the closing are tried again. Its receipt goes into the sealing of plan 1 (--way-back, with its approved SHA-256).
#>
param([switch]$Build, [switch]$Settle, [switch]$NobodyElse, [ValidatePattern('^([0-9a-f]{64}(,[0-9a-f]{64})*)?$')][string]$Evidence = '')
$ErrorActionPreference = 'Stop'; Set-StrictMode -Version Latest
if ($PSVersionTable.PSVersion.Major -lt 7) { throw 'PowerShell 7 is needed (pwsh)' }; if ($Build -and $Settle) { throw '-Build or -Settle, not both' }
$Sub = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Group = 'rg-textvideo-r4-window'; $Staging = 'acrtextvideo1794671698'
$StagingId = "/subscriptions/$Sub/resourceGroups/rg-textvideo-dev/providers/Microsoft.ContainerRegistry/registries/$Staging"
$B = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'studio-build.json') -Raw | ConvertFrom-Json
$Production = $B.registry.Split('.')[0]; $Repo = $B.repository
$Tag = "way-back-$($B.commit.Substring(0, 7))-$((Get-Date).ToUniversalTime().ToString('yyyyMMddHHmmss'))-$([guid]::NewGuid().ToString('N').Substring(0, 8))"      # new on every run
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ'); $Log = Join-Path (Get-Location) "studio-back-log-$Stamp.txt"
function Say($m) { $l = "[{0:u}] {1}" -f (Get-Date).ToUniversalTime(), $m; Write-Host $l; Add-Content -LiteralPath $Log -Value $l -Encoding utf8 }
function Sha($p) { return (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLower() }
# The rollout's engine, beside this script or one folder up: one place for what is asked of Azure, its numbers, notes and its log. The reviewed file only.
$at = '.', '..' | ForEach-Object { Join-Path $PSScriptRoot $_ 'Rollout.psm1' } | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $at -or (Sha $at) -cne $B.engine_sha256) { throw 'Rollout.psm1 is missing or another file than the reviewed one' }
Import-Module $at -Force; $engine = Get-Module Rollout; $Pace = $(if ($env:STUDIO_BACK_TEST) { [double]$env:STUDIO_BACK_TEST } else { 1 })
$Gate = "/subscriptions/$Sub/resourceGroups/$Group/providers/Microsoft.ContainerRegistry/registries/$Production"
& $engine { param($Sub, $Group, $Log, $Pace)
    $script:S = @{ log = $Log; phase = $null; phases = [System.Collections.Generic.List[object]]::new(); said = (Now); beat = 60; pace = $Pace; changes = 0; notes = (Join-Path (Get-Home) 'notes'); sent = [ordered]@{}; asked = [ordered]@{}; never = @{}; own = @{}
        plan = [ordered]@{ subscription = $Sub; api_version = '2023-07-01'; parts = [ordered]@{ registry = [ordered]@{ group = $Group } } } }
    Start-Phase "Studio's way back" } $Sub $Group $Log $Pace
$Pending = Join-Path (& $engine { Get-Home }) 'studio-back-pending.json'
function Keep($Doc) { & $engine { param($f, $d) Write-Whole $f (Canon $d) } $Pending $Doc }
# One direct read; it also runs after Ctrl+C. Private counts only when Azure is not at work on the registry any more.
function Registry { return (& $engine { param($p) $r = & $Call @('rest', '--method', 'get', '--url', (Get-Url $p)); if ($r.code -ne 0) { throw 'the Production registry could not be read' }; Read-Json $r.out } $Gate) }
function Test-Registry($s, [string]$Bypass) {
    $p = $s.properties; return ($s.id -ieq $Gate -and $p.provisioningState -ceq 'Succeeded' -and $p.publicNetworkAccess -ceq 'Disabled' -and $p.networkRuleBypassOptions -ceq $Bypass -and $p.adminUserEnabled -eq $false -and $p.anonymousPullEnabled -eq $false)
}
function Test-Private($s) { return (Test-Registry $s 'None') }
# Opens or closes, and nothing else. Written down first, with its number. A note that cannot be written never keeps the registry open: closing goes
# out all the same, but then there is no PASS.
function Set-Gate([string]$Bypass) {
    return (& $engine { param($path, $to, $run)
            $n = [guid]::NewGuid().ToString(); $lost = $false
            try { $null = Add-Note ([ordered]@{ asked = (Stamp (Now)); plan = $run; step = "studio-back-$(if ($to -ceq 'None') { 'close' } else { 'open' })"; part = 'registry'; number = $n; path = $path; does = 'microsoft.containerregistry/registries/write' }) } catch { if ($to -cne 'None') { throw }; $lost = $true }
            $r = Send-Azure 'patch' $path ([ordered]@{ properties = [ordered]@{ networkRuleBypassOptions = $to } }) 'registry' $n
            return [ordered]@{ failed = [bool](Get-Field $r 'failed'); error = [string](Get-Field $r 'error'); lost = $lost } } $Gate $Bypass "studio-back-$Stamp")
}
# What became of every opening and closing that was ever asked for: Azure's own log says for each number that it was done or refused. Only after
# that the registry is read, and it has to be private. What only came late and opened it again is closed again.
function Confirm-Settled {
    $ends = (Get-Date).AddSeconds(2400 * $Pace + 20); $closed = 0; $again = $false; $extra = $false          # ``extra``: the one closing after a failed opening was sent; its entry can be late too
    while ($true) {
        $now = Registry; if ($now.properties.provisioningState -ceq 'Succeeded' -and (($again -and -not $extra) -or -not (Test-Private $now))) { if (++$closed -gt 5) { throw 'the Production registry does not stay private' }; Say $(if ($again) { 'An opening failed, and no closing came after it; closing once more' } else { 'The registry is open; closing it' }); if ($again) { $extra = $true }; $r = Set-Gate 'None'; if ($r.failed) { Say "Azure's answer to the closing: $($r.error)" }; if ($r.lost) { if (Test-Path -LiteralPath $Pending) { $w = Read-Json ([IO.File]::ReadAllText($Pending)); $w.copied = $false; Keep $w }; throw 'a closing could not be written down, so nothing is proven by it' } }
        $left = & $engine { param($Evidence)
            $script:S.asked = [ordered]@{}; $open = 0; $again = $false; $shut = @{}
            $mine = @(foreach ($f in @(Get-ChildItem -LiteralPath $script:S.notes -Filter 'ask-*.json' | Sort-Object Name)) { $a = Read-Kept $f.FullName; if ([string](Get-Field $a 'step') -clike 'studio-back-*') { if ($a.step -ceq 'studio-back-close') { $shut[$a.number] = 1 }; , @($f, $a) } })
            foreach ($pair in $mine) {
                $f, $a = $pair; if (Test-Path -LiteralPath ($f.FullName -replace 'ask-(\d+\.json)$', 'run-$1')) { continue }
                $x = @{ file = $f.FullName; ask = $a; closed = $null }; $script:S.asked[$a.number] = $x
                # Azure's own remarks beside a change (a policy's, an alert's) say nothing about what became of it
                $all = @((Read-Events (Read-Azure ([ordered]@{ 'activity log of the registry' = @('monitor', 'activity-log', 'list', '--resource-id', $a.path, '--start-time', (Stamp (When $a.asked).AddMinutes(-10)), '--max-events', '1000', '--subscription', $script:S.plan.subscription) }))) | Where-Object { $OtherKinds -cnotcontains $_.kind })
                $m = @($all | Where-Object { $_.number -ceq $a.number })
                $fits = @($m).Count -and -not @($m | Where-Object { $_.kind -cne 'Administrative' -or $_.path -ine $a.path -or $_.does -cne $a.does -or $_.once -cne $m[0].once }).Count
                $no = Test-Refusal $m $a; $bad = @($m | Where-Object { $_.state -ceq 'Failed' }); $good = @($m | Where-Object { $_.state -ceq 'Succeeded' })
                # Azure ended it as failed, with another word than a refusal. A closing that failed can open nothing. An opening that failed is over only if a closing of ours succeeded after it
                $over = $fits -and $bad.Count -and -not $good.Count; $later = $over -and @($all | Where-Object { $shut[$_.number] -and $_.state -ceq 'Succeeded' -and $_.at -gt ($bad | ForEach-Object { $_.at } | Sort-Object | Select-Object -Last 1) }).Count
                if ($fits -and $good.Count -and -not $bad.Count) { Close-Note $f.FullName ([ordered]@{ done = $true; number = $a.number }); Say "  $($a.step) of $($a.asked): done, says Azure's log" }
                elseif ($no) { Close-Note $f.FullName ([ordered]@{ refused = $no; number = $a.number }); Say "  $($a.step) of $($a.asked): refused, says Azure's log" }
                elseif ($over -and ($later -or $shut[$a.number])) { Close-Note $f.FullName ([ordered]@{ done = $true; failed = $true; number = $a.number }); Say "  $($a.step) of $($a.asked): failed, says Azure's log; it is over" }
                elseif ($over) { $again = $true; $open++ }
                else {
                    $e = Get-Evidence $x $Evidence
                    if ($e) { if ($e.outcome -cne 'not accepted') { Stop-Rollout 'the evidence does not say that it was not accepted' }; Close-Note $f.FullName ([ordered]@{ evidence = $e.sha; number = $a.number }); Say "  $($a.step) of $($a.asked): closed by ADMIN's evidence" } else { $open++ }
                }
            }
            return @($open, $again) } @($Evidence.Split(',') | Where-Object { $_ })
        $again = [bool]$left[1]; if (-not $left[0] -and (Test-Private (Registry))) { Say 'Every opening and closing is settled, and the Production registry was read back as private after it'; return }
        if ((Get-Date) -gt $ends) { throw "NOT SETTLED: Azure's log does not say yet what became of every opening and closing, or the registry is not private. Start no rollout. Later: -Settle -NobodyElse" }
        & $engine { Wait-Step 20 'run' "Azure's activity log, which can be 20 minutes late" }
    }
}
# A name counts as free only if the registry gave a whole list that holds a known older name and not this one.
function Confirm-Free {
    $t = (az acr repository show-tags -n $Staging --repository $Repo --subscription $Sub --only-show-errors -o json | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or -not $t.StartsWith('[') -or -not $t.EndsWith(']')) { throw 'the list of names in staging could not be read' }
    $l = ConvertFrom-Json -InputObject $t -NoEnumerate
    if ($l -isnot [array] -or $l -cnotcontains 'r184-f5a1888') { throw 'the list of names in staging is not whole' }
    if ($l -ccontains $Tag -or $l -ccontains "$Tag-read-back") { throw 'this name is taken in staging' }
}
# The digest of the one manifest under this name, or '' if there is a list of several, or nothing that can be read.
function Digest-Of([string]$Ref) {
    $o = (docker buildx imagetools inspect $Ref | Out-String)
    if ($LASTEXITCODE -ne 0 -or $o -cnotmatch '(?m)^MediaType:\s+application/vnd\.(oci\.image|docker\.distribution)\.manifest\.v[12]\+json\s*$' -or $o -cnotmatch '(?m)^Digest:\s+(sha256:[0-9a-f]{64})\s*$') { return '' }; return $Matches[1]
}
function Inside([string]$File) { $o = docker run --rm --platform linux/amd64 --network none --entrypoint sha256sum $Local $File; if ($LASTEXITCODE -ne 0) { throw "$File is not in the image" }; return (($o | Out-String).Trim() -split '\s+')[0] }

$Close = "az acr update -n $Production -g $Group --subscription $Sub --allow-trusted-services false"
$lock = $null; $code = 2; $touched = $false; $receipt = [ordered]@{ step = 'studio-back-build'; result = 'STOPPED'; utc = $Stamp; commit = $B.commit; context_sha256 = $B.context_sha256; page_sha256 = $B.page_sha256; gateway_sha256 = $B.gateway_sha256; versions_sha256 = $B.versions_sha256; lists_sha256 = $B.lists_sha256; image = $null; manifest = $null; config = $null; settled = $false }
try {
    # the lock that every script of this release holds (Rollout.psm1, Enter-OnlyOne)
    $lock = Enter-OnlyOne "build of Studio's way back"; if (-not $lock) { throw 'another script of this release is at work on this computer' }
    if ($Settle) {
        if (-not $NobodyElse) { throw "-Settle may close the registry, so it needs ADMIN's word that nobody else changes anything meanwhile: -NobodyElse" }
        $id = az account show --subscription $Sub --query id -o tsv; if ($LASTEXITCODE -ne 0 -or $id -cne $Sub) { throw 'not signed in to our subscription' }
        $touched = $true; Say '== Settling only. Nothing is built or copied =='; Confirm-Settled; $receipt.settled = $true; $receipt.result = 'SETTLED'
        if (Test-Path -LiteralPath $Pending) {
            $w = Read-Json ([IO.File]::ReadAllText($Pending))
            if ($w.copied -eq $true -and -not @('commit', 'context_sha256', 'page_sha256', 'gateway_sha256', 'versions_sha256', 'lists_sha256' | Where-Object { $w[$_] -cne $receipt[$_] }).Count) { foreach ($k in 'image', 'manifest', 'config') { $receipt[$k] = $w[$k] }; $receipt.result = 'PASS' }
            [IO.File]::Move($Pending, (Join-Path (Split-Path $Pending) "studio-back-$($w.run)-$Stamp.json"))
        }
        $code = 0; Say "RESULT: $($receipt.result). $(if ($receipt.image) { "STUDIO_BACK_IMAGE = $($receipt.image)" } else { 'No image was proven; build again' })"; return
    }
    Say "== Looking only. Source $($B.commit) =="
    foreach ($f in @(@('studio-back.tar', $B.context_sha256), @('r55-versions.json', $B.lists_sha256), @('studio_reads.py', $B.reads_sha256))) {
        $p = Join-Path $PSScriptRoot $f[0]; if (-not (Test-Path -LiteralPath $p)) { throw "$($f[0]) is missing" }; if ((Sha $p) -cne $f[1]) { throw "$($f[0]) is another file than the reviewed one" }; Say "$($f[0]): the reviewed file"
    }
    $id = az account show --subscription $Sub --query id -o tsv; if ($LASTEXITCODE -ne 0 -or $id -cne $Sub) { throw 'not signed in to our subscription' }
    $e = docker version --format '{{.Server.Os}}/{{.Server.Arch}}'; if ($LASTEXITCODE -ne 0 -or $e -cne 'linux/amd64') { throw 'Docker Desktop is not running' }
    if ((Test-Path -LiteralPath $Pending) -or (& $engine { @(Get-ChildItem -LiteralPath $script:S.notes -Filter 'ask-*.json' | Where-Object { -not (Test-Path -LiteralPath ($_.FullName -replace 'ask-(\d+\.json)$', 'run-$1')) }).Count })) { throw 'something that was asked of Azure earlier is not settled. First -Settle -NobodyElse, or the rollout that asked' }
    Confirm-Free; if (-not (Test-Private (Registry))) { throw 'the Production registry is not private' }
    Say 'Docker is ready, the name is free, the Production registry is private'
    if (-not $Build) { $receipt.result = 'LOOKED'; $code = 0; Say 'RESULT: LOOKED. Nothing was built or changed.'; return }

    if (-not $NobodyElse) { throw "nothing is built without ADMIN's word that no rollout is unfinished and nobody else changes anything meanwhile: -NobodyElse" }
    Say '== Building and trying, without a network =='
    $dir = Join-Path (Get-Location) "studio-back-$Stamp"; $null = New-Item -ItemType Directory -Path $dir
    tar -xf (Join-Path $PSScriptRoot 'studio-back.tar') -C $dir; if ($LASTEXITCODE -ne 0) { throw 'the sources could not be unpacked' }
    $n = 0; foreach ($l in Get-Content -LiteralPath (Join-Path $dir 'MANIFEST.sha256')) { $h, $f = $l -split '\s+', 2; if ((Sha (Join-Path $dir $f)) -cne $h) { throw "$f is not as in the list of files" }; $n++ }
    if ($n -lt 20) { throw 'the list of files is not whole' }; Say "$n files are as listed"
    $Local = "studio-back:$($B.commit.Substring(0, 7))"
    docker build --platform linux/amd64 --pull --provenance=false --sbom=false -f (Join-Path $dir 'Dockerfile') -t $Local $dir; if ($LASTEXITCODE -ne 0) { throw 'the build failed' }
    $image = docker image inspect $Local --format '{{.Id}} {{.Os}}/{{.Architecture}}'; if ($LASTEXITCODE -ne 0 -or $image -cnotmatch '^(sha256:[0-9a-f]{64}) linux/amd64$') { throw 'the build gave no single image' }; $tried = $Matches[1]
    foreach ($f in @(@('/app/static/index.html', $B.page_sha256), @('/app/studio_durable_gateway/app.py', $B.gateway_sha256), @('/app/studio_durable_gateway/versions.py', $B.versions_sha256))) { if ((Inside $f[0]) -cne $f[1]) { throw "$($f[0]) in the image is not the reviewed one" } }
    $o = docker run --rm --platform linux/amd64 --network none -v "$($PSScriptRoot):/kit:ro" --entrypoint python $Local /kit/studio_reads.py /kit/r55-versions.json; if ($LASTEXITCODE -ne 0) { throw "the image does not read what 5.5 wrote: $o" }; Say "The image $(($o | Out-String).Trim())"

    Say '== Staging =='
    az acr login -n $Staging --subscription $Sub --only-show-errors; if ($LASTEXITCODE -ne 0) { throw 'the sign-in to staging failed' }
    Confirm-Free; $ref = "$Staging.azurecr.io/${Repo}:$Tag"; docker image tag $Local $ref; if ($LASTEXITCODE -ne 0) { throw 'the image could not be named' }
    docker image push $ref; if ($LASTEXITCODE -ne 0) { throw 'the push to staging failed' }
    $digest = Digest-Of $ref; if (-not $digest) { throw 'staging holds no single image under this name' }
    # Docker's own number of an image is that of its settings (config), or, with the newer image store, that of the manifest. Neither is taken for the other.
    $raw = (docker buildx imagetools inspect --raw "$Staging.azurecr.io/$Repo@$digest" | Out-String); if ($LASTEXITCODE -ne 0) { throw 'the manifest in staging could not be read' }
    try { $m = Read-Json $raw; $config = [string]$m.config.digest } catch { throw 'the manifest in staging could not be read' }
    if ($config -cnotmatch '^sha256:[0-9a-f]{64}$' -or ($tried -cne $config -and $tried -cne $digest)) { throw 'staging does not hold exactly the image that was tried' }
    Say "Staging holds exactly the image that was tried. Manifest $digest, settings $config"

    Say "== Copy into Production. If this window is closed or the PC goes off now, the registry can stay open. What closes it, after ADMIN's approval: $Close =="
    $no = ''; $private = $false; $taken = $false; $back = $false; $lost = $false; $rest = { if (-not $env:STUDIO_BACK_TEST) { Start-Sleep -Seconds $args[0] } }
    $work = [ordered]@{ run = $Stamp; image = "$($B.registry)/$Repo@$digest"; manifest = $digest; config = $config; copied = $false }; foreach ($k in 'commit', 'context_sha256', 'page_sha256', 'gateway_sha256', 'versions_sha256', 'lists_sha256') { $work[$k] = $receipt[$k] }; Keep $work; $touched = $true
    try {
        $r = Set-Gate 'AzureServices'; if ($r.failed) { Say "Azure's answer to the opening: $($r.error)" }
        for ($i = 1; $i -le 12 -and -not (Test-Registry (Registry) 'AzureServices'); $i++) { if ($i -eq 12) { throw 'the registry did not open for the copy' }; & $rest 5 }
        for ($i = 1; $i -le 6 -and -not $taken; $i++) { az acr import --name $Production -g $Group --subscription $Sub --registry $StagingId --source "$Repo@$digest" --image "${Repo}:$Tag" --only-show-errors; $taken = $LASTEXITCODE -eq 0; if (-not $taken -and $i -lt 6) { & $rest 30 } }
        # Production's own answer, by the name in Production: what it holds there is copied back to staging, where its digest can be read
        for ($i = 1; $i -le 3 -and $taken -and -not $back; $i++) { az acr import --name $Staging -g rg-textvideo-dev --subscription $Sub --registry $Gate --source "${Repo}:$Tag" --image "${Repo}:$Tag-read-back" --only-show-errors; $back = $LASTEXITCODE -eq 0; if (-not $back -and $i -lt 3) { & $rest 20 } }
    } catch { $no = $_.Exception.Message } finally {
        for ($i = 1; $i -le 5 -and -not $private; $i++) {                                        # no failure in here may skip the next try
            try { $r = Set-Gate 'None'; $lost = $lost -or $r.lost; if ($r.failed) { Say "Azure's answer to the closing: $($r.error)" } } catch {}
            try { & $rest 10; $private = [bool](Test-Private (Registry)) } catch { $private = $false }
        }
        # in here, because after Ctrl+C nothing behind this block runs
        if (-not $private) { $receipt.result = 'REGISTRY NOT PROVEN PRIVATE'; $code = 1; Say "THE PRODUCTION REGISTRY IS NOT PROVEN PRIVATE. Tell the chat at once. What closes it, after ADMIN's approval: $Close" }
        else { $receipt.result = 'NOT SETTLED'; Say 'The Production registry was read as private. That is not settled yet; if this run ends now: -Settle -NobodyElse' }
    }
    if (-not $private) { throw 'the Production registry is not proven private' }
    if (-not $no) { if (-not $taken) { $no = 'Production did not take the image' } elseif (-not $back) { $no = "Production's own copy could not be read back. ADMIN's account needs the right to read $Repo in that registry (back/README.md)" } elseif ((Digest-Of "$ref-read-back") -cne $digest) { $no = 'Production does not hold exactly this image under its name' } }
    if (-not $no -and $lost) { $no = 'a closing could not be written down, so nothing is proven by it' }
    if (-not $no) { $work.copied = $true; Keep $work; Say "Production holds exactly this manifest under ${Repo}:$Tag" }
    Confirm-Settled; $receipt.settled = $true
    [IO.File]::Move($Pending, (Join-Path (Split-Path $Pending) "studio-back-$Stamp.json")); $receipt.result = 'STOPPED'; if ($no) { throw $no }
    $receipt.image = $work.image; $receipt.manifest = $digest; $receipt.config = $config; $receipt.result = 'PASS'; $code = 0
    Say "RESULT: PASS. Nothing was installed.  STUDIO_BACK_IMAGE = $($receipt.image)   its page = $($B.page_sha256)"
} catch { Say "STOP: $($_.Exception.Message)" } finally {
    # the last word about the registry, whatever ended this run after it may have been opened
    if ($touched -and $code -eq 2) { $private = $false; try { $private = [bool](Test-Private (Registry)) } catch {}; if (-not $private) { $receipt.result = 'REGISTRY NOT PROVEN PRIVATE'; $code = 1; Say "THE PRODUCTION REGISTRY IS NOT PROVEN PRIVATE. Tell the chat at once. What closes it, after ADMIN's approval: $Close" } }
    try { docker logout "$Staging.azurecr.io" 2>$null | Out-Null } catch {}
    $r = Join-Path (Get-Location) "studio-back-receipt-$Stamp.json"; $receipt | ConvertTo-Json | Set-Content -LiteralPath $r -Encoding utf8NoBOM; Say "Receipt $(Split-Path $r -Leaf), SHA-256 $(Sha $r)"
    if ($lock) { $lock.Dispose() }; exit $code
}
