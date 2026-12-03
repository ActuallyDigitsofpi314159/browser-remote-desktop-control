param(
    [Parameter(Mandatory = $true)][string]$Pi,        # The Pi's SSH login, e.g. pi@raspberrypi.local
    [Parameter(Mandatory = $true)][string]$Hostname,  # The permanent address, e.g. remote.example.com
    [switch]$Overwrite,                               # Reclaim an address left by a deleted DK Remote tunnel
    [switch]$NoMediaRelay,                            # Only the tunnel backup, no video relay on the Pi
    [switch]$NoInternetBackup,                        # No internet backup for this PC through the Pi
    [switch]$InternetBackupOnly                       # Only (re)do the internet backup
)

# Optional upgrade: a permanent DK Remote address with a Raspberry Pi backup.
# Needs a Pi with a Cloudflare login (for example from the DASH Parkour setup).
#   - Creates the "dk-remote" tunnel on the Pi and points the address at it.
#   - Runs a backup connector on the Pi. Cloudflare uses whichever connector is
#     online, so while this PC's internet is down, new connections reach DK
#     Remote through the Pi over the home network.
#   - Copies the tunnel token here (remote_tunnel.json, ignored by git).
#   - Lets only the Pi reach DK Remote on port 8765 (Windows Firewall rule).
#   - Runs a video relay (TURN) on the Pi, for home-network use only: when the
#     receiver can't link to this PC directly, or this PC's internet is acting
#     up, the video goes PC -> Pi (home network) -> receiver. The DASH Parkour
#     relay is not changed. Skip it with -NoMediaRelay.
#   - Internet backup: a small proxy on the Pi that only this PC may use, and a
#     watcher here (pi_internet.py, started at sign-in). When this PC can't open
#     new internet connections, Windows is pointed at the Pi, so new connections
#     are made by the Pi; the old setting comes back when the PC's own internet
#     works again. Skip it with -NoInternetBackup; -InternetBackupOnly does just this.
# Run in an administrator PowerShell from the DK Remote folder. SSH asks for
# the Pi's password (a few times unless you use an SSH key).

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
if (-not ([Security.Principal.WindowsPrincipal]$identity).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Run this from an administrator PowerShell (it adds a Windows Firewall rule).'
}
if (-not (Get-Command ssh -ErrorAction SilentlyContinue)) {
    throw 'The Windows SSH client is missing. Settings > System > Optional features > add "OpenSSH Client".'
}
if ($Hostname -notmatch '^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$') {
    throw "'$Hostname' is not a valid address."
}

$piHost = ($Pi -split '@')[-1]
$piIp = [System.Net.Dns]::GetHostAddresses($piHost) |
    Where-Object { $_.AddressFamily -eq 'InterNetwork' } | Select-Object -First 1
if (-not $piIp) { throw "Could not find the Pi at $piHost. Use its IP address instead, e.g. user@192.168.1.30." }
$piIp = $piIp.IPAddressToString
$localIp = (Find-NetRoute -RemoteIPAddress $piIp | Where-Object { $_.IPAddress } | Select-Object -First 1).IPAddress
if (-not $localIp) { throw "Could not tell which address this PC uses to reach the Pi ($piIp)." }
Write-Host "Pi: $piIp   This PC: $localIp"

$raw = 'https://raw.githubusercontent.com/ActuallyDigitsofpi314159/browser-remote-desktop-control/main'

# What to say when a step on the Pi fails: which step, its exit code, and what to do.
# (ssh itself exits with 255 when it can't log in or loses the connection.)
function Get-PiFailure([string]$step, [int]$code) {
    if ($code -eq 255) {
        return "$step stopped: SSH could not reach or log in to $Pi (exit code 255). Check the Pi is on and the password, then run this again."
    }
    return "$step stopped with exit code $code. The red x line above says which command failed. Fix that and run this again: the steps that already worked are kept."
}

