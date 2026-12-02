param([switch]$Uninstall)

# Sets up automatic MTT virtual display switching for DK Remote and Sunshine.
#   - "DK Remote Display Manager" runs display_manager.py at sign-in, with
#     administrator rights, and restarts it if it stops.
#   - "DK Remote Display Recovery" runs at startup (before sign-in) and turns
#     the MTT device off, so a restart never leaves the monitors dark.
# Run in an administrator PowerShell from this folder:
#   powershell -NoProfile -ExecutionPolicy Bypass -File .\install_display_manager.ps1

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
if (-not ([Security.Principal.WindowsPrincipal]$identity).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Run this script from an administrator PowerShell (right-click PowerShell, Run as administrator).'
}

$managerTask = 'DK Remote Display Manager'
$recoveryTask = 'DK Remote Display Recovery'

if ($Uninstall) {
    foreach ($name in @($managerTask, $recoveryTask)) {
        if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) {
            Stop-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
            Unregister-ScheduledTask -TaskName $name -Confirm:$false
            Write-Host "Removed task: $name"
        }
    }
    $python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    if (Test-Path -LiteralPath $python) { & $python (Join-Path $PSScriptRoot 'display_manager.py') restore 2>$null | Out-Null }
    Write-Host 'Uninstalled. Physical monitors were restored; remove the Sunshine command preparations too.'
    return
}

$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$pythonw = Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'
$script = Join-Path $PSScriptRoot 'display_manager.py'
if (-not (Test-Path -LiteralPath $python)) {
    throw 'The host environment (.venv) has not been created. Run setup_windows.ps1 first.'
}
if (-not (Test-Path -LiteralPath $pythonw)) { $pythonw = $python }

$device = Get-PnpDevice -Class Display -PresentOnly -ErrorAction SilentlyContinue |
    Where-Object { ($_.HardwareID -match 'MttVDD') -or ($_.FriendlyName -match 'Virtual Display Driver') } |
    Select-Object -First 1
if (-not $device) {
    Write-Warning 'The MTT Virtual Display Driver was not found. Install it (setup_windows.ps1 -VirtualDisplay) before streaming.'
} else {
    Write-Host "Found $($device.FriendlyName) ($($device.Status))."
}

$user = "$env:USERDOMAIN\$env:USERNAME"
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew -StartWhenAvailable

$action = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$script`" serve" -WorkingDirectory $PSScriptRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Highest
Register-ScheduledTask -TaskName $managerTask -Action $action -Trigger $trigger -Principal $principal `
    -Settings $settings -Description 'Turns the MTT virtual display on while DK Remote or Sunshine streams.' -Force | Out-Null
Write-Host "Registered task: $managerTask (at sign-in, as $user, highest privileges)"

$action = New-ScheduledTaskAction -Execute $python -Argument "`"$script`" boot" -WorkingDirectory $PSScriptRoot
$trigger = New-ScheduledTaskTrigger -AtStartup
$principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
$bootSettings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 5)
Register-ScheduledTask -TaskName $recoveryTask -Action $action -Trigger $trigger -Principal $principal `
    -Settings $bootSettings -Description 'Turns the MTT virtual display off at startup so the physical monitors show the sign-in screen.' -Force | Out-Null
Write-Host "Registered task: $recoveryTask (at startup, as SYSTEM)"

# Stop the display manager that's running now, so the new task starts the
# updated display_manager.py. (Starting the task while the old one ran did
# nothing, so new features like the away hotkey only arrived after a restart.)
Stop-ScheduledTask -TaskName $managerTask -ErrorAction SilentlyContinue
Get-CimInstance Win32_Process -Filter "Name = 'python.exe' OR Name = 'pythonw.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -match 'display_manager\.py"?\s+serve' } |
    ForEach-Object {
        Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
        Write-Host "Stopped the old display manager (pid $($_.ProcessId))."
    }
Start-Sleep -Seconds 1
Start-ScheduledTask -TaskName $managerTask
Start-Sleep -Seconds 3
& $python $script status

Write-Host ''
Write-Host 'Sunshine setup (Web UI > Configuration > General > Command Preparations > Add):' -ForegroundColor Cyan
Write-Host "  Do command:   `"$pythonw`" `"$script`" acquire sunshine"
Write-Host "  Undo command: `"$pythonw`" `"$script`" release sunshine"
Write-Host '  Run as administrator: off'
Write-Host 'Remove any older commands that turn MTT or monitors on or off, set Sunshine'
Write-Host "Configuration > Audio/Video > Display Device configuration to 'Disabled' and leave"
Write-Host 'Output Name empty: while streaming, MTT is the only (primary) display.'
Write-Host ''
Write-Host "In DK Remote choose Capture display 'virtual-auto'."
Write-Host 'Test now:   .\.venv\Scripts\python.exe display_manager.py test 10'
Write-Host 'Emergency:  Ctrl+Alt+Shift+F12 restores the physical monitors (or restart the PC).'
Write-Host 'Away mode:  Ctrl+Alt+Shift+F11 keeps the monitors off (virtual display only) until you press it again.'
