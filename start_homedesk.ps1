<#
.SYNOPSIS
  Bootstraps and launches the HomeDesk GUI Control Panel (or headless server).

.PARAMETER InstallDeps
  Force reinstalling Python dependencies from requirements.txt into venv.

.PARAMETER Headless
  Run the CLI-only server workflow in the foreground (also supported as --headless).
#>
param(
    [switch]$InstallDeps,
    [switch]$Headless,
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$ExtraArgs
)

$ErrorActionPreference = "Stop"

# Ensure we run from the repository root (script directory).
Set-Location -LiteralPath $PSScriptRoot

$runHeadless = [bool]$Headless -or ($null -ne $ExtraArgs -and ($ExtraArgs -contains "--headless"))

$venvDir = Join-Path $PSScriptRoot "venv"
$venvPython = Join-Path $venvDir "Scripts\python.exe"
$venvPythonw = Join-Path $venvDir "Scripts\pythonw.exe"
$venvPip = Join-Path $venvDir "Scripts\pip.exe"
$requirementsPath = Join-Path $PSScriptRoot "requirements.txt"
$configExamplePath = Join-Path $PSScriptRoot "config.example.json"
$configLocalPath = Join-Path $PSScriptRoot "config.local.json"
$genCertScript = Join-Path $PSScriptRoot "scripts\gen_cert.py"
$launcherScript = Join-Path $PSScriptRoot "launcher.py"
$serverScript = Join-Path $PSScriptRoot "server.py"

$needDeps = [bool]$InstallDeps

# 1. Ensure virtual environment exists.
if (-not (Test-Path -LiteralPath $venvPython)) {
    Write-Host "[HomeDesk] Creating Python virtual environment in .\venv ..." -ForegroundColor Cyan
    python -m venv $venvDir
    if ($LASTEXITCODE -ne 0) {
        Write-Error "Failed to create virtual environment (exit code $LASTEXITCODE)."
        exit $LASTEXITCODE
    }
    $needDeps = $true
}

# 2. Install dependencies if venv was just created or -InstallDeps was passed.
if ($needDeps) {
    Write-Host "[HomeDesk] Installing dependencies from requirements.txt ..." -ForegroundColor Cyan
    & $venvPip install -r $requirementsPath
    if ($LASTEXITCODE -ne 0) {
        Write-Error "Failed to install dependencies (exit code $LASTEXITCODE)."
        exit $LASTEXITCODE
    }
}

# Default mode: launch the desktop GUI & system tray control panel detached.
if (-not $runHeadless) {
    if (-not (Test-Path -LiteralPath $venvPythonw)) {
        Write-Error "Missing $venvPythonw. Recreate .\venv or run with --headless."
        exit 1
    }
    if (-not (Test-Path -LiteralPath $launcherScript)) {
        Write-Error "Missing $launcherScript."
        exit 1
    }
    Write-Host "[HomeDesk] Launching Control Panel GUI ..." -ForegroundColor Cyan
    Start-Process -FilePath $venvPythonw -ArgumentList "`"$launcherScript`"" -WorkingDirectory $PSScriptRoot
    exit 0
}

# 3. Ensure config.local.json exists with a randomly generated PIN.
if (-not (Test-Path -LiteralPath $configLocalPath)) {
    if (-not (Test-Path -LiteralPath $configExamplePath)) {
        Write-Error "Missing config.example.json in $PSScriptRoot."
        exit 1
    }

    Copy-Item -LiteralPath $configExamplePath -Destination $configLocalPath
    $cfg = Get-Content -LiteralPath $configLocalPath -Raw | ConvertFrom-Json

    # Generate an 8-character random hex PIN using a CSPRNG.
    $bytes = New-Object byte[] 4
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $rng.GetBytes($bytes)
    }
    finally {
        $rng.Dispose()
    }
    $generatedPin = ([System.BitConverter]::ToString($bytes) -replace "-", "").ToUpperInvariant()

    $cfg.pin = $generatedPin
    $jsonOut = $cfg | ConvertTo-Json -Depth 10
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($configLocalPath, $jsonOut + [Environment]::NewLine, $utf8NoBom)

    Write-Host ""
    Write-Host "[HomeDesk] Created config.local.json with generated PIN:" -ForegroundColor Green
    Write-Host "           PIN: $generatedPin" -ForegroundColor Yellow
    Write-Host "           (Save this PIN or edit config.local.json to change it.)" -ForegroundColor Gray
    Write-Host ""
}

# 4. Read port and TLS cert/key paths from config.local.json.
$config = Get-Content -LiteralPath $configLocalPath -Raw | ConvertFrom-Json
$port = 8443
if ($null -ne $config.port) {
    $port = [int]$config.port
}

$certFile = if ($config.cert_file) { [string]$config.cert_file } else { "certs/homedesk.pem" }
$keyFile = if ($config.key_file) { [string]$config.key_file } else { "certs/homedesk.key" }

if (-not [System.IO.Path]::IsPathRooted($certFile)) {
    $certFile = Join-Path $PSScriptRoot $certFile
}
if (-not [System.IO.Path]::IsPathRooted($keyFile)) {
    $keyFile = Join-Path $PSScriptRoot $keyFile
}

if (-not (Test-Path -LiteralPath $certFile) -or -not (Test-Path -LiteralPath $keyFile)) {
    Write-Host "[HomeDesk] TLS certificate/key missing; running scripts/gen_cert.py ..." -ForegroundColor Cyan
    & $venvPython $genCertScript
    if ($LASTEXITCODE -ne 0) {
        Write-Error "Failed to generate TLS certificate (exit code $LASTEXITCODE)."
        exit $LASTEXITCODE
    }
}

# 5. Detect local non-loopback LAN IPv4 addresses.
$lanIps = @()
try {
    $netIps = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction Stop | Where-Object {
        $_.IPAddress -notlike "127.*" -and
        $_.IPAddress -notlike "169.254.*" -and
        $_.PrefixOrigin -ne "WellKnown"
    } | Select-Object -ExpandProperty IPAddress -Unique
    if ($netIps) {
        $lanIps = @($netIps)
    }
}
catch {
    # Fallback via .NET DNS lookup.
    $hostAddresses = [System.Net.Dns]::GetHostAddresses([System.Net.Dns]::GetHostName())
    foreach ($addr in $hostAddresses) {
        if ($addr.AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetwork) {
            $ipText = $addr.IPAddressToString
            if ($ipText -notlike "127.*" -and $ipText -notlike "169.254.*") {
                $lanIps += $ipText
            }
        }
    }
    $lanIps = $lanIps | Select-Object -Unique
}

Write-Host "============================================================" -ForegroundColor DarkGray
Write-Host "  HomeDesk Server" -ForegroundColor White
Write-Host "============================================================" -ForegroundColor DarkGray
if ($lanIps.Count -gt 0) {
    Write-Host "Connect from your laptop, iPad, or phone:" -ForegroundColor Green
    foreach ($ip in $lanIps) {
        Write-Host "  https://${ip}:${port}" -ForegroundColor Cyan
    }
}
else {
    Write-Host "Could not auto-detect LAN IPv4 address. Local URL:" -ForegroundColor Yellow
    Write-Host "  https://localhost:${port}" -ForegroundColor Cyan
}
Write-Host ""
Write-Host "Firewall tip: allow inbound TCP port $port (and UDP for WebRTC)" -ForegroundColor Gray
Write-Host "on your Private network profile in Windows Defender Firewall." -ForegroundColor Gray
Write-Host "============================================================" -ForegroundColor DarkGray
Write-Host ""

# 6. Launch server.
& $venvPython $serverScript
exit $LASTEXITCODE
