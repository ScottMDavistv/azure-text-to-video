Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$src = Get-Content $PSScriptRoot/p11b_real_ledger_switch.ps1 -Raw
$ast = [System.Management.Automation.Language.Parser]::ParseInput($src, [ref]$null, [ref]$null)
foreach ($f in $ast.FindAll({ $args[0] -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $true)) {
  if ($f.Name -in @('EnvMap','EnvVal','Env-With','Env-Diff','Copy-Deep','Snap')) { Invoke-Expression $f.Extent.Text } }
# the F2 guard lines exactly as in the script
$line = @($src -split "`n" | Where-Object { $_.StartsWith('$fDiff = ') })[0]
"guard line: $line"
$base = '[{"name":"A","value":"1"},{"name":"B","value":"2"}]' | ConvertFrom-Json
$tplA = [pscustomobject]@{ containers = @([pscustomobject]@{ env = $base }) }
foreach ($case in @(@{n='zero'; e='[{"name":"A","value":"1"},{"name":"B","value":"2"}]'}, @{n='one'; e='[{"name":"A","value":"9"},{"name":"B","value":"2"}]'}, @{n='two'; e='[{"name":"A","value":"9"}]'})) {
  $cur = [pscustomobject]@{ properties = [pscustomobject]@{ template = [pscustomobject]@{ containers = @([pscustomobject]@{ env = ($case.e | ConvertFrom-Json) }) } } }
  Invoke-Expression $line
  "$($case.n): count=$($fDiff.Count) pass=$($fDiff.Count -eq 0)"
}
