param(
    [int]$Port = 8443,
    [string[]]$Profile = @("Private", "Public"),
    [switch]$Remove
)

$ErrorActionPreference = "Stop"

$currentIdentity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($currentIdentity)
$isAdmin = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

if (-not $isAdmin) {
    Write-Error "Administrator privileges are required. Re-run PowerShell as Administrator and try again."
    exit 1
}

$tcpRuleName = "HomeDesk HTTPS (TCP $Port)"
$udpRuleName = "HomeDesk WebRTC (UDP)"

$existingTcp = Get-NetFirewallRule -DisplayName $tcpRuleName -ErrorAction SilentlyContinue
if ($existingTcp) {
    Remove-NetFirewallRule -DisplayName $tcpRuleName | Out-Null
}

$existingUdp = Get-NetFirewallRule -DisplayName $udpRuleName -ErrorAction SilentlyContinue
if ($existingUdp) {
    Remove-NetFirewallRule -DisplayName $udpRuleName | Out-Null
}

if ($Remove) {
    Write-Host "Removed HomeDesk firewall rules (if present): '$tcpRuleName', '$udpRuleName'."
    exit 0
}

$repoRoot = Split-Path -Parent $PSScriptRoot
$pythonExe = Join-Path $repoRoot "venv\Scripts\python.exe"
if (-not (Test-Path $pythonExe)) {
    Write-Warning "Python executable not found at '$pythonExe'. Create the venv first if WebRTC UDP rule needs a program path."
}

New-NetFirewallRule `
    -DisplayName $tcpRuleName `
    -Direction Inbound `
    -Action Allow `
    -Protocol TCP `
    -LocalPort $Port `
    -Profile $Profile | Out-Null

if (Test-Path $pythonExe) {
    New-NetFirewallRule `
        -DisplayName $udpRuleName `
        -Direction Inbound `
        -Action Allow `
        -Protocol UDP `
        -Program $pythonExe `
        -Profile $Profile | Out-Null
} else {
    New-NetFirewallRule `
        -DisplayName $udpRuleName `
        -Direction Inbound `
        -Action Allow `
        -Protocol UDP `
        -Profile $Profile | Out-Null
}

Write-Host "Configured Windows Firewall rules for profiles: $($Profile -join ', ')"
Write-Host "  - $tcpRuleName"
Write-Host "  - $udpRuleName"
exit 0
