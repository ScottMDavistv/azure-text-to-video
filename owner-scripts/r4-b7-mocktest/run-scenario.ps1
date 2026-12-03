# One mocked 0023 scenario in this (fresh) process. The script under test ends the process with its exit code.
param([Parameter(Mandatory)] [string] $Scenario, [Parameter(Mandatory)] [string] $Work)
$ErrorActionPreference = 'Stop'
$global:Scenario = $Scenario; $global:Work = $Work
. (Join-Path $PSScriptRoot 'mocks.ps1')
$ps = Join-Path $Work 'Powershell Scripts'
$script = Join-Path $ps '0023-r4-b7-collect.ps1'
switch ($Scenario) {
  'preflight-ok'          { & $script }
  'preflight-held'        { & $script -Mode preflight }
  'collect-no-approve'    { & $script -Mode collect }
  'collect-wrong-approve' { & $script -Mode collect -Approve 'store-a10-once' }
  'collect-approved'      { & $script -Mode collect -Approve 'STORE-A10-ONCE' }
  'bad-mode'              { & $script -Mode execute }
  default                 { & $script }
}
exit $LASTEXITCODE
