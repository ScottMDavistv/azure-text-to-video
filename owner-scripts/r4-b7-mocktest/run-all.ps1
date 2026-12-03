# R4 B7: OFFLINE mocked test of 0023-r4-b7-collect.ps1 (Windows PowerShell 5.1). No WSL, no Azure, no Entra, no Fal.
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
$lines = @("0023/0024 B7 v7 collect and blob-role mocked test, Windows PowerShell $($PSVersionTable.PSVersion)", '')
foreach ($n in ($expected.Keys | Sort-Object)) { $lines += "  $n sha256 $($expected[$n])" }
$lines += ''
$pass = 0; $fail = 0
$tokens = $null; $errs = $null
[void][System.Management.Automation.Language.Parser]::ParseFile((Join-Path $here 'pkg\0023-r4-b7-collect.ps1'), [ref]$tokens, [ref]$errs)
if (@($errs).Count) { $fail++; $lines += "FAIL parse 0023: $(@($errs | ForEach-Object { $_.Message }) -join ' / ')" } else { $pass++; $lines += 'PASS parse 0023' }
$tokens = $null; $errs = $null
[void][System.Management.Automation.Language.Parser]::ParseFile((Join-Path $here 'pkg\0024-r4-b7-blob-role.ps1'), [ref]$tokens, [ref]$errs)
if (@($errs).Count) { $fail++; $lines += "FAIL parse 0024: $(@($errs | ForEach-Object { $_.Message }) -join ' / ')" } else { $pass++; $lines += 'PASS parse 0024' }

