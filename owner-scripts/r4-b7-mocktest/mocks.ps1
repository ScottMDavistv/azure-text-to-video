# Mocks for the 0023 (R4 B7 collect) offline test. Dot-sourced by run-scenario.ps1 in a fresh powershell.exe.
# Replaced: wsl (a global function, found before wsl.exe) and az (must never be called by 0023).
# Any unmocked web call goes to a dead proxy and fails. Nothing contacts Azure, Entra, WSL or Fal.
[System.Net.WebRequest]::DefaultWebProxy = New-Object System.Net.WebProxy('http://127.0.0.1:9')
function global:az { Add-Content -LiteralPath (Join-Path $global:Work 'az-called.txt') -Value ($args -join ' '); $global:LASTEXITCODE = 99 }
function global:wsl {
  Add-Content -LiteralPath (Join-Path $global:Work 'wsl-args.txt') -Value ($args -join "`n")
  Add-Content -LiteralPath (Join-Path $global:Work 'wsl-args.txt') -Value '----'
  switch -Wildcard ($global:Scenario) {
    '*reconcile*' { 'To sign in, use a web browser to open the page https://microsoft.com/devicelogin and enter the code FAKE12345 to authenticate.'; 'RECONCILE-REQUIRED: the planned grant was never confirmed'; $global:LASTEXITCODE = 75 }
    '*held*' { 'To sign in, use a web browser to open the page https://microsoft.com/devicelogin and enter the code FAKE12345 to authenticate.'; 'STOPPED: owner file is not the A10 clip'; $global:LASTEXITCODE = 78 }
    default  { 'To sign in, use a web browser to open the page https://microsoft.com/devicelogin and enter the code FAKE12345 to authenticate.'; '== runtime'; 'os: Ubuntu 24.04.5 LTS'; '{"event": "one_clip_collect_preflight_ok", "status": "preflight_ok"}'; 'exit: 0'; $global:LASTEXITCODE = 0 }
  }
}
