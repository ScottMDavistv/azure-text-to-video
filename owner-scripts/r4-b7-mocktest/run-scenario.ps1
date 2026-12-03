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
  'role-show'             { & (Join-Path $ps '0024-r4-b7-blob-role.ps1') }
  'role-define'           { & (Join-Path $ps '0024-r4-b7-blob-role.ps1') -Mode define -Approve 'DEFINE-B7-ROLE' }
  'role-define-no-approve' { & (Join-Path $ps '0024-r4-b7-blob-role.ps1') -Mode define -Approve 'GRANT-BLOB-ROLE' }
  'role-grant-no-approve' { & (Join-Path $ps '0024-r4-b7-blob-role.ps1') -Mode grant }
  'role-grant-wrong'      { & (Join-Path $ps '0024-r4-b7-blob-role.ps1') -Mode grant -Approve 'REMOVE-BLOB-ROLE' }
  'role-grant'            { & (Join-Path $ps '0024-r4-b7-blob-role.ps1') -Mode grant -Approve 'GRANT-BLOB-ROLE' }
  'role-grant-3h'         { & (Join-Path $ps '0024-r4-b7-blob-role.ps1') -Mode grant -Approve 'GRANT-BLOB-ROLE' -Hours 3 }
  'role-grant-5h'         { & (Join-Path $ps '0024-r4-b7-blob-role.ps1') -Mode grant -Approve 'GRANT-BLOB-ROLE' -Hours 5 }
  'role-common-tampered'  { & (Join-Path $ps '0024-r4-b7-blob-role.ps1') -Mode grant -Approve 'GRANT-BLOB-ROLE' }
  'role-remove-no-approve' { & (Join-Path $ps '0024-r4-b7-blob-role.ps1') -Mode remove -Approve 'GRANT-BLOB-ROLE' }
  'role-remove'           { & (Join-Path $ps '0024-r4-b7-blob-role.ps1') -Mode remove -Approve 'REMOVE-BLOB-ROLE' }
  'role-reconcile'        { & (Join-Path $ps '0024-r4-b7-blob-role.ps1') -Mode remove -Approve 'REMOVE-BLOB-ROLE' }
  'role-sh-tampered'      { & (Join-Path $ps '0024-r4-b7-blob-role.ps1') -Mode grant -Approve 'GRANT-BLOB-ROLE' }
  'role-held'             { & (Join-Path $ps '0024-r4-b7-blob-role.ps1') -Mode grant -Approve 'GRANT-BLOB-ROLE' }
  default                 { & $script }
}
exit $LASTEXITCODE
