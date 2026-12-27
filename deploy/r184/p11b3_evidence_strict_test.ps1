Set-StrictMode -Version Latest
$src = Get-Content $PSScriptRoot/p11b3_api_and_studio.ps1 -Raw
$ast = [System.Management.Automation.Language.Parser]::ParseInput($src, [ref]$null, [ref]$null)
foreach ($f in $ast.FindAll({ $args[0] -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $true)) { if ($f.Name -eq 'Parse-Line') { Invoke-Expression $f.Extent.Text } }
$lines = $src -split "`n"; $i = [array]::FindIndex($lines, [Predicate[string]]{ param($l) $l.Trim().StartsWith('$evidence = ($pp.pass') })
$expr = ($lines[$i..($i+3)] -join "`n")
foreach ($probe in @(
 '2026 stdout F R184P11PROBE {"health": [200], "job_create": [503, "studio_intake_paused"], "pass": true, "quote_preview": [401, "identity_required"], "setup_preview": [401, "identity_required"], "setup_status": [401, "identity_required"], "setup_stop": [401, "identity_required"], "writer": [200, true, true, true]}',
 '2026 stdout F R184P11PROBE {"health": [200], "job_create": [503, "studio_intake_paused"], "pass": true, "quote_preview": [401, "identity_required"], "setup_preview": [404, "not_found"], "setup_status": [401, "identity_required"], "setup_stop": [401, "identity_required"], "writer": [200, true, true, true]}',
 '2026 stdout F R184P11PROBE {"health": [200], "job_create": [503, "studio_intake_paused"], "pass": true, "quote_preview": [401, "identity_required"], "setup_preview": [401, "identity_required"], "setup_status": [401, "identity_required"], "setup_stop": [401, "identity_required"], "writer": [200, true, false, true]}')) {
  $pp = Parse-Line $probe 'R184P11PROBE'
  try { Invoke-Expression $expr; "evidence=$evidence" } catch { "threw: $($_.Exception.Message)" }
}
