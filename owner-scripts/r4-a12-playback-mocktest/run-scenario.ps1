# One mocked 0026 scenario in this (fresh) process. The script under test ends the process with its exit code.
param([Parameter(Mandatory)] [string] $Scenario, [Parameter(Mandatory)] [string] $Work)
$ErrorActionPreference = 'Stop'
$global:Scenario = $Scenario; $global:Work = $Work
. (Join-Path $PSScriptRoot 'mocks.ps1')
$script = Join-Path (Join-Path $Work 'Powershell Scripts') '0026-r4-a12-playback-window.ps1'
$g = '9db3778e-3f07-45e0-b74d-35b876bf702c'
switch ($Scenario) {
  'no-approve'    { & $script }
  'wrong-approve' { & $script -Approve 'playback-a10-window' }
  'hours-2'       { & $script -Approve 'PLAYBACK-A10-WINDOW' -Hours 2 }
  'hours-3'       { & $script -Approve 'PLAYBACK-A10-WINDOW' -Hours 3 }
  'remove-only'   { & $script -Approve 'PLAYBACK-A10-WINDOW' -RemoveOnly -AssignmentId $g }
  'remove-only-no-bundle' { & $script -Approve 'PLAYBACK-A10-WINDOW' -RemoveOnly -AssignmentId $g }
  'remove-only-no-approve' { & $script -RemoveOnly -AssignmentId $g }
  'assignment-without-removeonly' { & $script -Approve 'PLAYBACK-A10-WINDOW' -AssignmentId $g }
  'bad-assignment' { & $script -Approve 'PLAYBACK-A10-WINDOW' -RemoveOnly -AssignmentId 'NOT-A-GUID' }
  'remove-only-without-id' { & $script -Approve 'PLAYBACK-A10-WINDOW' -RemoveOnly }
  'settle-token'  { & $script -Approve 'SETTLE-A10-WINDOW' }
  default         { & $script -Approve 'PLAYBACK-A10-WINDOW' }
}
exit $LASTEXITCODE
