<#
R208: shows the sign-in check page on this computer only, at http://localhost:5173 (the address that Microsoft already
knows for Studio on this PC). It serves one file, index.html next to this script, after checking its SHA-256.
It changes nothing. Stop it with Ctrl+C; it stops by itself after 20 minutes.
  pwsh -File .\open_sign_in_check.ps1 -Sha256 <the approved hash>
#>
param([Parameter(Mandatory)][ValidatePattern('^[0-9a-f]{64}$')][string]$Sha256)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$bytes = [System.IO.File]::ReadAllBytes((Join-Path $PSScriptRoot 'index.html'))
$hash = [System.BitConverter]::ToString([System.Security.Cryptography.SHA256]::Create().ComputeHash($bytes)).Replace('-', '').ToLowerInvariant()
if ($hash -cne $Sha256) { throw 'index.html is not the approved file' }
$server = [System.Net.HttpListener]::new()
$server.Prefixes.Add('http://localhost:5173/')
$server.Start()
try {
    Write-Host 'Open. The page opens in your browser. Ctrl+C here when you are finished.'
    Start-Process 'http://localhost:5173/'
    $end = [DateTime]::UtcNow.AddMinutes(20)
    while ([DateTime]::UtcNow -lt $end) {
        $next = $server.GetContextAsync()
        while (-not $next.Wait(500)) { if ([DateTime]::UtcNow -ge $end) { return } }
        $r = $next.Result.Response
        if ($next.Result.Request.Url.AbsolutePath -ceq '/' -and $next.Result.Request.HttpMethod -ceq 'GET') {
            $r.ContentType = 'text/html; charset=utf-8'; $r.Headers['Cache-Control'] = 'no-store'
            $r.ContentLength64 = $bytes.Length; $r.OutputStream.Write($bytes, 0, $bytes.Length)
        } else { $r.StatusCode = 404 }
        $r.Close()
    }
} finally { $server.Stop() }
