# Release 5.5 (R213 to R218): the rollout engine. It knows nothing about one release; the sealed plan says what to do.
#
#   Changes   one after another, each sent once. Before each: a fresh read says that nothing moved, the way back is saved, and a
#             checkpoint says what is about to happen. A change whose answer is lost is looked up, never sent again.
#   Checks    independent reads run together, at most six at a time, and wait politely when Azure says "too many requests".
#   Evidence  a finished run counts only by its exact name, its own image, command and settings, and exactly one report line.
#             Missing, late, doubled or unreadable proves nothing.
#   Start     every part must be exactly as it was read and approved, whole: settings, identity, profile, network, revisions, visitors.
#   Stop      writes what is known and ends. Continuing needs the owner's word for exactly the last checkpoint, and every finished
#             step is compared with Azure again first. There is no second sending: a change that never arrived needs a new plan.
# No secret is read, and only the report fields that the plan names are kept.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$script:S = $null
$Terminal = @('Succeeded', 'Failed', 'Stopped', 'Degraded')
$AtOnce = 6
$LookSeconds = 60                                        # how old the last look at every part may be when a change is sent
$LogAddress = 'https://api.loganalytics.io/v1/workspaces'
# One short run that only says which run it is: the image can be fetched and started, and Azure's list of runs is up to date.
$Starts = "import json, os; print('R55CHECK ' + json.dumps({'check': 'starts', 'run': os.environ.get('CONTAINER_APP_JOB_EXECUTION_NAME', ''), 'pass': True}))"

class RolloutStop : System.Exception { RolloutStop([string]$m) : base($m) {} }
function Stop-Rollout([string]$Why) { throw [RolloutStop]::new($Why) }

# ------------------------------------------------------------------------------- JSON, without changing one character of a value
# ConvertFrom-Json turns a text like 2027-01-13T20:00:00+00:00 into a date and would write it back differently. Settings are texts.
function Convert-Element($e) {
    switch ([string]$e.ValueKind) {
        'Object' { $o = [ordered]@{}; foreach ($p in $e.EnumerateObject()) { if ($o.Contains($p.Name)) { throw 'a name is there twice' }; $o[$p.Name] = Convert-Element $p.Value }; return $o }
        'Array' { $a = [System.Collections.Generic.List[object]]::new(); foreach ($x in $e.EnumerateArray()) { $a.Add((Convert-Element $x)) }; return , $a.ToArray() }
        'String' { return $e.GetString() }
        'Number' { $n = [long]0; if ($e.TryGetInt64([ref]$n)) { return $n }; return $e.GetDouble() }
        'True' { return $true }
        'False' { return $false }
        default { return $null }
    }
}
function Read-Json([string]$Text) { $d = [System.Text.Json.JsonDocument]::Parse($Text); try { return , (Convert-Element $d.RootElement) } finally { $d.Dispose() } }
# ``.PSBase.Keys``, never ``.Keys``: PowerShell would give the entry named "keys" instead, if a document has one.
function Canon($o) {
    if ($null -eq $o) { return 'null' }
    if ($o -is [System.Collections.IDictionary]) { $k = [string[]]@($o.PSBase.Keys); [Array]::Sort($k, [StringComparer]::Ordinal); return '{' + (@($k | ForEach-Object { (ConvertTo-Json $_ -Compress) + ':' + (Canon $o[$_]) }) -join ',') + '}' }
    if ($o -is [string]) { return (ConvertTo-Json $o -Compress) }
    if ($o -is [System.Collections.IEnumerable]) { return '[' + (@($o | ForEach-Object { Canon $_ }) -join ',') + ']' }
    if ($o -is [bool]) { return $(if ($o) { 'true' } else { 'false' }) }
    return ([System.IConvertible]$o).ToString([cultureinfo]::InvariantCulture)
}
function Get-Sha([string]$Text) { return [Convert]::ToHexString([System.Security.Cryptography.SHA256]::HashData([Text.Encoding]::UTF8.GetBytes($Text))).ToLowerInvariant() }
function Copy-Doc($o) { return (Read-Json (Canon $o)) }
# Where two documents differ: the names only, never a value.
function Get-Difference($a, $b, [string]$At = '') {
    if ((Canon $a) -ceq (Canon $b)) { return '' }
    if ($a -is [System.Collections.IDictionary] -and $b -is [System.Collections.IDictionary]) { $k = @(@($a.PSBase.Keys) + @($b.PSBase.Keys) | Select-Object -Unique); return (@($k | ForEach-Object { Get-Difference $a[$_] $b[$_] "$At.$_" } | Where-Object { $_ }) -join ', ') }
    if ($a -is [array] -and $b -is [array] -and $a.Count -eq $b.Count) { return (@(0..($a.Count - 1) | ForEach-Object { Get-Difference $a[$_] $b[$_] "$At[$_]" } | Where-Object { $_ }) -join ', ') }
    return $At.TrimStart('.')
}
function Get-Field($o, [string]$Path) { foreach ($n in $Path.Split('.')) { if ($o -isnot [System.Collections.IDictionary] -or -not $o.Contains($n)) { return $null }; $o = $o[$n] }; return $o }
function Now { return [datetime]::UtcNow }
function Stamp($t) { return $t.ToString('yyyy-MM-ddTHH:mm:ss.fffZ') }
function When($v) { $t = [datetimeoffset]::MinValue; if ($v -is [string] -and [datetimeoffset]::TryParse($v, [cultureinfo]::InvariantCulture, 'AssumeUniversal', [ref]$t)) { return $t.UtcDateTime }; return $null }

# ------------------------------------------------------------------------------- what is shown and measured (R213, R218)
function Say([string]$m) { $line = "[$((Now).ToString('HH:mm:ss'))Z] $m"; Write-Host $line; Add-Content -LiteralPath $script:S.log -Value $line -Encoding utf8 }
function Start-Phase([string]$Name) {
    Stop-Phase
    $script:S.phase = [ordered]@{ name = $Name; began = Now; az_calls = 0; az_ms = 0; az_wall = 0; waits = [ordered]@{} }
    Say "== $Name"
}
function Stop-Phase {
    $p = $script:S.phase; if ($null -eq $p) { return }
    $ms = ((Now) - $p.began).TotalMilliseconds; $waited = 0; foreach ($v in $p.waits.PSBase.Values) { $waited += $v }
    $script:S.phases.Add([ordered]@{ name = $p.name; seconds = [math]::Round($ms / 1000, 1); az_calls = $p.az_calls; az_seconds = [math]::Round($p.az_wall / 1000, 1); az_seconds_added_up = [math]::Round($p.az_ms / 1000, 1)
            waits = $p.waits; wait_seconds = [math]::Round($waited, 1); own_seconds = [math]::Round([math]::Max(0, ($ms - $p.az_wall) / 1000 - $waited), 1) })
    $script:S.phase = $null
}
# One pause of a loop. ``Kind``: run (a job works), proof (a scheduled run is due), retry, outage. At most one line a minute; an
# unknown rest is said as unknown, never guessed.
function Wait-Step([int]$Seconds, [string]$Kind, [string]$What, [int]$Done = -1, [int]$Of = -1, [int]$LeftSeconds = -1) {
    $w = $script:S.phase.waits; $began = Now
    if (((Now) - $script:S.said).TotalSeconds -ge $script:S.beat) {
        $script:S.said = Now
        Say ("  ... {0}: {1}{2}; {3} min in this phase, {4}" -f @{ run = 'a job is working'; proof = 'waiting for a scheduled run'; retry = 'trying a read again'; outage = 'Azure does not answer' }[$Kind], $What,
            $(if ($Of -ge 0) { " ($Done of $Of)" }), [math]::Floor(((Now) - $script:S.phase.began).TotalMinutes), $(if ($LeftSeconds -ge 0) { "at most $([math]::Ceiling($LeftSeconds / 60)) min more" } else { 'time left unknown' }))
    }
    Start-Sleep -Milliseconds ([int](1000 * $Seconds * $script:S.pace))
    $w[$Kind] = [double]($w.Contains($Kind) ? $w[$Kind] : 0) + ((Now) - $began).TotalSeconds
}

