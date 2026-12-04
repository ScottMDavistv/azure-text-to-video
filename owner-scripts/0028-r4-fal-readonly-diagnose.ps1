# 0028 (v3) -- R4 A20.5 diagnosis: why did 0025 hold? READ-ONLY, Fal only, no Azure.
# v2: tries EACH key on each query, and lists each key's own workspace keys (GET /v1/keys: alias,
# preset, permissions, expiry -- no secrets), so a swapped paste or a wrong workspace shows directly.
#
# Run once in Windows PowerShell 5.1 on the PC:
#   powershell -ExecutionPolicy Bypass -File .\0028-r4-fal-readonly-diagnose.ps1 -Approve READONLY-FAL-DIAGNOSE
#
# What it does (v3): six GET requests to Fal's Platform API with the two READ-ONLY keys, typed at hidden
# prompts (never stored, never printed, never written to a file):
#   1. the request record with the requests key (exactly 0025's canonical request query);
#   2. the billing events with the billing key (exactly 0025's canonical billing query);
#   3. the request record with the billing key, and 4. the billing events with the requests key
#      (a swapped paste shows directly);
#   5-6. each key's workspace key list (GET /v1/keys): only alias, mode, preset and expiry are saved,
#      never the raw list.
# Every saved body and printed message is scrubbed of both keys and both halves of each key first.
# No POST, no Azure call, no settlement, no ledger. It does not repeat 0025. Pages beyond the first
# are not fetched (has_more is reported). Evidence: r4-evidence\fal-diagnose-<utc time>\.
param([string] $Approve = '')
$ErrorActionPreference = 'Stop'
if ($Approve -cne 'READONLY-FAL-DIAGNOSE') { Write-Host 'Refused: pass -Approve READONLY-FAL-DIAGNOSE'; exit 64 }
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$rid = '01a2348b-600e-7841-8444-4b142760b780'
$api = 'https://api.fal.ai/v1/models/'
$ep  = 'wan%2Fv2.6%2Ftext-to-video'
$req  = $api + 'requests/by-endpoint?endpoint_id=' + $ep + '&request_id=' + $rid
$bill = $api + 'billing-events?endpoint_id=' + $ep + '&request_id=' + $rid + '&start=2026-12-02'
$keyl = 'https://api.fal.ai/v1/keys?limit=50'
$urls = @(
  @{ name = '1-request-record-with-requests-key'; key = 'requests'; url = $req },
  @{ name = '2-billing-events-with-billing-key';  key = 'billing';  url = $bill },
  @{ name = '3-request-record-with-billing-key';  key = 'billing';  url = $req },
  @{ name = '4-billing-events-with-requests-key'; key = 'requests'; url = $bill },
  @{ name = '5-key-list-seen-by-billing-key';     key = 'billing';  url = $keyl },
  @{ name = '6-key-list-seen-by-requests-key';    key = 'requests'; url = $keyl }
)

$root = Join-Path $PSScriptRoot ('r4-evidence\fal-diagnose-' + (Get-Date).ToUniversalTime().ToString('yyyyMMdd-HHmmss'))
New-Item -ItemType Directory -Path $root | Out-Null
$summary = Join-Path $root 'summary.txt'
function Note([string] $t) { Write-Host $t; Add-Content -LiteralPath $summary -Value $t -Encoding UTF8 }

function Read-Key([string] $label) {
  $sec = Read-Host -AsSecureString $label
  $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
  try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) }
  finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
}

Write-Host 'Type each READ-ONLY Fal key at its hidden prompt (paste with a right-click; nothing shows).'
$keys = @{}
$keys['billing']  = Read-Key 'Fal BILLING read key (vr-r3-billing-read), hidden'
$keys['requests'] = Read-Key 'Fal REQUESTS read key (vr-r3-requests-read), hidden'
foreach ($k in $keys.Keys) {
  if ($keys[$k] -notmatch '^[^:\s]+:\S+$') { Note "Refused: the $k key is not one key_id:secret value. Nothing was sent."; exit 64 }
}
if ($keys['billing'] -ceq $keys['requests']) { Note 'Refused: the two keys are the same. Nothing was sent.'; exit 64 }
# Every secret-shaped string to remove from saved bodies and printed messages: both full keys and both halves.
$scrub = New-Object System.Collections.ArrayList
foreach ($k in @($keys['billing'], $keys['requests'])) { [void]$scrub.Add($k); foreach ($part in $k.Split(':', 2)) { if ($part.Length -ge 4) { [void]$scrub.Add($part) } } }
function Scrub([string] $t) { if ($t -eq $null) { return '' }; foreach ($x in $scrub) { $t = $t.Replace($x, '[redacted]') }; return $t }

Note ("0028 started " + (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ') + "; request $rid; GET only")
try {
  foreach ($u in $urls) {
    $status = ''; $body = ''
    try {
      $r = Invoke-WebRequest -Uri $u.url -Method Get -UseBasicParsing -MaximumRedirection 0 -TimeoutSec 30 `
             -Headers @{ Authorization = 'Key ' + $keys[$u.key] }
      $status = [int] $r.StatusCode; $body = $r.Content
    } catch [System.Net.WebException] {
      $resp = $_.Exception.Response
      if ($resp -ne $null) {
        $status = [int] $resp.StatusCode
        try { $sr = New-Object System.IO.StreamReader($resp.GetResponseStream()); $body = $sr.ReadToEnd(); $sr.Close() }
        catch { $body = '' }
      } else { $status = 'no response (' + $_.Exception.Status + ')' }
    } catch {
      $status = 'error: ' + $_.Exception.GetType().Name      # e.g. a redirect refused; never the message
    }
    $body = Scrub $body
    $file = Join-Path $root ($u.name + '.json')
    $save = $body
    try {
      $jj = $body | ConvertFrom-Json
      if ($jj.PSObject.Properties.Name -contains 'keys') {
        $save = (@($jj.keys) | ForEach-Object { [pscustomobject]@{ alias = $_.alias; mode = $_.mode; preset = $_.preset; expires_at = $_.expires_at } }) | ConvertTo-Json -Compress
      }
    } catch { }
    Set-Content -LiteralPath $file -Value $save -Encoding UTF8
    $count = ''
    try {
      $j = $body | ConvertFrom-Json
      foreach ($p in 'items', 'billing_events') { if ($j.PSObject.Properties.Name -contains $p) { $count = "$p=" + @($j.$p).Count + " has_more=" + $j.has_more } }
      if ($j.PSObject.Properties.Name -contains 'keys') {
        $count = 'keys in this workspace: ' + ((@($j.keys) | ForEach-Object { $_.alias + ' [' + $_.mode + ' ' + $_.preset + '; expires ' + $_.expires_at + ']' }) -join ', ')
      }
      if ($j.PSObject.Properties.Name -contains 'error') { $count = Scrub ('error type=' + $j.error.type + ' message=' + $j.error.message) }
    } catch { $count = 'body not JSON (' + $body.Length + ' chars)' }
    Note ("$($u.name): HTTP $status; $count; saved $($u.name).json")
  }
} finally {
  $keys['billing'] = $null; $keys['requests'] = $null; $keys = $null; $scrub.Clear()
  [GC]::Collect()
}
Note "0028 finished. Revoke both Fal keys now. Evidence: $root"
exit 0
