<#
R184 P11k3 - READ-ONLY diagnostic of the collector's read of the two NEW team secrets (after P11k2 run 1 = CHECK, 12-23 10:31Z).
P11k2's first collector run on team-fal-billing-read / team-fal-requests-read recorded a single row with no Fal calls, so the
watch rolled the settings back (old access kept). This finds out why, without changing anything:
  1. management-plane metadata (never values) of fal-billing-read, fal-requests-read, team-fal-billing-read and
     team-fal-requests-read: current version, enabled, created, expiry;
  2. the collector identity's role assignments that touch the vault;
  3. ONE execution of job-r184-collector with a command override, its own identity and image, and the 4 name/version
     settings pointed at the new secrets FOR THIS EXECUTION ONLY (the job itself is not changed). It reads each new secret with
     the collector's own vault code and reports only: HTTP status, version/enabled/expiry checks, value length, whether the
     value has whitespace, whether it matches the key format (and would after trimming), whether the two key IDs differ, and
     whether each key reads THIS Fal account (one GET account/billing per key, the same read the collector makes every minute).
No key value, key ID or username is printed. No ledger command, no writer or state-table call, no Fal write, no render, no spend.
Rev 2 (review of 28c1fae): exact P11k1 image, identity and settings pinned; team versions must match the P11k2 receipt;
a credential is only used when every normal validation passes; fixed error labels; DONE only with a parsed diagnostic.
Rev 3 (review of 38e91b7): identity type UserAssigned only and no duplicate settings; provider reads only with the
production helper's accepted pair; az errors and the raw diagnostic line are never printed, only typed allowlisted fields.
Rev 4 (review of 46f8bc5): both labels required, pass checked against its own evidence, fixed outer error label.
Rev 6 (review of 7507991): source provenance (exact id + enabled) required; the complete comparison set is required for DONE.
Rev 5 (run 1 12-23 16:59Z: the two new secrets carry the SAME key ID): also compares each new copy with the team version it
should have been copied from (fal-billing-read@16ab6167, fal-requests-read@d5084425) and with the other one; booleans only.
No pause (read-only). Run:  pwsh -ExecutionPolicy Bypass -File .\p11k3_read_diag.ps1
#>
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$SubId = '41fbffdc-1793-44f9-b70f-220ea8a9bc6c'; $Rt = 'rg-textvideo-r4-window'; $Rg = 'rg-video-render-prod-foundation'
$Vault = 'kv-vr-prod-41fbffdc'; $VaultId = "/subscriptions/$SubId/resourceGroups/$Rg/providers/Microsoft.KeyVault/vaults/$Vault"
$Job = 'job-r184-collector'; $ArmApi = '2024-03-01'
$JobPath = "/subscriptions/$SubId/resourceGroups/$Rt/providers/Microsoft.App/jobs/$Job"
$Stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ')
$Log = Join-Path (Get-Location) "r184-p11k3-log-$Stamp.txt"
function Say($m) { $line = "[{0:u}] {1}" -f (Get-Date).ToUniversalTime(), $m; Write-Host $line; Add-Content -LiteralPath $Log -Value $line -Encoding utf8 }
function Az-Json([string[]]$A, [switch]$AllowFail) {
    if ($A[0] -ne 'rest' -and $A -notcontains '--subscription') { $A = @($A + @('--subscription', $SubId)) }
    $errFile = [System.IO.Path]::GetTempFileName()
    try { $out = & az @A --output json --only-show-errors 2>$errFile; $code = $LASTEXITCODE
          $err = Get-Content -Raw -Path $errFile -ErrorAction SilentlyContinue }
    finally { Remove-Item $errFile -ErrorAction SilentlyContinue }
    if ($code -ne 0) { if ($AllowFail) { return [pscustomobject]@{ failed = $true; error = "$err" } }
                       throw "az $($A[0..([Math]::Min(3,$A.Count-1))] -join ' ') failed (error text not printed)" }
    $t = ($out | Out-String).Trim(); if (-not $t) { return $null }; return ($t | ConvertFrom-Json)
}
function Failed($r) { return ($null -ne $r -and $r.PSObject.Properties.Name -contains 'failed') }
function EnvMap($list) { $m = [ordered]@{}; foreach ($e in @($list | Where-Object { $_ })) { $m[$e.name] = $e }; return $m }
function EnvVal($map, $n) { if ($map.Contains($n) -and $map[$n].PSObject.Properties['value']) { return [string]$map[$n].value }; return $null }
function Iso($u) { if ($null -eq $u) { return 'none' }; return [DateTimeOffset]::FromUnixTimeSeconds([long]$u).UtcDateTime.ToString('yyyy-MM-dd HH:mm') + 'Z' }
function Meta($name) {
    $m = Az-Json @('rest', '--method', 'get', '--url', "https://management.azure.com$VaultId/secrets/${name}?api-version=2023-07-01", '--query',
        '{uri:properties.secretUriWithVersion,enabled:properties.attributes.enabled,created:properties.attributes.created,expires:properties.attributes.exp}') -AllowFail
    if ((Failed $m) -or $null -eq $m) { return $null }
    return $m
}

