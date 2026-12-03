# Mocks for the 0025 (A20.5 settle window) offline test. Dot-sourced by run-scenario.ps1 in a fresh powershell.exe.
# Replaced: wsl (a global function, found before wsl.exe) and az (must never be called by 0025).
# Any unmocked web call goes to a dead proxy and fails. Nothing contacts Azure, Entra, WSL or Fal.
[System.Net.WebRequest]::DefaultWebProxy = New-Object System.Net.WebProxy('http://127.0.0.1:9')
function global:az { Add-Content -LiteralPath (Join-Path $global:Work 'az-called.txt') -Value ($args -join ' '); $global:LASTEXITCODE = 99 }
function global:wsl {
  Add-Content -LiteralPath (Join-Path $global:Work 'wsl-args.txt') -Value ($args -join "`n")
  Add-Content -LiteralPath (Join-Path $global:Work 'wsl-args.txt') -Value '----'
  $mode = $args[11]
  Add-Content -LiteralPath (Join-Path $global:Work 'wsl-modes.txt') -Value $mode
  'To sign in, use a web browser to open the page https://microsoft.com/devicelogin and enter the code FAKE12345 to authenticate.'
  $code = 0
  switch ($global:Scenario) {
    'define-fail'      { if ($mode -eq 'define-reader') { $code = 78 } }
    'grant-fail'       { if ($mode -eq 'grant-reader') { $code = 78 } }
    'settle-held'      { if ($mode -eq 'settle') { $code = 78 } }
    'remove-reconcile' { if ($mode -eq 'remove-reader') { $code = 75 } }
    'remove-fail'      { if ($mode -eq 'remove-reader') { $code = 78 } }
  }
  "mock $mode exit $code"
  $global:LASTEXITCODE = $code
}
