<#
Release 5.5: how every part of a plan is now. Only reads (GET and "revision list"); it starts nothing and changes nothing. It needs
ADMIN's approval like every live read. The file it writes goes into seal_plan.py with --start; the rollout begins only if Azure still
says exactly the same. No secret's value is in it; if Azure ever showed one, nothing is written.
#>
param([Parameter(Mandatory)][string]$Plan, [Parameter(Mandatory)][ValidatePattern('^[0-9a-f-]{36}$')][string]$Subscription, [Parameter(Mandatory)][string]$Out)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
if ($PSVersionTable.PSVersion.Major -lt 7) { throw 'PowerShell 7 is needed (pwsh)' }
Import-Module (Join-Path $PSScriptRoot 'Rollout.psm1') -Force
exit (Read-Start -PlanFile (Resolve-Path -LiteralPath $Plan).Path -Subscription $Subscription -OutFile ([IO.Path]::GetFullPath($Out, (Get-Location).Path)))