# ------------------------------------------------------------------------------- Azure: reads together, changes one by one (R216)
$Call = {
    param($A) $ErrorActionPreference = 'Continue'
    $e = [IO.Path]::GetTempFileName(); $sw = [Diagnostics.Stopwatch]::StartNew()
    try { $out = (& az @A --only-show-errors --output json 2>$e | Out-String); $code = $LASTEXITCODE; $err = [string](Get-Content -Raw -LiteralPath $e -ErrorAction SilentlyContinue) } finally { Remove-Item -LiteralPath $e -ErrorAction SilentlyContinue }
    [pscustomobject]@{ code = $code; out = $out; err = $err; ms = $sw.ElapsedMilliseconds }
}
function Test-Passing([string]$e) { return $e -match '(?i)\b(429|TooManyRequests|500|502|503|504)\b|timed? ?out|timeout|connection (was )?(reset|aborted)|temporarily' }
# Azure's answer in one word. Its sentence can name accounts and addresses, and stays out of the log.
function Get-Code([string]$e) { if ($e -match '\(([A-Za-z]{3,60})\)') { return $Matches[1] }; return $(if (Test-Passing $e) { 'no answer' } else { 'no reason that can be read' }) }
# ``Calls``: ordered name -> az arguments. Every answer, or a stop. Only reads come here: a command that could change is refused.
function Read-Azure($Calls, [switch]$MayMiss) {
    foreach ($a in $Calls.PSBase.Values) {
        $words = @(); foreach ($x in $a) { if ($x -like '-*') { break }; $words += $x }
        if (-not ($words[-1] -cin @('show', 'list', 'query') -or ($words[0] -ceq 'rest' -and ($a -join ' ') -cmatch "^rest --method (get --url https://management\.azure\.com/|post --url $([regex]::Escape($LogAddress))/[^/ ]+/query )"))) { Stop-Rollout "not a read: az $($words -join ' ')" }
    }
    $left = [ordered]@{}; foreach ($k in $Calls.PSBase.Keys) { $left[$k] = $Calls[$k] }; $got = [ordered]@{}; $text = $Call.ToString()
    for ($n = 0; $left.Count; $n++) {
        $wall = [Diagnostics.Stopwatch]::StartNew()
        $rows = @($left.GetEnumerator() | ForEach-Object { [pscustomobject]@{ key = $_.Key; args = [string[]]$_.Value } } | ForEach-Object -ThrottleLimit $AtOnce -Parallel {
                $r = & ([scriptblock]::Create($using:text)) $_.args; [pscustomobject]@{ key = $_.key; r = $r } })
        $again = $false; $script:S.phase.az_wall += $wall.ElapsedMilliseconds
        foreach ($x in $rows) {
            $script:S.phase.az_calls++; $script:S.phase.az_ms += $x.r.ms
            if ($x.r.code -eq 0) { $got[$x.key] = $(if ($Calls[$x.key] -ccontains 'text') { $x.r.out } elseif ($x.r.out.Trim()) { Read-Json $x.r.out } else { $null }); $left.Remove($x.key) }
            elseif (Test-Passing $x.r.err) { $again = $true }
            elseif ($MayMiss) { $got[$x.key] = $null; $left.Remove($x.key) }
            else { Stop-Rollout "a read failed: $($x.key) ($(Get-Code $x.r.err))" }
        }
        if ($again) { if ($n -ge 5) { Stop-Rollout "Azure did not answer in $($n + 1) tries: $(@($left.PSBase.Keys)[0])" }; Wait-Step ([math]::Min(60, 5 * [math]::Pow(2, $n))) $(if ($n -ge 2) { 'outage' } else { 'retry' }) @($left.PSBase.Keys)[0] }
    }
    return $got
}
function Get-Url([string]$Path) { return "https://management.azure.com$Path`?api-version=$($script:S.plan.api_version)" }
function Get-Path($p) { return "/subscriptions/$($script:S.plan.subscription)/resourceGroups/$($p.group)/providers/Microsoft.App/$($p.kind)/$($p.name)" }
function Read-Parts([string[]]$Names) {
    $calls = [ordered]@{}; foreach ($n in $Names) { $calls[$n] = @('rest', '--method', 'get', '--url', (Get-Url (Get-Path $script:S.plan.parts[$n]))) }
    $got = Read-Azure $calls; $out = [ordered]@{}
    foreach ($n in $Names) { $out[$n] = $got[$n]; if ($null -eq (Get-Field $got[$n] 'properties.template')) { Stop-Rollout "the answer about $n is not complete" } }
    return $out
}
# Everything that decides what a part does: program, settings, start rule, visitors, identity, profile, network, place. Azure's own notes
# about it are not in here.
function Get-Face($doc) {
    $c = Copy-Doc $doc.properties.configuration; if ($c -is [System.Collections.IDictionary]) { $c.Remove('revisionTransitionThreshold')
        $t = Get-Field $c 'ingress.traffic'      # only who gets how much; a share of nothing is the same as not being there
        if ($null -ne $t) { $c.ingress.traffic = @($t | Where-Object { $_ -and [int](Get-Field $_ 'weight') -gt 0 } | ForEach-Object { $o = [ordered]@{ weight = [int]$_.weight }; foreach ($k in @('revisionName', 'label')) { if (Get-Field $_ $k) { $o[$k] = $_[$k] } }; if ((Get-Field $_ 'latestRevision') -eq $true) { $o.latestRevision = $true }; $o } | Sort-Object { [string](Get-Field $_ 'revisionName') } -CaseSensitive) } }
    $f = [ordered]@{ template = $doc.properties.template; configuration = $c; identity = (Get-Field $doc 'identity'); location = (Get-Field $doc 'location') }
    foreach ($k in @('workloadProfileName', 'environmentId', 'managedEnvironmentId')) { $f[$k] = Get-Field $doc.properties $k }
    return $f
}
function Get-FaceSha($doc) { return (Get-Sha (Canon (Get-Face $doc))) }

# ------------------------------------------------------------------------------- checkpoints (R214): written once, each names the one before
function Get-Checkpoints {
    $last = ''; $out = @(); $n = 0
    foreach ($f in @(Get-ChildItem -LiteralPath $script:S.dir -Filter 'cp-*.json' | Sort-Object Name)) {
        $t = [IO.File]::ReadAllText($f.FullName); $d = Read-Json $t; $n++
        if ($f.Name -cne ('cp-{0:d4}.json' -f $n) -or $d.before -cne $last -or $d.plan -cne $script:S.planSha -or $d.script -cne $script:S.scriptSha) { Stop-Rollout "checkpoint $($f.Name) does not belong to this plan, this script or its place" }
        $last = Get-Sha $t; $out += , ([ordered]@{ doc = $d; sha = $last })
    }
    return , $out
}
function Add-Checkpoint([string]$Step, [string]$State, $More) {
    $all = Get-Checkpoints; $d = [ordered]@{ n = $all.Count + 1; before = $(if ($all.Count) { $all[-1].sha } else { '' }); plan = $script:S.planSha; script = $script:S.scriptSha; at = (Stamp (Now)); step = $Step; state = $State }
    foreach ($k in $More.PSBase.Keys) { $d[$k] = $More[$k] }
    $t = Canon $d; $b = [Text.Encoding]::UTF8.GetBytes($t)
    $f = [IO.File]::Open((Join-Path $script:S.dir ('cp-{0:d4}.json' -f $d.n)), 'CreateNew', 'Write', 'None'); try { $f.Write($b, 0, $b.Length); $f.Flush($true) } finally { $f.Dispose() }
    return (Get-Sha $t)
}

