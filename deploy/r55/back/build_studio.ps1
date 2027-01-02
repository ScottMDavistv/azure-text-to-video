<#
Release 5.5 (R243, R256, R219): builds ONE image, Studio's way back, and puts it into the Production registry. Nothing is installed by it.
Made after the approved p26a_images.ps1 of 5.4.4, for Studio alone. What is built stands in studio-build.json beside this file.

  pwsh -File .\build_studio.ps1            looks only: the files, Docker, the free name, the private registry
  pwsh -File .\build_studio.ps1 -Build -NobodyElse
                                           builds, tries the image without a network, pushes it to staging, copies it into Production by digest

NO app, job, setting, identity or right is changed. The Production registry lets Azure's own services in for the copy, about a minute, and is read
back as private, also after an error or Ctrl+C, but not if the window is closed or the PC goes off. After any run that was interrupted, the registry
is read once more on its own.
Run it before plan 0 begins, or between two rollouts whose evidence is finished. Never during one, also not between two stages, nor after a stop: the
lock does not notice that, and the rollout could then never finish, because Azure's log shows something that it did not send. -NobodyElse is ADMIN's
word for exactly this: no rollout is unfinished, and nobody else changes anything until the script ends. Needs beside it: studio-back.tar, r55-versions.json, studio_reads.py. Cost: storage of one image, a few cents a month.
It stops at the first failure. Only the copy and the closing are tried again. Its receipt goes into the sealing of plan 1 (--way-back).
#>
param([switch]$Build, [switch]$NobodyElse)
$ErrorActionPreference = 'Stop'; Set-StrictMode -Version Latest
if ($PSVersionTable.PSVersion.Major -lt 7) { throw 'PowerShell 7 is needed (pwsh)' }
$Sub = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Group = 'rg-textvideo-r4-window'; $Staging = 'acrtextvideo1794671698'
$StagingId = "/subscriptions/$Sub/resourceGroups/rg-textvideo-dev/providers/Microsoft.ContainerRegistry/registries/$Staging"
$B = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'studio-build.json') -Raw | ConvertFrom-Json
$Production = $B.registry.Split('.')[0]; $Repo = $B.repository
$Tag = "way-back-$($B.commit.Substring(0, 7))-$((Get-Date).ToUniversalTime().ToString('yyyyMMddHHmmss'))-$([guid]::NewGuid().ToString('N').Substring(0, 8))"      # new on every run
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ'); $Log = Join-Path (Get-Location) "studio-back-log-$Stamp.txt"
function Say($m) { $l = "[{0:u}] {1}" -f (Get-Date).ToUniversalTime(), $m; Write-Host $l; Add-Content -LiteralPath $Log -Value $l -Encoding utf8 }
function Sha($p) { return (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLower() }
function Registry {
    $j = az acr show -n $Production -g $Group --subscription $Sub --only-show-errors --query "{public:publicNetworkAccess, bypass:networkRuleBypassOptions, admin:adminUserEnabled, anonymous:anonymousPullEnabled}" -o json
    if ($LASTEXITCODE -ne 0) { throw 'the Production registry could not be read' }; return (($j -join "`n") | ConvertFrom-Json)
}
function Test-Private($s) { return ($s -and $s.public -ceq 'Disabled' -and $s.bypass -ceq 'None' -and $s.admin -eq $false -and $s.anonymous -eq $false) }
# A name counts as free only if the registry gave a whole list that holds a known older name and not this one.
function Confirm-Free {
    $t = (az acr repository show-tags -n $Staging --repository $Repo --subscription $Sub --only-show-errors -o json | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or -not $t.StartsWith('[') -or -not $t.EndsWith(']')) { throw 'the list of names in staging could not be read' }
    $l = ConvertFrom-Json -InputObject $t -NoEnumerate
    if ($l -isnot [array] -or $l -cnotcontains 'r184-f5a1888') { throw 'the list of names in staging is not whole' }
    if ($l -ccontains $Tag) { throw 'this name is taken in staging' }
}
function Inside([string]$File) { $o = docker run --rm --platform linux/amd64 --network none --entrypoint sha256sum $Local $File; if ($LASTEXITCODE -ne 0) { throw "$File is not in the image" }; return (($o | Out-String).Trim() -split '\s+')[0] }

$Close = "az acr update -n $Production -g $Group --subscription $Sub --allow-trusted-services false"
$lock = $null; $code = 2; $receipt = [ordered]@{ step = 'studio-back-build'; result = 'STOPPED'; utc = $Stamp; commit = $B.commit; context_sha256 = $B.context_sha256; page_sha256 = $B.page_sha256; gateway_sha256 = $B.gateway_sha256; versions_sha256 = $B.versions_sha256; lists_sha256 = $B.lists_sha256; image = $null }
try {
    # the lock that every script of this release holds (Rollout.psm1, Enter-OnlyOne)
    $at = Join-Path ([Environment]::GetFolderPath('UserProfile')) '.azure-text-to-video-maintenance.lock'
    try { $lock = [System.IO.FileStream]::new($at, 'OpenOrCreate', 'ReadWrite', 'None') } catch { throw 'another script of this release is at work on this computer' }
    $w = [Text.Encoding]::UTF8.GetBytes("build of Studio's way back, since $Stamp, process $PID`n"); $lock.SetLength(0); $lock.Write($w, 0, $w.Length); $lock.Flush($true)
    Say "== Looking only. Source $($B.commit) =="
    foreach ($f in @(@('studio-back.tar', $B.context_sha256), @('r55-versions.json', $B.lists_sha256), @('studio_reads.py', $B.reads_sha256))) {
        $p = Join-Path $PSScriptRoot $f[0]; if (-not (Test-Path -LiteralPath $p)) { throw "$($f[0]) is missing" }; if ((Sha $p) -cne $f[1]) { throw "$($f[0]) is another file than the reviewed one" }; Say "$($f[0]): the reviewed file"
    }
    $id = az account show --subscription $Sub --query id -o tsv; if ($LASTEXITCODE -ne 0 -or $id -cne $Sub) { throw 'not signed in to our subscription' }
    $e = docker version --format '{{.Server.Os}}/{{.Server.Arch}}'; if ($LASTEXITCODE -ne 0 -or $e -cne 'linux/amd64') { throw 'Docker Desktop is not running' }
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
    $image = docker image inspect $Local --format '{{.Id}} {{.Os}}/{{.Architecture}}'; if ($LASTEXITCODE -ne 0 -or $image -cnotmatch '^(sha256:[0-9a-f]{64}) linux/amd64$') { throw 'the build gave no single image' }; $digest = $Matches[1]
    foreach ($f in @(@('/app/static/index.html', $B.page_sha256), @('/app/studio_durable_gateway/app.py', $B.gateway_sha256), @('/app/studio_durable_gateway/versions.py', $B.versions_sha256))) { if ((Inside $f[0]) -cne $f[1]) { throw "$($f[0]) in the image is not the reviewed one" } }
    $o = docker run --rm --platform linux/amd64 --network none -v "$($PSScriptRoot):/kit:ro" --entrypoint python $Local /kit/studio_reads.py /kit/r55-versions.json; if ($LASTEXITCODE -ne 0) { throw "the image does not read what 5.5 wrote: $o" }; Say "The image $(($o | Out-String).Trim())"

    Say '== Staging =='
    az acr login -n $Staging --subscription $Sub --only-show-errors; if ($LASTEXITCODE -ne 0) { throw 'the sign-in to staging failed' }
    Confirm-Free; $ref = "$Staging.azurecr.io/${Repo}:$Tag"; docker image tag $Local $ref; if ($LASTEXITCODE -ne 0) { throw 'the image could not be named' }
    docker image push $ref; if ($LASTEXITCODE -ne 0) { throw 'the push to staging failed' }
    $o = (docker buildx imagetools inspect $ref | Out-String); if ($LASTEXITCODE -ne 0 -or $o -cnotmatch '(?m)^Digest:\s+(sha256:[0-9a-f]{64})\s*$' -or $Matches[1] -cne $digest -or $o -cnotmatch '(?m)^MediaType:\s+application/vnd\.(oci\.image|docker\.distribution)\.manifest\.v[12]\+json\s*$') { throw 'staging does not hold exactly the image that was tried' }
    Say "Staging holds exactly the image that was tried: $digest"

    Say "== Copy into Production. If this window is closed or the PC goes off now, the registry can stay open. What closes it, after ADMIN's approval: $Close =="
    $no = ''; $private = $false; $taken = $false
    try {
        az acr update -n $Production -g $Group --subscription $Sub --allow-trusted-services true --only-show-errors -o none; if ($LASTEXITCODE -ne 0) { throw 'the registry did not open for the copy' }
        for ($i = 1; $i -le 6 -and -not $taken; $i++) { az acr import --name $Production -g $Group --subscription $Sub --registry $StagingId --source "$Repo@$digest" --image "${Repo}:$Tag" --only-show-errors; $taken = $LASTEXITCODE -eq 0; if (-not $taken -and $i -lt 6) { Start-Sleep -Seconds $(if ($env:STUDIO_BACK_TEST) { 0 } else { 30 }) } }
    } catch { $no = $_.Exception.Message } finally {
        for ($i = 1; $i -le 5 -and -not $private; $i++) {                                        # no failure in here may skip the next try
            try { az acr update -n $Production -g $Group --subscription $Sub --allow-trusted-services false --only-show-errors -o none } catch {}
            try { Start-Sleep -Seconds $(if ($env:STUDIO_BACK_TEST) { 0 } else { 10 }); $private = [bool](Test-Private (Registry)) } catch { $private = $false }
        }
        # in here, because after Ctrl+C nothing behind this block runs
        if (-not $private) { $receipt.result = 'REGISTRY NOT PROVEN PRIVATE'; $code = 1; Say "THE PRODUCTION REGISTRY IS NOT PROVEN PRIVATE. Tell the chat at once. What closes it, after ADMIN's approval: $Close" }
    }
    if (-not $private) { throw 'the Production registry is not proven private' }
    Say 'The Production registry was read back as private'
    if ($no) { throw $no }; if (-not $taken) { throw 'Production did not take the image' }
    $receipt.image = "$($B.registry)/$Repo@$digest"; $receipt.result = 'PASS'; $code = 0
    Say "RESULT: PASS. Nothing was installed.  STUDIO_BACK_IMAGE = $($receipt.image)   its page = $($B.page_sha256)"
} catch { Say "STOP: $($_.Exception.Message)" } finally {
    try { docker logout "$Staging.azurecr.io" 2>$null | Out-Null } catch {}
    $r = Join-Path (Get-Location) "studio-back-receipt-$Stamp.json"; $receipt | ConvertTo-Json | Set-Content -LiteralPath $r -Encoding utf8NoBOM; Say "Receipt $(Split-Path $r -Leaf), SHA-256 $(Sha $r)"
    if ($lock) { $lock.Dispose() }; exit $code
}
