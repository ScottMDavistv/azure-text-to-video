# One mocked 0027 scenario in this (fresh) process. The script under test ends the process with its exit code.
param([Parameter(Mandatory)] [string] $Scenario, [Parameter(Mandatory)] [string] $Work)
$ErrorActionPreference = 'Stop'
$global:Scenario = $Scenario; $global:Work = $Work
. (Join-Path $PSScriptRoot 'mocks.ps1')
$script = Join-Path (Join-Path $Work 'Powershell Scripts') '0027-r4-r3-evidence-upload-window.ps1'
$g = '9db3778e-3f07-45e0-b74d-35b876bf702c'
switch ($Scenario) {
  'no-approve'    { & $script }
  'wrong-approve' { & $script -Approve 'upload-r3-evidence-window' }
  'hours-2'       { & $script -Approve 'UPLOAD-R3-EVIDENCE-WINDOW' -Hours 2 }
  'hours-3'       { & $script -Approve 'UPLOAD-R3-EVIDENCE-WINDOW' -Hours 3 }
  'remove-only'   { & $script -Approve 'UPLOAD-R3-EVIDENCE-WINDOW' -RemoveOnly -AssignmentId $g }
  'remove-only-no-upload-script' { & $script -Approve 'UPLOAD-R3-EVIDENCE-WINDOW' -RemoveOnly -AssignmentId $g }
  'remove-only-no-approve' { & $script -RemoveOnly -AssignmentId $g }
  'assignment-without-removeonly' { & $script -Approve 'UPLOAD-R3-EVIDENCE-WINDOW' -AssignmentId $g }
  'bad-assignment' { & $script -Approve 'UPLOAD-R3-EVIDENCE-WINDOW' -RemoveOnly -AssignmentId 'NOT-A-GUID' }
  'remove-only-without-id' { & $script -Approve 'UPLOAD-R3-EVIDENCE-WINDOW' -RemoveOnly }
  'other-token'   { & $script -Approve 'PLAYBACK-A10-WINDOW' }
  default         { & $script -Approve 'UPLOAD-R3-EVIDENCE-WINDOW' }
}
exit $LASTEXITCODE