# scenario, expected exit, wsl called?, expected mode passed to the runner
$cases = @(
  @('preflight-ok', 0, $true, 'preflight'), @('preflight-held', 78, $true, 'preflight'),
  @('collect-no-approve', 64, $false, ''), @('collect-wrong-approve', 64, $false, ''),
  @('collect-approved', 0, $true, 'collect'), @('bad-mode', 1, $false, ''),
  @('sh-tampered', 78, $false, ''), @('bundle-tampered', 78, $false, ''), @('bundle-missing', 78, $false, ''),
  @('a10-wrong-bytes', 78, $false, ''), @('a10-missing', 78, $false, ''), @('a10-one-byte-short', 78, $false, ''),
  @('role-show', 0, $true, 'show'), @('role-define', 0, $true, 'define'), @('role-define-no-approve', 64, $false, ''), @('role-grant-no-approve', 64, $false, ''), @('role-grant-wrong', 64, $false, ''),
  @('role-grant', 0, $true, 'grant'), @('role-grant-3h', 0, $true, 'grant'), @('role-grant-5h', 1, $false, ''), @('role-remove-no-approve', 64, $false, ''), @('role-remove', 0, $true, 'remove'), @('role-reconcile', 75, $true, 'remove'),
  @('role-sh-tampered', 78, $false, ''), @('common-tampered', 78, $false, ''), @('role-common-tampered', 78, $false, ''), @('role-held', 78, $true, 'grant')
)
foreach ($c in $cases) {
  $name, $wantExit, $wantWsl, $wantMode = $c
  $work = Join-Path ([IO.Path]::GetTempPath()) ("r4 b7 test\" + $name)
  if (Test-Path $work) { Remove-Item -LiteralPath $work -Recurse -Force }
  $ps = Join-Path $work 'Powershell Scripts'; New-Item -ItemType Directory -Path (Join-Path $ps 'r4-b7') -Force | Out-Null
  New-Item -ItemType Directory -Path (Join-Path $work 'pilot-output') -Force | Out-Null
  Copy-Item -LiteralPath (Join-Path $here 'pkg\0023-r4-b7-collect.ps1') -Destination $ps
  Copy-Item -LiteralPath (Join-Path $here 'pkg\r4-b7\b7-wsl.sh') -Destination (Join-Path $ps 'r4-b7')
  Copy-Item -LiteralPath (Join-Path $here 'pkg\r4-b7\r4-b7-backend-e83bade.tar.gz') -Destination (Join-Path $ps 'r4-b7')
  Copy-Item -LiteralPath (Join-Path $here 'pkg\0024-r4-b7-blob-role.ps1') -Destination $ps
  Copy-Item -LiteralPath (Join-Path $here 'pkg\r4-b7\b7-role.sh') -Destination (Join-Path $ps 'r4-b7')
  Copy-Item -LiteralPath (Join-Path $here 'pkg\r4-b7\b7-common.sh') -Destination (Join-Path $ps 'r4-b7')
  $a10 = Join-Path $work 'pilot-output\r3-a10-paid-bedab896.mp4'
  Copy-Item -LiteralPath $a10Real -Destination $a10
  switch ($name) {
    'sh-tampered'      { Add-Content -LiteralPath (Join-Path $ps 'r4-b7\b7-wsl.sh') -Value '# extra' }
    'role-sh-tampered' { Add-Content -LiteralPath (Join-Path $ps 'r4-b7\b7-role.sh') -Value '# extra' }
    'common-tampered' { Add-Content -LiteralPath (Join-Path $ps 'r4-b7\b7-common.sh') -Value '# extra' }
    'role-common-tampered' { Add-Content -LiteralPath (Join-Path $ps 'r4-b7\b7-common.sh') -Value '# extra' }
    'bundle-tampered'  { $b = [IO.File]::ReadAllBytes((Join-Path $ps 'r4-b7\r4-b7-backend-e83bade.tar.gz')); $b[100] = $b[100] -bxor 1; [IO.File]::WriteAllBytes((Join-Path $ps 'r4-b7\r4-b7-backend-e83bade.tar.gz'), $b) }
    'bundle-missing'   { Remove-Item -LiteralPath (Join-Path $ps 'r4-b7\r4-b7-backend-e83bade.tar.gz') }
    'a10-wrong-bytes'  { $b = [IO.File]::ReadAllBytes($a10); $b[5000] = $b[5000] -bxor 1; [IO.File]::WriteAllBytes($a10, $b) }
    'a10-missing'      { Remove-Item -LiteralPath $a10 }
    'a10-one-byte-short' { $b = [IO.File]::ReadAllBytes($a10); [IO.File]::WriteAllBytes($a10, $b[0..($b.Length - 2)]) }
  }
  $argLine = '-NoProfile -ExecutionPolicy Bypass -File "{0}" -Scenario {1} -Work "{2}"' -f (Join-Path $here 'run-scenario.ps1'), $name, $work
  $out = Join-Path $results "$name.txt"
  $p = Start-Process -FilePath 'powershell.exe' -ArgumentList $argLine -RedirectStandardOutput $out -RedirectStandardError "$out.err" -NoNewWindow -PassThru
  $null = $p.Handle; $p.WaitForExit(); $code = $p.ExitCode
  $wslFile = Join-Path $work 'wsl-args.txt'
  $called = Test-Path -LiteralPath $wslFile
  $problems = @()
  if ($code -ne $wantExit) { $problems += "exit $code, expected $wantExit" }
  if ($called -ne $wantWsl) { $problems += "wsl called=$called, expected $wantWsl" }
  if (Test-Path -LiteralPath (Join-Path $work 'az-called.txt')) { $problems += 'az was called' }
  if ($called -and $wantWsl -and $name -like 'role-*') {
    $a = @((Get-Content -LiteralPath $wslFile) | Where-Object { $_ -ne '----' })
    $ws = '/mnt/' + $work.Substring(0,1).ToLowerInvariant() + '/' + ($work.Substring(3) -replace '\\', '/')
    $want = @('-d', 'Ubuntu-24.04', '--exec', '/usr/bin/env', '-i', 'PATH=/usr/bin:/bin', 'LANG=C.UTF-8', '/bin/bash', '--noprofile', '--norc', "$ws/Powershell Scripts/r4-b7/b7-role.sh", $wantMode)
    for ($i = 0; $i -lt $want.Count; $i++) { if ($a[$i] -cne $want[$i]) { $problems += "arg $i '$($a[$i])' expected '$($want[$i])'" } }
    $wantCount = 13; if ($wantMode -eq 'grant') { $wantCount = 14; $h = '2'; if ($name -eq 'role-grant-3h') { $h = '3' }; if ($a[13] -cne $h) { $problems += "hours arg '$($a[13])' expected '$h'" } }
    if ($a.Count -ne $wantCount -or $a[12] -notmatch ('^' + [regex]::Escape("$ws/Powershell Scripts/r4-evidence/b7-role-$wantMode-") + '\d{8}-\d{6}$')) { $problems += "evidence arg '$($a[12])'" }
    $logs = @(Get-ChildItem -LiteralPath (Join-Path $ps 'r4-evidence') -Recurse -Filter 'b7-role-log.txt')
    if ($logs.Count -ne 1 -or -not ((Get-Content -LiteralPath $logs[0].FullName -Raw) -match "exit=$wantExit")) { $problems += 'role log missing or wrong exit' }
  } elseif ($called -and $wantWsl) {
    $a = @((Get-Content -LiteralPath $wslFile) | Where-Object { $_ -ne '----' })
    $ws = '/mnt/' + $work.Substring(0,1).ToLowerInvariant() + '/' + ($work.Substring(3) -replace '\\', '/')
    $want = @('-d', 'Ubuntu-24.04', '--exec', '/usr/bin/env', '-i', 'PATH=/usr/bin:/bin', 'LANG=C.UTF-8', '/bin/bash', '--noprofile', '--norc', "$ws/Powershell Scripts/r4-b7/b7-wsl.sh", $wantMode,
              "$ws/Powershell Scripts/r4-b7/r4-b7-backend-e83bade.tar.gz", '99fdb07d433e388b90137960e4120dc37daa2321d5a478a9e025673b2176a7f7',
              "$ws/pilot-output/r3-a10-paid-bedab896.mp4")
    for ($i = 0; $i -lt $want.Count; $i++) { if ($a[$i] -cne $want[$i]) { $problems += "arg $i '$($a[$i])' expected '$($want[$i])'" } }
    if ($a.Count -ne 16 -or $a[15] -notmatch ('^' + [regex]::Escape("$ws/Powershell Scripts/r4-evidence/b7-$wantMode-") + '\d{8}-\d{6}$')) { $problems += "evidence arg '$($a[15])'" }
    $logs = @(Get-ChildItem -LiteralPath (Join-Path $ps 'r4-evidence') -Recurse -Filter 'b7-run-log.txt')
    if ($logs.Count -ne 1 -or -not ((Get-Content -LiteralPath $logs[0].FullName -Raw) -match "exit=$wantExit")) { $problems += 'run log missing or wrong exit' }
  }
  if ($called -and $wantWsl) {
    $allLogs = @(Get-ChildItem -LiteralPath (Join-Path $ps 'r4-evidence') -Recurse -Filter '*log.txt')
    foreach ($lg in $allLogs) { if ((Get-Content -LiteralPath $lg.FullName -Raw) -match 'FAKE12345|devicelogin') { $problems += "device code saved in $($lg.Name)" } }
    if (-not ((Get-Content -LiteralPath $out -Raw) -match 'FAKE12345')) { $problems += 'device code not shown on screen' }
  }
  if ($problems) { $fail++; $lines += "FAIL $name : $($problems -join '; ')" } else { $pass++; $lines += "PASS $name (exit $code)" }
}
$lines += ''; $lines += "TOTAL pass=$pass fail=$fail"
Set-Content -LiteralPath (Join-Path $results 'summary.txt') -Value $lines
$lines | Write-Output
if ($fail) { exit 1 } else { exit 0 }
