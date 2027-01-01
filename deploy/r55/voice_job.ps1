#Requires -Version 7
<#
Release 5.5 (R221): while the voice job looks for work every minute, this watches what that really costs, and is the way back to every
five minutes. Three uses, each only with ADMIN's approval:

  -Look -Folder <dir>        Reads the job, Azure's list of its runs and which runs the lasting log names, writes them as one new file,
                             and says OK, HOLD or BACK. It changes nothing. Meant for Windows' Task Scheduler on ADMIN's main PC, every
                             30 minutes, from before the first minute of the new schedule until R222 replaces it.
  -Back                      Shows the one change back to 300 seconds, with its SHA-256. It changes nothing.
  -Back -Approved <sha256> -NobodyElse
                             Sends exactly that change, once, and reads it back. It needs no stop of the ledger or of the services: no
                             program, setting or run is touched, only how often Azure looks. A lost answer is looked up, never repeated.

ADMIN can approve the SHA-256 of the way back together with the faster schedule, so that it is ready. It stays the same as long as nobody
changes the job. Exit 0: OK or done. 2: HOLD or stopped. 3: BACK.
#>
param([switch]$Look, [switch]$Back, [string]$Folder = '', [ValidatePattern('^([0-9a-f]{64})?$')][string]$Approved = '', [Parameter(Mandatory)][string]$Subscription, [string]$LogWorkspace = '',
    [string]$Group = 'rg-textvideo-r4-window', [string]$Job = 'job-vr-prod-finishing', [string]$Python = 'python', [double]$Pace = 1, [switch]$NobodyElse)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
