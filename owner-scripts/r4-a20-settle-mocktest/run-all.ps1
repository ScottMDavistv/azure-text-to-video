# R4 A20.5: OFFLINE mocked test of 0025-r4-a20-settle-window.ps1 (Windows PowerShell 5.1). No WSL, Azure, Entra or Fal.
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
$a10Real = Join-Path (Split-Path -Parent (Split-Path -Parent $here)) 'pilot-output\r3-a10-paid-bedab896.mp4'
if (-not (Test-Path -LiteralPath $a10Real)) { Write-Output "STOPPED: real A10 copy not found at $a10Real"; exit 1 }
$results = Join-Path $here 'results'
if (Test-Path $results) { Remove-Item -LiteralPath $results -Recurse -Force }
New-Item -ItemType Directory -Path $results | Out-Null
$lines = @("0025 A20.5 settle-window mocked test, Windows PowerShell $($PSVersionTable.PSVersion)", '')
foreach ($n in ($expected.Keys | Sort-Object)) { $lines += "  $n sha256 $($expected[$n])" }
$lines += ''
$pass = 0; $fail = 0
$tokens = $null; $errs = $null
[void][System.Management.Automation.Language.Parser]::ParseFile((Join-Path $here 'pkg\0025-r4-a20-settle-window.ps1'), [ref]$tokens, [ref]$errs)
if (@($errs).Count) { $fail++; $lines += "FAIL parse 0025: $(@($errs | ForEach-Object { $_.Message }) -join ' / ')" } else { $pass++; $lines += 'PASS parse 0025' }
$all = 'prepare-settle,define-reader,grant-reader,settle,remove-reader'
$g = '9db3778e-3f07-45e0-b74d-35b876bf702c'
# scenario, expected exit, expected wsl modes in order ('' = wsl never called), expected remove binding, CLEANUP-PENDING left?
$cases = @(
  @('ok', 0, $all, 'planned', $false), @('hours-2', 0, $all, 'planned', $false), @('settle-held', 78, $all, 'planned', $false),
  @('settle-throws', 1, $all, 'planned', $false),
  @('remove-reconcile', 75, $all, 'planned', $true), @('remove-fail', 78, $all, 'planned', $true),
  @('remove-no-closure', 78, $all, 'planned', $true), @('closure-mismatch', 78, $all, 'planned', $true),
  @('prepare-fail', 78, 'prepare-settle', '', $false), @('prepare-throws', 1, 'prepare-settle', '', $false),
  @('define-fail', 78, 'prepare-settle,define-reader', '', $false),
  @('grant-fail', 78, 'prepare-settle,define-reader,grant-reader,remove-reader', 'planned', $false),
  @('grant-refused', 78, 'prepare-settle,define-reader,grant-reader,remove-reader', 'planned', $false),
  @('grant-throws-after-create', 1, 'prepare-settle,define-reader,grant-reader,remove-reader', 'planned', $false),
  @('remove-only', 0, 'remove-reader', $g, $false), @('remove-only-no-bundle-no-a10', 0, 'remove-reader', $g, $false),
  @('remove-only-no-approve', 64, '', '', $false), @('remove-only-without-id', 64, '', '', $false),
  @('assignment-without-removeonly', 64, '', '', $false), @('bad-assignment', 1, '', '', $false),
  @('no-approve', 64, '', '', $false), @('wrong-approve', 64, '', '', $false), @('hours-3', 1, '', '', $false),
  @('role-tampered', 78, '', '', $false), @('common-tampered', 78, '', '', $false), @('wsl-tampered', 78, '', '', $false),
  @('bundle-tampered', 78, '', '', $false), @('a10-wrong-bytes', 78, '', '', $false)
)
foreach ($c in $cases) {
  $name, $wantExit, $wantModes, $wantExpect, $wantPending = $c
  $work = Join-Path ([IO.Path]::GetTempPath()) ("r4 a20 test\" + $name)
  if (Test-Path $work) { Remove-Item -LiteralPath $work -Recurse -Force }
  $ps = Join-Path $work 'Powershell Scripts'; New-Item -ItemType Directory -Path (Join-Path $ps 'r4-b7') -Force | Out-Null
  New-Item -ItemType Directory -Path (Join-Path $work 'pilot-output') -Force | Out-Null
  Copy-Item -LiteralPath (Join-Path $here 'pkg\0025-r4-a20-settle-window.ps1') -Destination $ps
  foreach ($f in 'b7-role.sh', 'b7-common.sh', 'b7-wsl.sh', 'r4-b7-backend-94a6186.tar.gz') { Copy-Item -LiteralPath (Join-Path $here "pkg\r4-b7\$f") -Destination (Join-Path $ps 'r4-b7') }
  $a10 = Join-Path $work 'pilot-output\r3-a10-paid-bedab896.mp4'
  Copy-Item -LiteralPath $a10Real -Destination $a10
  switch ($name) {
    'role-tampered'   { Add-Content -LiteralPath (Join-Path $ps 'r4-b7\b7-role.sh') -Value '# extra' }
    'common-tampered' { Add-Content -LiteralPath (Join-Path $ps 'r4-b7\b7-common.sh') -Value '# extra' }
    'wsl-tampered'    { Add-Content -LiteralPath (Join-Path $ps 'r4-b7\b7-wsl.sh') -Value '# extra' }
    'bundle-tampered' { $b = [IO.File]::ReadAllBytes((Join-Path $ps 'r4-b7\r4-b7-backend-94a6186.tar.gz')); $b[100] = $b[100] -bxor 1; [IO.File]::WriteAllBytes((Join-Path $ps 'r4-b7\r4-b7-backend-94a6186.tar.gz'), $b) }
    'a10-wrong-bytes' { $b = [IO.File]::ReadAllBytes($a10); $b[5000] = $b[5000] -bxor 1; [IO.File]::WriteAllBytes($a10, $b) }
    'remove-only-no-bundle-no-a10' { Remove-Item -LiteralPath (Join-Path $ps 'r4-b7\r4-b7-backend-94a6186.tar.gz'); Remove-Item -LiteralPath (Join-Path $ps 'r4-b7\b7-wsl.sh'); Remove-Item -LiteralPath $a10 }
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
    # the run's own GUID: chosen by 0025, passed to grant, and the ONLY one removed (and settled on)
    if ($grantGuid -notmatch '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$') { $problems += "grant GUID '$grantGuid'" }
    if ($exp -ne $grantGuid) { $problems += "remove bound to '$exp', grant planned '$grantGuid'" }
    # review 8: prepare ran before define/grant, and settle uses the run id prepare sealed
    $pr = Join-Path $work 'prepare-runid.txt'; $sr = Join-Path $work 'settle-runid.txt'
    if (Test-Path -LiteralPath $sr) { if (-not (Test-Path -LiteralPath $pr) -or (Get-Content -LiteralPath $pr -Raw).Trim() -cne (Get-Content -LiteralPath $sr -Raw).Trim()) { $problems += 'settle run id differs from the prepared run id' } }
    $sf = Join-Path $work 'settle-guid.txt'
    if (Test-Path -LiteralPath $sf) { $sg = (Get-Content -LiteralPath $sf -Raw).Trim(); if ($sg -ne $grantGuid) { $problems += "settle bound to '$sg', grant planned '$grantGuid'" } }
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
      if ($m -eq 'settle' -or $m -eq 'prepare-settle') {
        $sub = '3-settle'; $n = 18; if ($m -eq 'prepare-settle') { $sub = '0-prepare'; $n = 17 }
        if ($ca[10] -cne "$ws/Powershell Scripts/r4-b7/b7-wsl.sh" -or $ca[12] -cne "$ws/Powershell Scripts/r4-b7/r4-b7-backend-94a6186.tar.gz" -or
            $ca[13] -cne '23c49d18314e624662a948b012b9e66d754c988a839f78b62de5573eb83efce8' -or $ca[14] -cne "$ws/pilot-output/r3-a10-paid-bedab896.mp4" -or
            $ca[15] -notmatch ('^' + [regex]::Escape("$ws/Powershell Scripts/r4-evidence/a20-settle-") + '\d{8}-\d{6}-([0-9a-f]{8})/' + $sub + '$') -or $ca.Count -ne $n -or $ca[$n - 1] -cne $Matches[1]) { $problems += "$m args wrong: $($ca[10..($ca.Count-1)] -join ' | ')" }
      } else {
        if ($ca[10] -cne "$ws/Powershell Scripts/r4-b7/b7-role.sh" -or $ca[12] -notmatch ('^' + [regex]::Escape("$ws/Powershell Scripts/r4-evidence/a20-settle-") + '\d{8}-\d{6}-[0-9a-f]{8}/\d-\w+$')) { $problems += "role args wrong: $($ca[10..($ca.Count-1)] -join ' | ')" }
        if ($m -eq 'grant-reader') { $h = '1'; if ($name -eq 'hours-2') { $h = '2' }; if ($ca.Count -ne 15 -or $ca[13] -cne $h) { $problems += "grant args: hours '$($ca[13])' expected '$h', count $($ca.Count)" } }
        elseif ($m -eq 'remove-reader') { $wantG = $g; if ($wantExpect -eq 'planned') { $wantG = $grantGuid }; if ($ca.Count -ne 14 -or $ca[13] -cne $wantG) { $problems += "remove not bound to the planned GUID: '$($ca[13])'" } }
        elseif ($ca.Count -ne 13) { $problems += "$m arg count $($ca.Count)" }
      }
    }
    $root = @(Get-ChildItem -LiteralPath (Join-Path $ps 'r4-evidence') -Directory -Filter 'a20-settle-*')
    if ($root.Count -ne 1) { $problems += 'evidence root missing' } else {
      $sum = Get-Content -LiteralPath (Join-Path $root[0].FullName 'window-summary.txt') -Raw
      if ($sum -notmatch ('b7-role.sh=' + 'e149a4f91d127852f46241ce83a6d04b72e6922c33aa1b929896256c8e47de88')) { $problems += 'summary lacks full pins' }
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
