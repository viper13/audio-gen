param(
    [switch]$Lan,
    [switch]$LocalOnly,
    [int]$Port = 8765,
    [string]$TaskName = "YuE2Studio"
)

$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$LauncherVbs = Join-Path $RootDir "service-launcher.vbs"

if (-not (Test-Path $LauncherVbs)) {
    throw "Missing launcher script: $LauncherVbs"
}

$UseLan = -not $LocalOnly
$BindHost = if ($UseLan) { "0.0.0.0" } else { "127.0.0.1" }

# Stop existing instance cleanly before re-registering
$UninstallScript = Join-Path $RootDir "uninstall-service.ps1"
if ((Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) -and (Test-Path $UninstallScript)) {
    & $UninstallScript -TaskName $TaskName -Quiet
}

$extraArgs = if ($UseLan) { "-Lan -Port $Port" } else { "-LocalOnly -Port $Port" }

$action = New-ScheduledTaskAction `
    -Execute "wscript.exe" `
    -Argument "//B //Nologo `"$LauncherVbs`" $extraArgs" `
    -WorkingDirectory $RootDir

$currentUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $currentUser
$trigger.Delay = "PT10S"

$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew

$principal = New-ScheduledTaskPrincipal `
    -UserId $currentUser `
    -LogonType Interactive `
    -RunLevel Limited

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Principal $principal `
    -Description "YuE2 Studio (Windows) AI music generation & analysis web server (http://${BindHost}:$Port)" `
    -Force | Out-Null

# Ensure inbound Windows Firewall rule allows LAN traffic when running as Administrator
$firewallStatus = $null
if ($UseLan) {
    $ruleName = "YuE2 Studio (TCP $Port)"
    $isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator
    )
    $existingRule = Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue
    if ($isAdmin) {
        if ($existingRule) {
            Remove-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue
        }
        New-NetFirewallRule `
            -DisplayName $ruleName `
            -Direction Inbound `
            -Protocol TCP `
            -LocalPort $Port `
            -Profile Private,Domain `
            -Action Allow | Out-Null
        $firewallStatus = "Allowed TCP $Port on Private/Domain networks"
    } elseif ($existingRule) {
        $firewallStatus = "Existing rule '$ruleName' found"
    } else {
        $firewallStatus = "MISSING"
    }
}

Start-ScheduledTask -TaskName $TaskName

$lanIps = @()
if ($UseLan) {
    try {
        $lanIps = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
            Where-Object {
                $_.IPAddress -notlike "127.*" -and
                $_.IPAddress -notlike "169.254.*" -and
                $_.InterfaceAlias -notlike "*Loopback*" -and
                $_.InterfaceAlias -notlike "*vEthernet*"
            } |
            Select-Object -ExpandProperty IPAddress -Unique
    } catch {
        $lanIps = @()
    }
}

Write-Host "Registered and started Windows automatic startup service '$TaskName'." -ForegroundColor Green
Write-Host "  Trigger  : At Windows logon ($currentUser, 10s delay)" -ForegroundColor DarkGray
Write-Host "  Bind     : ${BindHost}:$Port" -ForegroundColor DarkGray
Write-Host "  Local    : http://127.0.0.1:$Port" -ForegroundColor Cyan
if ($UseLan) {
    foreach ($ip in $lanIps) {
        Write-Host "  LAN IP   : http://${ip}:$Port" -ForegroundColor Cyan
    }
    if ($env:COMPUTERNAME) {
        Write-Host "  Hostname : http://$($env:COMPUTERNAME.ToLower()).local:$Port" -ForegroundColor Cyan
    }
}
Write-Host "  Logs     : $(Join-Path $RootDir 'logs\studio.log')" -ForegroundColor DarkGray

if ($firewallStatus -eq "MISSING") {
    Write-Host ""
    Write-Host "Note: Not running as Administrator, so a Windows Firewall rule could not be created." -ForegroundColor Yellow
    Write-Host "If other devices on your LAN cannot connect, run once in an Admin PowerShell:" -ForegroundColor Yellow
    Write-Host "  New-NetFirewallRule -DisplayName 'YuE2 Studio (TCP $Port)' -Direction Inbound -Protocol TCP -LocalPort $Port -Profile Private,Domain -Action Allow" -ForegroundColor White
} elseif ($firewallStatus) {
    Write-Host "  Firewall : $firewallStatus" -ForegroundColor DarkGray
}
