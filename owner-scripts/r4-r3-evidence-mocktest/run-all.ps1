# R4 D61: OFFLINE mocked test of 0027-r4-r3-evidence-upload-window.ps1 (Windows PowerShell 5.1). No WSL, Azure, Entra or Fal.
#   powershell -ExecutionPolicy Bypass -File .\run-all.ps1
# Each scenario runs in its own fresh powershell.exe against a copy of the packaged files in a temp tree
# whose path contains a space. results\summary.txt has the verdicts.
$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
$expected = @{}
foreach ($l in Get-Content -LiteralPath (Join-Path $here 'SCRIPTS-SHA256.txt')) { $p = $l -split '\s+'; if ($p.Count -ge 2) { $expected[$p[1].TrimStart('*')] = $p[0] } }
foreach ($n in $expected.Keys) {
  $sha = (Get-FileHash -LiteralPath (Join-Path $here $n) -Algorithm SHA256).Hash.ToLowerInvariant()
  if ($sha -ne $expected[$n]) { Write-Output "STOPPED: $n is not the packaged file ($sha)"; exit 1 }
}
$manReal = Join-Path (Split-Path -Parent $here) 'r3-evidence\SHA256SUMS.txt'
if (-not (Test-Path -LiteralPath $manReal)) { Write-Output "STOPPED: real manifest not found at $manReal"; exit 1 }
$results = Join-Path $here 'results'
if (Test-Path $results) { Remove-Item -LiteralPath $results -Recurse -Force }
New-Item -ItemType Directory -Path $results | Out-Null
$lines = @("0027 D61 r3-evidence upload-window mocked test, Windows PowerShell $($PSVersionTable.PSVersion)", '')
foreach ($n in ($expected.Keys | Sort-Object)) { $lines += "  $n sha256 $($expected[$n])" }
$lines += ''
$pass = 0; $fail = 0
$tokens = $null; $errs = $null
[void][System.Management.Automation.Language.Parser]::ParseFile((Join-Path $here 'pkg\0027-r4-r3-evidence-upload-window.ps1'), [ref]$tokens, [ref]$errs)
if (@($errs).Count) { $fail++; $lines += "FAIL parse 0027: $(@($errs | ForEach-Object { $_.Message }) -join ' / ')" } else { $pass++; $lines += 'PASS parse 0027' }
$all = 'ev-container,grant,ev-upload,remove'
$g = '9db3778e-3f07-45e0-b74d-35b876bf702c'
# scenario, expected exit, expected wsl modes in order ('' = wsl never called), expected remove binding, CLEANUP-PENDING left?
$cases = @(
  @('ok', 0, $all, 'planned', $false), @('hours-2', 0, $all, 'planned', $false), @('upload-fail', 78, $all, 'planned', $false),
  @('upload-throws', 1, $all, 'planned', $false),
  @('remove-reconcile', 75, $all, 'planned', $true), @('remove-fail', 78, $all, 'planned', $true),
  @('remove-no-closure', 78, $all, 'planned', $true), @('closure-mismatch', 78, $all, 'planned', $true),
  @('container-fail', 78, 'ev-container', '', $false),
  @('grant-fail', 78, 'ev-container,grant,remove', 'planned', $false),
  @('grant-refused', 78, 'ev-container,grant,remove', 'planned', $false),
  @('grant-throws-after-create', 1, 'ev-container,grant,remove', 'planned', $false),
  @('remove-only', 0, 'remove', $g, $false), @('remove-only-no-upload-script', 0, 'remove', $g, $false),
  @('remove-only-no-approve', 64, '', '', $false), @('remove-only-without-id', 64, '', '', $false),
  @('assignment-without-removeonly', 64, '', '', $false), @('bad-assignment', 1, '', '', $false),
  @('no-approve', 64, '', '', $false), @('wrong-approve', 64, '', '', $false), @('hours-3', 1, '', '', $false),
  @('other-token', 64, '', '', $false),
  @('evrole-tampered', 78, '', '', $false), @('common-tampered', 78, '', '', $false), @('evupload-tampered', 78, '', '', $false),
  @('manifest-tampered', 78, '', '', $false), @('manifest-missing', 78, '', '', $false)
)
foreach ($c in $cases) {
  $name, $wantExit, $wantModes, $wantExpect, $wantPending = $c
  $work = Join-Path ([IO.Path]::GetTempPath()) ("r4 d61 test\" + $name)
  if (Test-Path $work) { Remove-Item -LiteralPath $work -Recurse -Force }
  $ps = Join-Path $work 'Powershell Scripts'; New-Item -ItemType Directory -Path (Join-Path $ps 'r4-b7') -Force | Out-Null
  Copy-Item -LiteralPath (Join-Path $here 'pkg\0027-r4-r3-evidence-upload-window.ps1') -Destination $ps
  foreach ($f in 'ev-role.sh', 'b7-common.sh', 'ev-upload.sh') { Copy-Item -LiteralPath (Join-Path $here "pkg\r4-b7\$f") -Destination (Join-Path $ps 'r4-b7') }
  New-Item -ItemType Directory -Path (Join-Path $ps 'r3-evidence') -Force | Out-Null
  Copy-Item -LiteralPath $manReal -Destination (Join-Path $ps 'r3-evidence\SHA256SUMS.txt')
  switch ($name) {
    'evrole-tampered' { Add-Content -LiteralPath (Join-Path $ps 'r4-b7\ev-role.sh') -Value '# extra' }
    'evupload-tampered' { Add-Content -LiteralPath (Join-Path $ps 'r4-b7\ev-upload.sh') -Value '# extra' }
    'manifest-tampered' { Add-Content -LiteralPath (Join-Path $ps 'r3-evidence\SHA256SUMS.txt') -Value 'x' }
    'manifest-missing' { Remove-Item -LiteralPath (Join-Path $ps 'r3-evidence\SHA256SUMS.txt') }
    'common-tampered' { Add-Content -LiteralPath (Join-Path $ps 'r4-b7\b7-common.sh') -Value '# extra' }
    'remove-only-no-upload-script' { Remove-Item -LiteralPath (Join-Path $ps 'r4-b7\ev-upload.sh'); Remove-Item -LiteralPath (Join-Path $ps 'r3-evidence\SHA256SUMS.txt') }
  }
  $argLine = '-NoProfile -ExecutionPolicy Bypass -File "{0}" -Scenario {1} -Work "{2}"' -f (Join-Path $here 'run-scenario.ps1'), $name, $work
  $out = Join-Path $results "$name.txt"
  $p = Start-Process -FilePath 'powershell.exe' -ArgumentList $argLine -RedirectStandardOutput $out -RedirectStandardError "$out.err" -NoNewWindow -PassThru
  $null = $p.Handle; $p.WaitForExit(); $code = $p.ExitCode
  $problems = @()
  if ($code -ne $wantExit) { $problems += "exit $code, expected $wantExit" }
  $modesFile = Join-Path $work 'wsl-modes.txt'
  $modes = ''; if (Test-Path -LiteralPath $modesFile) { $modes = (@(Get-Content -LiteralPath $modesFile) -join ',') }
  if ($modes -ne $wantModes) { $problems += "wsl modes '$modes', expected '$wantModes'" }
  if (Test-Path -LiteralPath (Join-Path $work 'az-called.txt')) { $problems += 'az was called' }
  $expFile = Join-Path $work 'remove-expect.txt'
  $exp = ''; if (Test-Path -LiteralPath $expFile) { $exp = (@(Get-Content -LiteralPath $expFile) -join ',').Trim() }
  $grantGuid = ''; $gf = Join-Path $work 'grant-guid.txt'; if (Test-Path -LiteralPath $gf) { $grantGuid = (@(Get-Content -LiteralPath $gf) -join ',').Trim() }
  if ($wantExpect -eq 'planned') {
    # the run's own GUID: chosen by 0027, passed to grant, and the ONLY one removed (and checked on)
    if ($grantGuid -notmatch '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$') { $problems += "grant GUID '$grantGuid'" }
    if ($exp -ne $grantGuid) { $problems += "remove bound to '$exp', grant planned '$grantGuid'" }
    $sf = Join-Path $work 'settle-guid.txt'
    if (Test-Path -LiteralPath $sf) { $sg = (Get-Content -LiteralPath $sf -Raw).Trim(); if ($sg -ne $grantGuid) { $problems += "upload bound to '$sg', grant planned '$grantGuid'" } }
  } elseif ($exp -ne $wantExpect) { $problems += "remove bound to '$exp', expected '$wantExpect'" }
  $pend = @(Get-ChildItem -LiteralPath (Join-Path $ps 'r4-evidence') -Recurse -Filter 'CLEANUP-PENDING.txt' -ErrorAction SilentlyContinue).Count -gt 0
  if ($pend -ne $wantPending) { $problems += "CLEANUP-PENDING present=$pend, expected $wantPending" }
  if ($wantModes) {
    $a = @((Get-Content -LiteralPath (Join-Path $work 'wsl-args.txt')) -split "`n")
    $ws = '/mnt/' + $work.Substring(0,1).ToLowerInvariant() + '/' + ($work.Substring(3) -replace '\\', '/')
    $prefix = @('-d', 'Ubuntu-24.04', '--exec', '/usr/bin/env', '-i', 'PATH=/usr/bin:/bin', 'LANG=C.UTF-8', '/bin/bash', '--noprofile', '--norc')
    for ($i = 0; $i -lt $prefix.Count; $i++) { if ($a[$i] -cne $prefix[$i]) { $problems += "arg $i '$($a[$i])' expected '$($prefix[$i])'" } }
    $calls = @(((Get-Content -LiteralPath (Join-Path $work 'wsl-args.txt') -Raw) -split "----\r?\n") | Where-Object { $_.Trim() })
    foreach ($call in $calls) {
      $ca = @($call.TrimEnd() -split "\r?\n")
      $m = $ca[11]
      if ($ca[10] -like '*/ev-upload.sh') {
        $evRe = '^' + [regex]::Escape("$ws/Powershell Scripts/r4-evidence/r3-evidence-upload-") + '\d{8}-\d{6}-[0-9a-f]{8}/\d-\w+$'
        if ($ca[10] -cne "$ws/Powershell Scripts/r4-b7/ev-upload.sh") { $problems += "ev-upload path wrong: $($ca[10])" }
        elseif ($ca[11] -ceq 'container') { if ($ca.Count -ne 13 -or $ca[12] -notmatch $evRe) { $problems += "container args wrong: $($ca[10..($ca.Count-1)] -join ' | ')" } }
        elseif ($ca[11] -ceq 'upload') {
          if ($ca.Count -ne 15 -or $ca[12] -cne "$ws/Powershell Scripts/r3-evidence" -or $ca[13] -notmatch $evRe) { $problems += "upload args wrong: $($ca[10..($ca.Count-1)] -join ' | ')" }
        } else { $problems += "ev-upload mode '$($ca[11])'" }
      } else {
        if ($ca[10] -cne "$ws/Powershell Scripts/r4-b7/ev-role.sh" -or $ca[12] -notmatch ('^' + [regex]::Escape("$ws/Powershell Scripts/r4-evidence/r3-evidence-upload-") + '\d{8}-\d{6}-[0-9a-f]{8}/\d-\w+$')) { $problems += "role args wrong: $($ca[10..($ca.Count-1)] -join ' | ')" }
        if ($m -eq 'grant') { $h = '1'; if ($name -eq 'hours-2') { $h = '2' }; if ($ca.Count -ne 15 -or $ca[13] -cne $h) { $problems += "grant args: hours '$($ca[13])' expected '$h', count $($ca.Count)" } }
        elseif ($m -eq 'remove') { $wantG = $g; if ($wantExpect -eq 'planned') { $wantG = $grantGuid }; if ($ca.Count -ne 14 -or $ca[13] -cne $wantG) { $problems += "remove not bound to the planned GUID: '$($ca[13])'" } }
        elseif ($ca.Count -ne 13) { $problems += "$m arg count $($ca.Count)" }
      }
    }
    $root = @(Get-ChildItem -LiteralPath (Join-Path $ps 'r4-evidence') -Directory -Filter 'r3-evidence-upload-*')
    if ($root.Count -ne 1) { $problems += 'evidence root missing' } else {
      $sum = Get-Content -LiteralPath (Join-Path $root[0].FullName 'window-summary.txt') -Raw
      if ($sum -notmatch ('b7-common.sh=' + 'f1e99af66efec957d25fb686f15e740b6772341e5239b91b38a752c51dabfc8a')) { $problems += 'summary lacks full pins' }
      foreach ($lg in @(Get-ChildItem -LiteralPath $root[0].FullName -Recurse -File)) { if ((Get-Content -LiteralPath $lg.FullName -Raw) -match 'FAKE12345|devicelogin') { $problems += "device code saved in $($lg.Name)" } }
    }
    if (-not ((Get-Content -LiteralPath $out -Raw) -match 'FAKE12345')) { $problems += 'device code not shown on screen' }
  }
  if ($problems) { $fail++; $lines += "FAIL $name : $($problems -join '; ')" } else { $pass++; $lines += "PASS $name (exit $code)" }
}
$lines += ''; $lines += "TOTAL pass=$pass fail=$fail"
Set-Content -LiteralPath (Join-Path $results 'summary.txt') -Value $lines
$lines | Write-Output
if ($fail) { exit 1 } else { exit 0 }