if ($Look -eq $Back) { throw 'either -Look or -Back' }
if ($Look -and (-not $Folder -or $LogWorkspace -cnotmatch '^[0-9a-z-]{1,40}$')) { throw '-Look needs -Folder and -LogWorkspace' }
if ($Approved -and -not $NobodyElse) { throw 'nothing is changed without ADMIN''s word that nobody else changes anything meanwhile: -NobodyElse' }
Import-Module (Join-Path $PSScriptRoot 'Rollout.psm1') -Force
$engine = Get-Module Rollout
$only = $null; if ($Approved) { $only = Enter-OnlyOne 'the voice job back to five minutes'; if (-not $only) { Write-Host 'STOP: another script of this release is at work on this computer. Nothing was changed'; exit 2 } }
if ($Look) { $null = New-Item -ItemType Directory -Force -Path $Folder; $Folder = (Resolve-Path -LiteralPath $Folder).Path }
$code = & $engine {
    param($Look, $Folder, $Approved, $Subscription, $LogWorkspace, $Group, $Job, $Pace)
    $log = [IO.Path]::GetTempFileName()
    $script:S = @{ log = $log; phase = $null; phases = [System.Collections.Generic.List[object]]::new(); said = (Now); beat = 60; pace = $Pace; changes = 0; notes = (Join-Path (Get-Home) 'notes'); sent = [ordered]@{}
        plan = [ordered]@{ subscription = $Subscription; api_version = '2024-03-01'; log_workspace = $LogWorkspace; parts = [ordered]@{ voice = [ordered]@{ kind = 'jobs'; group = $Group; name = $Job } } } }
    try {
        Start-Phase 'The voice job'; $doc = (Read-Parts @('voice')).voice; $every = Get-Field $doc 'properties.configuration.eventTriggerConfig.scale.pollingInterval'
        if ($Look) {
            # the log first, then the list: a run that starts in between is in the list and not missing from it
            $q = "ContainerAppConsoleLogs_CL | where TimeGenerated > ago(26h) | where ContainerGroupName_s startswith '$Job-' | summarize by g=ContainerGroupName_s"
            $f = [IO.Path]::GetTempFileName()
            try { [IO.File]::WriteAllText($f, (Canon ([ordered]@{ query = $q }))); $a = (Read-Azure ([ordered]@{ 'the lasting log' = @('rest', '--method', 'post', '--url', "$LogAddress/$LogWorkspace/query", '--resource', 'https://api.loganalytics.io', '--body', "@$f") })).PSBase.Values | Select-Object -First 1 } finally { Remove-Item -LiteralPath $f -ErrorAction SilentlyContinue }
            $t = @(Get-Field $a 'tables'); if ($t.Count -ne 1 -or $null -eq $t[0] -or $null -ne (Get-Field $a 'error')) { Stop-Rollout 'the lasting log gave no whole answer' }
            $logged = @(@($t[0].rows) | Where-Object { $_ } | ForEach-Object { [string]@($_)[0] } | Sort-Object -Unique -CaseSensitive); $at = Now
            $runs = @((Read-Runs 'voice').PSBase.Values | ForEach-Object { [ordered]@{ name = $_.name; status = $_.status; start = $_.start; end = $_.end } })
            $file = Join-Path $Folder "look-$($at.ToString('yyyyMMddTHHmmssfffZ')).json"; $h = [IO.File]::Open($file, 'CreateNew', 'Write', 'None')
            try { $b = [Text.Encoding]::UTF8.GetBytes((Canon ([ordered]@{ at = (Stamp $at); job = $Job; every = $every; runs = $runs; logged = $logged }))); $h.Write($b, 0, $b.Length); $h.Flush($true) } finally { $h.Dispose() }
            Say "  looks every $every s; $($runs.Count) runs listed, $($logged.Count) in the log of the last 26 hours"; return 0
        }
        if ($every -eq 300) { Say '  it looks every 300 s already; nothing to do'; return 0 }
        if ($every -ne 60) { Stop-Rollout "it looks every $every s; this way back is only for 60" }
        $was = Get-Face $doc; $want = Copy-Doc $was; $want.configuration.eventTriggerConfig.scale.pollingInterval = 300; $after = Get-Sha (Canon $want)
        $body = [ordered]@{ properties = [ordered]@{ configuration = [ordered]@{ eventTriggerConfig = $want.configuration.eventTriggerConfig } } }; $sha = Get-Sha (Canon ([ordered]@{ job = (Get-Path $script:S.plan.parts.voice); from = (Get-Sha (Canon $was)); body = $body }))
        Say "  the change: every 300 s instead of every 60, and nothing else. SHA-256 $sha"
        if (-not $Approved) { return 0 }
        if ($Approved -cne $sha) { Stop-Rollout 'this is not the approved change; the job is not as it was then' }
        $number = [guid]::NewGuid().ToString(); $null = Add-Note ([ordered]@{ asked = (Stamp (Now)); plan = $sha; step = 'voice-job-back'; part = 'voice'; number = $number; path = (Get-Path $script:S.plan.parts.voice); does = 'microsoft.app/jobs/write' })
        $r = Send-Azure 'patch' (Get-Path $script:S.plan.parts.voice) $body 'back' $number; if ($r.Contains('failed')) { Say "  Azure's answer: $($r.error). Nothing is sent again; looking what became of it" }
        $ends = (Now).AddSeconds(600 * $script:S.pace + 1)
        while ($true) {
            $doc = (Read-Parts @('voice')).voice; $state = [string](Get-Field $doc 'properties.provisioningState'); $now = Get-FaceSha $doc
            if ($now -ceq $after -and $state -ceq 'Succeeded') { Say '  done: it looks every 300 s, and nothing else changed'; return 0 }
            if ($now -cne $after -and $now -cne (Get-Sha (Canon $was))) { Stop-Rollout 'the job is neither as before nor as wanted' }
            if ((Now) -gt $ends) { Stop-Rollout 'the change did not arrive in time. Until it has, ADMIN can press Stop in Studio, so that no paid service is used' }; Wait-Step 5 'run' 'the voice job takes the change'
        }
    } catch [RolloutStop] { Say "STOP: $($_.Exception.Message)"; return 2 } finally { Remove-Item -LiteralPath $log -ErrorAction SilentlyContinue }
} ([bool]$Look) $Folder $Approved $Subscription $LogWorkspace $Group $Job $Pace
$code = @($code)[-1]; if ($only) { $only.Dispose() }
if (-not $Look) { exit $code }
if ($code) { Write-Host 'HOLD: this look gave no whole answer'; exit 2 }
& $Python (Join-Path $PSScriptRoot '../../tools/rollout/voice_job_schedule.py') watch $Folder
if ($LASTEXITCODE -notin 0, 2, 3) { Write-Host 'HOLD: the looks could not be judged'; exit 2 }
exit $LASTEXITCODE