# ------------------------------------------------------------------------------- runs of a job and their reports (R215, R217)
function Get-Shape($t) { return (Get-Sha (Canon ([ordered]@{ containers = @($t.containers | ForEach-Object { $c = $_; $o = [ordered]@{}; foreach ($k in @('name', 'image', 'command', 'args')) { $o[$k] = $(if ($c.Contains($k) -and @($c[$k]).Count) { $c[$k] } else { $null }) }; $o.env = @(@(Get-Field $c 'env') | Where-Object { $_ } | Sort-Object { $_.name } -CaseSensitive); $o.cpu = (Get-Field $c 'resources.cpu'); $o.memory = (Get-Field $c 'resources.memory'); $o }); others = @(Get-Field $t 'initContainers' | Where-Object { $_ }).Count }))) }
function Read-Runs([string]$Part) {
    $p = $script:S.plan.parts[$Part]
    for ($n = 0; $n -lt 5; $n++) {
        $l = (Read-Azure ([ordered]@{ "runs of $Part" = @('containerapp', 'job', 'execution', 'list', '-g', $p.group, '-n', $p.name, '--subscription', $script:S.plan.subscription) })).PSBase.Values | Select-Object -First 1
        $seen = @{}; $twice = $false; $out = [ordered]@{}
        foreach ($x in @($l)) {
            $r = [ordered]@{ name = [string](Get-Field $x 'name'); status = [string](Get-Field $x 'properties.status'); start = (Get-Field $x 'properties.startTime'); end = (Get-Field $x 'properties.endTime') }
            if (-not $r.name -or @('Running', 'Processing', 'Unknown') + $Terminal -cnotcontains $r.status) { Stop-Rollout "the list of runs of $Part is not readable" }
            if ($seen[$r.name]) { $twice = $true }; $seen[$r.name] = 1; $out[$r.name] = $r
        }
        if (-not $twice) { return $out }                             # read across a page change: thrown away whole, never repaired
        Wait-Step 5 'retry' "a run of $Part was listed twice"
    }
    Stop-Rollout "the list of runs of $Part had a run twice, five times in a row"
}
function Read-Run([string]$Part, [string]$Run) {
    $p = $script:S.plan.parts[$Part]
    $x = (Read-Azure ([ordered]@{ "run $Run" = @('containerapp', 'job', 'execution', 'show', '-g', $p.group, '-n', $p.name, '--job-execution-name', $Run, '--subscription', $script:S.plan.subscription) })).PSBase.Values | Select-Object -First 1
    if ([string](Get-Field $x 'name') -cne $Run -or [string](Get-Field $x 'id') -ine "$(Get-Path $p)/executions/$Run") { Stop-Rollout "the answer about run $Run is not about this run of this job" }
    return $x
}
# What is kept of a run that counts: which run of which job in which state, its times, and what ran.
function New-Proof([string]$Part, $Run, [string]$Shape, $Report) {
    $a = When (Get-Field $Run 'properties.startTime'); $b = When (Get-Field $Run 'properties.endTime')
    if ($null -eq $a -or $null -eq $b -or $b -lt $a) { Stop-Rollout "run $($Run.name) has no proven time" }
    return [ordered]@{ id = $Run.id; run = $Run.name; part = $Part; status = $Run.properties.status; start = $Run.properties.startTime; end = $Run.properties.endTime; shape = $Shape; face = $script:S.base[$Part]; plan = $script:S.planSha; report = $Report }
}
function Read-Working([string]$Part) { return , @((Read-Runs $Part).PSBase.Values | Where-Object { $Terminal -cnotcontains $_.status } | ForEach-Object { $_.name }) }
function Wait-Quiet([string]$Part) {
    $p = $script:S.plan.parts[$Part]; $ends = (Now).AddSeconds((60 + [int]$p.limit_seconds) * $script:S.pace + 8)
    while (($w = Read-Working $Part).Count) { if ((Now) -gt $ends) { Stop-Rollout "run $($w[0]) did not end" }; Wait-Step 10 'run' "$($w[0]), before its job is changed" }
}
# Old runs of a job are proven ended once. The proof is kept under everything that made it, and is good only while Azure's fresh list
# still shows exactly the same run. A run that is new, changed, unproven or gone is never skipped. Nothing after ``Since`` is ever kept.
function Confirm-OldRuns([string]$Part, [datetime]$Since) {
    $p = $script:S.plan.parts[$Part]; $file = Join-Path $script:S.proofs "$($p.name).json"; $kept = [ordered]@{}
    if (Test-Path -LiteralPath $file) { $kept = Read-Json ([IO.File]::ReadAllText($file)) }
    $live = Read-Runs $Part; $fresh = 0; $open = @()
    foreach ($k in @($kept.PSBase.Keys)) {
        $x = $live[$k]
        if ($null -eq $x) { $kept.Remove($k); continue }             # Azure keeps only the last runs; a proof without its run is worth nothing
        if ((Canon $x) -cne (Canon $kept[$k].run)) { Stop-Rollout "run $k changed after it was proven ended" }
    }
    foreach ($x in $live.PSBase.Values) {
        $at = When $x.start; $end = When $x.end
        if ($null -ne $at -and $at -ge $Since) { continue }
        if ($kept.Contains($x.name)) { continue }
        if ($Terminal -cnotcontains $x.status -or $null -eq $at) { $open += $x; continue }
        $y = Read-Run $Part $x.name; $same = [string](Get-Field $y 'name') -ceq $x.name -and [string](Get-Field $y 'properties.status') -ceq $x.status -and (Canon (Get-Field $y 'properties.startTime')) -ceq (Canon $x.start) -and (Canon (Get-Field $y 'properties.endTime')) -ceq (Canon $x.end)
        if (-not $same) { Stop-Rollout "run $($x.name) is not the same in the list and by itself" }
        if ($null -eq $end) {
            # Azure gives a failed run no end time. It has ended when it is older than twice its limit and nothing of it is left.
            if ($x.status -cne 'Failed' -or ((Now) - $at).TotalSeconds -lt [math]::Max(900, 2 * [int]$p.limit_seconds)) { $open += $x; continue }
            $r = (Read-Azure ([ordered]@{ "copies of $($x.name)" = @('containerapp', 'job', 'replica', 'list', '-g', $p.group, '-n', $p.name, '--execution', $x.name, '--subscription', $script:S.plan.subscription) })).PSBase.Values | Select-Object -First 1
            if (@($r | Where-Object { $_ }).Count) { $open += $x; continue }
        }
        $kept[$x.name] = [ordered]@{ run = $x; shape = (Get-Shape $y.properties.template); proven = (Stamp (Now)) }; $fresh++
    }
    [IO.File]::WriteAllText($file, (Canon $kept))
    Say "  $($p.name): $($kept.Count - $fresh) old runs known, $fresh proven now$(if ($open.Count) { ", $($open.Count) still open" })"
    return , $open
}
# Everything that began before this moment has ended, proven run by run. A young run is waited for; one that is older than its limit and
# has no proven end stops everything: nothing is called checked while it is open.
function Resolve-Runs([string]$Part) {
    $p = $script:S.plan.parts[$Part]; $wait = [math]::Max(900, 2 * [int]$p.limit_seconds) + 60; $first = $null; $ends = (Now).AddSeconds($wait * $script:S.pace + 20)
    while ($true) {
        $open = Confirm-OldRuns $Part ([datetime]::MaxValue); if ($null -eq $first) { $first = @($open | ForEach-Object { $_.name }) }; $mine = @($open | Where-Object { $first -ccontains $_.name }); if (-not $mine.Count) { return }
        $x = $mine[0]; $at = When $x.start
        if ($null -eq $at -or ((Now) - $at).TotalSeconds -gt $wait -or (Now) -gt $ends) { Stop-Rollout "run $($x.name) is not over, or its end is not proven" }
        Wait-Step 10 'run' "$($x.name), so that every run has a proven end"
    }
}
# Azure's list of runs has hidden new runs before (a fault that Microsoft confirmed in June 2026). "Nothing is at work" is worth something
# only while the list shows a run that this program started itself a moment ago.
function Confirm-Shown([string]$Part, [string]$Run) {
    for ($n = 0; -not (Read-Runs $Part).Contains($Run); $n++) { if ($n -ge 12) { Stop-Rollout "Azure's list does not show run $Run, which was just started. So it cannot prove that nothing is at work" }; Wait-Step 10 'retry' "Azure's list of runs to show $Run" }
    $script:S.shown[$Part] = Now
}
# What one finished run reported: its one line, or, if the plan names ``lines``, each of them once, as one document. $null: not (yet)
# there. ``$script:S.partly``: some of it is there. The run's own log comes first, it is there at once but goes with the run; then the
# lasting log, which can be minutes late. Two different lines are no proof at all, wherever they stand.
function Read-Report([string]$Part, [string]$Run, $Want) {
    if ($Run -cnotmatch '^[a-z0-9-]{2,80}$') { Stop-Rollout 'a run has a name that cannot be asked for' }
    $p = $script:S.plan.parts[$Part]; $found = @{}
    $own = (Read-Azure ([ordered]@{ "log of $Run" = @('containerapp', 'job', 'logs', 'show', '-g', $p.group, '-n', $p.name, '--execution', $Run, '--container', $p.container, '--tail', '100', '--format', 'text', '--subscription', $script:S.plan.subscription) }) -MayMiss).PSBase.Values | Select-Object -First 1
    $lines = @(([string]$own) -split "`n" | Where-Object { $_.Contains($Want.marker) })
    if (-not $lines.Count) {
        $q = "ContainerAppConsoleLogs_CL | where ContainerGroupName_s startswith '$Run-' | project t=TimeGenerated, l=Log_s | order by t asc"
        $f = [IO.Path]::GetTempFileName()               # a question is sent as a file; it needs no extension of the Azure CLI
        try { [IO.File]::WriteAllText($f, (Canon ([ordered]@{ query = $q }))); $a = (Read-Azure ([ordered]@{ "report of $Run" = @('rest', '--method', 'post', '--url', "$LogAddress/$($script:S.plan.log_workspace)/query", '--resource', 'https://api.loganalytics.io', '--body', "@$f") })).PSBase.Values | Select-Object -First 1 } finally { Remove-Item -LiteralPath $f -ErrorAction SilentlyContinue }
        $t = @(Get-Field $a 'tables'); if ($t.Count -ne 1 -or $null -eq $t[0]) { Stop-Rollout "the lasting log gave no whole answer about run $Run" }
        $at = [array]::IndexOf(@($t[0].columns | ForEach-Object { $_.name }), 'l'); if ($at -lt 0) { Stop-Rollout "the lasting log gave no whole answer about run $Run" }
        $lines = @(@($t[0].rows) | Where-Object { $_ } | ForEach-Object { [string]$_[$at] } | Where-Object { $_.Contains($Want.marker) })
    }
    foreach ($l in $lines) { $i = $l.IndexOf('{'); if ($i -lt 0) { continue }; try { $d = Read-Json $l.Substring($i).Trim(); $found[(Canon $d)] = $d } catch { Stop-Rollout "run $Run has a report that cannot be read" } }
    $script:S.partly = $found.Count -gt 0; $named = Get-Field $Want 'lines'
    if ($null -eq $named) { if ($found.Count -gt 1) { Stop-Rollout "run $Run has $($found.Count) different reports" }; return ($found.PSBase.Values | Select-Object -First 1) }
    $all = [ordered]@{}
    foreach ($n in $named.PSBase.Keys) {
        $w = $named[$n]; $mine = @($found.PSBase.Values | Where-Object { $d = $_; -not @($w.PSBase.Keys | Where-Object { (Canon (Get-Field $d $_)) -cne (Canon $w[$_]) }).Count })
        if (-not $mine.Count) { return $null }; if ($mine.Count -gt 1) { Stop-Rollout "run $Run has $($mine.Count) different lines of '$n'" }; $all[$n] = $mine[0]
    }
    return $all
}
# "" or why this report is not the one the plan asks for. Only the named fields are kept afterwards.
function Test-Report($Report, $Want, $Keep) {
    foreach ($k in $Want.equals.PSBase.Keys) { $v = Get-Field $Report $k; if ((Canon $v) -cne (Canon $Want.equals[$k])) { return "$k is not what the plan says" } }
    foreach ($k in @(Get-Field $Want 'absent' | Where-Object { $_ })) { if ($null -ne (Get-Field $Report $k)) { return "$k is there" } }
    foreach ($g in @(Get-Field $Want 'same' | Where-Object { $_ })) { $v = @($g | ForEach-Object { Canon (Get-Field $Report $_) }); if (@($v | Where-Object { $_ -cne $v[0] -or $_ -ceq 'null' }).Count) { return "$($g -join ', ') are not the same" } }
    $least = Get-Field $Want 'least'; if ($least) { foreach ($k in $least.PSBase.Keys) { $v = Get-Field $Report $k; if ($v -isnot [long] -or $v -lt $least[$k]) { return "$k is less than $($least[$k])" } } }
    foreach ($k in @($Want.keep)) { $v = Get-Field $Report $k; if ($null -eq $v -or $v -is [System.Collections.IDictionary]) { return "$k is missing" }; $Keep[$k] = $v }
    return ''
}
function Save-Evidence([string]$Name, $Doc) {
    $f = Join-Path $script:S.dir "evidence-$Name.json"; if (-not (Test-Path -LiteralPath $f)) { [IO.File]::WriteAllText($f, (Canon $Doc)) }
}
# ``Need`` scheduled runs in a row that began after now, each with the part's present image and settings and a good report.
function Watch-Runs([string]$Part, $Want, [string]$OldShape) {
    $p = $script:S.plan.parts[$Part]; $shape = Get-Shape ((Read-Parts @($Part))[$Part].properties.template); $from = (Now).AddSeconds(-2); $ends = (Now).AddSeconds(60 * [int]$Want.minutes * $script:S.pace)
    $row = @(); $done = @{}; $known = @{}; $tries = @{}; $lastN = $null
    while ($row.Count -lt [int]$Want.runs) {
        if ((Now) -gt $ends) { Stop-Rollout "$($Want.runs) good runs of $($p.name) in a row were not seen in $($Want.minutes) minutes" }
        $all = Read-Runs $Part
        foreach ($k in @($known.PSBase.Keys)) { if (-not $all.Contains($k)) { Stop-Rollout "run $k is gone from Azure's list" } }
        $late = @($all.PSBase.Values | Where-Object { $s = When $_.start; -not $script:S.own[$_.name] -and $null -ne $s -and $s -gt $from } | Sort-Object { When $_.start })   # our own checks are not its runs
        foreach ($x in $late) {
            $known[$x.name] = 1; if ($done[$x.name]) { continue }
            if ($Terminal -cnotcontains $x.status) { break }          # an unfinished run holds the later ones
            if ($x.status -cne 'Succeeded' -or $null -eq (When $x.end)) { Stop-Rollout "run $($x.name) ended as $($x.status)" }
            if ($x.name -cnotmatch "^$([regex]::Escape($p.name))-\d{8,9}$") { $done[$x.name] = 1; Say "  $($x.name) does not count: it was not started by the schedule"; continue }
            $y = Read-Run $Part $x.name; $ran = Get-Shape $y.properties.template
            if ($ran -ceq $OldShape -and $OldShape -cne $shape -and (When $x.start) -lt $from.AddSeconds(60)) { $done[$x.name] = 1; $row = @(); $lastN = $null; Say "  $($x.name) does not count: it began as the change arrived"; continue }
            if ($ran -cne $shape) { Stop-Rollout "run $($x.name) did not run the approved image and settings" }
            $r = Read-Report $Part $x.name $Want
            if ($null -eq $r) { $tries[$x.name] = 1 + [int]$tries[$x.name]; if ($tries[$x.name] -lt 12) { break }          # a log can be late; it is never taken for good
                if (-not $script:S.partly) { Stop-Rollout "run $($x.name) has no report" }; $done[$x.name] = 1; $row = @(); $lastN = $null; Say "  $($x.name) does not count: its report is not complete"; continue }
            $keep = [ordered]@{}; $bad = Test-Report $r $Want $keep; $done[$x.name] = 1
            if ($bad) { Say "  $($x.name) does not count: $bad"; $row = @(); $lastN = $null; continue }
            if ($Want.Contains('in_order')) { $n = [long]$keep[$Want.in_order]; if ($null -ne $lastN -and $n -ne $lastN + 1) { $row = @() }; $lastN = $n }
            $row += $x.name; Save-Evidence $x.name (New-Proof $Part $y $shape $keep); Say "  $($x.name) counts ($($row.Count) of $($Want.runs))"
        }
        if ($row.Count -lt [int]$Want.runs) { Wait-Step 10 'proof' $p.name $row.Count ([int]$Want.runs) ([int]($ends - (Now)).TotalSeconds) }
    }
    return , $row
}
# Runs of our own with another command, for checks that only read. The jobs themselves stay as they are. Each start is written down
# before it is asked for, asked for once, and waited for. Every one is proven by its own name, its own job in an unchanged state, its own
# template, its times and its own report, which names the run itself. ``With``: a step whose image and settings the run gets before the
# job itself gets them.
function Start-Probes([string[]]$Names, $With = $null) {
    $mine = [ordered]@{}; $all = [ordered]@{}
    foreach ($q in $Names) {
        $d = $script:S.plan.probes[$q]; $doc = (Read-Parts @($d.part))[$d.part]; if ((Get-FaceSha $doc) -cne $script:S.base[$d.part]) { Stop-Rollout "$($d.part) is not as this run left it" }
        $c = Copy-Doc $(if ($With -and $With.part -ceq $d.part) { (New-Face $doc $With) } else { $doc.properties }).template.containers[0]; $c.command = @($d.command); foreach ($k in @('args', 'probes', 'volumeMounts')) { $c.Remove($k) }
        if ((Get-Field $d 'settings') -eq $false) { $c.env = @() }            # a check that needs none gets none
        $body = [ordered]@{ containers = @($c) }; $shape = Get-Shape $body; $at = Now
        $note = Add-Note ([ordered]@{ asked = (Stamp $at); plan = $script:S.planSha; check = $q; part = $d.part; shape = $shape })
        $x = Send-Azure 'post' "$(Get-Path $script:S.plan.parts[$d.part])/start" $body "probe $q"; $run = [string](Get-Field $x 'name')
        if (-not $run) { Stop-Rollout "the check $q was asked for, but Azure gave no name for it. It only reads; the next look finds out what became of it" }
        Close-Note $note $run; $mine[$q] = @{ run = $run; shape = $shape; at = $at; ends = (Now).AddSeconds([int]$d.seconds * $script:S.pace + 20) }
    }
    foreach ($q in $Names) {
        $d = $script:S.plan.probes[$q]; $m = $mine[$q]; $run = $m.run
        while ($true) {
            $y = Read-Run $d.part $run; $s = [string](Get-Field $y 'properties.status'); if ($Terminal -ccontains $s) { break }
            if ((Now) -gt $m.ends) { Stop-Rollout "the check $q did not end in time" }; Wait-Step 5 'run' "check $q"
        }
        if ($s -cne 'Succeeded') { Stop-Rollout "the check $q ended as $s" }
        if ((Get-Shape $y.properties.template) -cne $m.shape) { Stop-Rollout "the check $q did not run what was asked for" }
        $began = When $y.properties.startTime; if ($null -eq $began -or $began -lt $m.at.AddSeconds(-120)) { Stop-Rollout "the check $q began before it was asked for" }
        for ($n = 0; $null -eq ($r = Read-Report $d.part $run $d); $n++) { if ($n -ge 24) { Stop-Rollout "the check $q left no report" }; Wait-Step 10 'run' "the report of check $q" }
        if ([string](Get-Field $r 'run') -cne $run) { Stop-Rollout "the report of the check $q is not about its own run" }
        $keep = [ordered]@{}; $bad = Test-Report $r $d $keep; if ($bad) { Stop-Rollout "the check ${q}: $bad" }
        Confirm-Shown $d.part $run
        if ((Get-FaceSha (Read-Parts @($d.part))[$d.part]) -cne $script:S.base[$d.part]) { Stop-Rollout "$($d.part) changed while the check $q ran" }
        $e = New-Proof $d.part $y $m.shape $keep; $e.check = $q; Save-Evidence $run $e; $all[$q] = $keep
    }
    return $all
}
function Add-Note($Doc) {
    $n = 1 + @(Get-ChildItem -LiteralPath $script:S.notes -Filter 'ask-*.json').Count; $f = Join-Path $script:S.notes ('ask-{0:d4}.json' -f $n); $b = [Text.Encoding]::UTF8.GetBytes((Canon $Doc))
    $h = [IO.File]::Open($f, 'CreateNew', 'Write', 'None'); try { $h.Write($b, 0, $b.Length); $h.Flush($true) } finally { $h.Dispose() }
    return $f
}
function Close-Note([string]$Note, [string]$Run) { [IO.File]::WriteAllText(($Note -replace 'ask-', 'run-'), (Canon ([ordered]@{ run = $Run; at = (Stamp (Now)) }))); if ($Run) { $script:S.own[$Run] = 1 } }
# Checks of an earlier run of this program. One without a name lost its answer: it is looked for by what was asked, and then counts as ours.
function Resolve-Notes {
    $lost = @()
    foreach ($f in @(Get-ChildItem -LiteralPath $script:S.notes -Filter 'ask-*.json' | Sort-Object Name)) {
        $g = $f.FullName -replace 'ask-', 'run-'; if (Test-Path -LiteralPath $g) { $k = [string](Read-Json ([IO.File]::ReadAllText($g))).run; if ($k) { $script:S.own[$k] = 1 } } else { $lost += $f.FullName }
    }
    foreach ($f in $lost) {
        $a = Read-Json ([IO.File]::ReadAllText($f)); $found = ''; if (-not $script:S.plan.parts.Contains($a.part)) { Stop-Rollout 'an earlier check ran in a part that this plan does not know' }
        foreach ($x in @((Read-Runs $a.part).PSBase.Values)) { $s = When $x.start; if (-not $script:S.own[$x.name] -and $null -ne $s -and $s -ge (When $a.asked).AddSeconds(-120) -and (Get-Shape (Read-Run $a.part $x.name).properties.template) -ceq $a.shape) { $found = $x.name } }
        Close-Note $f $found; Say "  check $($a.check), asked for earlier without an answer: $(if ($found) { "it ran as $found" } else { 'no run of it is there' })"
    }
}
# The ledger is stopped and as it was, and so is everything else in ``gates`` (the voice services are stopped and empty). The age counts
# from before the checks were started. One read may end a step and begin the next, only while it is fresh and nothing was changed since.
function Test-Fresh { $l = $script:S.ledger; return ($null -ne $l -and $l.changes -eq $script:S.changes -and ((Now) - $l.at).TotalSeconds -le [int]$script:S.plan.ledger_fresh_seconds) }
function Confirm-Ledger {
    if (-not (Test-Fresh)) {
        $at = Now; $v = Start-Probes (@($script:S.plan.ledger_probe) + @(Get-Field $script:S.plan 'gates' | Where-Object { $_ }))
        $script:S.ledger = @{ at = $at; changes = $script:S.changes; sha = (Get-Sha (Canon $v)) }; Say '  the ledger was read; it is stopped, and nothing waits'
    }
    if (-not $script:S.ledgerSha) { $script:S.ledgerSha = $script:S.ledger.sha } elseif ($script:S.ledgerSha -cne $script:S.ledger.sha) { Stop-Rollout 'the ledger or the services are not as they were at the start' }
}
# Everything at once: the ledger and the services, then every part, and when the last answer is in, both are still fresh.
function Test-Ready { $r = $script:S.rest; return ((Test-Fresh) -and $null -ne $r -and $r.changes -eq $script:S.changes -and ((Now) - $r.at).TotalSeconds -le $LookSeconds) }
function Confirm-Now([string]$But = '') { for ($n = 0; ; $n++) { Confirm-Ledger; Confirm-Rest $But; if (Test-Ready) { return }; if ($n -ge 5) { Stop-Rollout "the proofs were too old $($n + 1) times in a row; Azure answers too slowly" } } }
# Settings that two parts must share (prices, limits, switches) have the same value in both, or are missing in both. Asked at the end
# of a run: between its steps they may differ, and the services are stopped then.
function Confirm-Twins {
    foreach ($t in @(Get-Field $script:S.plan 'twins' | Where-Object { $_ })) {
        $d = Read-Parts ([string[]]$t.parts); $seen = @($t.parts | ForEach-Object { $e = @{}; foreach ($x in @($d[$_].properties.template.containers[0].env)) { $e[$x.name] = Canon $x }; $e })
        foreach ($k in $t.settings) { if ([string]$seen[0][$k] -cne [string]$seen[1][$k]) { Stop-Rollout "$k is not the same in $($t.parts -join ' and ')" } }
    }
}
# Every part is as this run knows it, and what must hold outside the parts (the registry is private, ...) holds.
function Confirm-Rest([string]$But = '') {
    $calls = [ordered]@{}; $g = Get-Field $script:S.plan 'guards'
    if ($g) { foreach ($k in $g.PSBase.Keys) { $calls[$k] = @('rest', '--method', 'get', '--url', "https://management.azure.com$($g[$k].path)") } }
    $names = @($script:S.plan.parts.PSBase.Keys); foreach ($n in $names) { $calls["part $n"] = @('rest', '--method', 'get', '--url', (Get-Url (Get-Path $script:S.plan.parts[$n]))) }
    $apps = @($names | Where-Object { $script:S.plan.parts[$_].kind -ceq 'containerApps' }); foreach ($n in $apps) { $calls["revisions of $n"] = Get-RevisionCall $script:S.plan.parts[$n] }
    $at = Now; $got = Read-Azure $calls
    foreach ($n in $apps) { if ($n -cne $But -and (Get-Active $got["revisions of $n"]) -cne $script:S.active[$n]) { Stop-Rollout "other revisions of $n are active than this run knows" } }
    if ($g) { foreach ($k in $g.PSBase.Keys) { foreach ($f in $g[$k].equals.PSBase.Keys) { if ((Canon (Get-Field $got[$k] $f)) -cne (Canon $g[$k].equals[$f])) { Stop-Rollout "${k}: $f is not what the plan says" } } } }
    foreach ($n in $names) { if ($null -eq (Get-Field $got["part $n"] 'properties.template')) { Stop-Rollout "the answer about $n is not complete" }; if ($n -cne $But -and (Get-FaceSha $got["part $n"]) -cne $script:S.base[$n]) { Stop-Rollout "$n is not as this run left it" } }
    $script:S.rest = @{ at = $at; changes = $script:S.changes }
}
function Get-RevisionCall($p) { return @('containerapp', 'revision', 'list', '-g', $p.group, '-n', $p.name, '--subscription', $script:S.plan.subscription) }
function Get-Active($l) { $a = [string[]]@(@($l) | Where-Object { $_ -and (Get-Field $_ 'properties.active') -eq $true } | ForEach-Object { [string]$_.name }); [Array]::Sort($a, [StringComparer]::Ordinal); return ($a -join ' ') }
# Pages, asked from this computer, without a sign-in. Nothing of the answer is kept but its number and its fingerprint.
function Confirm-Web($step) {
    foreach ($w in @(Get-Field $step 'web' | Where-Object { $_ })) {
        for ($n = 0; ; $n++) {
            $why = 'no answer'
            try { $h = @{}; if (Get-Field $w 'echo') { $h[$w.echo] = '00000000-0000-4000-8000-0000000000b1' }
                $a = Invoke-WebRequest -Uri $w.url -Headers $h -MaximumRedirection 0 -TimeoutSec 30 -SkipHttpErrorCheck -UseBasicParsing; $b = $a.RawContentStream.ToArray()
                $why = $(if ([int]$a.StatusCode -ne [int]$w.status) { "answer $([int]$a.StatusCode)" } elseif ((Get-Field $w 'sha256') -and [Convert]::ToHexString([System.Security.Cryptography.SHA256]::HashData($b)).ToLowerInvariant() -cne $w.sha256) { 'another page' } elseif ((Get-Field $w 'echo') -and (@($a.Headers[$w.echo]) -join ',') -cne $h[$w.echo]) { 'the request number did not come back' } else { '' })
            } catch { $why = 'no answer' }
            if (-not $why) { break }; if ($n -ge 11) { Stop-Rollout "$($w.name): $why" }; Wait-Step 10 'run' $w.name
        }
        Say "  $($w.name): good"
    }
}