$prog = @'
import hashlib, json, os, re, sys, time
from datetime import datetime, timezone
out = {"job": "collector-read-diag"}
try:
    import studio_vault_credentials as v
    import ledger_evidence_source as les
    from azure.core.exceptions import HttpResponseError
    url, client_id, refs = v._config(os.environ, "collector")
    out["refs"] = [[n, ver[:8]] for n, ver in refs]
    keys, rows = {}, []
    with v._managed_client(url, client_id) as client:
        for (name, version), label in zip(refs, ("billing", "requests")):
            r = {"label": label, "secret": name, "version": version[:8]}
            try:
                s = client.get_secret(name, version, logging_enable=False)
                p, now = s.properties, datetime.now(timezone.utc)
                r["idMatches"] = s.id == f"{url}/secrets/{name}/{version}"
                r["enabled"] = p.enabled is True
                r["expires"] = p.expires_on.isoformat() if p.expires_on else None
                r["expiryOk"] = bool(p.expires_on and p.expires_on.utcoffset() is not None and p.expires_on > now)
                r["notBeforeOk"] = p.not_before is None or p.not_before <= now
                val = s.value
                r["length"] = len(val) if type(val) is str else None
                r["hasWhitespace"] = bool(type(val) is str and re.search(r"\s", val))
                r["formatOk"] = bool(type(val) is str and re.fullmatch(r"[!-9;-~]+:[!-9;-~]+", val))
                r["formatOkIfTrimmed"] = bool(type(val) is str and re.fullmatch(r"[!-9;-~]+:[!-9;-~]+", val.strip()))
                r["lengthOk"] = bool(type(val) is str and 1 <= len(val) <= 512)
                r["keyId"] = val.partition(":")[0] if r["formatOk"] else None       # kept in memory only, removed below
                r["digest"] = hashlib.sha256(val.encode()).digest() if type(val) is str else None    # in memory only
                val = None
            except HttpResponseError as exc:
                r["httpStatus"] = exc.status_code
            except Exception as exc:
                r["error"] = type(exc).__name__
            rows.append(r)
        # rev 5: compare each NEW copy with the TEAM version it should have been copied from (P11k2 steps A and B):
        # fal-billing-read@16ab6167... and fal-requests-read@d5084425... (team keys; the collector reads them today).
        # Only booleans leave this process; values, key IDs and digests are discarded.
        src = {}
        for label, name, version in (("billing", "fal-billing-read", "16ab6167a64645f28a0c0d98bb09bcd7"),
                                     ("requests", "fal-requests-read", "d5084425260a4511abcbbef84f679d6f")):
            try:
                so = client.get_secret(name, version, logging_enable=False)
                sv = so.value
                # review H1 (rev 6): provenance - the returned object must be exactly that approved team version
                if so.id == f"{url}/secrets/{name}/{version}" and so.properties.enabled is True and type(sv) is str:
                    src[label] = (hashlib.sha256(sv.encode()).digest(), sv.partition(":")[0], len(sv))
                else:
                    src[label] = None
                so = sv = None
            except Exception:
                src[label] = None
        cc = {}
        rowby = {r["label"]: r for r in rows}
        for copy in ("billing", "requests"):
            for source in ("billing", "requests"):
                if src.get(source) and rowby.get(copy) and rowby[copy].get("digest"):
                    cc[copy + "CopyEquals" + source.capitalize() + "Source"] = rowby[copy]["digest"] == src[source][0]
                    cc[copy + "CopyKeyIdIs" + source.capitalize() + "Source"] = rowby[copy].get("keyId") == src[source][1]
        for source in ("billing", "requests"):
            if src.get(source):
                cc[source + "SourceLength" + str(src[source][2])] = True
        cc["sourcesReadable"] = bool(src.get("billing") and src.get("requests"))
        out["copyChecks"] = cc
        src = None
    for r in rows:
        r.pop("digest", None)
    ids = [r.pop("keyId", None) for r in rows]
    out["keyIdsDiffer"] = bool(len(ids) == 2 and all(ids) and ids[0] != ids[1])
    ids = None
    out["secrets"] = rows
    # review H2 (rev 3): the provider reads use ONLY the production helper's result, i.e. exactly what the collector accepts
    try:
        pair = v.read_collector_keys(env=os.environ, client_factory=v._managed_client)
        keys = {"billing": pair[0], "requests": pair[1]}
        pair = None
        out["productionRead"] = "ok"
    except Exception:
        out["productionRead"] = "failed"
    if len(keys) == 2:
        rd = les.FalReader(les.requests_send(), lambda: (keys["billing"], keys["requests"]))
        rd.begin(None)
        try:
            for label in ("billing", "requests"):
                try:
                    doc = rd.get("account/billing", [], key=label)
                    u = doc.get("username") if isinstance(doc, dict) else None
                    out[label + "AccountMatches"] = bool(type(u) is str and u and les.account_fingerprint(u) == os.environ["LEDGER_ACCOUNT_FP"])
                except les.ReadFailed:
                    out[label + "AccountRead"] = "failed"
        finally:
            rd.end()
    keys = None
    out["pass"] = bool(out.get("productionRead") == "ok" and out.get("billingAccountMatches") and out.get("requestsAccountMatches"))
