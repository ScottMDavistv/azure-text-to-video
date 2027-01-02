# Release 5.5 (R213 to R218): the rollout engine. It knows nothing about one release; the sealed plan says what to do.
#
#   Changes   one after another, each sent once. Before each: a fresh read says that nothing moved, the way back is saved, and a
#             checkpoint says what is about to happen. A change whose answer is lost is looked up, never sent again.
#   Checks    independent reads run together, at most six at a time, and wait politely when Azure says "too many requests".
#   Evidence  a finished run counts only by its exact name, its own image, command and settings, and exactly one report line.
#             Missing, late, doubled or unreadable proves nothing.
#   Start     every part must be exactly as it was read and approved, whole: settings, identity, profile, network, revisions, visitors.
#   Alone     one lock file for every script that changes something, ADMIN's word that nobody else does, and Azure's own activity log,
#             in which every change and every started run must be one of ours, by the number that we gave it.
#   Stop      writes what is known and ends. Continuing needs the owner's word for exactly the last checkpoint, and every finished
#             step is compared with Azure again first. There is no second sending: a change that never arrived needs a new plan.
# No secret is read, and only the report fields that the plan names are kept.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$script:S = $null
$Terminal = @('Succeeded', 'Failed', 'Stopped', 'Degraded')
$AtOnce = 6
$Refusals = @('AuthorizationFailed', 'Forbidden', 'BadRequest', 'Conflict', 'NotFound', 'ResourceNotFound', 'InvalidRequestContent', 'InvalidParameter')        # Azure read the question and said no
$LookSeconds = 60                                        # how old the last look at every part may be when a change is sent
$LogAddress = 'https://api.loganalytics.io/v1/workspaces'
# One short run that only says which run it is: the image can be fetched and started, and Azure's list of runs is up to date.
$Starts = "import json, os; print('R55CHECK ' + json.dumps({'check': 'starts', 'run': os.environ.get('CONTAINER_APP_JOB_EXECUTION_NAME', ''), 'pass': True}))"

class RolloutStop : System.Exception { RolloutStop([string]$m) : base($m) {} }
function Stop-Rollout([string]$Why) { throw [RolloutStop]::new($Why) }

