<#
Release 5.5: the rollout. What it does is only in the sealed plan; how it does it is in Rollout.psm1 next to this file.

  How everything is now, to seal a plan with it (only reads; the plan is the one from plans\, not yet sealed):
      pwsh -File .\read_start.ps1 -Plan plans\1-mp4.json -Subscription <id> -Out start-1.json
  Look only (reads, and short check runs of existing jobs; changes nothing):
      pwsh -File .\rollout.ps1 -Plan 1-mp4.sealed.json -PlanSha256 <hash> -EngineSha256 <hash> -CheckOnly
  One stage, after ADMIN approved exactly these two hashes:
      pwsh -File .\rollout.ps1 -Plan 1-mp4.sealed.json -PlanSha256 <hash> -EngineSha256 <hash> -Stage 1 -NobodyElse
  Going on after a stage or a stop, after ADMIN approved exactly the last checkpoint that was shown:
      ... -Stage 2 -Continue <hash of the last checkpoint> -NobodyElse
-Settle before Resume: after every good end and after every stop (finds out what became of everything, waits until Azure's logs had their
time, and finishes the evidence; changes nothing). Without it the next plan cannot be sealed:
      ... -Settle -Continue <hash of the last checkpoint> -NobodyElse
After a good end it also works later, after a Resume. After a stop, run it before Resume, and start or change nothing in Azure before it. If Resume was
pressed all the same, both Stops must be set again, and every part must be as the stop left it.
-NobodyElse is ADMIN's word: while this runs he is the only operator. Nobody, he included, presses Resume, Start or Stop, starts another
script or deployment, or changes anything in Azure. Two scripts of this release never run at once on this computer.
A change that never arrived is never sent a second time. What is left then needs a new plan, sealed from a new look.

It needs PowerShell 7 and the Azure CLI, signed in as ADMIN. Both stops of the ledger and the Stop of the voice services must be set
before; it proves them and never presses or lifts one. No render, no Fal request, no key, no right, no deletion. No paid service call, but
one harmless sentence for Azure's content check in plan 5.
What it writes is in the folder "rollout-<plan>" next to the plan, which the next plan needs, and in ".r55-rollout" in ADMIN's own folder. Exit 0: done. Exit 2: stopped, nothing is repeated by itself.
#>
param([Parameter(Mandatory)][string]$Plan, [Parameter(Mandatory)][ValidatePattern('^[0-9a-f]{64}$')][string]$PlanSha256, [Parameter(Mandatory)][ValidatePattern('^[0-9a-f]{64}$')][string]$EngineSha256,
    [switch]$CheckOnly, [switch]$Settle, [ValidateRange(1, 9)][int]$Stage = 1, [string]$Continue = '',
    [switch]$NobodyElse, [ValidatePattern('^[0-9a-f]{64}(,[0-9a-f]{64})*$')][string[]]$Evidence = @())
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
if ($PSVersionTable.PSVersion.Major -lt 7) { throw 'PowerShell 7 is needed (pwsh)' }
$engine = Join-Path $PSScriptRoot 'Rollout.psm1'; $hash = (Get-FileHash -LiteralPath $engine -Algorithm SHA256).Hash.ToLowerInvariant()
if ($hash -cne $EngineSha256) { Write-Host 'STOP: Rollout.psm1 is not the approved file'; exit 2 }
$file = (Resolve-Path -LiteralPath $Plan).Path
Import-Module $engine -Force
exit (Invoke-Rollout -PlanFile $file -PlanSha256 $PlanSha256 -ScriptSha $hash -Folder (Join-Path (Split-Path $file) "rollout-$([IO.Path]::GetFileNameWithoutExtension($file))") -CheckOnly:$CheckOnly -Settle:$Settle -Stage $Stage -Continue $Continue -NobodyElse:$NobodyElse -Evidence @($Evidence | ForEach-Object { $_.Split(',') }))          # "pwsh -File" hands over "a,b" as one text
