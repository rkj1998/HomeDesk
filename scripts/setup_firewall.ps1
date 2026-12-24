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
$udpVenvRuleName = "HomeDesk WebRTC (UDP - venv)"

foreach ($ruleName in @($tcpRuleName, $udpRuleName, $udpVenvRuleName)) {
    $existing = Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue
    if ($existing) {
        Remove-NetFirewallRule -DisplayName $ruleName | Out-Null
    }
}

if ($Remove) {
    Write-Host "Removed HomeDesk firewall rules (if present): '$tcpRuleName', '$udpRuleName', '$udpVenvRuleName'."
    exit 0
}

$repoRoot = Split-Path -Parent $PSScriptRoot
$venvPython = Join-Path $repoRoot "venv\Scripts\python.exe"
$basePython = $null

if (Test-Path $venvPython) {
    try {
        $resolved = (& $venvPython -c "import sys; print(sys._base_executable)").Trim()
        if ($resolved -and (Test-Path $resolved)) {
            $basePython = $resolved
        }
    } catch {
        Write-Warning "Could not resolve base Python executable from '$venvPython': $_"
    }
}

if (-not $basePython) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source -and (Test-Path $cmd.Source)) {
        $basePython = $cmd.Source
    } elseif (Test-Path $venvPython) {
        $basePython = $venvPython
    }
}

New-NetFirewallRule `
    -DisplayName $tcpRuleName `
    -Direction Inbound `
    -Action Allow `
    -Protocol TCP `
    -LocalPort $Port `
    -Profile $Profile | Out-Null

$createdRules = @("  - $tcpRuleName")

if ($basePython) {
    New-NetFirewallRule `
        -DisplayName $udpRuleName `
        -Direction Inbound `
        -Action Allow `
        -Protocol UDP `
        -Program $basePython `
        -Profile $Profile | Out-Null
    $createdRules += "  - $udpRuleName -> $basePython"

    if ((Test-Path $venvPython) -and ($venvPython -ne $basePython)) {
        New-NetFirewallRule `
            -DisplayName $udpVenvRuleName `
            -Direction Inbound `
            -Action Allow `
            -Protocol UDP `
            -Program $venvPython `
            -Profile $Profile | Out-Null
        $createdRules += "  - $udpVenvRuleName -> $venvPython"
    }
} else {
    Write-Warning "Python executable not found; creating '$udpRuleName' without a program filter."
    New-NetFirewallRule `
        -DisplayName $udpRuleName `
        -Direction Inbound `
        -Action Allow `
        -Protocol UDP `
        -Profile $Profile | Out-Null
    $createdRules += "  - $udpRuleName -> (any program)"
}

Write-Host "Configured Windows Firewall rules for profiles: $($Profile -join ', ')"
foreach ($line in $createdRules) {
    Write-Host $line
}
exit 0
