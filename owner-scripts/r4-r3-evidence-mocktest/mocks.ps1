# Mocks for the 0027 (D61 r3-evidence upload window) offline test. Dot-sourced by run-scenario.ps1 in a fresh powershell.exe.
# Replaced: wsl (a global function, found before wsl.exe) and az (must never be called by 0027).
# Any unmocked web call goes to a dead proxy and fails. Nothing contacts Azure, Entra, WSL or Fal.
# The wsl mock plays ev-role.sh / ev-upload.sh: grant writes b7-role-planned.txt, remove writes the closure record.
[System.Net.WebRequest]::DefaultWebProxy = New-Object System.Net.WebProxy('http://127.0.0.1:9')
function global:az { Add-Content -LiteralPath (Join-Path $global:Work 'az-called.txt') -Value ($args -join ' '); $global:LASTEXITCODE = 99 }
function global:Win($w) { if ($w -match '^/mnt/([a-z])/(.*)$') { return ($Matches[1].ToUpperInvariant() + ':\' + ($Matches[2] -replace '/', '\')) } else { return $w } }
$global:Planned = '9db3778e-3f07-45e0-b74d-35b876bf702c'
function global:wsl {
  Add-Content -LiteralPath (Join-Path $global:Work 'wsl-args.txt') -Value ($args -join "`n")
  Add-Content -LiteralPath (Join-Path $global:Work 'wsl-args.txt') -Value '----'
  $mode = [string]$args[11]; if ([string]$args[10] -like '*/ev-upload.sh') { $mode = 'ev-' + $mode }
  Add-Content -LiteralPath (Join-Path $global:Work 'wsl-modes.txt') -Value $mode
  'To sign in, use a web browser to open the page https://microsoft.com/devicelogin and enter the code FAKE12345 to authenticate.'
  $sc = $global:Scenario; $code = 0
  if ($mode -eq 'ev-container') {
    if ($sc -eq 'container-fail') { $code = 78 }
  } elseif ($mode -eq 'ev-upload') {
    Add-Content -LiteralPath (Join-Path $global:Work 'settle-guid.txt') -Value ([string]$args[14])
    if ($sc -eq 'upload-throws') { throw 'mock: WSL died during the upload' }
    if ($sc -eq 'upload-fail') { $code = 78 }
  } else {
    $evid = Win $args[12]
    if ($mode -eq 'grant') {
      $g = [string]$args[14]
      Add-Content -LiteralPath (Join-Path $global:Work 'grant-guid.txt') -Value $g
      if ($sc -ne 'grant-refused') { Set-Content -LiteralPath (Join-Path $evid 'b7-role-planned.txt') -Value $g }
      if ($sc -eq 'grant-throws-after-create') { throw 'mock: host error after Azure accepted the grant' }
      if ($sc -eq 'grant-fail' -or $sc -eq 'grant-refused') { $code = 78 }
    }
    if ($mode -eq 'remove') {
      Add-Content -LiteralPath (Join-Path $global:Work 'remove-expect.txt') -Value ([string]$args[13])
      switch ($sc) {
        'remove-reconcile' { $code = 75 }
        'remove-fail'      { $code = 78 }
        'remove-no-closure' { }
        default {
          $g = [string]$args[13]; if ($sc -eq 'closure-mismatch') { $g = '00000000-0000-4000-8000-000000000000' }
          Set-Content -LiteralPath (Join-Path $evid 'b7-role-receipt-closed.json') -Value ('{"state": "closed", "id": "/subscriptions/x/providers/Microsoft.Authorization/roleAssignments/' + $g + '", "final_readback": "HTTP 404 RoleAssignmentNotFound (exact ID)"}')
        }
      }
    }
  }
  "mock $mode exit $code"
  $global:LASTEXITCODE = $code
}
