#Requires -Version 7
<#
Release 5.5 (R221): while the voice job looks for work every minute, this watches what that really costs, and is the way back to every
five minutes. Each use needs ADMIN's approval:

  -Look -Folder <dir> [-Approved <sha256>]
                             Reads the job, every run of it from Azure's list and from the lasting log, writes them as one new file, and
                             says OK, HOLD or BACK. It changes nothing. Meant for Windows' Task Scheduler on ADMIN's main PC, every 30
                             minutes. -Approved is the way back that ADMIN approved: each look checks that it still fits the job.
  -Late -Folder <dir>        Asks nothing of Azure: is the newest look younger than an hour? A second task, every 30 minutes, so that a
                             first one that no longer works is noticed. HOLD, BACK and a missing look open a window on the PC and leave a
                             file ALERT-...txt. A PC that is switched off tells nobody.
  -Back                      Shows the one change back to 300 seconds, with its SHA-256. It sends nothing. While the job still looks every
                             300 seconds, it shows the SHA-256 that the way back will have, so that it can be approved beforehand.
  -Back -Approved <sha256> -NobodyElse
                             Sends exactly that change, once, and reads it back. It needs no stop of the ledger or of the services: no
                             program, setting or run is touched, only how often Azure looks.

One approval is good for one attempt. The attempt is written down before it is sent (".r55-rollout/notes" in ADMIN's folder). If its answer
is lost or the PC dies, every later -Back only looks what became of it: arrived, refused by Azure's own word, or ADMIN's evidence
(-Evidence, as in README.md, "An open question"). Until then nothing is sent, whatever is approved. The next attempt has another SHA-256.
Every attempt is written down twice, in two folders: the note itself, and a numbered chain (".r55-voice-back" in ADMIN's folder) that names each
note by its hash. If one of them lacks an attempt or says something else, nothing is sent and every look is HOLD: a lost file must never make
a used approval good again. The word that an attempt is over counts only whole and for exactly that attempt; otherwise it is open again.
Exit 0: OK or done. 2: HOLD or stopped. 3: BACK.
#>
param([switch]$Look, [switch]$Back, [switch]$Late, [string]$Folder = '', [ValidatePattern('^([0-9a-f]{64})?$')][string]$Approved = '', [Parameter(Mandatory)][string]$Subscription, [string]$LogWorkspace = '',
    [string]$Group = 'rg-textvideo-r4-window', [string]$Job = 'job-vr-prod-finishing', [string]$Python = 'python', [double]$Pace = 1, [switch]$NobodyElse, [ValidatePattern('^[0-9a-f]{64}$')][string[]]$Evidence = @())
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
if (@($Look, $Back, $Late | Where-Object { $_ }).Count -ne 1) { throw 'one of -Look, -Back and -Late' }
if ($Late -and -not $Folder) { throw '-Late needs -Folder' }
if ($Look -and (-not $Folder -or $LogWorkspace -cnotmatch '^[0-9a-z-]{1,40}$')) { throw '-Look needs -Folder and -LogWorkspace' }
if ($Back -and $Approved -and -not $NobodyElse) { throw 'nothing is changed without ADMIN''s word that nobody else changes anything meanwhile: -NobodyElse' }
Import-Module (Join-Path $PSScriptRoot 'Rollout.psm1') -Force
$engine = Get-Module Rollout
# A word that somebody has to read: a file that stays, and on Windows a window of its own.
function Alert([string]$Text) {
    Write-Host "ALERT: $Text"; $null = New-Item -ItemType Directory -Force -Path $Folder
    [IO.File]::WriteAllText((Join-Path $Folder "ALERT-$([datetime]::UtcNow.ToString('yyyyMMddTHHmmssfffZ')).txt"), $Text)
    if ($IsWindows) { try { $b = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes("Add-Type -AssemblyName System.Windows.Forms; `$null = [System.Windows.Forms.MessageBox]::Show('$($Text -replace "'", '')', 'Voice job, release 5.5')")); Start-Process pwsh -ArgumentList '-NoProfile', '-WindowStyle', 'Hidden', '-EncodedCommand', $b } catch { Write-Host 'no window could be opened' } }
}
if ($Late) {
    & $Python (Join-Path $PSScriptRoot '../../tools/rollout/voice_job_schedule.py') late $Folder; if (-not $LASTEXITCODE) { exit 0 }
    Alert 'The looks at the voice job have stopped. Nobody knows what it costs. Start the looks again, or go back to five minutes.'; exit 2
}
$only = $null; if ($Back) { $only = Enter-OnlyOne 'the voice job back to five minutes'; if (-not $only) { Write-Host 'STOP: another script of this release is at work on this computer. Nothing was changed'; exit 2 } }
if ($Look) { $null = New-Item -ItemType Directory -Force -Path $Folder; $Folder = (Resolve-Path -LiteralPath $Folder).Path }
$code = & $engine {
    param($Look, $Folder, $Approved, $Evidence, $Subscription, $LogWorkspace, $Group, $Job, $Pace)
    $log = [IO.Path]::GetTempFileName()
    $script:S = @{ log = $log; phase = $null; phases = [System.Collections.Generic.List[object]]::new(); said = (Now); beat = 60; pace = $Pace; changes = 0; notes = (Join-Path (Get-Home) 'notes'); sent = [ordered]@{}; asked = [ordered]@{}; never = @{}; own = @{}; since = (Now)
        plan = [ordered]@{ subscription = $Subscription; api_version = '2024-03-01'; log_workspace = $LogWorkspace; parts = [ordered]@{ voice = [ordered]@{ kind = 'jobs'; group = $Group; name = $Job } } } }
    try {
        Start-Phase 'The voice job'; $doc = (Read-Parts @('voice')).voice; $every = Get-Field $doc 'properties.configuration.eventTriggerConfig.scale.pollingInterval'
        $l = Get-Field $doc 'properties.configuration.replicaTimeout'; if ($l -isnot [long] -or $l -lt 1) { Stop-Rollout 'the time limit of the job cannot be read' }; $script:S.plan.parts.voice.limit_seconds = $l
        # the way back, for this job as it is: everything stays, only 60 seconds become 300. ``Attempt``: one approval, one attempt
        if ($every -notin 60, 300) { Stop-Rollout "it looks every $every s; this is only for 60 and 300" }
        $part = $script:S.plan.parts.voice; $path = Get-Path $part; $was = Get-Face $doc; $was.configuration.eventTriggerConfig.scale.pollingInterval = [long]60; $want = Copy-Doc $was; $want.configuration.eventTriggerConfig.scale.pollingInterval = [long]300; $after = Get-Sha (Canon $want)
        $body = [ordered]@{ properties = [ordered]@{ configuration = [ordered]@{ eventTriggerConfig = $want.configuration.eventTriggerConfig } } }
        # Azure does not care about capitals in these names, so an attempt is found and counted however they were typed
        $chain = Join-Path ([Environment]::GetFolderPath('UserProfile')) '.r55-voice-back'; $null = New-Item -ItemType Directory -Force -Path $chain
        $lost = 'the notes about earlier attempts are not whole. Nothing is sent, whatever is approved. Do not delete or change anything there; tell the chat'
        try {
            $tries = @(Get-ChildItem -LiteralPath $script:S.notes -Filter 'ask-*.json' | Sort-Object Name | ForEach-Object { $t = [IO.File]::ReadAllText($_.FullName); $a = Read-Json $t; if ($a -isnot [System.Collections.IDictionary]) { throw 'no note' }; if ((Get-Field $a 'step') -ceq 'voice-job-back') { , @($_.FullName, $a, $t) } })
            $before = ''; $n = 0
            foreach ($f in @(Get-ChildItem -LiteralPath $chain -File | Sort-Object Name)) {
                $n++; $t = [IO.File]::ReadAllText($f.FullName); $w = Read-Json $t; $mine = @($tries | Where-Object { $_[1].number -ceq $w.number })
                if ($f.Name -cne ('attempt-{0:d4}.json' -f $n) -or $w.attempt -ne $n -or $w.before -cne $before -or $mine.Count -ne 1 -or (Get-Sha $mine[0][2]) -cne $w.ask) { throw 'another attempt' }; $before = Get-Sha $t
            }
            if ($n -ne $tries.Count) { throw 'an attempt is missing' }
        } catch { Stop-Rollout $lost }
        $tries = @($tries | Where-Object { $_[1].path -ieq $path })
        # over: exactly one of the four words, whole, later than the question, and about exactly this attempt. Anything else, also a damaged file, is open
        $isOver = { param($x) try { $w = Read-Json ([IO.File]::ReadAllText(($x[0] -replace 'ask-(\d+\.json)$', 'run-$1'))); $at = When $w.at; $words = @('done', 'withdrawn', 'refused', 'evidence' | Where-Object { $null -ne (Get-Field $w $_) })
                return ($w.number -ceq $x[1].number -and $null -ne $at -and $at -ge (When $x[1].asked) -and $words.Count -eq 1 -and $(if ($words[0] -in 'done', 'withdrawn') { $w[$words[0]] -eq $true -and $w[$words[0]] -is [bool] } elseif ($words[0] -ceq 'evidence') { $w.evidence -cmatch '^[0-9a-f]{64}$' } else { $w.refused -is [string] -and $w.refused })) } catch { return $false } }
        $open = @($tries | Where-Object { -not (& $isOver $_) })
        foreach ($t in $tries) { $script:S.asked[$t[1].number] = @{ file = $t[0]; ask = $t[1]; closed = $null } }
        $sha = Get-Sha (Canon ([ordered]@{ job = $path.ToLowerInvariant(); from = (Get-Sha (Canon $was)); body = $body; attempt = $tries.Count + 1 }))
        if ($Look) {
            # the log first, then the list: a run that starts in between is in the list and not missing from it
            $at = Now; $rows = Read-Lasting 'the lasting log' "ContainerAppConsoleLogs_CL | where TimeGenerated > ago(26h) | where ContainerGroupName_s startswith '$Job-' | summarize by g=ContainerGroupName_s" @('g')
            $logged = @($rows | ForEach-Object { [string]$_[0] } | Where-Object { $_ } | Sort-Object -Unique -CaseSensitive)
            $all = Read-AllRuns 'voice' -Repair; $seen = Now       # a run that is at work in this list was there at least until the list was read, not only until ``at``
            # ``over``: a failed run, which Azure never gives an end. The rule is that of ``Confirm-OldRuns`` in the engine: older than twice
            # its limit, and no copy of it is left
            $over = { param($x) $a = When $x.start; if ($x.status -cne 'Failed' -or $null -ne $x.end -or $null -eq $a -or ((Now) - $a).TotalSeconds -lt [math]::Max(900, 2 * $l)) { return $false }
                $read = Read-Azure ([ordered]@{ copies = @('containerapp', 'job', 'replica', 'list', '-g', $Group, '-n', $Job, '--execution', $x.name, '--subscription', $Subscription) }); $r = $read['copies']
                return $r -is [array] -and $r.Count -eq 0 }       # only a real list with nothing in it says that no copy is left; no answer, one word, or a list with an empty entry does not
            $runs = @($all.PSBase.Values | ForEach-Object { $o = [ordered]@{ name = $_.name; status = $_.status; start = $_.start; end = $_.end }; if (& $over $_) { $o.over = $true }; $o }); $proven = Now       # the proof that a failed run is over comes after the list, so it has a time of its own
            $c = $was.configuration; $box = @($was.template.containers)[0]; $rest = Copy-Doc $was; $rest.configuration.eventTriggerConfig.scale.Remove('pollingInterval')
            if ((Get-FaceSha (Read-Parts @('voice')).voice) -cne (Get-FaceSha $doc)) { Stop-Rollout 'the job changed during this look' }
            $size = [ordered]@{ cpu = (Get-Field $box 'resources.cpu'); memory = (Get-Field $box 'resources.memory'); limit = (Get-Field $c 'replicaTimeout'); retries = (Get-Field $c 'replicaRetryLimit'); at_once = (Get-Field $c 'eventTriggerConfig.parallelism'); copies = (Get-Field $c 'eventTriggerConfig.replicaCompletionCount'); containers = @($was.template.containers).Count }
            $file = Join-Path $Folder "look-$($at.ToString('yyyyMMddTHHmmssfffZ')).json"; $h = [IO.File]::Open($file, 'CreateNew', 'Write', 'None')
            try { $b = [Text.Encoding]::UTF8.GetBytes((Canon ([ordered]@{ at = (Stamp $at); seen = (Stamp $seen); proven = (Stamp $proven); job = $path; every = $every; face = (Get-FaceSha $doc); rest = (Get-Sha (Canon $rest)); size = $size; runs = $runs; logged = $logged; back = [ordered]@{ sha256 = $sha; approved = ($Approved -ceq $sha); open = [bool]$open.Count } }))); $h.Write($b, 0, $b.Length); $h.Flush($true) } finally { $h.Dispose() }
            Say "  looks every $every s; $($runs.Count) runs known, $($logged.Count) in the log of the last 26 hours; way back $sha$(if ($Approved -ceq $sha) { ', approved' } else { ', NOT approved' })"; return 0
        }
        $state = [string](Get-Field $doc 'properties.provisioningState'); $now = Get-FaceSha $doc
        foreach ($t in $open) {
            $f, $a, $text = $t
            if ($now -ceq $a.after -and $state -cne 'Succeeded') { Stop-Rollout "the attempt of $($a.asked) is there, but Azure says $(if ($state) { $state } else { 'nothing about its state' }). It counts as open until Azure says Succeeded; nothing is sent" }
            if ($now -ceq $a.after) { Close-Note $f ([ordered]@{ done = $true; number = $a.number }); Say "  the attempt of $($a.asked) arrived"; continue }
            $no = Get-Refusal $a; $d = $(if ($no) { $null } else { Get-Evidence $script:S.asked[$a.number] $Evidence })
            if ($no) { Close-Note $f ([ordered]@{ refused = $no; number = $a.number }); Say "  Azure's own log says that the attempt of $($a.asked) was refused ($no)" }
            elseif ($d) {
                if ($d.outcome -cne 'not accepted') { Stop-Rollout 'the evidence does not say that the change was not accepted' }; Close-Note $f ([ordered]@{ evidence = $d.sha; number = $a.number }); Say "  the attempt of $($a.asked) is closed by ADMIN's evidence"
            } else { Stop-Rollout "the change was asked for at $($a.asked), and nobody knows what became of it. It is never sent again by itself, whatever is approved. Until it is known, ADMIN can press Stop in Studio, so that no paid service is used ($(Split-Path $f -Leaf); README, `"An open question`")" }
        }
        if ($every -eq 300) { Say "  it looks every 300 s; nothing to do. Once it looks every 60 s, the way back is SHA-256 $sha"; return 0 }
        if ($now -cne (Get-Sha (Canon $was)) -or $state -cne 'Succeeded') { Stop-Rollout 'the job is being changed at this moment' }
        Say "  the change: every 300 s instead of every 60, and nothing else. Attempt $($tries.Count + 1). SHA-256 $sha"
        if (-not $Approved) { return 0 }
        if ($Approved -cne $sha) { Stop-Rollout 'this is not the approved change, or its one attempt was used; the job or the number of attempts is not as it was then' }
        $next = Join-Path $script:S.notes ('ask-{0:d4}.json' -f (1 + @(Get-ChildItem -LiteralPath $script:S.notes -Filter 'ask-*.json').Count)); if (Test-Path -LiteralPath $next) { Stop-Rollout $lost }       # a gap in the notes: seen before anything is written
        $number = [guid]::NewGuid().ToString(); $ask = [ordered]@{ asked = (Stamp (Now)); plan = $sha; step = 'voice-job-back'; part = 'voice'; number = $number; path = $path; does = 'microsoft.app/jobs/write'; from = $now; after = $after }
        $h = [IO.File]::Open((Join-Path $chain ('attempt-{0:d4}.json' -f ($n + 1))), 'CreateNew', 'Write', 'None')         # the chain first: cut off in between, nothing is ever sent again on this approval
        try { $b = [Text.Encoding]::UTF8.GetBytes((Canon ([ordered]@{ attempt = ($n + 1); number = $number; ask = (Get-Sha (Canon $ask)); before = $before }))); $h.Write($b, 0, $b.Length); $h.Flush($true) } finally { $h.Dispose() }
        $note = Add-Note $ask
        # the job once more, right before sending: what was read before the older attempts were looked at can be old
        try { $last = (Read-Parts @('voice')).voice; $same = (Get-FaceSha $last) -ceq $now -and [string](Get-Field $last 'properties.provisioningState') -ceq 'Succeeded' } catch { Close-Note $note ([ordered]@{ withdrawn = $true; number = $number }); throw }
        if (-not $same) { Close-Note $note ([ordered]@{ withdrawn = $true; number = $number }); Stop-Rollout 'the job changed while this was prepared. Nothing was sent. Another attempt needs a new approval' }
        $r = Send-Azure 'patch' $path $body 'back' $number
        if (Get-Field $r 'refused') { Stop-Rollout "Azure said no to the change ($($r.error)). What counts is its own log; the next -Back asks it. Another attempt needs a new approval" }
        if ($r.Contains('failed')) { Say "  Azure's answer: $($r.error). Nothing is sent again; looking what became of it" }
        $ends = (Now).AddSeconds(600 * $script:S.pace + 1)
        while ($true) {
            $doc = (Read-Parts @('voice')).voice; $state = [string](Get-Field $doc 'properties.provisioningState'); $now = Get-FaceSha $doc
            if ($now -ceq $after -and $state -ceq 'Succeeded') { Close-Note $note ([ordered]@{ done = $true; number = $number }); Say '  done: it looks every 300 s, and nothing else changed'; return 0 }
            if ($now -cne $after -and $now -cne (Get-Sha (Canon $was))) { Stop-Rollout 'the job is neither as before nor as wanted' }
            if ((Now) -gt $ends) { Stop-Rollout 'the change did not arrive in time. Until it has, ADMIN can press Stop in Studio, so that no paid service is used' }; Wait-Step 5 'run' 'the voice job takes the change'
        }
    } catch [RolloutStop] { Say "STOP: $($_.Exception.Message)"; return 2 } finally { Remove-Item -LiteralPath $log -ErrorAction SilentlyContinue }
} ([bool]$Look) $Folder $Approved $Evidence $Subscription $LogWorkspace $Group $Job $Pace
$code = @($code)[-1]; if ($only) { $only.Dispose() }
if (-not $Look) { exit $code }
if ($code) { Alert 'HOLD: this look at the voice job gave no whole answer. If the next one does not either, go back to five minutes.'; exit 2 }
& $Python (Join-Path $PSScriptRoot '../../tools/rollout/voice_job_schedule.py') watch $Folder; $code = $LASTEXITCODE
if ($code -eq 3) { Alert 'BACK: the voice job costs too much or runs twice at once. Go back to five minutes now: voice_job.ps1 -Back' }
elseif ($code) { Alert 'HOLD: it is not known whole what the voice job costs. If the next look does not clear it, go back to five minutes.'; $code = 2 }
exit $code