except Exception as exc:
    out["pass"], out["error"] = False, type(exc).__name__         # review H3: exception class only, never its text
print("R184P11K3DIAG " + json.dumps(out, sort_keys=True))
sys.exit(0)

'@

try {
Say "== P11k3 read-only collector read diagnostic. Log: $Log =="
if ((az account show --subscription $SubId --query id -o tsv) -ne $SubId) { throw 'cannot read the Video Render subscription' }
# review H1: the exact approved workload and versions, from the SHA-checked P11k1 PASS and P11k2 receipts
function Receipt($pattern, $step) {
    foreach ($rf in @(Get-ChildItem -LiteralPath (Get-Location) -Filter $pattern | Sort-Object Name -Descending)) {
        $sf = "$($rf.FullName).sha256"
        if (-not (Test-Path -LiteralPath $sf)) { continue }
        if ((Get-FileHash -LiteralPath $rf.FullName -Algorithm SHA256).Hash.ToLower() -ne ((Get-Content -LiteralPath $sf -Raw).Trim() -split '\s+')[0]) { continue }
        $rj = Get-Content -LiteralPath $rf.FullName -Raw | ConvertFrom-Json
        if ($rj.step -ceq $step) { return $rj }
    }
    return $null
}
$k1 = Receipt 'r184-p11k1-receipt-*.json' 'p11k1-collector-image'
if (-not $k1 -or $k1.result -cne 'PASS' -or [string]$k1.newImage -notmatch '^acrv437adb5497afca\.azurecr\.io/v43/1e5950bf27ef/worker@sha256:[0-9a-f]{64}$') { throw 'no SHA-checked PASS P11k1 receipt' }
$k2 = Receipt 'r184-p11k2-receipt-*.json' 'p11k2-team-read-keys'
if (-not $k2 -or -not $k2.PSObject.Properties['teamSecrets'] -or -not $k2.teamSecrets) { throw 'no SHA-checked P11k2 receipt with the team secret versions' }
$k2Team = [ordered]@{ 'team-fal-billing-read' = [string]$k2.teamSecrets.'team-fal-billing-read'; 'team-fal-requests-read' = [string]$k2.teamSecrets.'team-fal-requests-read' }
foreach ($v in $k2Team.Values) { if ($v -notmatch '^[0-9a-f]{32}$') { throw 'the P11k2 receipt has no valid team versions' } }
$CollectorClient = '23e30569-63c4-43d0-8bd7-c5541cace6f1'
$CollectorIdentity = "/subscriptions/$SubId/resourcegroups/$Rt/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-vr-prod-ledger-collector"
$Pins = [ordered]@{ AZURE_CLIENT_ID = $CollectorClient; STUDIO_FAL_COLLECTOR_CLIENT_ID = $CollectorClient; STUDIO_FAL_VAULT_NAME = $Vault
    LEDGER_ACCOUNT_FP = 'fal-e4485d481c5bbf538b79d0fa'; LEDGER_INVENTORY_DIGEST = 'ad570deb0db39180ca647172766cb52106989b48b8e1373e32c4e07ed676e408'
    STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION = '16ab6167a64645f28a0c0d98bb09bcd7'; STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_VERSION = 'd5084425260a4511abcbbef84f679d6f'
    LEDGER_WRITER_URL = 'https://ca-vr-prod-ledger-writer.internal.livelystone-efc4330f.eastus.azurecontainerapps.io'
    LEDGER_WRITER_AUDIENCE = 'api://b84822b9-6591-453f-ab57-3732c37f0af0'; LEDGER_ENVIRONMENT = 'prod' }
$new = [ordered]@{}
foreach ($n in @('fal-billing-read', 'fal-requests-read', 'team-fal-billing-read', 'team-fal-requests-read')) {
    $m = Meta $n
    if (-not $m) { Say "secret ${n}: NOT FOUND or unreadable"; continue }
    $ver = ([string]$m.uri -split '/')[-1]
    Say "secret ${n}: current $ver enabled=$($m.enabled) created $(Iso $m.created) expires $(Iso $m.expires)"
    if ($n.StartsWith('team-')) { $new[$n] = $ver }
}
if ($new.Count -ne 2) { throw 'the two team secrets are not both readable' }
foreach ($n in $k2Team.Keys) { if ($new[$n] -cne $k2Team[$n]) { throw "$n current version is not the one P11k2 recorded" } }
$j = Az-Json @('rest', '--method', 'get', '--url', "https://management.azure.com$JobPath`?api-version=$ArmApi")
$c = $j.properties.template.containers[0]
$ids = @($j.identity.userAssignedIdentities.PSObject.Properties.Name)
if ([string]$j.identity.type -cne 'UserAssigned') { throw 'the collector identity type is not UserAssigned only' }      # review H1 rev 3
$envNames = @($c.env | Where-Object { $_ } | ForEach-Object { [string]$_.name })
if (@($envNames | Sort-Object -Unique).Count -ne $envNames.Count) { throw 'the collector has duplicate settings' }
if ($ids.Count -ne 1 -or $ids[0].ToLowerInvariant() -ne $CollectorIdentity.ToLowerInvariant() -or [string]$j.identity.userAssignedIdentities.($ids[0]).clientId -ne $CollectorClient) { throw 'the collector identity is not the approved one' }
if (@($j.properties.template.containers).Count -ne 1 -or $c.image -cne [string]$k1.newImage) { throw 'the collector is not on the P11k1 image' }
$em = EnvMap $c.env
foreach ($n in $Pins.Keys) { if ((EnvVal $em $n) -cne $Pins[$n]) { throw "collector setting $n is not the approved value" } }
if ($em.Contains('STUDIO_FAL_COLLECTOR_BILLING_SECRET_NAME') -or $em.Contains('STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_NAME') -or $em.Contains('STUDIO_FAL_RENDER_SECRET_VERSION') -or $em.Contains('STUDIO_FAL_RENDER_SECRET_NAME')) { throw 'the collector has unexpected name or render settings' }
$principal = [string]$j.identity.userAssignedIdentities.($ids[0]).principalId
Say "$Job image $($c.image.Split('@')[1].Substring(7,12))... trigger=$($j.properties.configuration.triggerType); billing version setting=$(EnvVal (EnvMap $c.env) 'STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION'); name settings present=$(@($c.env | Where-Object { $_ -and $_.name -like 'STUDIO_FAL_COLLECTOR_*_SECRET_NAME' }).Count)"
$ra = Az-Json @('role', 'assignment', 'list', '--assignee', $principal, '--all', '--include-inherited', '--query', '[].{role:roleDefinitionName,scope:scope,created:createdOn}')
foreach ($x in @($ra | Where-Object { $_ })) { Say "collector role $($x.role) @ $(([string]$x.scope) -replace '^.*/vaults/', 'vault ') (created $($x.created))" }

# one execution: the job's own env with the 4 settings pointed at the new secrets (this execution only)
$override = [ordered]@{ STUDIO_FAL_COLLECTOR_BILLING_SECRET_NAME = 'team-fal-billing-read'; STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_NAME = 'team-fal-requests-read'
                        STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION = $new['team-fal-billing-read']; STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_VERSION = $new['team-fal-requests-read'] }
$envList = @($c.env | Where-Object { $_ -and $_.name -notin $override.Keys } | ForEach-Object { $e = [ordered]@{ name = $_.name }
             foreach ($p in @('value', 'secretRef')) { if ($_.PSObject.Properties[$p]) { $e[$p] = $_.PSObject.Properties[$p].Value } }; $e })
foreach ($k in $override.Keys) { $envList += [ordered]@{ name = $k; value = $override[$k] } }
$body = @{ containers = @([ordered]@{ name = $c.name; image = $c.image; command = @('python', '-c', $prog)
                                      resources = [ordered]@{ cpu = 0.5; memory = '1Gi' }; env = $envList }) }
$bf = [System.IO.Path]::GetTempFileName()
try { $body | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $bf -Encoding utf8NoBOM
      $ex = Az-Json @('rest', '--method', 'post', '--url', "https://management.azure.com$JobPath/start?api-version=$ArmApi", '--body', "@$bf") }
finally { Remove-Item $bf -ErrorAction SilentlyContinue }
$exName = [string]$ex.name; $status = $null
Say "diagnostic execution $exName started"
for ($i = 1; $i -le 30; $i++) {
    Start-Sleep -Seconds 10
    $sx = Az-Json @('containerapp', 'job', 'execution', 'show', '-g', $Rt, '-n', $Job, '--job-execution-name', $exName, '--query', 'properties.status') -AllowFail
    if (-not (Failed $sx)) { $status = [string]$sx; if ($status -in @('Succeeded', 'Failed', 'Stopped', 'Degraded')) { break } }
}
$line = $null
for ($i = 1; $i -le 6 -and -not $line; $i++) {
    $lt = (& az containerapp job logs show -g $Rt -n $Job --subscription $SubId --execution $exName --container $c.name --tail 40 --format text --only-show-errors 2>$null | Out-String)
    $line = @($lt -split "`n" | Where-Object { $_ -match 'R184P11K3DIAG' }) | Select-Object -Last 1
    if (-not $line) { Start-Sleep -Seconds 10 }
}
Say "execution $exName status=$status"
$pd = $null; if ($line) { try { $pd = ($line.Trim() -replace '^.*?R184P11K3DIAG\s+', '') | ConvertFrom-Json } catch { $pd = $null } }
# review H3 (rev 3): the raw line is never logged. Only allowlisted fields of the expected types are printed; DONE needs the
# complete typed report.
function B($o, $n) { if ($o -and $o.PSObject.Properties[$n] -and $o.$n -is [bool]) { return [string]$o.$n }; return $null }
$report = @(); $complete = $false
if ($pd -and $pd.PSObject.Properties['job'] -and $pd.job -ceq 'collector-read-diag' -and (B $pd 'pass') -and $pd.PSObject.Properties['secrets'] -and @($pd.secrets).Count -eq 2) {
    $complete = $true
    foreach ($r in @($pd.secrets)) {
        $label = $(if ($r.PSObject.Properties['label'] -and $r.label -in @('billing', 'requests')) { $r.label } else { $complete = $false; '?' })
        $parts = @()
        if ($r.PSObject.Properties['httpStatus']) { if ($r.httpStatus -is [long] -or $r.httpStatus -is [int]) { $parts += "httpStatus=$($r.httpStatus)" } else { $complete = $false } }
        elseif ($r.PSObject.Properties['error']) { if ([string]$r.error -match '^[A-Za-z_][A-Za-z0-9_]{0,60}$') { $parts += "error=$($r.error)" } else { $complete = $false } }
        else {
            foreach ($n in @('idMatches', 'enabled', 'expiryOk', 'notBeforeOk', 'lengthOk', 'hasWhitespace', 'formatOk', 'formatOkIfTrimmed')) {
                $bv = B $r $n; if ($null -eq $bv) { $complete = $false } else { $parts += "$n=$bv" } }
            if ($r.PSObject.Properties['length'] -and ($r.length -is [long] -or $r.length -is [int])) { $parts += "length=$($r.length)" } else { $complete = $false }
            if ($r.PSObject.Properties['expires'] -and $null -eq $r.expires) { $parts += 'expires=none' }
            elseif ($r.PSObject.Properties['expires'] -and $r.expires -is [datetime]) { $parts += "expires=$($r.expires.ToUniversalTime().ToString('yyyy-MM-dd'))" }   # ConvertFrom-Json makes ISO text a DateTime
            else { $complete = $false }
        }
        $report += "$label : $($parts -join ' ')"
    }
    if ($pd.PSObject.Properties['copyChecks'] -and $pd.copyChecks) {          # rev 5: booleans only, allowlisted names
        foreach ($cp in $pd.copyChecks.PSObject.Properties) {
            if ($cp.Name -match '^(billing|requests)(CopyEquals|CopyKeyIdIs)(Billing|Requests)Source$|^(billing|requests)SourceLength\d{1,3}$|^sourcesReadable$' -and $cp.Value -is [bool]) { $report += "$($cp.Name)=$($cp.Value)" }
            else { $complete = $false }
        }
        # review H2 (rev 6): the COMPLETE comparison set must be present - sources verified readable, both source lengths,
        # and all 8 copy/source comparisons; otherwise the evidence is inconclusive (CHECK)
        $names = @($pd.copyChecks.PSObject.Properties.Name)
        if ((B $pd.copyChecks 'sourcesReadable') -cne 'True') { $complete = $false }
        foreach ($cpy in @('billing', 'requests')) { foreach ($kind in @('CopyEquals', 'CopyKeyIdIs')) { foreach ($srcn in @('Billing', 'Requests')) {
            if ($null -eq (B $pd.copyChecks "$cpy$kind${srcn}Source")) { $complete = $false } } } }
        foreach ($srcn in @('billing', 'requests')) { if (@($names | Where-Object { $_ -match "^${srcn}SourceLength\d{1,3}$" }).Count -ne 1) { $complete = $false } }
    } else { $complete = $false }
    foreach ($n in @('keyIdsDiffer')) { $bv = B $pd $n; if ($null -eq $bv) { $complete = $false } else { $report += "$n=$bv" } }
    if ($pd.PSObject.Properties['productionRead'] -and $pd.productionRead -in @('ok', 'failed')) { $report += "productionRead=$($pd.productionRead)" } else { $complete = $false }
    foreach ($n in @('billingAccountMatches', 'requestsAccountMatches')) { $bv = B $pd $n; if ($null -ne $bv) { $report += "$n=$bv" } }
    foreach ($n in @('billingAccountRead', 'requestsAccountRead')) { if ($pd.PSObject.Properties[$n]) { if ($pd.$n -ceq 'failed') { $report += "$n=failed" } else { $complete = $false } } }
    if ($pd.PSObject.Properties['error']) { if ([string]$pd.error -match '^[A-Za-z_][A-Za-z0-9_]{0,60}$') { $report += "error=$($pd.error)" } else { $complete = $false } }
    $report += "pass=$(B $pd 'pass')"
    # review H3 (rev 4): one billing and one requests row; the result must be consistent with its own evidence
    $labels = @(@($pd.secrets) | ForEach-Object { if ($_.PSObject.Properties['label']) { [string]$_.label } })
    if (($labels | Sort-Object) -join ',' -cne 'billing,requests') { $complete = $false }
    $prOk = ($pd.PSObject.Properties['productionRead'] -and $pd.productionRead -ceq 'ok')
    foreach ($n in @('billing', 'requests')) {
        $hasMatch = ($null -ne (B $pd "${n}AccountMatches")); $hasFail = [bool]($pd.PSObject.Properties["${n}AccountRead"])
        if ($prOk -and ($hasMatch -eq $hasFail)) { $complete = $false }                 # exactly one account outcome per key
        if (-not $prOk -and ($hasMatch -or $hasFail)) { $complete = $false }            # no provider read without the production pair
    }
    $pass = ((B $pd 'pass') -ceq 'True')
    $derived = ($prOk -and (B $pd 'billingAccountMatches') -ceq 'True' -and (B $pd 'requestsAccountMatches') -ceq 'True')
    if ($pass -ne $derived) { $complete = $false }
}
foreach ($x in $report) { Say "    $x" }
if (-not $line) { Say '    (no diagnostic line found in the log)' }
if ($status -ne 'Succeeded' -or -not $complete) { Say "RESULT: CHECK - the diagnostic did not complete with a full report (nothing changed). Tell Claude 'done'."; exit 1 }
Say "RESULT: DONE (read-only, nothing changed; diagnostic pass=$(B $pd 'pass')). Tell Claude 'done'."
} catch {
    # review H3 (rev 4): only this script's own fixed messages (plain 'throw' strings) are printed; anything else by class name
    $ex = $_.Exception
    $msg = $(if ($ex -is [System.Management.Automation.RuntimeException] -and $ex.GetType().Name -eq 'RuntimeException' -and $ex.Message -match '^[A-Za-z0-9 ,.()''/_-]{1,160}$') { $ex.Message } else { "unexpected error ($($ex.GetType().Name))" })
    Say "ERROR: $msg"; Say "RESULT: STOPPED (nothing changed). Tell Claude 'done'."; exit 2 }