# ------------------------------------------------------------------------------- alone on this computer (review V14, number 2)
# One folder for every rollout on this computer, whatever the plan: what was asked of Azure and when. Nothing in it is ever
# deleted by a script, and it must not be moved while a question is open.
function Get-Home { $d = Join-Path ([Environment]::GetFolderPath('UserProfile')) '.r55-rollout'; $null = New-Item -ItemType Directory -Force -Path $d, (Join-Path $d 'notes'); return $d }
# The open file is the lock, the same one for every script of this project, also Lane 3's old_entries.ps1: the system itself gives it back
# when the program ends, however it ends. Its content does not matter. $null: somebody else has it.
# Every script that changes something in Azure begins with it:  $only = Enter-OnlyOne 'what I do'; if (-not $only) { stop }; try { ... } finally { $only.Dispose() }
function Enter-OnlyOne([string]$What) {
    $at = Join-Path ([Environment]::GetFolderPath('UserProfile')) '.azure-text-to-video-maintenance.lock'; try { $f = [System.IO.FileStream]::new($at, 'OpenOrCreate', 'ReadWrite', 'None') } catch { return $null }
    $b = [Text.Encoding]::UTF8.GetBytes("$What, since $([datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')), process $PID`n"); $f.SetLength(0); $f.Write($b, 0, $b.Length); $f.Flush($true)
    return $f
}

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
# What is kept is written whole under another name, brought to the disk, and only then gets its own name. So a power loss leaves the file as it was, or none.
function Write-Whole([string]$Path, [string]$Text) {
    $new = Join-Path (Split-Path $Path -Parent) "new-$(Split-Path $Path -Leaf).tmp"; $b = [Text.Encoding]::UTF8.GetBytes($Text)
    $f = [IO.File]::Open($new, 'Create', 'Write', 'None'); try { $f.Write($b, 0, $b.Length); $f.Flush($true) } finally { $f.Dispose() }; [IO.File]::Move($new, $Path, $true)
}
function Read-Kept([string]$Path) { try { return , (Read-Json ([IO.File]::ReadAllText($Path))) } catch { Stop-Rollout "the file $(Split-Path $Path -Leaf) cannot be read. Nothing was changed. Do not delete it; tell the chat" } }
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
            if ($x.r.code -eq 0) { if ($Calls[$x.key] -ccontains 'text') { $got[$x.key] = $x.r.out } elseif ($x.r.out.Trim()) { $got[$x.key] = Read-Json $x.r.out } else { $got[$x.key] = $null }; $left.Remove($x.key) }          # an empty list stays one; no answer is no list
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
    foreach ($n in $Names) { $out[$n] = $got[$n]; Confirm-Whose $n $got[$n] }
    return $out
}
# The answer is whole and about exactly this resource.
function Confirm-Whose([string]$Name, $Doc) {
    $p = $script:S.plan.parts[$Name]; if ($null -eq (Get-Field $Doc 'properties.template') -or $null -eq (Get-Field $Doc 'properties.configuration')) { Stop-Rollout "the answer about $Name is not complete" }
    if ((Get-Field $Doc 'id') -isnot [string] -or $Doc.id -ine (Get-Path $p) -or (Get-Field $Doc 'name') -cne $p.name -or [string](Get-Field $Doc 'type') -ine "Microsoft.App/$($p.kind)") { Stop-Rollout "the answer about $Name is about another resource, or does not say about which" }
}
# Everything that decides what a part does: program, settings, start rule, visitors, identity, profile, network, place. Azure's own notes
# about it are not in here.
function Get-Visitors($List) {
    $out = @($List | ForEach-Object { if ($_ -isnot [System.Collections.IDictionary] -or (Get-Field $_ 'weight') -isnot [long]) { Stop-Rollout 'the list of who gets how many visitors is not readable' }; $o = [ordered]@{}; foreach ($k in $_.PSBase.Keys) { if ($null -ne $_[$k] -and -not ($k -ceq 'latestRevision' -and $_[$k] -eq $false) -and -not ($k -ceq 'label' -and $_[$k] -ceq '')) { $o[$k] = $_[$k] } }; $o } | Sort-Object { Canon $_ } -CaseSensitive)
    return , $out
}
function Get-Face($doc) {
    $c = Copy-Doc $doc.properties.configuration; if ($c -is [System.Collections.IDictionary]) { $c.Remove('revisionTransitionThreshold')
        # every entry counts, also a share of nothing: a label can hang on it. Only their order and Azure's empty fields do not
        $t = Get-Field $c 'ingress.traffic'; if ($null -ne $t) { $c.ingress.traffic = Get-Visitors $t } }
    $f = [ordered]@{ id = ([string](Get-Field $doc 'id')).ToLowerInvariant(); name = (Get-Field $doc 'name'); type = ([string](Get-Field $doc 'type')).ToLowerInvariant(); template = $doc.properties.template; configuration = $c; identity = (Get-Field $doc 'identity'); location = (Get-Field $doc 'location') }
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
# Where the open evidence of this run lies. A run on a rollout that is finished has a folder of its own (review V14, round 5): whatever it finds,
# the finished evidence stays as it is. Only with its first checkpoint does it become a part of the rollout, and its open evidence with it.
function Get-Work { return $(if ($script:S.Contains('work')) { $script:S.work } else { $script:S.dir }) }
function Join-Work {
    $w = Get-Work; if ($w -cne $script:S.dir) { foreach ($f in @(Get-ChildItem -LiteralPath $w -File | Where-Object { $_.Name -ceq 'activity-open.json' -or $_.Name -clike 'twice-*.json' })) { [IO.File]::Move($f.FullName, (Join-Path $script:S.dir $f.Name)) } }
    $script:S.work = $script:S.dir; $script:S.added = $true
}
function Add-Checkpoint([string]$Step, [string]$State, $More) {
    Join-Work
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
        if ($l -isnot [array]) { if ($n -ge 4) { Stop-Rollout "Azure gave no list of the runs of $Part" }; Wait-Step 5 'retry' "a list of the runs of $Part"; continue }          # no answer is no list; only an empty list says that there is none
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
    if ($null -eq $a -or $null -eq $b -or $b -lt $a -or $b -gt (Now).AddMinutes(5)) { Stop-Rollout "run $($Run.name) has no proven time" }
    return [ordered]@{ id = $Run.id; run = $Run.name; part = $Part; status = $Run.properties.status; start = $Run.properties.startTime; end = $Run.properties.endTime; shape = $Shape; face = $script:S.base[$Part]; plan = $script:S.planSha; report = $Report }
}
function Read-Working([string]$Part) { return , @((Read-Runs $Part).PSBase.Values | Where-Object { $Terminal -cnotcontains $_.status } | ForEach-Object { $_.name }) }
function Wait-Quiet([string]$Part) {
    $p = $script:S.plan.parts[$Part]; $ends = (Now).AddSeconds((60 + [int]$p.limit_seconds) * $script:S.pace + 8)
    while (($w = Read-Working $Part).Count) { if ((Now) -gt $ends) { Stop-Rollout "run $($w[0]) did not end" }; Wait-Step 10 'run' "$($w[0]), before its job is changed" }
}
# Old runs of a job are proven ended once. The proof is kept under everything that made it, and is good only while Azure's fresh list
# still shows exactly the same run. A run that is new, changed, unproven or gone is never skipped. Nothing after ``Since`` is ever kept.
# The second source: every run of this job that wrote anything, in a time of more than twice its longest run. Both must name the same runs.
# A list that lacks one of them, or one that we started ourselves in that time, is known not to be whole, also an empty list: after two
# minutes of patience it stops everything, however short it is. A run that was proven before has the same rule in ``Confirm-OldRuns``. ``Repair``: only for the watching of the voice job's cost, which changes
# nothing; there a run that only the log names is read by its own name and counted. What neither source names nobody can see from here.
function Get-Back($p) { return [math]::Max(3600, 4 * [int]$p.limit_seconds) }          # seconds in which every run of a job that we know of must still be in Azure's list
function Read-AllRuns([string]$Part, [switch]$Repair) {
    $p = $script:S.plan.parts[$Part]; $back = Get-Back $p
    for ($n = 0; ; $n++) {
        $rows = Read-Lasting "runs of $Part in the lasting log" "ContainerAppConsoleLogs_CL | where TimeGenerated > ago(${back}s) | where ContainerGroupName_s startswith '$($p.name)-' | summarize by g=ContainerGroupName_s" @('g')
        $live = Read-Runs $Part; $names = @{}; $at = @($live.PSBase.Values | ForEach-Object { When $_.start } | Where-Object { $null -ne $_ } | Sort-Object); $oldest = $(if ($at.Count) { $at[0] } else { $null })
        if ($live.Count -ge 100 -and ($null -eq $oldest -or ((Now) - $oldest).TotalSeconds -lt $back)) { Stop-Rollout "Azure's list of runs of $Part is cut off; it does not reach back $back s" }
        foreach ($x in $rows) {
            $g = [string]$x[0]; if ($g -cmatch "^($([regex]::Escape($p.name))-[a-z0-9]+)-[a-z0-9]+$") { $names[$Matches[1]] = 1; continue }
            $others = @(@($script:S.plan.parts.PSBase.Values | ForEach-Object { $_.name }) + @(Get-Field $script:S.plan 'other_jobs') | Where-Object { $_ -and $_ -clike "$($p.name)-*" })      # a longer name is another job, if the plan knows it
            if (-not @($others | Where-Object { $g -clike "$_-*" }).Count) { Stop-Rollout "the lasting log names something that could be a run of $($p.name), and nobody knows what it is: $(if ($g -cmatch '^[a-z0-9-]{1,90}$') { $g } else { 'not readable' })" }
        }
        $miss = @(@($names.PSBase.Keys) + @($script:S.own.PSBase.Keys | Where-Object { $_ -clike "$($p.name)-*" -and $script:S.own[$_] -is [datetime] -and ((Now) - $script:S.own[$_]).TotalSeconds -lt $back }) | Where-Object { -not $live.Contains($_) } | Sort-Object -Unique -CaseSensitive)
        if ($Repair -or -not $miss.Count) { break }
        if ($n -ge 12) { Stop-Rollout "Azure's list of runs of $Part is not whole: $($miss[0]) is missing" }; Wait-Step 10 'retry' "Azure's list of runs to show $($miss[0])"
    }
    foreach ($k in $miss) {
        $y = (Read-Azure ([ordered]@{ "run $k" = @('containerapp', 'job', 'execution', 'show', '-g', $p.group, '-n', $p.name, '--job-execution-name', $k, '--subscription', $script:S.plan.subscription) }) -MayMiss).PSBase.Values | Select-Object -First 1
        if ($null -eq $y) { Stop-Rollout "run $k wrote into the lasting log, but Azure's list does not name it and it cannot be read" }
        $s = [string](Get-Field $y 'properties.status'); if ([string](Get-Field $y 'name') -cne $k -or @('Running', 'Processing', 'Unknown') + $Terminal -cnotcontains $s) { Stop-Rollout "the answer about run $k is not readable" }
        $live[$k] = [ordered]@{ name = $k; status = $s; start = (Get-Field $y 'properties.startTime'); end = (Get-Field $y 'properties.endTime') }; Say "  $k is missing in Azure's list; it was read by its own name"
    }
    return $live
}
# The list and the run by itself name the same state and the same times.
function Test-SameRun($x, $y) { return [string](Get-Field $y 'name') -ceq $x.name -and [string](Get-Field $y 'properties.status') -ceq $x.status -and (Canon (Get-Field $y 'properties.startTime')) -ceq (Canon $x.start) -and (Canon (Get-Field $y 'properties.endTime')) -ceq (Canon $x.end) }
# The times of a run that has ended are there, can be read, and are in order. Only a failed run may lack its end; that has its own rule.
function Confirm-Times($x) {
    $a = When $x.start; $b = When $x.end; $soon = (Now).AddMinutes(5)
    if ($null -eq $a -or ($null -ne $x.end -and $null -eq $b) -or ($null -eq $b -and $x.status -cne 'Failed') -or ($null -ne $b -and ($b -lt $a -or $b -gt $soon)) -or $a -gt $soon) { Stop-Rollout "run $($x.name) says $($x.status), but its times are missing or impossible. So nothing proves that it has ended" }
}
function Confirm-OldRuns([string]$Part, [datetime]$Since) {
    $p = $script:S.plan.parts[$Part]; $file = Join-Path $script:S.proofs "$($p.name).json"; $kept = [ordered]@{}
    if (Test-Path -LiteralPath $file) { $kept = Read-Json ([IO.File]::ReadAllText($file)) }
    $live = Read-AllRuns $Part; $fresh = 0; $open = @()
    if ($kept.Count -and -not $live.Count) { Stop-Rollout "Azure's list of runs of $Part is empty, and $($kept.Count) runs of it were proven before. So it is not whole" }
    foreach ($k in @($kept.PSBase.Keys)) {
        $x = $live[$k]
        if ($null -eq $x) {                                          # Azure keeps only the last runs; a proof without its run is worth nothing
            $was = When $kept[$k].run.start; if ($null -eq $was -or ((Now) - $was).TotalSeconds -lt (Get-Back $p)) { Stop-Rollout "Azure's list of runs of $Part is not whole: $k is gone, and it is too young for that" }
            if (@($live.PSBase.Values | Where-Object { $t = When $_.start; $null -ne $t -and $t -lt $was }).Count) { Stop-Rollout "Azure's list of runs of $Part is not whole: $k is gone, and older ones are still in it" }
            $kept.Remove($k); continue
        }
        if ((Canon $x) -cne (Canon $kept[$k].run)) { Stop-Rollout "run $k changed after it was proven ended" }
    }
    foreach ($x in $live.PSBase.Values) {
        $at = When $x.start; $end = When $x.end
        if ($null -ne $at -and $at -ge $Since) { continue }
        if ($kept.Contains($x.name)) { continue }
        if ($Terminal -cnotcontains $x.status) { $open += $x; continue }; Confirm-Times $x
        $y = Read-Run $Part $x.name
        if (-not (Test-SameRun $x $y)) { Stop-Rollout "run $($x.name) is not the same in the list and by itself" }
        if ($null -eq $end) {
            # Azure gives a failed run no end time. It has ended when it is older than twice its limit and nothing of it is left.
            if ($x.status -cne 'Failed' -or ((Now) - $at).TotalSeconds -lt [math]::Max(900, 2 * [int]$p.limit_seconds)) { $open += $x; continue }
            $r = (Read-Azure ([ordered]@{ "copies of $($x.name)" = @('containerapp', 'job', 'replica', 'list', '-g', $p.group, '-n', $p.name, '--execution', $x.name, '--subscription', $script:S.plan.subscription) })).PSBase.Values | Select-Object -First 1
            if ($r -isnot [array] -or $r.Count) { $open += $x; continue }          # only an empty list says that no copy is left; no answer, or nothing in it, does not
        }
        $kept[$x.name] = [ordered]@{ run = $x; shape = (Get-Shape $y.properties.template); proven = (Stamp (Now)) }; $fresh++
    }
    Write-Whole $file (Canon $kept)
    Say "  $($p.name): $($kept.Count - $fresh) old runs known, $fresh proven now$(if ($open.Count) { ", $($open.Count) still open" })"
    return , $open
}
# Every run has ended, proven run by run, also one that began while we looked. A young run is waited for; one that is older than its limit
# and has no proven end stops everything: nothing is called checked while it is open. No overlap is accepted: a run of an old program is
# never taken for harmless because something is stopped.
function Resolve-Runs([string]$Part) {
    $p = $script:S.plan.parts[$Part]; $wait = [math]::Max(900, 2 * [int]$p.limit_seconds) + 60; $ends = (Now).AddSeconds($wait * $script:S.pace + 20)
    while ($true) {
        $open = Confirm-OldRuns $Part ([datetime]::MaxValue); if (-not $open.Count) { return }
        $x = $open[0]; $at = When $x.start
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
# The lasting log: rows of one question, as names of columns and lists. Anything else than one whole table is no answer.
function Read-Lasting([string]$What, [string]$Query, [string[]]$Columns) {
    $f = [IO.Path]::GetTempFileName()                   # a question is sent as a file; it needs no extension of the Azure CLI
    try { [IO.File]::WriteAllText($f, (Canon ([ordered]@{ query = $Query }))); $a = (Read-Azure ([ordered]@{ $What = @('rest', '--method', 'post', '--url', "$LogAddress/$($script:S.plan.log_workspace)/query", '--resource', 'https://api.loganalytics.io', '--body', "@$f") })).PSBase.Values | Select-Object -First 1 } finally { Remove-Item -LiteralPath $f -ErrorAction SilentlyContinue }
    $t = @(Get-Field $a 'tables'); if ($t.Count -ne 1 -or $null -eq $t[0] -or $null -ne (Get-Field $a 'error') -or $t[0].rows -isnot [array]) { Stop-Rollout "the lasting log gave no whole answer: $What" }
    $at = @($Columns | ForEach-Object { [array]::IndexOf(@($t[0].columns | ForEach-Object { $_.name }), $_) }); if ($at -lt 0) { Stop-Rollout "the lasting log gave no whole answer: $What" }
    $out = @($t[0].rows | ForEach-Object { $row = $_; , @($at | ForEach-Object { $row[$_] }) }); return , $out
}
function Read-Lines([string]$Run) { $r = Read-Lasting "report of $Run" "ContainerAppConsoleLogs_CL | where ContainerGroupName_s startswith '$Run-' | project t=TimeGenerated, l=Log_s | order by t asc" @('l'); return , @($r | ForEach-Object { [string]$_[0] }) }
# The one report in these lines, or, if the plan names ``lines``, each of them once, as one document. $null: not (yet) there.
# ``$script:S.partly``: some of it is there. Two different lines are no proof at all, wherever they stand.
function Select-Report([string]$Run, $Lines, $Want) {
    $found = [System.Collections.Hashtable]::new([StringComparer]::Ordinal)            # capitals count: @{} would take two reports for one
    foreach ($l in @($Lines | Where-Object { $_ -and $_.Contains($Want.marker) })) { $i = $l.IndexOf('{'); if ($i -lt 0) { Stop-Rollout "run $Run has a report that cannot be read" }; try { $d = Read-Json $l.Substring($i).Trim(); $found[(Canon $d)] = $d } catch { Stop-Rollout "run $Run has a report that cannot be read" } }
    $script:S.partly = $found.Count -gt 0; $named = Get-Field $Want 'lines'
    if ($null -eq $named) { if ($found.Count -gt 1) { Stop-Rollout "run $Run has $($found.Count) different reports" }; return ($found.PSBase.Values | Select-Object -First 1) }
    $all = [ordered]@{}
    foreach ($n in $named.PSBase.Keys) {
        $w = $named[$n]; $mine = @($found.PSBase.Values | Where-Object { $d = $_; -not @($w.PSBase.Keys | Where-Object { (Canon (Get-Field $d $_)) -cne (Canon $w[$_]) }).Count })
        if (-not $mine.Count) { return $null }; if ($mine.Count -gt 1) { Stop-Rollout "run $Run has $($mine.Count) different lines of '$n'" }; $all[$n] = $mine[0]
    }
    return $all
}
# What one finished run reported, from its own log. That one is there at once but goes with the run; the lasting log can be minutes late. Both
# are needed: what was read here is compared with the second before the stage ends (``Confirm-Reports``). A report that only the lasting log
# has does not count; ``$script:S.partly`` says then that there is something.
function Read-Report([string]$Part, [string]$Run, $Want) {
    if ($Run -cnotmatch '^[a-z0-9-]{2,80}$') { Stop-Rollout 'a run has a name that cannot be asked for' }
    $p = $script:S.plan.parts[$Part]
    $own = (Read-Azure ([ordered]@{ "log of $Run" = @('containerapp', 'job', 'logs', 'show', '-g', $p.group, '-n', $p.name, '--execution', $Run, '--container', $p.container, '--tail', '100', '--format', 'text', '--subscription', $script:S.plan.subscription) }) -MayMiss).PSBase.Values | Select-Object -First 1
    $lines = @(([string]$own) -split "`n" | Where-Object { $_.Contains($Want.marker) })
    if (-not $lines.Count) { $null = Select-Report $Run (Read-Lines $Run) $Want; return $null }
    $r = Select-Report $Run $lines $Want
    if ($null -ne $r) { $f = Join-Path (Get-Work) "twice-$Run.json"; if (-not (Test-Path -LiteralPath $f)) { Write-Whole $f (Canon ([ordered]@{ run = $Run; want = [ordered]@{ marker = $Want.marker; lines = (Get-Field $Want 'lines') }; sha = (Get-Sha (Canon $r)) })) } }
    return $r
}
# Every report that was read from a run's own log stands in the lasting log too, and says the same. The names of the files say what is open,
# so a later run of this rollout finishes what this one could not.
function Confirm-Reports([string[]]$In = @(Get-Work)) {
    $ends = (Now).AddSeconds(1500 * $script:S.pace + 20); $n = 0
    foreach ($f in @(Get-ChildItem -LiteralPath $In -Filter 'twice-*.json' | Sort-Object Name)) {
        $w = Read-Kept $f.FullName; $want = $w.want; if ($null -eq $want.lines) { $want.Remove('lines') }
        while ($null -eq ($r = Select-Report $w.run (Read-Lines $w.run) $want)) { if ((Now) -gt $ends) { Stop-Rollout "the lasting log has no report of run $($w.run)" }; Wait-Step 20 'run' "the lasting log to show $($w.run)" }
        if ((Get-Sha (Canon $r)) -cne $w.sha) { Stop-Rollout "the lasting log says something else about run $($w.run) than the run itself" }
        [IO.File]::Move($f.FullName, (Join-Path $f.DirectoryName "same-$($w.run).json")); $n++
    }
    if ($n) { Say "  $n reports are the same in the run's own log and in the lasting log" }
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
    $f = Join-Path $script:S.dir "evidence-$Name.json"; if (-not (Test-Path -LiteralPath $f)) { Write-Whole $f (Canon $Doc) }
}
# ``Need`` scheduled runs in a row that began after now, each with the part's present image and settings and a good report.
function Watch-Runs([string]$Part, $Want, [string]$OldShape) {
    $p = $script:S.plan.parts[$Part]; $shape = Get-Shape ((Read-Parts @($Part))[$Part].properties.template); $from = (Now).AddSeconds(-2); $ends = (Now).AddSeconds(60 * [int]$Want.minutes * $script:S.pace)
    $row = @(); $done = @{}; $known = @{}; $tries = @{}; $lastN = $null
    while ($row.Count -lt [int]$Want.runs) {
        if ((Now) -gt $ends) { Stop-Rollout "$($Want.runs) good runs of $($p.name) in a row were not seen in $($Want.minutes) minutes" }
        $all = Read-AllRuns $Part          # both lists; a run that only the lasting log names stops it
        foreach ($k in @($known.PSBase.Keys)) { if (-not $all.Contains($k)) { Stop-Rollout "run $k is gone from Azure's list" } }
        $late = @($all.PSBase.Values | Where-Object { $s = When $_.start; -not $script:S.own[$_.name] -and $null -ne $s -and $s -gt $from } | Sort-Object { When $_.start })   # our own checks are not its runs
        foreach ($x in $late) {
            $known[$x.name] = 1; if ($done[$x.name]) { continue }
            if ($Terminal -cnotcontains $x.status) { break }          # an unfinished run holds the later ones
            if ($x.status -cne 'Succeeded' -or $null -eq (When $x.end)) { Stop-Rollout "run $($x.name) ended as $($x.status)" }
            if ($x.name -cnotmatch "^$([regex]::Escape($p.name))-\d{8,9}$") { $done[$x.name] = 1; Say "  $($x.name) does not count: it was not started by the schedule"; continue }
            # the list and the run by itself say the same about its end, or it is looked at again; a contradiction that stays stops everything
            $y = Read-Run $Part $x.name; if (-not (Test-SameRun $x $y)) { $tries[$x.name] = 1 + [int]$tries[$x.name]; if ($tries[$x.name] -lt 12) { break }; Stop-Rollout "run $($x.name) is not the same in the list and by itself" }; Confirm-Times $x
            $ran = Get-Shape $y.properties.template
            if ($ran -ceq $OldShape -and $OldShape -cne $shape -and (When $x.start) -lt $from.AddSeconds(60)) { $done[$x.name] = 1; $row = @(); $lastN = $null; Say "  $($x.name) does not count: it began as the change arrived"; continue }
            if ($ran -cne $shape) { Stop-Rollout "run $($x.name) did not run the approved image and settings" }
            $r = Read-Report $Part $x.name $Want
            if ($null -eq $r) { $tries[$x.name] = 1 + [int]$tries[$x.name]; if ($tries[$x.name] -lt 12) { break }          # a log can be late; it is never taken for good
                if (-not $script:S.partly) { Stop-Rollout "run $($x.name) has no report" }; $done[$x.name] = 1; $row = @(); $lastN = $null; Say "  $($x.name) does not count: its report is not complete, or only one of the two logs has it"; continue }
            $keep = [ordered]@{}; $bad = Test-Report $r $Want $keep; $done[$x.name] = 1
            if ($bad) { Say "  $($x.name) does not count: $bad"; $row = @(); $lastN = $null; continue }
            if ($Want.Contains('in_order')) { $n = [long]$keep[$Want.in_order]; if ($null -ne $lastN -and $n -ne $lastN + 1) { $row = @() }; $lastN = $n }
            $row += $x.name; Save-Evidence $x.name (New-Proof $Part $y $shape $keep); Say "  $($x.name) counts ($($row.Count) of $($Want.runs))"
        }
        if ($row.Count -lt [int]$Want.runs) { Wait-Step 10 'proof' $p.name $row.Count ([int]$Want.runs) ([int]($ends - (Now)).TotalSeconds) }
    }
    # the lasting log is late: once it shows the counted runs themselves, it also shows one that came between them, and both lists are compared again
    Confirm-Reports; $all = Read-AllRuns $Part; $a = When $all[$row[0]].start; $b = When $all[$row[-1]].start
    foreach ($x in $all.PSBase.Values) { $s = When $x.start; if ($null -ne $s -and $s -ge $a -and $s -le $b -and -not $done[$x.name] -and -not $script:S.own[$x.name]) { Stop-Rollout "run $($x.name) came between the counted runs of $($p.name) and was not seen then" } }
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
        $number = [guid]::NewGuid().ToString(); $c.env = @(@(Get-Field $c 'env' | Where-Object { $_ }) + [ordered]@{ name = 'R55_ASKED_AS'; value = $number })      # so one run belongs to one question
        $body = [ordered]@{ containers = @($c) }; $shape = Get-Shape $body; $at = Now
        $note = Add-Note ([ordered]@{ asked = (Stamp $at); plan = $script:S.planSha; check = $q; part = $d.part; job = $script:S.plan.parts[$d.part].name; shape = $shape; number = $number; path = (Get-Path $script:S.plan.parts[$d.part]); does = 'microsoft.app/jobs/start/action' })
        $x = Send-Azure 'post' "$(Get-Path $script:S.plan.parts[$d.part])/start" $body "probe $q" $number; $run = [string](Get-Field $x 'name')
        if (-not $run) {
            if (Get-Field $x 'refused') { Stop-Rollout "Azure said no to the check $q ($($x.error)). What counts is its own log; the next look asks it" }
            Stop-Rollout "the check $q was asked for, but Azure gave no name for it. It only reads; the next look finds out what became of it"
        }
        Close-Note $note ([ordered]@{ run = $run }); $mine[$q] = @{ run = $run; shape = $shape; at = $at; ends = (Now).AddSeconds([int]$d.seconds * $script:S.pace + 20) }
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
        for ($n = 0; $null -eq ($r = Read-Report $d.part $run $d); $n++) { if ($n -ge 24) { Stop-Rollout "the check $q left no report$(if ($script:S.partly) { ' in its own log; only the lasting log has one, and one alone does not count' })" }; Wait-Step 10 'run' "the report of check $q" }
        if ([string](Get-Field $r 'run') -cne $run) { Stop-Rollout "the report of the check $q is not about its own run" }
        $keep = [ordered]@{}; $bad = Test-Report $r $d $keep
        if (Get-Field $script:S.plan 'look_only') { Say "  the check ${q} said: $(@(@($d.equals.PSBase.Keys) + @($d.keep) | Select-Object -Unique | ForEach-Object { $v = Get-Field $r $_; if ("$v" -cmatch '^[A-Za-z0-9_.:-]{1,64}$') { "$_ = $v" } }) -join ', ')" }
        if ($bad) { Stop-Rollout "the check ${q}: $bad" }
        Confirm-Shown $d.part $run
        if ((Get-FaceSha (Read-Parts @($d.part))[$d.part]) -cne $script:S.base[$d.part]) { Stop-Rollout "$($d.part) changed while the check $q ran" }
        $e = New-Proof $d.part $y $m.shape $keep; $e.check = $q; Save-Evidence $run $e; $all[$q] = $keep
    }
    return $all
}
# What was asked of Azure, written down before it is asked: ``ask-0001.json``. ``run-0001.json`` beside it says what became of it. All rollouts
# of this computer share these notes, so a question that is open stops the next plan too.
function Add-Note($Doc) {
    $n = 1 + @(Get-ChildItem -LiteralPath $script:S.notes -Filter 'ask-*.json').Count; $f = Join-Path $script:S.notes ('ask-{0:d4}.json' -f $n); $b = [Text.Encoding]::UTF8.GetBytes((Canon $Doc))
    $h = [IO.File]::Open($f, 'CreateNew', 'Write', 'None'); try { $h.Write($b, 0, $b.Length); $h.Flush($true) } finally { $h.Dispose() }
    $script:S.asked[$Doc.number] = @{ file = $f; ask = $Doc; closed = $null }
    $script:S.sent[$Doc.number] = [ordered]@{ path = $Doc.path; does = $Doc.does; at = (When $Doc.asked); plan = $Doc.plan; what = $(if ($Doc.Contains('check')) { "check $($Doc.check)" } else { "step $($Doc.step)" }) }
    return $f
}
# ``What``: run, done, withdrawn (never sent), refused or evidence. All but the first two say that Azure never did it.
function Close-Note([string]$Note, $What) {
    $What.at = Stamp (Now); Write-Whole ($Note -replace 'ask-(\d+\.json)$', 'run-$1') (Canon $What); $e = @($script:S.asked.PSBase.Values | Where-Object { $_.file -ceq $Note })[0]; Set-Closed $e $What
}
function Set-Closed($Entry, $What) {
    $Entry.closed = $What; if (Get-Field $What 'run') { $script:S.own[$What.run] = When $Entry.ask.asked } elseif (-not (Get-Field $What 'done')) { $script:S.never[$Entry.ask.number] = 1 }
}
# Everything that was ever asked of Azure. A check whose answer was lost is looked for by its own number, never by its time. The note is
# closed only by exactly one run with that number and a proven end, by Azure's own word that it refused exactly this question, or by what
# ADMIN found out and wrote down (``Evidence``). A list without the run, a later run and time prove nothing. A change without an outcome
# stops everything but the rollout that sent it.
function Resolve-Notes([string[]]$Evidence) {
    foreach ($f in @(Get-ChildItem -LiteralPath $script:S.notes -Filter 'ask-*.json' | Sort-Object Name)) {
        $a = Read-Json ([IO.File]::ReadAllText($f.FullName)); foreach ($k in @('number', 'path', 'does', 'asked', 'plan')) { if (-not (Get-Field $a $k)) { Stop-Rollout "the note $($f.Name) is not whole" } }; if ($script:S.asked.Contains($a.number)) { Stop-Rollout "the note $($f.Name) has the number of another one" }
        $script:S.sent[$a.number] = [ordered]@{ path = $a.path; does = $a.does; at = (When $a.asked); plan = $a.plan; what = $(if ($a.Contains('check')) { "check $($a.check)" } else { "step $($a.step)" }) }
        $e = @{ file = $f.FullName; ask = $a; closed = $null }; $script:S.asked[$a.number] = $e; $g = $f.FullName -replace 'ask-(\d+\.json)$', 'run-$1'; if (Test-Path -LiteralPath $g) { Set-Closed $e (Read-Json ([IO.File]::ReadAllText($g))) }
    }
    foreach ($x in @($script:S.asked.PSBase.Values | Where-Object { $null -eq $_.closed })) {
        $f = $x.file; $a = $x.ask; $id = Split-Path $f -Leaf
        if (-not $a.Contains('check')) {
            if ($a.plan -cne $script:S.planSha) { Stop-Rollout "nobody knows yet what became of the change $($a.step) ($id), which another rollout or script sent. That one has to settle it first" }
            $t = Get-Evidence $x $Evidence; if ($t) { if ($t.outcome -cne 'not accepted') { Stop-Rollout "the evidence about $id does not say that the change was not accepted" }; Close-Note $f ([ordered]@{ evidence = $t.sha }); Say "  ${id}: closed by ADMIN's evidence" }; continue         # the step itself looks what is there
        }
        $part = @($script:S.plan.parts.PSBase.Keys | Where-Object { (Get-Path $script:S.plan.parts[$_]) -ceq $a.path })[0]; if (-not $part) { Stop-Rollout "the check of $id ran in a job that this plan does not know; what became of it is open" }
        $ends = (Now).AddSeconds((60 + [int]$script:S.plan.parts[$part].limit_seconds) * $script:S.pace + 20)
        while ($true) {
            $mine = @()
            foreach ($q in @((Read-AllRuns $part).PSBase.Values)) { $s = When $q.start; if ($script:S.own[$q.name] -or ($null -ne $s -and $s -lt (When $a.asked).AddSeconds(-600))) { continue }
                $y = Read-Run $part $q.name; if (Test-Number $y $a.number) { $mine += , $y } }
            if ($mine.Count -gt 1) { Stop-Rollout "the check of $id ran $($mine.Count) times" }
            if ($mine.Count) {
                $y = $mine[0]; if ((Get-Shape $y.properties.template) -cne $a.shape) { Stop-Rollout "the check of $id did not run what was asked for" }
                if ($Terminal -ccontains [string]$y.properties.status -and $null -ne (When (Get-Field $y 'properties.endTime'))) { Confirm-Times ([ordered]@{ name = $y.name; status = $y.properties.status; start = $y.properties.startTime; end = $y.properties.endTime }); Close-Note $f ([ordered]@{ run = $y.name; id = $y.id; status = $y.properties.status; start = $y.properties.startTime; end = $y.properties.endTime }); Say "  check $($a.check), asked for earlier without an answer: it ran as $($y.name)"; break }
                if ((Now) -gt $ends) { Stop-Rollout "the check of $id runs as $($y.name) and has no proven end" }; Wait-Step 10 'run' "$($y.name), an earlier check"; continue
            }
            $no = Get-Refusal $a; if ($no) { Close-Note $f ([ordered]@{ refused = $no }); Say "  check $($a.check), asked for earlier without an answer: Azure's own log says that it was refused; it never ran"; break }
            $t = Get-Evidence $x $Evidence
            if ($t) {
                if ($t.outcome -ceq 'not accepted') { Close-Note $f ([ordered]@{ evidence = $t.sha }) } else {
                    $name = $t.run.Split('/')[-1]; $p = $script:S.plan.parts[$part]; $y = (Read-Azure ([ordered]@{ "run $name" = @('containerapp', 'job', 'execution', 'show', '-g', $p.group, '-n', $p.name, '--job-execution-name', $name, '--subscription', $script:S.plan.subscription) }) -MayMiss).PSBase.Values | Select-Object -First 1
                    if ($null -ne $y -and (-not (Test-Number $y $a.number) -or [string]$y.properties.status -cne $t.status -or (When $y.properties.startTime) -ne (When $t.start) -or (When $y.properties.endTime) -ne (When $t.end))) { Stop-Rollout "the evidence about $id says something else about $name than Azure" }
                    Close-Note $f ([ordered]@{ evidence = $t.sha; run = $name })
                }
                Say "  ${id}: closed by ADMIN's evidence"; break
            }
            Stop-Rollout "nobody knows what became of the check $($a.check) ($id): no run has its number, and Azure does not say that it was refused. A later run or time prove nothing. ADMIN looks in Azure and writes down what he finds (README, `"An open question`")"
        }
    }
}
function Test-Number($Run, [string]$Number) { return [bool]@(@($Run.properties.template.containers)[0].env | Where-Object { $_ -and (Get-Field $_ 'name') -ceq 'R55_ASKED_AS' -and (Get-Field $_ 'value') -ceq $Number }).Count }
# ADMIN's file about one open note, if there is one: approved by its SHA-256, whole, and not against what Azure's own log says. $null: none.
function Get-Evidence($Entry, [string[]]$Approved) {
    $id = Split-Path $Entry.file -Leaf; $e = $Entry.file -replace 'ask-(\d+\.json)$', 'evidence-$1'; if (-not (Test-Path -LiteralPath $e)) { return $null }
    $t = [IO.File]::ReadAllText($e); $sha = Get-Sha $t; if ($Approved -cnotcontains $sha) { Stop-Rollout "the evidence about $id needs ADMIN's approval of its SHA-256: -Evidence $sha" }
    $d = Read-Json $t; Confirm-Evidence $id $Entry.ask ([IO.File]::ReadAllText($Entry.file)) $d
    if ($d.outcome -ceq 'not accepted') { $m = Read-Number $Entry.ask; if ($m.Count -and -not (Test-Refusal $m $Entry.ask)) { Stop-Rollout "the evidence about $id says that Azure did not accept it, and Azure's own log says that it did, or at least that it was begun" } }
    $d.sha = $sha; return $d
}
# What ADMIN found out about one question, in a file: about exactly this note, what happened, where he saw it, and who read it after him.
function Confirm-Evidence([string]$Id, $Ask, [string]$Text, $E) {
    if ((Get-Field $E 'note') -cne (Get-Sha $Text) -or (Get-Field $E 'number') -cne $Ask.number) { Stop-Rollout "the evidence is not about $Id" }
    if (@('not accepted', 'ended') -cnotcontains (Get-Field $E 'outcome')) { Stop-Rollout "the evidence about $Id says neither `"not accepted`" nor `"ended`"" }
    $asked = When $Ask.asked; $t = Confirm-Seen $Id $E @('seen_where', 'what_it_says') $asked
    if ($E.outcome -cne 'ended') { return }
    $a = When (Get-Field $E 'start'); $b = When (Get-Field $E 'end')
    if ([string](Get-Field $E 'run') -cnotmatch "^$([regex]::Escape($Ask.path))/executions/[a-z0-9-]{2,80}$" -or $Terminal -cnotcontains (Get-Field $E 'status') -or $null -eq $a -or $null -eq $b) { Stop-Rollout "the evidence about $Id does not name the run, its state, its start and its end" }
    if ($a -lt $asked.AddSeconds(-120) -or $b -lt $a -or $b -gt $t) { Stop-Rollout "the evidence about ${Id}: these times do not fit the question" }
}
# The same for every evidence of ADMIN's: what was seen, where, after it happened, by whom, and by which second reader.
function Confirm-Seen([string]$Id, $E, [string[]]$Words, [datetime]$After) {
    foreach ($k in $Words) { $v = Get-Field $E $k; if ($v -isnot [string] -or $v.Trim().Length -lt 20) { Stop-Rollout "the evidence about $Id has no ${k}: a statement alone is not enough" } }
    $t = When (Get-Field $E 'seen_at'); if ($null -eq $t -or $t -le $After -or $t -gt (Now).AddMinutes(5)) { Stop-Rollout "the evidence about $Id was not seen after the question" }
    $by = @('seen_by', 'reviewed_by' | ForEach-Object { $v = Get-Field $E $_; $(if ($v -is [string]) { $v.Trim() } else { '' }) }); if ($by[0].Length -lt 2 -or $by[1].Length -lt 2 -or $by[0] -ieq $by[1]) { Stop-Rollout "the evidence about $Id does not name who saw it and a second reader" }
    return $t
}

# ------------------------------------------------------------------------------- Azure's own activity log (review V14, number 2)
# Every change and every start carries a number that we made before (``x-ms-correlation-request-id``). Azure writes it into its activity log,
# which nobody can edit. The log is up to 20 minutes late. It supports ADMIN's word that nobody else changes anything; it cannot replace it.
$Harmless = '^microsoft\.app/(containerapps|jobs)/(listsecrets|getauthtoken|authtoken)/action$'                         # reading a log or an app's settings asks for these; they change nothing
$OtherKinds = @('Policy', 'ResourceHealth', 'ServiceHealth', 'Recommendation', 'Security', 'Alert')             # Azure's own remarks, no changes
function Get-ActivityCalls([string]$Since, [string]$Until = '') {
    $o = [ordered]@{}; foreach ($g in @($script:S.plan.parts.PSBase.Values | ForEach-Object { $_.group } | Sort-Object -Unique)) { $o["activity log of $g"] = @('monitor', 'activity-log', 'list', '--resource-group', $g, '--start-time', $Since, '--max-events', '1000', '--subscription', $script:S.plan.subscription) + @($(if ($Until) { '--end-time', $Until })) }; return $o
}
function Read-Events($Lists) {
    $out = @()
    foreach ($k in $Lists.PSBase.Keys) {
        if ($Lists[$k] -isnot [array]) { Stop-Rollout "no whole answer: $k" }; if ($Lists[$k].Count -ge 1000) { Stop-Rollout "too long to be read whole: $k" }
        foreach ($x in $Lists[$k]) {
            $e = [ordered]@{ kind = (Get-Field $x 'category.value'); does = ([string](Get-Field $x 'operationName.value')).ToLowerInvariant(); path = [string](Get-Field $x 'resourceId'); number = [string](Get-Field $x 'correlationId'); once = [string](Get-Field $x 'operationId'); id = [string](Get-Field $x 'eventDataId'); who = [string](Get-Field $x 'caller'); at = (When (Get-Field $x 'eventTimestamp')); state = [string](Get-Field $x 'status.value'); under = [string](Get-Field $x 'subStatus.value') }
            if (-not $e.kind -or -not $e.does -or -not $e.path -or -not $e.number -or -not $e.once -or $null -eq $e.at -or -not $e.state) { Stop-Rollout "an entry is not readable: $k" }; $out += , $e
        }
    }
    return , $out
}
# From when on the log is read: the beginning of this rollout, or earlier, if something was asked within the last day and then closed as never
# taken. The log can be late, and what it says about such a question still counts.
function Get-From { $t = $script:S.since; foreach ($k in $script:S.never.PSBase.Keys) { $a = $script:S.sent[$k].at; if ($a -lt $t -and ((Now) - $a).TotalHours -lt 24) { $t = $a } }; return (Stamp $t.AddMinutes(-10)) }
# Each entry since the beginning is one that we sent: same number, same resource, same operation, and only once. Nothing that was closed as
# never taken may have been taken after all. ``Until``: the end of a rollout that is over; what others did after it does not concern it.
function Test-Events($Events, $Until = $null) {
    $seen = @{}; $none = [ordered]@{}; $foreign = @()
    foreach ($e in $Events) {
        if ($OtherKinds -ccontains $e.kind -or $e.does -cmatch $Harmless) { continue }
        $m = $script:S.sent[$e.number]
        if ($null -eq $m) { if ($e.at -lt $script:S.since -or ($null -ne $Until -and $e.at -gt $Until)) { continue }; $foreign += , $e; continue }
        if ($e.path -ine $m.path -or $e.does -cne $m.does) { Stop-Rollout "Azure's activity log shows $($e.does) on $($e.path.Split('/')[-1]) under the number of our $($m.what)" }
        if ($script:S.never[$e.number]) { if (-not $none.Contains($e.number)) { $none[$e.number] = @() }; $none[$e.number] += , $e }
        if (-not $seen[$e.number]) { $seen[$e.number] = @{ once = $e.once; good = $false } } elseif ($seen[$e.number].once -cne $e.once) { Stop-Rollout "Azure's activity log shows our $($m.what) twice" }
        if (@('Succeeded', 'Accepted') -ccontains $e.state) { $seen[$e.number].good = $true }
    }
    # only one clean refusal fits "never taken"; "Started" alone does not, because "Succeeded" can still follow
    foreach ($k in $none.PSBase.Keys) { if (-not (Test-Refusal $none[$k] $script:S.asked[$k].ask)) { Stop-Rollout "it was said that Azure never took our $($script:S.sent[$k].what), and Azure's activity log now shows that it did, or at least that it was begun" } }
    $left = @($foreign | Where-Object { -not (Test-Excused $_) }); if ($left.Count) { $e = $left[0]; Stop-Rollout "Azure's activity log shows something that no script of ours sent: $($e.does) on $($e.path.Split('/')[-1]) at $(Stamp $e.at)$(if ($left.Count -gt 1) { ", and $($left.Count - 1) more" }). Each is written down in foreign-….json (README, `"A foreign entry`")" }
    return $seen
}
# One entry that is not ours is written down by itself, whole. Only ``-Settle`` takes ADMIN's word for one, and only as evidence of the same form as for an
# open question: a file about exactly this entry, two named readers, and ADMIN's approval of its SHA-256. One file is good for one entry.
function Test-Excused($Entry) {
    $d = [ordered]@{ id = $Entry.id; operation = $Entry.does; resource = $Entry.path; who = $Entry.who; at = (Stamp $Entry.at); state = $Entry.state; kind = $Entry.kind; number = $Entry.number; once = $Entry.once }
    $t = Canon $d; $name = "foreign-$((Get-Sha $t).Substring(0, 16)).json"; $f = Join-Path (Get-Work) $name; if (-not (Test-Path -LiteralPath $f)) { Write-Whole $f $t }
    $g = Join-Path $script:S.dir "evidence-$name"; if (-not $script:S.settle -or -not (Test-Path -LiteralPath $g)) { return $false }
    $u = [IO.File]::ReadAllText($g); $sha = Get-Sha $u; if ($script:S.approved -cnotcontains $sha) { Stop-Rollout "the evidence about $name needs ADMIN's approval of its SHA-256: -Evidence $sha" }
    try { $e = Read-Json $u } catch { Stop-Rollout "the evidence about $name cannot be read; something in it is mistyped" }; foreach ($k in @('id', 'operation', 'resource', 'who', 'at')) { if (-not $d[$k] -or (Get-Field $e $k) -cne $d[$k]) { Stop-Rollout "the evidence about $name does not name exactly this entry ($k)" } }
    if ((Get-Field $e 'note') -cne (Get-Sha $t) -or (Get-Field $e 'outcome') -cne 'harmless') { Stop-Rollout "the evidence is not about $name, or does not say `"harmless`"" }
    $null = Confirm-Seen $name $e @('seen_where', 'what_it_says', 'why_harmless') $Entry.at
    if (-not $script:S.excused.Contains($name)) { $script:S.excused[$name] = [ordered]@{ entry = $d; evidence = $e; sha = $sha }; Say "  ${name}: harmless by ADMIN's evidence; every part has to be as the last checkpoint says" }
    return $true
}
# At the end: Azure's log shows each of our own changes and starts, also the last one. Until then there is no PASS. It only looks: what was
# found foreign, now or later in the same run, is found again by the next one, from the same moment, until ``Close-Activity``. What others did can
# come later into the log than what we did. So no run that changed something closes its own window: ``-Settle`` does, 20 minutes after it at the earliest.
function Wait-Activity($Until = $null) {
    $ends = (Now).AddSeconds(1800 * $script:S.pace + 20)
    while ($true) {
        $seen = Test-Events (Read-Events (Read-Azure (Get-ActivityCalls (Get-From) $(if ($Until) { Stamp $Until.AddMinutes(10) })))) $Until
        $miss = @($script:S.sent.PSBase.Keys | Where-Object { $m = $script:S.sent[$_]; $m.plan -ceq $script:S.planSha -and $m.at -ge $script:S.since -and ($null -eq $Until -or $m.at -le $Until) -and -not $script:S.never[$_] -and -not ($seen[$_] -and $seen[$_].good) })
        if (-not $miss.Count) { break }
        if ((Now) -gt $ends) { Stop-Rollout "Azure's activity log does not show our $($script:S.sent[$miss[0]].what). So it cannot say that nobody else changed anything" }; Wait-Step 30 'run' "Azure's activity log to show our $($script:S.sent[$miss[0]].what)"
    }
    Say "  Azure's activity log shows every change and start of ours, and nothing else"
}
# The receipt of the last run that became a part of this rollout, if nothing was written after it. $null: there is none.
function Get-LastEnd([string]$Last) {
    foreach ($f in @(Get-ChildItem -LiteralPath $script:S.dir -Filter 'receipt-*.json' | Sort-Object Name -Descending)) {
        $r = Read-Kept $f.FullName; if ((Get-Field $r 'check_only') -eq $true -or (Get-Field $r 'counts') -eq $false) { continue }
        return $(if ($r.plan -ceq $script:S.planSha -and $r.script -ceq $script:S.scriptSha -and $r.last_checkpoint -ceq $Last -and $null -ne (When $r.began) -and $null -ne (When $r.ended)) { $r } else { $null })
    }
    return $null
}
# Azure's activity log has had its 20 minutes since then.
function Wait-Late([datetime]$After) {
    $ready = $After.AddSeconds(1200 * $script:S.pace); while ((Now) -lt $ready) { Wait-Step 20 'run' "Azure's activity log, which can be 20 minutes late" -LeftSeconds ([int]($ready - (Now)).TotalSeconds) }
}
# The evidence of a rollout that ended well, finished afterwards (review V14, round 5). Everything was proven stopped and as planned at its end; what
# ADMIN did since, a Resume too, does not concern it. So nothing is started and nothing is compared with how it is now: only the last
# reports with the lasting log, and Azure's activity log up to that end. Only if an entry of somebody else is to be excused, every part has to be
# exactly as the last checkpoint says.
function Complete-Evidence($End, $cps) {
    $until = When $End.ended; Say "  the last run ended well at $(Stamp $until); only its evidence is finished"; Confirm-Reports; Wait-Late $until; Wait-Activity $until
    if (-not $script:S.excused.Count) { return }; $left = Get-Left $cps; $names = [string[]]@($script:S.plan.parts.PSBase.Keys); $docs = Read-Parts $names; $calls = [ordered]@{}
    foreach ($n in $names) { if ($left.revisions.Contains($n)) { $calls[$n] = Get-RevisionCall $script:S.plan.parts[$n] } }; $live = Read-Azure $calls
    foreach ($n in $names) { if ((Get-FaceSha $docs[$n]) -cne $left.base[$n] -or ($left.revisions.Contains($n) -and (Test-Revisions $left.revisions[$n] (Get-Revisions $n $live[$n])))) { Stop-Rollout "$n is not as the last run left it, so no entry of somebody else can be called harmless" } }
}
# How every part was left: as at the very start, moved on by every finished step.
function Get-Left($cps) {
    $l = [ordered]@{ base = (Copy-Doc $cps[0].doc.base); revisions = (Copy-Doc $cps[0].doc.revisions) }
    foreach ($c in @($cps | Where-Object { $_.doc.state -ceq 'done' })) { $l.base[$c.doc.part] = $c.doc.after; if ($c.doc.revisions) { $l.revisions[$c.doc.part] = $c.doc.revisions } }
    return $l
}
# Once, directly before the result of ``-Settle``, or of a look before the first checkpoint: everything was compared, and nothing is open any more.
function Close-Activity { $f = Join-Path (Get-Work) 'activity-open.json'; if (Test-Path -LiteralPath $f) { [IO.File]::Move($f, (Join-Path (Get-Work) "activity-$((Now).ToString('yyyyMMddTHHmmssfffZ')).json")) }; $script:S.watched = $true }
function Read-Number($Ask) { return , @((Read-Events (Read-Azure (Get-ActivityCalls (Stamp (When $Ask.asked).AddMinutes(-10))))) | Where-Object { $_.number -ceq $Ask.number }) }
# Azure's own word that exactly this was refused: every entry with our number names this operation on this resource, all of them are one
# single record, it failed with a refusal, and nothing says anything else. '' : Azure does not say so.
function Get-Refusal($Ask) { return (Test-Refusal (Read-Number $Ask) $Ask) }
function Test-Refusal($mine, $Ask) {
    if (-not @($mine).Count) { return '' }
    if (@($mine | Where-Object { $_.kind -cne 'Administrative' -or $_.path -ine $Ask.path -or $_.does -cne $Ask.does -or $_.once -cne $mine[0].once -or @('Started', 'Failed') -cnotcontains $_.state }).Count) { return '' }
    $no = @($mine | Where-Object { $_.state -ceq 'Failed' }); if (-not $no.Count -or @($no | Where-Object { $Refusals -cnotcontains $_.under -or $_.under -cne $no[0].under }).Count) { return '' }; return [string]$no[0].under
}
# The ledger is stopped and as it was, and so is everything else in ``gates`` (the voice services are stopped and empty). The age counts
# from before the checks were started. One read may end a step and begin the next, only while it is fresh and nothing was changed since.
function Test-Fresh { $l = $script:S.ledger; return ($null -ne $l -and $l.changes -eq $script:S.changes -and ((Now) - $l.at).TotalSeconds -le [int]$script:S.plan.ledger_fresh_seconds) }
# What has to stay as it was at the start: everything that is kept, except what the plan names in ``moves``. That moves by itself and says nothing about money or a Stop.
function Get-Lasting($v) {
    $o = [ordered]@{}; foreach ($q in $v.PSBase.Keys) { $o[$q] = [ordered]@{}; foreach ($k in $v[$q].PSBase.Keys) { if (@(Get-Field $script:S.plan.probes[$q] 'moves') -cnotcontains $k) { $o[$q][$k] = $v[$q][$k] } } }; return $o
}
# What may move goes only up, from the last value that any run of this rollout proved; its evidence files keep it. A whole number, or it is no proof.
function Confirm-Moved($v) {
    foreach ($q in $v.PSBase.Keys) { foreach ($k in @(Get-Field $script:S.plan.probes[$q] 'moves' | Where-Object { $_ })) {
            $now = $v[$q][$k]; $was = $script:S.moved["$q $k"]; if ($now -isnot [long] -or $now -lt 0) { Stop-Rollout "$k of the check $q is no whole number" }
            if ($null -ne $was -and $now -lt $was) { Stop-Rollout "$k of the check $q went back from $was to $now" }; $script:S.moved["$q $k"] = $now } }
}
function Read-Moved {
    foreach ($f in @(Get-ChildItem -LiteralPath $script:S.dir -Filter 'evidence-*.json' | Where-Object { $_.Name -cnotlike 'evidence-foreign-*' })) {          # those are ADMIN's own
        $e = Read-Kept $f.FullName; $q = [string](Get-Field $e 'check'); if (-not $q -or -not $script:S.plan.probes.Contains($q)) { continue }
        foreach ($k in @(Get-Field $script:S.plan.probes[$q] 'moves' | Where-Object { $_ })) { $n = Get-Field $e "report.$k"; if ($n -is [long] -and ($null -eq $script:S.moved["$q $k"] -or $n -gt $script:S.moved["$q $k"])) { $script:S.moved["$q $k"] = $n } }
    }
}
function Confirm-Ledger {
    if (-not (Test-Fresh)) {
        $at = Now; $v = Start-Probes (@($script:S.plan.ledger_probe) + @(Get-Field $script:S.plan 'gates' | Where-Object { $_ })); Confirm-Moved $v
        $script:S.ledger = @{ at = $at; changes = $script:S.changes; sha = (Get-Sha (Canon (Get-Lasting $v))) }; Say '  the ledger was read; it is stopped, and nothing waits'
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
    $log = Get-ActivityCalls (Get-From); foreach ($k in $log.PSBase.Keys) { $calls[$k] = $log[$k] }
    $at = Now; $got = Read-Azure $calls; $seen = [ordered]@{}; foreach ($k in $log.PSBase.Keys) { $seen[$k] = $got[$k] }; $null = Test-Events (Read-Events $seen)
    foreach ($n in $apps) { if ($n -cne $But) { $w = Test-Revisions $script:S.revs[$n] (Get-Revisions $n $got["revisions of $n"]); if ($w) { Stop-Rollout "${n}: $w" } } }
    if ($g) { foreach ($k in $g.PSBase.Keys) { foreach ($f in $g[$k].equals.PSBase.Keys) { if ((Canon (Get-Field $got[$k] $f)) -cne (Canon $g[$k].equals[$f])) { Stop-Rollout "${k}: $f is not what the plan says" } } } }
    foreach ($n in $names) { Confirm-Whose $n $got["part $n"]; if ($n -cne $But -and (Get-FaceSha $got["part $n"]) -cne $script:S.base[$n]) { Stop-Rollout "$n is not as this run left it" } }
    $script:S.rest = @{ at = $at; changes = $script:S.changes }
}
function Get-RevisionCall($p) { return @('containerapp', 'revision', 'list', '-g', $p.group, '-n', $p.name, '--subscription', $script:S.plan.subscription) }
# The active revisions, each with everything that says which one it is: its ID, its name, when Azure made it, its image and its whole template.
function Get-Revisions([string]$Part, $List) {
    $p = $script:S.plan.parts[$Part]; $out = [ordered]@{}; if ($List -isnot [array] -or -not $List.Count) { Stop-Rollout "the list of revisions of $Part is not whole" }
    foreach ($x in @($List | Sort-Object { [string](Get-Field $_ 'name') } -CaseSensitive)) {
        $n = [string](Get-Field $x 'name'); $on = Get-Field $x 'properties.active'; if ($on -isnot [bool] -or $n -cnotlike "$($p.name)--*" -or $out.Contains($n)) { Stop-Rollout "the list of revisions of $Part is not readable" }
        if ($on) { $out[$n] = Get-Identity $p $x }
    }
    return $out
}
function Get-Identity($p, $x) {
    $n = [string](Get-Field $x 'name'); $made = Get-Field $x 'properties.createdTime'; $t = Get-Field $x 'properties.template'
    if ([string](Get-Field $x 'id') -ine "$(Get-Path $p)/revisions/$n" -or $null -eq (When $made) -or @(Get-Field $t 'containers').Count -lt 1 -or -not (Get-Field @(Get-Field $t 'containers')[0] 'image')) { Stop-Rollout "the answer about revision $n does not say which revision it is" }
    return [ordered]@{ id = ([string]$x.id).ToLowerInvariant(); made = (Stamp (When $made)); image = @($t.containers)[0].image; template = (Get-Sha (Canon $t)) }
}
# "" or what is different between the revisions that should be active and those that are.
function Test-Revisions($Want, $Have) {
    if ((@($Want.PSBase.Keys | Sort-Object -CaseSensitive) -join ' ') -cne (@($Have.PSBase.Keys | Sort-Object -CaseSensitive) -join ' ')) { return 'other revisions are active' }
    foreach ($n in $Want.PSBase.Keys) { if ((Canon $Want[$n]) -cne (Canon $Have[$n])) { return "revision $n is another one under the same name" } }; return ''
}
# After a step: exactly these are active, those that were there are still the same, and the new one is known from now on.
function Update-Revisions([string]$Part, [string[]]$Names) {
    $have = Get-Revisions $Part ((Read-Azure ([ordered]@{ "revisions of $Part" = (Get-RevisionCall $script:S.plan.parts[$Part]) })).PSBase.Values | Select-Object -First 1)
    $want = [ordered]@{}; foreach ($n in @($Names | Sort-Object -CaseSensitive)) { $want[$n] = $(if ($script:S.known.Contains($n)) { $script:S.known[$n] } else { $have[$n] }) }
    $w = Test-Revisions $want $have; if ($w) { Stop-Rollout "${Part}: $w" }; $script:S.revs[$Part] = $have; foreach ($n in $have.PSBase.Keys) { $script:S.known[$n] = $have[$n] }
}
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
# ``Number``: our own, written down before; Azure keeps it in its activity log. ``refused``: Azure read the question and said no.
# ``Fresh``: the proofs are asked for their age once more, when everything else is ready. Too old: nothing is sent, and the answer says so.
function Send-Azure([string]$Method, [string]$Path, $Body, [string]$What, [string]$Number, [switch]$Fresh) {
    if ($Number -cnotmatch '^[0-9a-f-]{36}$') { Stop-Rollout 'nothing is sent without a number of its own' }
    $f = [IO.Path]::GetTempFileName()
    try { [IO.File]::WriteAllText($f, (Canon $Body)); if ($Fresh -and -not (Test-Ready)) { return [ordered]@{ withdrawn = $true } }; $r = & $Call @('rest', '--method', $Method, '--url', (Get-Url $Path), '--headers', "x-ms-correlation-request-id=$Number", '--body', "@$f") } finally { Remove-Item -LiteralPath $f -ErrorAction SilentlyContinue }
    $script:S.phase.az_calls++; $script:S.phase.az_ms += $r.ms; $script:S.phase.az_wall += $r.ms; if ($What -notlike 'probe *') { $script:S.changes++ }
    if ($r.code -ne 0) { $c = Get-Code $r.err; return [ordered]@{ failed = $true; error = $c; refused = ($Refusals -ccontains $c -and -not (Test-Passing $r.err)) } }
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
    if ($step.Contains('traffic')) {                                  # the whole new list: everybody to one revision, and every label stays where it is
        $l = @(); $to = [ordered]@{ revisionName = $step.traffic; weight = [long]100 }
        foreach ($x in @(Get-Field $f.configuration 'ingress.traffic')) { if ((Get-Field $x 'revisionName') -ceq $step.traffic) { if ($x.Contains('label')) { $to.label = $x.label } } elseif ($x.Contains('label')) { $y = Copy-Doc $x; $y.weight = [long]0; $l += , $y } }
        $f.configuration.ingress.traffic = Get-Visitors (@($l) + $to)
    }
    if ($step.Contains('revision')) { $f.template.revisionSuffix = $step.revision }
    return $f
}
# "" when a replaced revision is stopped: it is exactly the one that was there, not active, no visitors by its own word and by the app's list,
# and a list of its copies that is there and empty. Whatever is missing or of another kind is no zero and no empty list.
function Test-Stopped([string]$Part, [string]$Rev) {
    $p = $script:S.plan.parts[$Part]; $at = @('-g', $p.group, '-n', $p.name, '--revision', $Rev, '--subscription', $script:S.plan.subscription)
    $x = Read-Azure ([ordered]@{ it = (@('containerapp', 'revision', 'show') + $at); copies = (@('containerapp', 'replica', 'list') + $at); app = @('rest', '--method', 'get', '--url', (Get-Url (Get-Path $p))) })
    $on = Get-Field $x.it 'properties.active'; $share = Get-Field $x.it 'properties.trafficWeight'
    if (-not $script:S.known.Contains($Rev)) { Stop-Rollout "$Rev was not among the revisions that this run found" }; if ((Canon (Get-Identity $p $x.it)) -cne (Canon $script:S.known[$Rev])) { Stop-Rollout "$Rev is another revision under the same name" }
    if ($on -isnot [bool] -or $share -isnot [long]) { Stop-Rollout "Azure does not say whether $Rev is active and visited" }; Confirm-Whose $Part $x.app
    if ($share -or @(Get-Visitors (Get-Field $x.app 'properties.configuration.ingress.traffic') | Where-Object { (Get-Field $_ 'revisionName') -ceq $Rev -and $_.weight }).Count) { Stop-Rollout "$Rev still gets visitors" }
    if ($x.copies -isnot [array]) { Stop-Rollout "Azure gave no list of the copies of $Rev" }
    if ($on) { return 'it is still active' }; if ($x.copies.Count) { return 'a copy of it still runs' }; return ''
}
function Send-Step($step, $p, $want, [string]$number) {
    if ($step.Contains('stop_revision')) { return Send-Azure 'post' "$(Get-Path $p)/revisions/$($step.stop_revision)/deactivate" ([ordered]@{}) $step.id $number -Fresh }
    else {
        $body = [ordered]@{ properties = [ordered]@{} }
        if ($step.Contains('image') -or $step.Contains('env')) { $body.properties.template = $want.template }
        if ($step.Contains('event')) { $body.properties.configuration = [ordered]@{ eventTriggerConfig = $want.configuration.eventTriggerConfig } }
        if ($step.Contains('traffic')) { $body.properties.configuration = [ordered]@{ ingress = [ordered]@{ traffic = $want.configuration.ingress.traffic } } }
        return Send-Azure 'patch' (Get-Path $p) $body $step.id $number -Fresh
    }
}
# Replaced revisions are proven stopped, and once more after the longest request could have ended. Only then may anything that depends on
# it follow. What was proven, and when, goes into the step's checkpoint: a later plan stands on it.
function Confirm-Drained([string]$Part, [string[]]$Names, [int]$Quiet) {
    if (-not $Names.Count) { return , @() }; $ends = (Now).AddSeconds(600 * $script:S.pace + 8); $first = @{}; $out = @()
    foreach ($off in $Names) { while ($b = Test-Stopped $Part $off) { if ((Now) -gt $ends) { Stop-Rollout "${off}: $b" }; Wait-Step 5 'run' "$off to stop" }; $first[$off] = Now }
    $ends = (Now).AddSeconds($Quiet * $script:S.pace); while ((Now) -lt $ends) { Wait-Step 10 'run' "the quiet time of $($Names -join ', ')" -LeftSeconds ([int]($ends - (Now)).TotalSeconds) }
    foreach ($off in $Names) { $b = Test-Stopped $Part $off; if ($b) { Stop-Rollout "${off}: $b" }; $out += , ([ordered]@{ revision = $off; who = $script:S.known[$off]; quiet = $Quiet; first = (Stamp $first[$off]); second = (Stamp (Now)) }) }
    Say "  stopped, proven twice, $Quiet s apart: $($Names -join ', ')"; return , $out
}
# The steps that were begun and not finished: asked for, and neither withdrawn before sending nor done.
function Get-Begun($cps) { $o = [ordered]@{}; foreach ($c in $cps) { switch -CaseSensitive ($c.doc.state) { 'intent' { $o[$c.doc.step] = $c } 'not-sent' { $o.Remove($c.doc.step) } 'never' { $o.Remove($c.doc.step) } 'done' { $o.Remove($c.doc.step) } } }; return $o.PSBase.Values }
# What became of a change that was begun: ``arrived`` (Azure shows exactly the new state), ``never`` (proven by Azure's own refusal or by
# ADMIN's evidence, and Azure shows exactly the old state) or ``not-sent`` (there is no note of it, and no change is sent before its note).
# Each is written down. Anything else stops, and the question stays open: no other plan can begin before it is settled.
function Resolve-Change($step, $intent) {
    $part = $step.part; $p = $script:S.plan.parts[$part]; $off = Get-Field $step 'stop_revision'; $from = $intent.doc.from; $after = $intent.doc.after; $e = $script:S.asked[$intent.doc.number]; $keep = [ordered]@{ part = $part; number = $intent.doc.number }
    $ends = (Now).AddSeconds(600 * $script:S.pace + 8)
    while ($true) {
        $doc = (Read-Parts @($part))[$part]; $state = [string](Get-Field $doc 'properties.provisioningState'); $now = Get-FaceSha $doc; $is = $now -ceq $after -and $state -ceq 'Succeeded' -and (-not $off -or -not (Test-Stopped $part $off)); $was = $now -ceq $from -and (-not $off -or -not $is)
        if ($now -cne $after -and $now -cne $from) { Stop-Rollout "$part is neither as before nor as after step $($step.id)" }
        if ($null -eq $e -or (Get-Field $e.closed 'withdrawn')) { if (-not $was) { Stop-Rollout "step $($step.id) was never sent, and $part is not as it was" }; $null = Add-Checkpoint $step.id 'not-sent' ([ordered]@{ part = $part }); return 'not-sent' }
        if ($script:S.never[$intent.doc.number]) { if (-not $was -or $state -cne 'Succeeded') { Stop-Rollout "step $($step.id): it is said that Azure never took this change, but $part is not as it was" }; $null = Add-Checkpoint $step.id 'never' $keep; return 'never' }
        if ($is) { if ($null -eq $e.closed) { Close-Note $e.file ([ordered]@{ done = $true }) }; $all = Get-Checkpoints; if (-not @($all | Where-Object { $_.doc.step -ceq $step.id -and $_.doc.state -ceq 'arrived' }).Count) { $keep.after = $after; $null = Add-Checkpoint $step.id 'arrived' $keep }; return 'arrived' }
        if ($state -cin @('Failed', 'Canceled')) { Stop-Rollout "step $($step.id): Azure says $state" }
        if ((Now) -gt $ends) {
            $no = $(if ($was) { Get-Refusal $e.ask } else { '' }); if ($no) { Close-Note $e.file ([ordered]@{ refused = $no }); continue }
            Stop-Rollout "step $($step.id): $(if ($now -ceq $after -and -not $off) { 'not finished in time' } else { "the change did not arrive, and nobody knows whether Azure took it ($(Split-Path $e.file -Leaf)). It is never sent again, and no other plan can begin before this is settled (README: An open question)" })"
        }
        Wait-Step 5 'run' "$($p.name) takes the change"
    }
}
function Invoke-Step($step, $cps) {
    $part = $step.part; $p = $script:S.plan.parts[$part]; $mine = @($cps | Where-Object { $_.doc.step -ceq $step.id }); $off = Get-Field $step 'stop_revision'
    $intent = Get-Begun $mine | Select-Object -First 1; $done = $mine | Where-Object { $_.doc.state -ceq 'done' } | Select-Object -First 1
    if (@($mine | Where-Object { $_.doc.state -ceq 'never' }).Count) { Stop-Rollout "step $($step.id): Azure never took this change; that is proven. It is not sent again. What is left needs a new plan, made from a new look at every part" }
    if ($done) { Say "  $($step.id): already done, and $part was found as it was left"; return }       # compared with Azure at the start of this run
    $doc = (Read-Parts @($part))[$part]; $sha = Get-FaceSha $doc; $job = $p.kind -ceq 'jobs'; $back = Join-Path $script:S.dir "back-$($step.id).json"; $old = $(if ($job) { '' } else { @($script:S.revs[$part].PSBase.Keys) -join ' ' }); $stopped = @()
    if (-not $intent) {
        if ($sha -cne $script:S.base[$part]) { Stop-Rollout "$part is not as it was at the start" }
        $want = New-Face $doc $step; $after = Get-Sha (Canon $want); if ($after -ceq $sha -and -not $off) { Stop-Rollout "step $($step.id) would change nothing" }
        # before anything is changed: the checks that the step names, run with the image and the settings that it is about to bring
        $q = @(Get-Field $step 'before' | Where-Object { $_ }); if ($q.Count) { $null = Start-Probes $q $step; Say "  good before the change: $($q -join ', ')" }
        elseif ($job) { $script:S.plan.probes['starts'] = [ordered]@{ part = $part; command = @('python', '-c', $Starts); seconds = 300; settings = $false; marker = 'R55CHECK'; equals = [ordered]@{ pass = $true }; keep = @() }; $null = Start-Probes @('starts') $step; Say '  the new program can be fetched and started' }
        if ($job) { Wait-Quiet $part; Resolve-Runs $part }
        $was = Canon (Get-Face $doc)
        if (-not (Test-Path -LiteralPath $back)) { Write-Whole $back $was } elseif ([IO.File]::ReadAllText($back) -cne $was) { Stop-Rollout "another way back of $($step.id) is there already" }
        # the last look at everything; nothing slow comes after it. What is too old when the change would be sent is withdrawn and looked at again
        for ($n = 0; ; $n++) {
            if ($n -ge 6) { Stop-Rollout "no quiet moment for $($p.name) in $n tries. Nothing was changed by this step" }
            Confirm-Now; if ($job -and (Confirm-OldRuns $part ([datetime]::MaxValue)).Count) { Resolve-Runs $part; continue }          # also a run that came and went since: its end is proven too
            if ($job -and (-not $script:S.shown.Contains($part) -or ((Now) - $script:S.shown[$part]).TotalSeconds -gt 900)) { Stop-Rollout "nothing proves that Azure's list of runs of $part is up to date" }
            if (-not (Test-Ready)) { continue }
            # written down first, then the age is asked once more; what is too old by then was never sent, and both papers say so
            $number = [guid]::NewGuid().ToString(); $null = Add-Checkpoint $step.id 'intent' ([ordered]@{ part = $part; from = $sha; after = $after; ledger = $script:S.ledgerSha; back = (Get-Sha $was); old = $old; number = $number })
            $note = Add-Note ([ordered]@{ asked = (Stamp (Now)); plan = $script:S.planSha; step = $step.id; part = $part; number = $number; path = "$(Get-Path $p)$(if ($off) { "/revisions/$off" })"; does = "microsoft.app/$($p.kind.ToLowerInvariant())/$(if ($off) { 'revisions/deactivate/action' } else { 'write' })" })
            $r = Send-Step $step $p $want $number; if (-not ($r -and $r.Contains('withdrawn'))) { break }
            Close-Note $note ([ordered]@{ withdrawn = $true }); $null = Add-Checkpoint $step.id 'not-sent' ([ordered]@{ part = $part })
        }
        Say "  $($step.id): sent to $($p.name)"
        if ($r -and $r.Contains('failed')) { Say "  Azure's answer: $($r.error). Nothing is sent again; looking what became of it" }
        $intent = @(Get-Begun (Get-Checkpoints) | Where-Object { $_.doc.step -ceq $step.id })[0]
    } else { Say "  $($step.id): was begun before the stop; looking what became of it" }
    $after = $intent.doc.after; $old = [string]$intent.doc.old
    switch -CaseSensitive (Resolve-Change $step $intent) {
        'not-sent' { Say "  $($step.id): the program had stopped before it sent this change; that is certain"; Invoke-Step $step (Get-Checkpoints); return }
        'never' { Stop-Rollout "step $($step.id): the change did not arrive, and Azure never took it; that is proven. It is not sent again. Now -Settle, then a new plan for what is left, made from a new look at every part" }
    }
    $doc = (Read-Parts @($part))[$part]
    $script:S.base[$part] = $after
    if ($step.Contains('revision')) { Confirm-Revision $p $step $doc }
    $names = @($old.Split(' ') | Where-Object { $_ }); $new = "$($p.name)--$(Get-Field $step 'revision')"
    if ($off) { $also = @(Get-Field $step 'drains' | Where-Object { $_ }); $stopped = Confirm-Drained $part $(if ($also.Count) { $also } else { @($off) }) ([int]$step.quiet_seconds); $names = @($names | Where-Object { $_ -cne $off }) }
    elseif ($step.Contains('revision')) {
        if ([string](Get-Field $doc 'properties.configuration.activeRevisionsMode') -ceq 'Multiple') { $names += $new }
        else { $stopped = Confirm-Drained $part @($names | Where-Object { $_ -cne $new }) $(if ($step.Contains('quiet_seconds')) { [int]$step.quiet_seconds } else { 300 }); $names = @($new) }
    }
    if ($job) { Resolve-Runs $part } else { Update-Revisions $part $names }             # nothing of the old program is at work any more, run by run
    if ($step.Contains('watch')) { $null = Watch-Runs $part $step.watch (Get-Shape (Read-Json ([IO.File]::ReadAllText((Join-Path $script:S.dir "back-$($step.id).json")))).template) }
    $q = @(Get-Field $step 'probes' | Where-Object { $_ }); if ($q.Count) { $null = Start-Probes $q; Say "  checks good: $($q -join ', ')" }
    Confirm-Web $step; Confirm-Now
    $null = Add-Checkpoint $step.id 'done' ([ordered]@{ part = $part; after = $after; revisions = $(if ($job) { $null } else { $script:S.revs[$part] }); stopped = $stopped; ledger = $script:S.ledgerSha })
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
            $null = Get-Identity $p $r; if ([string]$r.name -cne $want -or (Get-Field $r 'properties.trafficWeight') -isnot [long]) { Stop-Rollout "the answer about revision $want is not whole" }
            if ([int](Get-Field $r 'properties.trafficWeight') -ne $(if ((Get-Field $step 'no_visitors') -eq $true) { 0 } else { 100 })) { Stop-Rollout "revision $want has $([int](Get-Field $r 'properties.trafficWeight'))% of the visitors" }
            return
        }
        if ($h -ceq 'Unhealthy' -or $s -ceq 'Failed') { Stop-Rollout "revision $want is $h $s" }
        if ((Now) -gt $ends) { Stop-Rollout "revision $want was not healthy in time" }; Wait-Step 5 'run' "revision $want starts"
    }
}
# ------------------------------------------------------------------------------- the whole rollout
function Test-Plan($p) {
    $looks = (Get-Field $p 'look_only') -eq $true; if ($looks -and @($p.stages | Where-Object { $_ }).Count) { Stop-Rollout 'a plan that only looks changes nothing' }
    foreach ($k in @('release', 'subscription', 'api_version', 'log_workspace', 'ledger_probe', 'ledger_fresh_seconds', 'name', 'built_on', 'parts', 'probes', 'stages')) { if ($looks -and $k -ceq 'stages') { continue }; if (-not $p.Contains($k) -or $null -eq $p[$k] -or "$($p[$k])" -eq '') { Stop-Rollout "the plan has no $k" } }
    $ids = @{}; $before = @(Get-Field $p 'done_before' | Where-Object { $_ })
    foreach ($n in $p.parts.PSBase.Keys) { $s = Get-Field $p.parts[$n] 'start'; if ($null -eq (Get-Field $s 'properties.template') -or $null -eq (Get-Field $s 'properties.configuration') -or ($p.parts[$n].kind -ceq 'containerApps' -and $null -eq (Get-Field $s 'revisions'))) { Stop-Rollout "the plan does not say how $n is at the start" } }
    foreach ($b in @($p.built_on)) { if ([string](Get-Field $b 'receipt') -cnotmatch '^[0-9a-f]{64}$' -or -not (Get-Field $b 'name')) { Stop-Rollout 'the plan does not name the receipts that it is built on' } }
    if ($p.probes.Contains('starts')) { Stop-Rollout "a check must not be named 'starts'" }
    foreach ($s in $p.stages) { foreach ($t in $s.steps) {
            if ($t.id -cnotmatch '^[a-z0-9-]{2,40}$' -or $ids[$t.id]) { Stop-Rollout "step '$($t.id)' has no name of its own" }
            foreach ($q in @(Get-Field $t 'needs' | Where-Object { $_ })) { if (-not $ids[$q] -and $before -cnotcontains $q) { Stop-Rollout "step $($t.id) needs $q first" } }; $ids[$t.id] = 1
            if (-not $p.parts.Contains($t.part)) { Stop-Rollout "step $($t.id) names an unknown part" }
            if ($t.Contains('image') -and $t.image -cnotmatch '^[a-z0-9.]+/[a-z0-9./_-]+@sha256:[0-9a-f]{64}$') { Stop-Rollout "step $($t.id): an image needs its full digest" }
            $does = @('image', 'env', 'event', 'traffic', 'stop_revision' | Where-Object { $t.Contains($_) }); if (-not $does.Count) { Stop-Rollout "step $($t.id) changes nothing" }
            if (($t.Contains('traffic') -or $t.Contains('stop_revision')) -and $does.Count -ne 1) { Stop-Rollout "step $($t.id) does two things" }
            if ($t.Contains('stop_revision') -and [int](Get-Field $t 'quiet_seconds') -lt 1) { Stop-Rollout "step $($t.id) needs its quiet time" }
            if ($t.Contains('quiet_seconds') -and [int]$t.quiet_seconds -lt 300 -and -not (Get-Field $t 'drained_by')) { Stop-Rollout "step $($t.id): an old program is proven stopped twice, 300 s apart" }
            foreach ($u in @(Get-Field $t 'web' | Where-Object { $_ })) { if ($u.url -cnotmatch '^https://[a-z0-9.-]+/[^?#]*$|^http://127\.0\.0\.1:\d+/[^?#]*$') { Stop-Rollout "step $($t.id): a page needs a plain https address" } }
            if ($t.Contains('env')) { foreach ($k in $t.env.PSBase.Keys) { if ($k -cmatch 'FAL_KEY$|SECRET$|TOKEN$|PASSWORD$' -or ($null -ne $t.env[$k] -and "$($t.env[$k])" -eq '') -or "$($t.env[$k])" -cmatch '@@') { Stop-Rollout "step $($t.id): setting $k does not belong into a plan" } } }
            if ($p.parts[$t.part].kind -ceq 'containerApps' -and ($t.Contains('image') -or $t.Contains('env')) -and -not $t.Contains('revision')) { Stop-Rollout "step $($t.id) needs a name for the new revision" }
            foreach ($q in @(Get-Field $t 'probes') + @(Get-Field $t 'before')) { if ($q -and -not $p.probes.Contains($q)) { Stop-Rollout "step $($t.id) names an unknown check" } } } }
    foreach ($q in $p.probes.PSBase.Values) { if (@(Get-Field $q 'moves' | Where-Object { $_ -and @($q.keep) -cnotcontains $_ }).Count) { Stop-Rollout 'a check lets something move that it does not keep' }; if (-not $p.parts.Contains($q.part) -or $p.parts[$q.part].kind -cne 'jobs') { Stop-Rollout 'a check needs a job to run in' } }
    foreach ($t in @(Get-Field $p 'twins' | Where-Object { $_ })) { if (@($t.parts).Count -ne 2 -or @($t.parts | Where-Object { -not $p.parts.Contains($_) }).Count) { Stop-Rollout 'twins are two known parts' } }
    foreach ($q in @($p.ledger_probe) + @(Get-Field $p 'gates' | Where-Object { $_ })) { if (-not $p.probes.Contains($q)) { Stop-Rollout "the plan has no check $q" } }
}
<#
Returns 0 (everything asked for is done), 2 (stopped; nothing is retried).
  -CheckOnly   every read and every check that changes nothing.
  -Continue    the owner's word: the fingerprint of the last checkpoint, as the stop printed it.
  -Stage       how many stages to do; the rest stays for a later run with -Continue.
  -NobodyElse  ADMIN's word for the time of this run: he is the only operator. Nobody, he included, presses Resume, Start or Stop, starts
               another script or deployment, or changes anything in Azure. No script can enforce that. Without it nothing is changed.
  -Settle      changes nothing and begins nothing: it finds out what became of everything that this rollout asked for, and finishes its
               evidence. Needed after a stop, before a new plan can be sealed for what is left, and after every good end, because Azure's logs are late.
               After a good end it starts no check and does not ask how everything is now, so it also works after ADMIN's Resume.
  -Evidence    the SHA-256 of what ADMIN found out about an open question, one for each file.
#>
function Invoke-Rollout {
    param([string]$PlanFile, [string]$PlanSha256, [string]$Folder, [switch]$CheckOnly, [switch]$Settle, [switch]$NobodyElse, [string[]]$Evidence = @(), [string]$Continue = '', [int]$Stage = 99, [double]$Pace = 1, [int]$BeatSeconds = 60, [string]$ScriptSha = '')
    $only = Enter-OnlyOne "rollout $(Split-Path $Folder -Leaf)"; if (-not $only) { Write-Host 'STOP: another script of this release is at work on this computer. Nothing was asked or changed'; return 2 }
    $null = New-Item -ItemType Directory -Force -Path $Folder, (Join-Path $Folder 'proofs'); $began = Now; $result = 'STOPPED'; $why = ''; $code = 2
    $script:S = @{ dir = $Folder; proofs = (Join-Path $Folder 'proofs'); log = (Join-Path $Folder 'log.txt'); phase = $null; phases = [System.Collections.Generic.List[object]]::new(); said = Now; beat = $BeatSeconds; pace = $Pace
        plan = $null; planSha = ''; scriptSha = $(if ($ScriptSha) { $ScriptSha } else { Get-Sha ([IO.File]::ReadAllText($PSCommandPath)) }); base = [ordered]@{}; changes = 0; ledger = $null; ledgerSha = ''; own = @{}; partly = $false; notes = (Join-Path (Get-Home) 'notes'); rest = $null; shown = @{}; revs = [ordered]@{}; known = [ordered]@{}; sent = [ordered]@{}; asked = [ordered]@{}; never = @{}; last_look = @(); since = $began; watched = $false; work = $Folder; added = $false; settle = [bool]$Settle; approved = $Evidence; excused = [ordered]@{}; moved = @{}; until = $null }
    try {
        $text = [IO.File]::ReadAllText($PlanFile); $script:S.planSha = Get-Sha $text
        if ($script:S.planSha -cne $PlanSha256) { Stop-Rollout 'the plan is not the approved one' }
        $script:S.plan = Read-Json $text; Test-Plan $script:S.plan
        if ((Get-Field $script:S.plan 'look_only') -and -not $CheckOnly) { Stop-Rollout 'this plan only looks: -CheckOnly' }
        if (-not $CheckOnly -and -not $NobodyElse) { Stop-Rollout "nothing is changed without ADMIN's word that nobody else changes anything meanwhile: -NobodyElse" }
        $copy = Join-Path $Folder 'plan.json'; if (-not (Test-Path -LiteralPath $copy)) { Write-Whole $copy $text } elseif ((Get-Sha ([IO.File]::ReadAllText($copy))) -cne $script:S.planSha) { Stop-Rollout 'this folder belongs to another plan' }
        $cps = Get-Checkpoints; $last = $(if ($cps.Count) { $cps[-1].sha } else { '' })
        if (-not $CheckOnly -and $last -cne $Continue) { Stop-Rollout $(if ($last) { 'this rollout was begun before; going on needs -Continue with its last checkpoint' } else { 'there is no checkpoint to continue from' }) }
        Start-Phase 'Looking at everything that is there'
        $open = @(Get-Begun $cps); $ended = $(if ($cps.Count) { Get-LastEnd $last }); $end = $(if ($null -ne $ended -and ($ended.result -ceq 'SETTLED' -or (-not $open.Count -and @('PASS', 'STAGE DONE') -ccontains $ended.result))) { $ended }); $o = Join-Path $Folder 'activity-open.json'
        $finished = $null -ne $end -and (Get-Field $end 'activity_confirmed') -eq $true -and -not @($end.last_look).Count -and -not (Test-Path -LiteralPath $o) -and -not @(Get-ChildItem -LiteralPath $Folder -Filter 'twice-*.json').Count
        if ($finished -and $Settle) { Say '  there is nothing to settle; the evidence is finished'; $script:S.work = ''; $script:S.watched = $true; $result = 'SETTLED'; $code = 0; return $code }
        if ($finished) { $script:S.work = Join-Path $Folder "look-$($began.ToString('yyyyMMddTHHmmssfffZ'))"; $null = New-Item -ItemType Directory -Path $script:S.work; $o = Join-Path $script:S.work 'activity-open.json'; Say '  this rollout is finished; what this run finds stays in a folder of its own until it changes something' }
        # once something was changed: what Azure's log did not confirm the last time is looked at again, from the same moment
        # also if the window was closed and the program died before its receipt: that a file is gone proves nothing, so it is opened again from where it began
        $shut = $(if ($cps.Count -and -not $finished) { Get-ChildItem -LiteralPath $Folder -Filter 'activity-2*.json' | Sort-Object Name | Select-Object -Last 1 })
        if ($cps.Count -and (Test-Path -LiteralPath $o)) { $script:S.since = When (Read-Kept $o).since }
        else { if ($shut) { $script:S.since = When (Read-Kept $shut.FullName).since }; Write-Whole $o (Canon ([ordered]@{ since = (Stamp $script:S.since) })) }
        Read-Moved
        $used = @($script:S.plan.parts.PSBase.Keys); $docs = Read-Parts $used; foreach ($n in $used) {
            $script:S.base[$n] = Get-FaceSha $docs[$n]; $p = $script:S.plan.parts[$n]; if (@($docs[$n].properties.template.containers).Count -ne 1) { Stop-Rollout "$n has not exactly one program" }; $p.container = $docs[$n].properties.template.containers[0].name
            if ($p.kind -ceq 'jobs') { $t = Get-Field $docs[$n] 'properties.configuration.replicaTimeout'; $x = Get-Field $docs[$n] 'properties.configuration.replicaRetryLimit'; if ($t -isnot [long] -or $x -isnot [long] -or $t -lt 1 -or $x -lt 0) { Stop-Rollout "the time limit of $n cannot be read" }; $p.limit_seconds = $t * ($x + 1) }
        }
        if ($Settle -and $null -ne $end) {
            $script:S.ledgerSha = $cps[0].doc.ledger; Resolve-Notes $Evidence; Complete-Evidence $end $cps; $script:S.until = When $end.ended; Close-Activity; $result = 'SETTLED'; $code = 0; return $code
        }
        foreach ($n in $used) { $w = [string](Get-Field $script:S.plan.parts[$n] 'image_now'); if ($w -and -not $cps.Count -and $docs[$n].properties.template.containers[0].image -cne $w) { Stop-Rollout "$n does not run the image that the plan starts from" } }
        $calls = [ordered]@{}; foreach ($n in $used) { if ($script:S.plan.parts[$n].kind -ceq 'containerApps') { $calls[$n] = Get-RevisionCall $script:S.plan.parts[$n] } }; $now = Read-Azure $calls; foreach ($n in $calls.PSBase.Keys) { $script:S.revs[$n] = Get-Revisions $n $now[$n] }
        if ($cps.Count) {
            # what was there at the very start, moved on by every finished step; the one step in between is looked at by itself
            $left = Get-Left $cps; $first = $left.base; $active = $left.revisions; $script:S.ledgerSha = $(if ($Settle) { '' } else { $cps[0].doc.ledger })          # -Settle only wants both Stops set, and nothing held or open, now; the amounts and numbers may have moved on since the stop
            foreach ($l in @($cps[0].doc.revisions.PSBase.Values) + @($cps | Where-Object { $_.doc.state -ceq 'done' -and $_.doc.revisions } | ForEach-Object { $_.doc.revisions })) { foreach ($k in $l.PSBase.Keys) { $script:S.known[$k] = $l[$k] } }
            foreach ($c in @($cps | Where-Object { $_.doc.state -ceq 'intent' })) { $f = Join-Path $script:S.dir "back-$($c.doc.step).json"; if (-not (Test-Path -LiteralPath $f) -or (Get-Sha ([IO.File]::ReadAllText($f))) -cne $c.doc.back) { Stop-Rollout "the way back of $($c.doc.step) is not the one of its checkpoint" } }
            foreach ($n in $used) { if (($first[$n] -cne $script:S.base[$n] -or ($active.Contains($n) -and (Test-Revisions $active[$n] $script:S.revs[$n]))) -and @($open | ForEach-Object { $_.doc.part }) -cnotcontains $n) { Stop-Rollout "$n is not as the last run left it" } }
            foreach ($n in $used) { $now[$n] = $script:S.base[$n]; $script:S.base[$n] = $first[$n]; if ($active.Contains($n)) { $script:S.revs[$n] = $active[$n] } }
        } else {
            # the approved state, whole. What Azure says now is never taken as the beginning by itself
            foreach ($n in $used) {
                $s = $script:S.plan.parts[$n].start; if ((Get-FaceSha $s) -cne $script:S.base[$n]) { Stop-Rollout "$n is not as it was approved: $(Get-Difference (Get-Face $s) (Get-Face $docs[$n]))" }
                if ($calls.Contains($n)) { $w = Test-Revisions $s.revisions $script:S.revs[$n]; if ($w) { Stop-Rollout "$n is not as it was approved: $w" }; foreach ($k in $s.revisions.PSBase.Keys) { $script:S.known[$k] = $s.revisions[$k] } }
            }
            # and it is where the last rollout ended (number 6): nothing was changed since by anybody
            $end = Get-Field @($script:S.plan.built_on)[-1] 'end'
            if ($null -ne $end) {
                $more = @($end.PSBase.Keys | Where-Object { -not $script:S.plan.parts.Contains($_) }); foreach ($n in $more) { $script:S.plan.parts[$n] = Copy-Doc $end[$n].who }          # only for this look
                try {
                    foreach ($n in $end.PSBase.Keys) {
                        $w = $script:S.plan.parts[$n]; if ($w.name -cne $end[$n].who.name -or $w.kind -cne $end[$n].who.kind -or $w.group -cne $end[$n].who.group) { Stop-Rollout "$n is another part than in the last rollout" }
                        if ($more -ccontains $n) { $have = Get-FaceSha (Read-Parts @($n))[$n] } else { $have = $script:S.base[$n] }; if ($end[$n].face -cne $have) { Stop-Rollout "$n is not as the last rollout left it" }
                        if ($null -ne $end[$n].revisions) { if ($more -ccontains $n) { $revs = Get-Revisions $n ((Read-Azure ([ordered]@{ "revisions of $n" = (Get-RevisionCall $w) })).PSBase.Values | Select-Object -First 1) } else { $revs = $script:S.revs[$n] }; $d = Test-Revisions $end[$n].revisions $revs; if ($d) { Stop-Rollout "$n is not as the last rollout left it: $d" } }
                    }
                } finally { foreach ($n in $more) { $script:S.plan.parts.Remove($n) } }
            }
        }
        Resolve-Notes $Evidence; foreach ($c in @($open)) { if ($script:S.plan.parts[$c.doc.part].kind -ceq 'jobs') { $script:S.base[$c.doc.part] = $now[$c.doc.part] } }    # a check may run in the part in between, as it is now
        # what an earlier run read only from a run's own log stands in the lasting log too, and says the same, before this one changes anything.
        # Only then come the new checks; they may still be open when the change is sent (review V14, round 7). What a look at the finished rollout
        # found stays in its own folder and does not spoil the receipt, but going on needs it confirmed too
        if (-not $CheckOnly -and -not $Settle) { Confirm-Reports (@($Folder) + @(Get-ChildItem -LiteralPath $Folder -Directory -Filter 'look-*' | ForEach-Object { $_.FullName })) }
        Confirm-Now ([string]($open | ForEach-Object { $_.doc.part } | Select-Object -First 1))
        foreach ($n in $used) { if ($script:S.plan.parts[$n].kind -ceq 'jobs') { Resolve-Runs $n } }
        if ($CheckOnly) { Confirm-Reports; Wait-Activity; if (-not $cps.Count -or $finished) { Close-Activity }; $result = 'CHECKED'; $code = 0; return $code }
        if ($Settle) {
            if (-not $cps.Count) { Stop-Rollout 'there is nothing to settle; this rollout never began' }; $all = [ordered]@{}; foreach ($g in $script:S.plan.stages) { foreach ($t in $g.steps) { $all[$t.id] = $t } }
            foreach ($c in $open) { Say "  $($c.doc.step): $(Resolve-Change $all[$c.doc.step] $c)" }
            $upto = @($began, (When (Get-Checkpoints)[-1].doc.at)) | Sort-Object | Select-Object -Last 1; Confirm-Reports; Wait-Late $upto; Wait-Activity
            if ($script:S.excused.Count) {
                $still = @(Get-Begun (Get-Checkpoints) | ForEach-Object { $_.doc.part })          # which revisions should be active in a part that is in between, no checkpoint says
                if (@($still | Where-Object { $script:S.plan.parts[$_].kind -ceq 'containerApps' }).Count) { Stop-Rollout "no entry of somebody else can be called harmless while a step of $($still[0]) is open" }; Confirm-Rest ([string]($still | Select-Object -First 1))
            }; $script:S.until = $upto; Close-Activity; $result = 'SETTLED'; $code = 0; return $code
        }
        if (-not $cps.Count) { $null = Add-Checkpoint 'start' 'base' ([ordered]@{ base = $script:S.base; revisions = $script:S.revs; nobody_else = $true; ledger = $script:S.ledgerSha }) }
        $n = 0
        foreach ($g in $script:S.plan.stages) {
            if (++$n -gt $Stage) { break }
            Start-Phase "Stage ${n}: $($g.name)"; if ($n -gt 1 -and $script:S.added) { Confirm-Reports; $script:S.ledger = $null; $script:S.rest = $null }          # the same between two stages of one run, and then every check is made anew
            foreach ($t in $g.steps) { Invoke-Step $t (Get-Checkpoints) }
        }
        Start-Phase 'Looking at everything once more'
        # first the waiting for both logs; then the proof that everything is stopped and idle, as new as before a change; then both logs must show
        # these last checks too. If that took longer than a proof may be old, one more is made right at the end. Its own two runs are proven one
        # by one and named in the receipt; the lasting log cannot have them yet. That is enough to end this rollout, but not to build the next plan on
        # it: the evidence stays open, also because Azure's activity log can be late, and the next plan can be sealed only after -Settle has finished it.
        Confirm-Twins; Confirm-Now; Confirm-Reports; Wait-Activity; Confirm-Now; Confirm-Reports; Wait-Activity; Confirm-Now
        if (-not (Test-Ready)) { Stop-Rollout 'the last proof is too old' }; $script:S.last_look = @(Get-ChildItem -LiteralPath (Get-Work) -Filter 'twice-*.json' | ForEach-Object { $_.Name -replace '^twice-|\.json$', '' }); $result = $(if ($Stage -lt $script:S.plan.stages.Count) { 'STAGE DONE' } else { 'PASS' }); $code = 0
    } catch [RolloutStop] { $why = $_.Exception.Message } catch { $why = "unexpected: $($_.Exception.GetType().Name) at line $($_.InvocationInfo.ScriptLineNumber)"; if ($env:ROLLOUT_DEBUG) { $why += " $($_.Exception.Message)" } }
    finally {
        Stop-Phase; $total = ((Now) - $began).TotalSeconds; $waited = 0; $azure = 0; foreach ($q in $script:S.phases) { $waited += $q.wait_seconds; $azure += $q.az_seconds }
        $last = ''; try { if ($script:S.plan) { $c = Get-Checkpoints; if ($c.Count) { $last = $c[-1].sha } } } catch { $last = 'unreadable' }
        if ($why) { Say "STOP: $why"; Say 'Nothing is sent again. The way back of each step is in its back- file.' }
        # only a run that became a part of the rollout counts for it: it wrote a checkpoint, or it ended well on its open evidence. Any other, a refused,
        # a mistyped or a stopped one, changed nothing, and sealing goes by the receipt before it (review V14, round 5)
        $counts = -not $CheckOnly -and $script:S.work -ceq $Folder -and ($script:S.added -or -not $code); if ($last -and $script:S.work -cne $Folder) { Say 'This run changed nothing; the finished evidence and the receipt before it stay as they are' }
        if ($code -and $last -and $script:S.work -ceq $Folder -and (Test-Path -LiteralPath (Join-Path $Folder 'activity-open.json'))) { Say "Do not press Resume yet, and start or change nothing in Azure. First:  -Settle -Continue $last. After a Resume this plan cannot go on; what is left then needs a new plan" }
        if ($code -and $last) { Say "To go on, once the cause is known and approved:  -Continue $last" }
        if (-not $code -and $last -and -not $script:S.watched -and $counts) { Say "The evidence is still open$(if ($script:S.last_look.Count) { " ($($script:S.last_look -join ', '))" }); Azure's logs are late. Next, best before ADMIN's Resume, and needed before the next plan can be sealed:  -Settle -Continue $last" }
        Say ("{0}. {1:n1} min, of it {2:n1} min waiting and {4:n1} min in calls to Azure; {3} calls" -f $result, ($total / 60), ($waited / 60), (($script:S.phases | ForEach-Object { $_.az_calls } | Measure-Object -Sum).Sum), ($azure / 60))
        $receipt = [ordered]@{ result = $result; name = $(if ($script:S.plan) { Get-Field $script:S.plan 'name' } else { $null }); pace = $Pace; nobody_else = [bool]$NobodyElse; activity_confirmed = $script:S.watched; evidence = $(if ($script:S.watched) { 'finished' } else { 'open' }); window = $(if ($null -ne $script:S.until) { [ordered]@{ since = (Stamp $script:S.since); until = (Stamp $script:S.until) } } else { $null }); last_look = $script:S.last_look; excused = $script:S.excused; why = $why; release = $(if ($script:S.plan) { $script:S.plan.release } else { $null }); plan = $script:S.planSha; script = $script:S.scriptSha; began = (Stamp $began); ended = (Stamp (Now)); seconds = [math]::Round($total, 1)
            waited_seconds = [math]::Round($waited, 1); az_seconds = [math]::Round($azure, 1); own_seconds = [math]::Round([math]::Max(0, $total - $waited - $azure), 1); phases = $script:S.phases.ToArray(); last_checkpoint = $last; ledger = $script:S.ledgerSha; continued = [bool]$Continue; check_only = [bool]$CheckOnly; counts = [bool]$counts }
        # the newest receipt has the last name, also if the clock of this computer was set back
        $r = "receipt-$($began.ToString('yyyyMMddTHHmmssfffZ')).json"; $newest = Get-ChildItem -LiteralPath $Folder -Filter 'receipt-*.json' | ForEach-Object { $_.Name } | Sort-Object | Select-Object -Last 1
        if ($newest -and [string]::CompareOrdinal($r, $newest) -le 0) { $r = "receipt-$([datetime]::ParseExact($newest.Substring(8, 18), 'yyyyMMddTHHmmssfff', [cultureinfo]::InvariantCulture).AddMilliseconds(1).ToString('yyyyMMddTHHmmssfffZ')).json" }
        $r = Join-Path $Folder $r; Write-Whole $r (Canon $receipt); Say "Receipt $(Split-Path $r -Leaf), SHA-256 $(Get-Sha ([IO.File]::ReadAllText($r)))"; $only.Dispose()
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
            $out[$n] = [ordered]@{ face = (Get-FaceSha $docs[$n]); id = $docs[$n].id; name = $docs[$n].name; type = $docs[$n].type; location = (Get-Field $docs[$n] 'location'); identity = (Get-Field $docs[$n] 'identity'); properties = $keep }; if ($calls.Contains($n)) { $out[$n].revisions = Get-Revisions $n $live[$n]; $out[$n].activeRevisions = @($out[$n].revisions.PSBase.Keys) }
        }
        [IO.File]::WriteAllText($OutFile, (Canon $out)); Say "$(Split-Path $OutFile -Leaf): $($names.Count) parts, SHA-256 $(Get-Sha (Canon $out))"; return 0
    } catch [RolloutStop] { Say "STOP: $($_.Exception.Message)"; return 2 } finally { Remove-Item -LiteralPath $log -ErrorAction SilentlyContinue }
}
Export-ModuleMember -Function Invoke-Rollout, Read-Start, Read-Json, Canon, Get-Sha, Enter-OnlyOne