# ------------------------------------------------------------------------------- one change (R214): sent once, whatever the answer
function Send-Azure([string]$Method, [string]$Path, $Body, [string]$What) {
    $f = [IO.Path]::GetTempFileName()
    try { [IO.File]::WriteAllText($f, (Canon $Body)); $r = & $Call @('rest', '--method', $Method, '--url', (Get-Url $Path), '--body', "@$f") } finally { Remove-Item -LiteralPath $f -ErrorAction SilentlyContinue }
    $script:S.phase.az_calls++; $script:S.phase.az_ms += $r.ms; $script:S.phase.az_wall += $r.ms; if ($What -notlike 'probe *') { $script:S.changes++ }
    if ($r.code -ne 0) { return [ordered]@{ failed = $true; error = (Get-Code $r.err) } }
    return $(if ($r.out.Trim()) { Read-Json $r.out } else { [ordered]@{} })
}
# The part exactly as it is, with only the plan's settings, image and schedule changed.
function New-Face($doc, $step) {
    $f = Copy-Doc (Get-Face $doc); $c = $f.template.containers[0]
    if ($step.Contains('image')) { $c.image = $step.image }
    if ($step.Contains('env')) {
        $env = [System.Collections.Generic.List[object]]::new(); foreach ($e in @(Get-Field $c 'env')) { if ($e) { $env.Add($e) } }
        foreach ($k in $step.env.PSBase.Keys) {
            $at = -1; for ($i = 0; $i -lt $env.Count; $i++) { if ($env[$i].name -ceq $k) { $at = $i } }
            if ($at -ge 0 -and $env[$at].Contains('secretRef')) { Stop-Rollout "setting $k is a secret; this script does not touch it" }
            if ($null -eq $step.env[$k]) { if ($at -ge 0) { $env.RemoveAt($at) } } else { $v = [ordered]@{ name = $k; value = [string]$step.env[$k] }; if ($at -ge 0) { $env[$at] = $v } else { $env.Add($v) } }
        }
        $c.env = $env.ToArray()
    }
    if ($step.Contains('event')) { $f.configuration.eventTriggerConfig = Copy-Doc $step.event }
    if ($step.Contains('traffic')) { $f.configuration.ingress.traffic = @([ordered]@{ weight = 100; revisionName = $step.traffic }) }
    if ($step.Contains('revision')) { $f.template.revisionSuffix = $step.revision }
    return $f
}
# "" when a replaced revision is stopped: no traffic, not active, nothing of it left.
function Test-Stopped($p, [string]$Rev) {
    $at = @('-g', $p.group, '-n', $p.name, '--revision', $Rev, '--subscription', $script:S.plan.subscription)
    $x = Read-Azure ([ordered]@{ it = (@('containerapp', 'revision', 'show') + $at); copies = (@('containerapp', 'replica', 'list') + $at) })
    if ([int](Get-Field $x.it 'properties.trafficWeight')) { Stop-Rollout "$Rev still gets visitors" }
    if ((Get-Field $x.it 'properties.active') -ne $false) { return 'it is still active' }; if (@($x.copies | Where-Object { $_ }).Count) { return 'a copy of it still runs' }; return ''
}
function Send-Step($step, $p, $want) {
    if ($step.Contains('stop_revision')) { return Send-Azure 'post' "$(Get-Path $p)/revisions/$($step.stop_revision)/deactivate" ([ordered]@{}) $step.id }
    else {
        $body = [ordered]@{ properties = [ordered]@{} }
        if ($step.Contains('image') -or $step.Contains('env')) { $body.properties.template = $want.template }
        if ($step.Contains('event')) { $body.properties.configuration = [ordered]@{ eventTriggerConfig = $want.configuration.eventTriggerConfig } }
        if ($step.Contains('traffic')) { $body.properties.configuration = [ordered]@{ ingress = [ordered]@{ traffic = $want.configuration.ingress.traffic } } }
        return Send-Azure 'patch' (Get-Path $p) $body $step.id
    }
}
# Replaced revisions are proven stopped, and once more after the longest request could have ended. Only then may anything that depends on
# it follow. ``Quiet`` 0: one proof, for a part whose old and new program may work side by side.
function Confirm-Drained($p, [string[]]$Names, [int]$Quiet) {
    if (-not $Names.Count) { return }; $ends = (Now).AddSeconds(600 * $script:S.pace + 8)
    foreach ($off in $Names) { while ($b = Test-Stopped $p $off) { if ((Now) -gt $ends) { Stop-Rollout "${off}: $b" }; Wait-Step 5 'run' "$off to stop" } }
    if (-not $Quiet) { Say "  stopped: $($Names -join ', ')"; return }
    $ends = (Now).AddSeconds($Quiet * $script:S.pace); while ((Now) -lt $ends) { Wait-Step 10 'run' "the quiet time of $($Names -join ', ')" -LeftSeconds ([int]($ends - (Now)).TotalSeconds) }
    foreach ($off in $Names) { $b = Test-Stopped $p $off; if ($b) { Stop-Rollout "${off}: $b" } }; Say "  stopped, proven twice, $Quiet s apart: $($Names -join ', ')"
}
# The steps that were begun and not finished: asked for, and neither withdrawn before sending nor done.
function Get-Begun($cps) { $o = [ordered]@{}; foreach ($c in $cps) { switch -CaseSensitive ($c.doc.state) { 'intent' { $o[$c.doc.step] = $c } 'not-sent' { $o.Remove($c.doc.step) } 'done' { $o.Remove($c.doc.step) } } }; return $o.PSBase.Values }
function Invoke-Step($step, $cps) {
    $part = $step.part; $p = $script:S.plan.parts[$part]; $mine = @($cps | Where-Object { $_.doc.step -ceq $step.id }); $off = Get-Field $step 'stop_revision'
    $intent = Get-Begun $mine | Select-Object -First 1; $done = $mine | Where-Object { $_.doc.state -ceq 'done' } | Select-Object -First 1
    if ($done) { Say "  $($step.id): already done, and $part was found as it was left"; return }       # compared with Azure at the start of this run
    $doc = (Read-Parts @($part))[$part]; $sha = Get-FaceSha $doc; $job = $p.kind -ceq 'jobs'; $back = Join-Path $script:S.dir "back-$($step.id).json"; $old = [string]$script:S.active[$part]
    if (-not $intent) {
        if ($sha -cne $script:S.base[$part]) { Stop-Rollout "$part is not as it was at the start" }
        $want = New-Face $doc $step; $after = Get-Sha (Canon $want); if ($after -ceq $sha -and -not $off) { Stop-Rollout "step $($step.id) would change nothing" }
        # before anything is changed: the checks that the step names, run with the image and the settings that it is about to bring
        $q = @(Get-Field $step 'before' | Where-Object { $_ }); if ($q.Count) { $null = Start-Probes $q $step; Say "  good before the change: $($q -join ', ')" }
        elseif ($job) { $script:S.plan.probes['starts'] = [ordered]@{ part = $part; command = @('python', '-c', $Starts); seconds = 300; settings = $false; marker = 'R55CHECK'; equals = [ordered]@{ pass = $true }; keep = @() }; $null = Start-Probes @('starts') $step; Say '  the new program can be fetched and started' }
        if ($job) { Wait-Quiet $part; Resolve-Runs $part }
        $was = Canon (Get-Face $doc)
        if (-not (Test-Path -LiteralPath $back)) { [IO.File]::WriteAllText($back, $was) } elseif ([IO.File]::ReadAllText($back) -cne $was) { Stop-Rollout "another way back of $($step.id) is there already" }
        # the last look at everything; nothing slow comes after it. What is too old when the change would be sent is withdrawn and looked at again
        for ($n = 0; ; $n++) {
            if ($n -ge 6) { Stop-Rollout "no quiet moment for $($p.name) in $n tries. Nothing was changed by this step" }
            Confirm-Now; if ($job -and (Read-Working $part).Count) { Wait-Quiet $part; continue }
            if ($job -and (-not $script:S.shown.Contains($part) -or ((Now) - $script:S.shown[$part]).TotalSeconds -gt 900)) { Stop-Rollout "nothing proves that Azure's list of runs of $part is up to date" }
            if (-not (Test-Ready)) { continue }
            $null = Add-Checkpoint $step.id 'intent' ([ordered]@{ part = $part; from = $sha; after = $after; ledger = $script:S.ledgerSha; back = (Get-Sha $was); old = $old })
            if (Test-Ready) { break }; $null = Add-Checkpoint $step.id 'not-sent' ([ordered]@{ part = $part })
        }
        $r = Send-Step $step $p $want; Say "  $($step.id): sent to $($p.name)"
        if ($r -and $r.Contains('failed')) { Say "  Azure's answer: $($r.error). Nothing is sent again; looking what became of it" }
    } else {
        $after = $intent.doc.after; $old = [string]$intent.doc.old; if ($sha -cne $after -and $sha -cne $intent.doc.from) { Stop-Rollout "$part is neither as before nor as after step $($step.id)" }
        Say "  $($step.id): was begun before the stop; looking what became of it"
    }
    $ends = (Now).AddSeconds(600 * $script:S.pace + 8)
    while ($true) {
        $doc = (Read-Parts @($part))[$part]; $state = [string](Get-Field $doc 'properties.provisioningState'); $now = Get-FaceSha $doc
        if ($now -ceq $after -and $state -ceq 'Succeeded' -and (-not $off -or -not (Test-Stopped $p $off))) { break }
        if ($state -cin @('Failed', 'Canceled')) { Stop-Rollout "step $($step.id): Azure says $state" }
        if ((Now) -gt $ends) { Stop-Rollout "step $($step.id): $(if ($now -ceq $after -and -not $off) { 'not finished in time' } else { 'the change did not arrive. It is never sent again; what is left needs a new plan, made from a new look at every part' })" }
        Wait-Step 5 'run' "$($p.name) takes the change"
    }
    $script:S.base[$part] = $after
    if ($step.Contains('revision')) { Confirm-Revision $p $step $doc }
    $names = @($old.Split(' ') | Where-Object { $_ }); $new = "$($p.name)--$(Get-Field $step 'revision')"
    if ($off) { Confirm-Drained $p @($off) ([int]$step.quiet_seconds); $names = @($names | Where-Object { $_ -cne $off }) }
    elseif ($step.Contains('revision')) {
        if ([string](Get-Field $doc 'properties.configuration.activeRevisionsMode') -ceq 'Multiple') { $names += $new }
        else { Confirm-Drained $p @($names | Where-Object { $_ -cne $new }) $(if ($step.Contains('quiet_seconds')) { [int]$step.quiet_seconds } else { 300 }); $names = @($new) }
    }
    if (-not $job) { $a = [string[]]$names; [Array]::Sort($a, [StringComparer]::Ordinal); $script:S.active[$part] = $a -join ' ' }
    if ($step.Contains('watch')) { $null = Watch-Runs $part $step.watch (Get-Shape (Read-Json ([IO.File]::ReadAllText((Join-Path $script:S.dir "back-$($step.id).json")))).template) }
    $q = @(Get-Field $step 'probes' | Where-Object { $_ }); if ($q.Count) { $null = Start-Probes $q; Say "  checks good: $($q -join ', ')" }
    Confirm-Web $step; Confirm-Now
    $null = Add-Checkpoint $step.id 'done' ([ordered]@{ part = $part; after = $after; active = [string]$script:S.active[$part]; ledger = $script:S.ledgerSha })
    Say "  $($step.id): done"
}
# The new revision itself is healthy, runs exactly the app's own template, and has the share of visitors that it should have.
function Confirm-Revision($p, $step, $doc) {
    $want = "$($p.name)--$($step.revision)"; $ends = (Now).AddSeconds(600 * $script:S.pace + 8)
    while ($true) {
        $r = (Read-Azure ([ordered]@{ "revision $want" = @('containerapp', 'revision', 'show', '-g', $p.group, '-n', $p.name, '--revision', $want, '--subscription', $script:S.plan.subscription) })).PSBase.Values | Select-Object -First 1
        $h = [string](Get-Field $r 'properties.healthState'); $s = [string](Get-Field $r 'properties.runningState')
        if ($h -ceq 'Healthy' -and (Get-Field $r 'properties.active') -eq $true) {
            if ((Get-Shape $r.properties.template) -cne (Get-Shape $doc.properties.template)) { Stop-Rollout "revision $want does not run the approved image and settings" }
            if ([int](Get-Field $r 'properties.trafficWeight') -ne $(if ((Get-Field $step 'no_visitors') -eq $true) { 0 } else { 100 })) { Stop-Rollout "revision $want has $([int](Get-Field $r 'properties.trafficWeight'))% of the visitors" }
            return
        }
        if ($h -ceq 'Unhealthy' -or $s -ceq 'Failed') { Stop-Rollout "revision $want is $h $s" }
        if ((Now) -gt $ends) { Stop-Rollout "revision $want was not healthy in time" }; Wait-Step 5 'run' "revision $want starts"
    }
}
# ------------------------------------------------------------------------------- the whole rollout
function Test-Plan($p) {
    foreach ($k in @('release', 'subscription', 'api_version', 'log_workspace', 'ledger_probe', 'ledger_fresh_seconds', 'parts', 'probes', 'stages')) { if (-not $p.Contains($k) -or $null -eq $p[$k] -or "$($p[$k])" -eq '') { Stop-Rollout "the plan has no $k" } }
    $ids = @{}; $before = @(Get-Field $p 'done_before' | Where-Object { $_ })
    foreach ($n in $p.parts.PSBase.Keys) { $s = Get-Field $p.parts[$n] 'start'; if ($null -eq (Get-Field $s 'properties.template') -or $null -eq (Get-Field $s 'properties.configuration') -or ($p.parts[$n].kind -ceq 'containerApps' -and $null -eq (Get-Field $s 'activeRevisions'))) { Stop-Rollout "the plan does not say how $n is at the start" } }
    if ($p.probes.Contains('starts')) { Stop-Rollout "a check must not be named 'starts'" }
    foreach ($s in $p.stages) { foreach ($t in $s.steps) {
            if ($t.id -cnotmatch '^[a-z0-9-]{2,40}$' -or $ids[$t.id]) { Stop-Rollout "step '$($t.id)' has no name of its own" }
            foreach ($q in @(Get-Field $t 'needs' | Where-Object { $_ })) { if (-not $ids[$q] -and $before -cnotcontains $q) { Stop-Rollout "step $($t.id) needs $q first" } }; $ids[$t.id] = 1
            if (-not $p.parts.Contains($t.part)) { Stop-Rollout "step $($t.id) names an unknown part" }
            if ($t.Contains('image') -and $t.image -cnotmatch '^[a-z0-9.]+/[a-z0-9./_-]+@sha256:[0-9a-f]{64}$') { Stop-Rollout "step $($t.id): an image needs its full digest" }
            $does = @('image', 'env', 'event', 'traffic', 'stop_revision' | Where-Object { $t.Contains($_) }); if (-not $does.Count) { Stop-Rollout "step $($t.id) changes nothing" }
            if (($t.Contains('traffic') -or $t.Contains('stop_revision')) -and $does.Count -ne 1) { Stop-Rollout "step $($t.id) does two things" }
            if ($t.Contains('stop_revision') -and [int](Get-Field $t 'quiet_seconds') -lt 1) { Stop-Rollout "step $($t.id) needs its quiet time" }
            foreach ($u in @(Get-Field $t 'web' | Where-Object { $_ })) { if ($u.url -cnotmatch '^https://[a-z0-9.-]+/[^?#]*$|^http://127\.0\.0\.1:\d+/[^?#]*$') { Stop-Rollout "step $($t.id): a page needs a plain https address" } }
            if ($t.Contains('env')) { foreach ($k in $t.env.PSBase.Keys) { if ($k -cmatch 'FAL_KEY$|SECRET$|TOKEN$|PASSWORD$' -or ($null -ne $t.env[$k] -and "$($t.env[$k])" -eq '') -or "$($t.env[$k])" -cmatch '@@') { Stop-Rollout "step $($t.id): setting $k does not belong into a plan" } } }
            if ($p.parts[$t.part].kind -ceq 'containerApps' -and ($t.Contains('image') -or $t.Contains('env')) -and -not $t.Contains('revision')) { Stop-Rollout "step $($t.id) needs a name for the new revision" }
            foreach ($q in @(Get-Field $t 'probes') + @(Get-Field $t 'before')) { if ($q -and -not $p.probes.Contains($q)) { Stop-Rollout "step $($t.id) names an unknown check" } } } }
    foreach ($q in $p.probes.PSBase.Values) { if (-not $p.parts.Contains($q.part) -or $p.parts[$q.part].kind -cne 'jobs') { Stop-Rollout 'a check needs a job to run in' } }
    foreach ($t in @(Get-Field $p 'twins' | Where-Object { $_ })) { if (@($t.parts).Count -ne 2 -or @($t.parts | Where-Object { -not $p.parts.Contains($_) }).Count) { Stop-Rollout 'twins are two known parts' } }
    foreach ($q in @($p.ledger_probe) + @(Get-Field $p 'gates' | Where-Object { $_ })) { if (-not $p.probes.Contains($q)) { Stop-Rollout "the plan has no check $q" } }
}
<#
Returns 0 (everything asked for is done), 2 (stopped; nothing is retried).
  -CheckOnly   every read and every check that changes nothing.
  -Continue    the owner's word: the fingerprint of the last checkpoint, as the stop printed it.
  -Stage       how many stages to do; the rest stays for a later run with -Continue.
