# One mocked 0025 scenario in this (fresh) process. The script under test ends the process with its exit code.
param([Parameter(Mandatory)] [string] $Scenario, [Parameter(Mandatory)] [string] $Work)
$ErrorActionPreference = 'Stop'
$global:Scenario = $Scenario; $global:Work = $Work
. (Join-Path $PSScriptRoot 'mocks.ps1')
$script = Join-Path (Join-Path $Work 'Powershell Scripts') '0025-r4-a20-settle-window.ps1'
switch ($Scenario) {
  'no-approve'    { & $script }
  'wrong-approve' { & $script -Approve 'settle-a10-window' }
  'hours-2'       { & $script -Approve 'SETTLE-A10-WINDOW' -Hours 2 }
  'hours-3'       { & $script -Approve 'SETTLE-A10-WINDOW' -Hours 3 }
  'remove-only'   { & $script -Approve 'SETTLE-A10-WINDOW' -RemoveOnly }
  'remove-only-no-approve' { & $script -RemoveOnly }
  default         { & $script -Approve 'SETTLE-A10-WINDOW' }
}
exit $LASTEXITCODE
