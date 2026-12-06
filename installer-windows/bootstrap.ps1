# Windows entry point. Checks dependencies before changing files, then runs install.py.
param([switch]$Check)
$ErrorActionPreference = 'Stop'
function Say($s) { Write-Host "Proxymity: $s" }
function Refresh-Path {
    $parts = @($env:PATH, [Environment]::GetEnvironmentVariable('Path','Machine'), [Environment]::GetEnvironmentVariable('Path','User'))
    if ($env:LOCALAPPDATA) {
        $parts += (Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Links')
        $parts += (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312')
        $parts += (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\Scripts')
        $parts += (Join-Path $env:LOCALAPPDATA 'Programs\Python\Launcher')
    }
    $env:PATH = ($parts | Where-Object { $_ }) -join ';'
}
function Find-Python {
    $choices = @()
    if ($env:PROXYMITY_PYTHON) { $choices += ,@($env:PROXYMITY_PYTHON) }
    else {
        $choices += ,@('py.exe','-3.12'); $choices += ,@('py.exe','-3.11')
        $choices += ,@('py.exe','-3'); $choices += ,@('python.exe')
        if ($env:LOCALAPPDATA) { $choices += ,@((Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe')) }
    }
    foreach ($choice in $choices) {
        $exe = $choice[0]; $pyargs = @(); if ($choice.Count -gt 1) { $pyargs = @($choice[1..($choice.Count-1)]) }
        try {
            & $exe @pyargs -c 'import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)' 2>$null | Out-Null
            if ($LASTEXITCODE -eq 0) { return @{ Exe=$exe; Args=$pyargs } }
        } catch { }
    }
    return $null
}
function Has-FFmpeg {
    $ff = Get-Command ffmpeg.exe -ErrorAction SilentlyContinue
    $probe = Get-Command ffprobe.exe -ErrorAction SilentlyContinue
    if (-not $ff -or -not $probe) { return $false }
    try {
        $ErrorActionPreference = 'SilentlyContinue'
        $enc = & $ff.Source -hide_banner -encoders 2>&1 | Out-String
        return ($LASTEXITCODE -eq 0 -and $enc -match '\blibx264\b')
    } catch { return $false }
}
function Has-WebView {
    $guid = '{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}'
    foreach ($base in @('HKLM:\SOFTWARE\WOW6432Node','HKLM:\SOFTWARE','HKCU:\Software')) {
        $value = (Get-ItemProperty -Path "$base\Microsoft\EdgeUpdate\Clients\$guid" -Name pv -ErrorAction SilentlyContinue).pv
        if ($value -and $value -ne '0.0.0.0') { return $true }
    }
    return $false
}
function Manual($pyMissing,$ffMissing,$webMissing) {
    if ($pyMissing) { Say 'winget install --id Python.Python.3.12 -e --scope user'; Say 'Python download: https://www.python.org/downloads/windows/' }
    if ($ffMissing) { Say 'winget install --id Gyan.FFmpeg -e'; Say 'ffmpeg download: https://www.gyan.dev/ffmpeg/builds/' }
    if ($webMissing) { Say 'winget install --id Microsoft.EdgeWebView2Runtime -e'; Say 'WebView2 download: https://developer.microsoft.com/microsoft-edge/webview2/' }
}
function Ask {
    if ($env:PROXYMITY_ASSUME_NO -eq '1') { return $false }
    if ($env:PROXYMITY_ASSUME_YES -eq '1') { return $true }
    for ($i=0; $i -lt 3; $i++) {
        try { $answer = Read-Host 'Install the missing items now? [y/n]' } catch { return $false }
        if ($null -eq $answer) { return $false }
        switch -Regex ($answer.Trim()) { '^(?i:y|yes)$' { return $true }; '^(?i:n|no)$' { return $false } }
        Say 'Please enter y or n.'
    }
    return $false
}
function Winget-Result($label,$code) {
    $hex = '0x{0:X8}' -f ([long]$code -band 4294967295)
    if ($code -eq 0) { return }
    if ($hex -eq '0x8A15002B' -or $hex -eq '0x8A150061') {
        Say "${label}: winget reports already installed or no applicable upgrade ($hex). Checking it again."
        return
    }
    Say "$label installation failed (winget exit $code, $hex). Nothing else will be installed."
    exit $script:wingetFailureCode
}
function Unblock-Package($path) {
    try { Get-ChildItem -LiteralPath $path -Recurse -File -Force -ErrorAction Stop | Unblock-File -ErrorAction Stop; Say 'Cleared downloaded-file blocks where present.' }
    catch { Say 'Could not clear every downloaded-file block; Windows may still show a warning.' }
}
Refresh-Path
$python = Find-Python; $hasFF = Has-FFmpeg; $hasWeb = Has-WebView
Say $(if ($python) { 'Found Python 3.11 or newer.' } else { 'Missing Python 3.11 or newer.' })
Say $(if ($hasFF) { 'Found ffmpeg and ffprobe with libx264.' } else { 'Missing ffmpeg or ffprobe, or ffmpeg does not include libx264.' })
Say $(if ($hasWeb) { 'Found the WebView2 runtime.' } else { 'Missing the WebView2 runtime.' })
$resolve = if ($env:PROXYMITY_RESOLVE_APP) { $env:PROXYMITY_RESOLVE_APP } else { Join-Path $env:PROGRAMFILES 'Blackmagic Design\DaVinci Resolve' }
if (-not (Test-Path -LiteralPath (Join-Path $resolve 'Resolve.exe') -PathType Leaf)) {
    Say "DaVinci Resolve was not found at: $resolve. Install DaVinci Resolve Studio 21 or higher first."
    Say 'Nothing was changed.'
    exit 11
}
Say "Found DaVinci Resolve at: $resolve"
$missingPy = -not $python; $missingFF = -not $hasFF; $missingWeb = -not $hasWeb
$firstCode = if ($missingPy) { 12 } elseif ($missingFF) { 13 } elseif ($missingWeb) { 16 } else { 0 }
if ($firstCode -ne 0) {
    Say 'Missing items would be installed using winget: Python 3.12 for this user, Gyan.FFmpeg and/or Microsoft Edge WebView2 Runtime as listed above.'
    Say 'Proxymity itself installs in Local AppData, with a Resolve script in AppData.'
    if ($Check) { Manual $missingPy $missingFF $missingWeb; Say 'Check finished. Nothing was changed.'; exit $firstCode }
    $winget = Get-Command winget.exe -ErrorAction SilentlyContinue
    if (-not $winget) { Say 'Windows Package Manager (winget) was not found. Install the missing items manually.'; Manual $missingPy $missingFF $missingWeb; Say 'Nothing was changed.'; exit $firstCode }
    if ($missingWeb) { Say 'Installing Microsoft Edge WebView2 Runtime may show a Windows permission (UAC) prompt.' }
    if (-not (Ask)) { Manual $missingPy $missingFF $missingWeb; Say 'No answer or declined. Nothing was changed.'; exit $firstCode }
    if ($missingPy) { Say 'Installing Python 3.12 for this user.'; $script:wingetFailureCode = 12; & $winget.Source install --id Python.Python.3.12 -e --scope user --accept-package-agreements --accept-source-agreements; Winget-Result 'Python 3.12' $LASTEXITCODE }
    if ($missingFF) { Say 'Installing ffmpeg.'; $script:wingetFailureCode = 13; & $winget.Source install --id Gyan.FFmpeg -e --accept-package-agreements --accept-source-agreements; Winget-Result 'Gyan.FFmpeg' $LASTEXITCODE }
    if ($missingWeb) { Say 'Installing the WebView2 runtime.'; $script:wingetFailureCode = 16; & $winget.Source install --id Microsoft.EdgeWebView2Runtime -e --accept-package-agreements --accept-source-agreements; Winget-Result 'Microsoft.EdgeWebView2Runtime' $LASTEXITCODE }
    Refresh-Path
    $python = Find-Python; $hasFF = Has-FFmpeg; $hasWeb = Has-WebView
    if (-not $python) { Say 'Python 3.11 or newer is still missing. Installation stopped.'; exit 12 }
    if (-not $hasFF) { Say 'ffmpeg with libx264 or ffprobe is still missing. Installation stopped.'; exit 13 }
    if (-not $hasWeb) { Say 'The WebView2 runtime is still missing. Installation stopped.'; exit 16 }
}
if (-not $Check) { Unblock-Package $PSScriptRoot }
$env:PROXYMITY_BOOTSTRAPPED = '1'
$pyargs = $python.Args
if ($Check) { & $python.Exe @pyargs (Join-Path $PSScriptRoot 'install.py') '--check' }
else { & $python.Exe @pyargs (Join-Path $PSScriptRoot 'install.py') }
$code = $LASTEXITCODE
if (-not $Check -and $code -eq 0) {
    $prefix = if ($env:PROXYMITY_PREFIX) { $env:PROXYMITY_PREFIX } else { Join-Path $env:LOCALAPPDATA 'Proxymity' }
    $app = Join-Path $prefix 'app'; if (Test-Path $app) { Unblock-Package $app }
}
exit $code