#>
function Invoke-Rollout {
    param([string]$PlanFile, [string]$PlanSha256, [string]$Folder, [switch]$CheckOnly, [string]$Continue = '', [int]$Stage = 99, [double]$Pace = 1, [int]$BeatSeconds = 60, [string]$ScriptSha = '')
    $null = New-Item -ItemType Directory -Force -Path $Folder, (Join-Path $Folder 'proofs'), (Join-Path $Folder 'notes'); $began = Now; $result = 'STOPPED'; $why = ''; $code = 2
    $script:S = @{ dir = $Folder; proofs = (Join-Path $Folder 'proofs'); log = (Join-Path $Folder 'log.txt'); phase = $null; phases = [System.Collections.Generic.List[object]]::new(); said = Now; beat = $BeatSeconds; pace = $Pace
        plan = $null; planSha = ''; scriptSha = $(if ($ScriptSha) { $ScriptSha } else { Get-Sha ([IO.File]::ReadAllText($PSCommandPath)) }); base = [ordered]@{}; changes = 0; ledger = $null; ledgerSha = ''; own = @{}; partly = $false; notes = (Join-Path $Folder 'notes'); rest = $null; shown = @{}; active = [ordered]@{} }
    try {
        $text = [IO.File]::ReadAllText($PlanFile); $script:S.planSha = Get-Sha $text
        if ($script:S.planSha -cne $PlanSha256) { Stop-Rollout 'the plan is not the approved one' }
        $script:S.plan = Read-Json $text; Test-Plan $script:S.plan
        $cps = Get-Checkpoints; $last = $(if ($cps.Count) { $cps[-1].sha } else { '' })
        if (-not $CheckOnly -and $last -cne $Continue) { Stop-Rollout $(if ($last) { 'this rollout was begun before; going on needs -Continue with its last checkpoint' } else { 'there is no checkpoint to continue from' }) }
        Start-Phase 'Looking at everything that is there'
        $used = @($script:S.plan.parts.PSBase.Keys); $open = @(); $docs = Read-Parts $used; foreach ($n in $used) {
            $script:S.base[$n] = Get-FaceSha $docs[$n]; $p = $script:S.plan.parts[$n]; if (@($docs[$n].properties.template.containers).Count -ne 1) { Stop-Rollout "$n has not exactly one program" }; $p.container = $docs[$n].properties.template.containers[0].name
            if ($p.kind -ceq 'jobs') { $t = Get-Field $docs[$n] 'properties.configuration.replicaTimeout'; $x = Get-Field $docs[$n] 'properties.configuration.replicaRetryLimit'; if ($t -isnot [long] -or $x -isnot [long] -or $t -lt 1 -or $x -lt 0) { Stop-Rollout "the time limit of $n cannot be read" }; $p.limit_seconds = $t * ($x + 1) }
        }
        foreach ($n in $used) { $w = [string](Get-Field $script:S.plan.parts[$n] 'image_now'); if ($w -and -not $cps.Count -and $docs[$n].properties.template.containers[0].image -cne $w) { Stop-Rollout "$n does not run the image that the plan starts from" } }
        $calls = [ordered]@{}; foreach ($n in $used) { if ($script:S.plan.parts[$n].kind -ceq 'containerApps') { $calls[$n] = Get-RevisionCall $script:S.plan.parts[$n] } }; $now = Read-Azure $calls; foreach ($n in $calls.PSBase.Keys) { $script:S.active[$n] = Get-Active $now[$n] }
        if ($cps.Count) {
            # what was there at the very start, moved on by every finished step; the one step in between is looked at by itself
            $first = $cps[0].doc.base; $active = $cps[0].doc.active; $script:S.ledgerSha = $cps[0].doc.ledger; $open = @(Get-Begun $cps)
            foreach ($c in @($cps | Where-Object { $_.doc.state -ceq 'done' })) { $first[$c.doc.part] = $c.doc.after; if ($c.doc.active) { $active[$c.doc.part] = $c.doc.active } }
            foreach ($c in @($cps | Where-Object { $_.doc.state -ceq 'intent' })) { $f = Join-Path $script:S.dir "back-$($c.doc.step).json"; if (-not (Test-Path -LiteralPath $f) -or (Get-Sha ([IO.File]::ReadAllText($f))) -cne $c.doc.back) { Stop-Rollout "the way back of $($c.doc.step) is not the one of its checkpoint" } }
            foreach ($n in $used) { if (($first[$n] -cne $script:S.base[$n] -or [string]$active[$n] -cne [string]$script:S.active[$n]) -and @($open | ForEach-Object { $_.doc.part }) -cnotcontains $n) { Stop-Rollout "$n is not as the last run left it" } }
            foreach ($n in $used) { $now[$n] = $script:S.base[$n]; $script:S.base[$n] = $first[$n]; if ($active.Contains($n)) { $script:S.active[$n] = $active[$n] } }
        } else {
            # the approved state, whole. What Azure says now is never taken as the beginning by itself
            foreach ($n in $used) { $s = $script:S.plan.parts[$n].start; if ((Get-FaceSha $s) -cne $script:S.base[$n] -or ($calls.Contains($n) -and ((@($s.activeRevisions) | Sort-Object -CaseSensitive) -join ' ') -cne (($script:S.active[$n].Split(' ') | Sort-Object -CaseSensitive) -join ' '))) { Stop-Rollout "$n is not as it was approved$(if ((Get-FaceSha $s) -cne $script:S.base[$n]) { ': ' + (Get-Difference (Get-Face $s) (Get-Face $docs[$n])) } else { ': other revisions are active' })" } }
        }
        Resolve-Notes; foreach ($c in @($open)) { if ($script:S.plan.parts[$c.doc.part].kind -ceq 'jobs') { $script:S.base[$c.doc.part] = $now[$c.doc.part] } }    # a check may run in the part in between, as it is now
        Confirm-Now ([string]($open | ForEach-Object { $_.doc.part } | Select-Object -First 1))
        foreach ($n in $used) { if ($script:S.plan.parts[$n].kind -ceq 'jobs') { Resolve-Runs $n } }
        if ($CheckOnly) { $result = 'CHECKED'; $code = 0; return $code }
        if (-not $cps.Count) { $null = Add-Checkpoint 'start' 'base' ([ordered]@{ base = $script:S.base; active = $script:S.active; ledger = $script:S.ledgerSha }) }
        $n = 0
        foreach ($g in $script:S.plan.stages) {
            if (++$n -gt $Stage) { break }
            Start-Phase "Stage ${n}: $($g.name)"; foreach ($t in $g.steps) { Invoke-Step $t (Get-Checkpoints) }
        }
        Start-Phase 'Looking at everything once more'
        Confirm-Twins; Confirm-Now; $result = $(if ($Stage -lt $script:S.plan.stages.Count) { 'STAGE DONE' } else { 'PASS' }); $code = 0
    } catch [RolloutStop] { $why = $_.Exception.Message } catch { $why = "unexpected: $($_.Exception.GetType().Name) at line $($_.InvocationInfo.ScriptLineNumber)"; if ($env:ROLLOUT_DEBUG) { $why += " $($_.Exception.Message)" } }
    finally {
        Stop-Phase; $total = ((Now) - $began).TotalSeconds; $waited = 0; $azure = 0; foreach ($q in $script:S.phases) { $waited += $q.wait_seconds; $azure += $q.az_seconds }
        $last = ''; try { if ($script:S.plan) { $c = Get-Checkpoints; if ($c.Count) { $last = $c[-1].sha } } } catch { $last = 'unreadable' }
        if ($why) { Say "STOP: $why"; Say 'Nothing is sent again. The way back of each step is in its back- file.' }
        if ($code -and $last) { Say "To go on, once the cause is known and approved:  -Continue $last" }
        Say ("{0}. {1:n1} min, of it {2:n1} min waiting and {4:n1} min in calls to Azure; {3} calls" -f $result, ($total / 60), ($waited / 60), (($script:S.phases | ForEach-Object { $_.az_calls } | Measure-Object -Sum).Sum), ($azure / 60))
        $receipt = [ordered]@{ result = $result; why = $why; release = $(if ($script:S.plan) { $script:S.plan.release } else { $null }); plan = $script:S.planSha; script = $script:S.scriptSha; began = (Stamp $began); ended = (Stamp (Now)); seconds = [math]::Round($total, 1)
            waited_seconds = [math]::Round($waited, 1); az_seconds = [math]::Round($azure, 1); own_seconds = [math]::Round([math]::Max(0, $total - $waited - $azure), 1); phases = $script:S.phases.ToArray(); last_checkpoint = $last; ledger = $script:S.ledgerSha; continued = [bool]$Continue; check_only = [bool]$CheckOnly }
        $r = Join-Path $Folder "receipt-$($began.ToString('yyyyMMddTHHmmssfffZ')).json"; [IO.File]::WriteAllText($r, (Canon $receipt)); Say "Receipt $(Split-Path $r -Leaf), SHA-256 $(Get-Sha ([IO.File]::ReadAllText($r)))"
    }
    return $code
}
# Reads how every part of a plan is now, for ADMIN's approval: the plan is sealed with it. It only reads, and keeps no secret's value.
function Read-Start {
    param([string]$PlanFile, [string]$Subscription, [string]$OutFile)
    if (Test-Path -LiteralPath $OutFile) { throw "$OutFile is there already" }
    $plan = Read-Json ([IO.File]::ReadAllText($PlanFile)); $plan.subscription = $Subscription; $log = [IO.Path]::GetTempFileName()
    $script:S = @{ log = $log; phase = $null; phases = [System.Collections.Generic.List[object]]::new(); said = Now; beat = 60; pace = 1; plan = $plan }
    try {
        Start-Phase 'Reading how everything is'; $names = [string[]]@($plan.parts.PSBase.Keys); $docs = Read-Parts $names; $calls = [ordered]@{}; $out = [ordered]@{}
        foreach ($n in $names) { if ($plan.parts[$n].kind -ceq 'containerApps') { $calls[$n] = Get-RevisionCall $plan.parts[$n] } }; $live = Read-Azure $calls
        foreach ($n in $names) {
            $q = $docs[$n].properties; $keep = [ordered]@{}; foreach ($k in @('provisioningState', 'template', 'configuration', 'workloadProfileName', 'environmentId', 'managedEnvironmentId')) { if ($q.Contains($k)) { $keep[$k] = $q[$k] } }
            if (@(Get-Field $q 'configuration.secrets' | Where-Object { $_ -and $_.Contains('value') -and $_.value }).Count) { Stop-Rollout "$n shows the value of a secret; nothing is written" }
            $out[$n] = [ordered]@{ name = $docs[$n].name; location = (Get-Field $docs[$n] 'location'); identity = (Get-Field $docs[$n] 'identity'); properties = $keep }; if ($calls.Contains($n)) { $out[$n].activeRevisions = @((Get-Active $live[$n]).Split(' ') | Where-Object { $_ }) }
        }
        [IO.File]::WriteAllText($OutFile, (Canon $out)); Say "$(Split-Path $OutFile -Leaf): $($names.Count) parts, SHA-256 $(Get-Sha (Canon $out))"; return 0
    } catch [RolloutStop] { Say "STOP: $($_.Exception.Message)"; return 2 } finally { Remove-Item -LiteralPath $log -ErrorAction SilentlyContinue }
}
Export-ModuleMember -Function Invoke-Rollout, Read-Start, Read-Json, Canon, Get-Sha