function Install-InternetBackup {
    $port = 3128
    Write-Host 'Setting up the internet backup (a proxy on the Pi only this PC may use)...'
    ssh -t $Pi "curl -fsSL $raw/setup_pi_internet.sh | DK_PC_IP=$localIp DK_PROXY_PORT=$port bash"
    if ($LASTEXITCODE -ne 0) { throw (Get-PiFailure 'The internet backup setup on the Pi' $LASTEXITCODE) }
    $config = @{ proxy = "${piIp}:$port" } | ConvertTo-Json -Compress
    Set-Content -Path (Join-Path $PSScriptRoot 'pi_internet.json') -Value $config -Encoding ascii

    $pythonw = Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'
    if (-not (Test-Path $pythonw)) { throw 'The DK Remote environment (.venv) is missing: run setup_windows.ps1 first.' }
    $task = 'DK Remote Internet Backup'
    $user = "$env:USERDOMAIN\$env:USERNAME"
    $action = New-ScheduledTaskAction -Execute $pythonw -Argument ('"' + (Join-Path $PSScriptRoot 'pi_internet.py') + '" watch') -WorkingDirectory $PSScriptRoot
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
    $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
    # As you, not as administrator: it changes your own proxy setting.
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
    Unregister-ScheduledTask -TaskName $task -Confirm:$false -ErrorAction SilentlyContinue
    Register-ScheduledTask -TaskName $task -Action $action -Trigger $trigger -Settings $settings -Principal $principal | Out-Null
    Start-ScheduledTask -TaskName $task
    Write-Host "Internet backup: the Pi's proxy ${piIp}:$port, watched by the '$task' task (starts at sign-in)."
    Write-Host '  Check it any time:  .\.venv\Scripts\python.exe pi_internet.py status'
    Write-Host '  Log: %LOCALAPPDATA%\DKRemote\internet.log'
}

if ($InternetBackupOnly) {
    Install-InternetBackup
    Write-Host ''
    Write-Host 'Done.' -ForegroundColor Green
    return
}

$script = "$raw/setup_remote_tunnel.sh"
$options = "DK_REMOTE_HOSTNAME=$Hostname DK_RELAY_TARGET=$localIp DK_QUIET=1"
if ($Overwrite) { $options += ' DK_REMOTE_OVERWRITE=1' }
Write-Host 'Setting up the tunnel and the backup connector on the Pi...'
ssh -t $Pi "curl -fsSL $script | $options bash"
if ($LASTEXITCODE -ne 0) { throw (Get-PiFailure 'The tunnel setup on the Pi' $LASTEXITCODE) }

Write-Host 'Copying the tunnel token to this PC...'
$token = ((ssh $Pi 'cloudflared tunnel token dk-remote') -join '') -replace '\s', ''
if ($LASTEXITCODE -ne 0 -or -not $token) { throw 'Could not read the tunnel token from the Pi.' }
$config = @{ token = $token; hostname = $Hostname; relay = $true } | ConvertTo-Json -Compress
Set-Content -Path (Join-Path $PSScriptRoot 'remote_tunnel.json') -Value $config -Encoding ascii

$rule = 'DK Remote (Pi relay)'
Get-NetFirewallRule -DisplayName $rule -ErrorAction SilentlyContinue | Remove-NetFirewallRule
New-NetFirewallRule -DisplayName $rule -Direction Inbound -Protocol TCP -LocalPort 8765 `
    -RemoteAddress $piIp -Action Allow -Profile Any | Out-Null
Write-Host "Firewall: only $piIp may reach DK Remote on port 8765."

if (-not $NoMediaRelay) {
    Write-Host 'Setting up the video relay on the Pi...'
    $turnScript = "$raw/setup_pi_turn.sh"
    ssh -t $Pi "curl -fsSL $turnScript | bash"
    if ($LASTEXITCODE -ne 0) { throw (Get-PiFailure 'The video relay setup on the Pi' $LASTEXITCODE) }
    $secret = ((ssh $Pi 'cat ~/.dk-remote-turn-secret') -join '') -replace '\s', ''
    if ($LASTEXITCODE -ne 0 -or $secret -notmatch '^[0-9a-f]{32,128}$') { throw 'Could not read the relay secret from the Pi.' }
    $turnFile = Join-Path $PSScriptRoot 'remote_turn.json'
    $turn = [ordered]@{}
    if (Test-Path $turnFile) {
        # Keep a Cloudflare relay for the receiver if one is set up.
        $old = Get-Content -Raw $turnFile | ConvertFrom-Json
        foreach ($property in $old.PSObject.Properties) { $turn[$property.Name] = $property.Value }
    }
    $turn['piTurn'] = [ordered]@{ urls = @("turn:${piIp}:3490?transport=udp"); secret = $secret }
    Set-Content -Path $turnFile -Value ($turn | ConvertTo-Json -Depth 5 -Compress) -Encoding ascii
    Write-Host "Video relay: $piIp port 3490 (saved in remote_turn.json, ignored by git)."
}

if (-not $NoInternetBackup) { Install-InternetBackup }

Write-Host ''
Write-Host "Done. Restart DK Remote; its address is now https://$Hostname." -ForegroundColor Green
Write-Host 'Give the PC and the Pi fixed addresses in your router (DHCP reservation), or rerun'
Write-Host 'this script if either address changes.'
