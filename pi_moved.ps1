param(
    [Parameter(Mandatory = $true)][string]$Address   # The Pi's new home-network address, e.g. 192.168.1.40
)

# The Pi got a new address (or DK Remote's Pi jobs moved to another Pi that has the
# same relay secret, like the move from the Pi 3B to the Pi 4B): point this PC at it.
# Nothing on the Pi changes, and no SSH login is needed. It updates:
#   - remote_turn.json: the video relay (turn:ADDRESS:3490)
#   - pi_internet.json: the internet backup's proxy (ADDRESS:3128), and restarts its watcher
#   - the "DK Remote (Pi relay)" firewall rule: only ADDRESS may reach DK Remote on port 8765
# Run in an administrator PowerShell from the DK Remote folder, then restart DK Remote.
#   .\pi_moved.ps1 -Address 192.168.1.40

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
if (-not ([Security.Principal.WindowsPrincipal]$identity).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Run this from an administrator PowerShell (it changes a Windows Firewall rule).'
}
$ip = $null
if (-not [System.Net.IPAddress]::TryParse($Address, [ref]$ip) -or $ip.AddressFamily -ne 'InterNetwork') {
    throw "'$Address' is not an IPv4 address (like 192.168.1.40)."
}
$Address = $ip.IPAddressToString
$changed = 0

# The video relay: a quick STUN check first, so a typo shows now and not at the next connection.
$turnFile = Join-Path $PSScriptRoot 'remote_turn.json'
if (Test-Path $turnFile) {
    $turn = Get-Content -Raw $turnFile | ConvertFrom-Json
    if ($turn.piTurn) {
        $old = @($turn.piTurn.urls)[0]
        $turn.piTurn.urls = @("turn:${Address}:3490?transport=udp")
        Set-Content -Path $turnFile -Value ($turn | ConvertTo-Json -Depth 5 -Compress) -Encoding ascii
        Write-Host "Video relay: $old -> turn:${Address}:3490"
        $changed++
        try {
            $udp = New-Object System.Net.Sockets.UdpClient
            $udp.Client.ReceiveTimeout = 1500
            [byte[]]$request = @(0, 1, 0, 0, 0x21, 0x12, 0xa4, 0x42) + @(1..12)
            [void]$udp.Send($request, $request.Length, $Address, 3490)
            $from = New-Object System.Net.IPEndPoint([System.Net.IPAddress]::Any, 0)
            $reply = $udp.Receive([ref]$from)
            if ($reply.Length -ge 20 -and $reply[0] -eq 1 -and $reply[1] -eq 1) {
                Write-Host '  The relay answers.' -ForegroundColor Green
            } else {
                Write-Host '  Something answered, but not like the relay.' -ForegroundColor Yellow
            }
        } catch {
            Write-Host "  The relay at ${Address}:3490 isn't answering yet. Check the address, and that the Pi's 'dk-remote-turn' service is running." -ForegroundColor Yellow
        } finally {
            if ($udp) { $udp.Close() }
        }
    }
}

# The internet backup
$internetFile = Join-Path $PSScriptRoot 'pi_internet.json'
if (Test-Path $internetFile) {
    $internet = Get-Content -Raw $internetFile | ConvertFrom-Json
    $port = 3128
    if ($internet.proxy -match ':(\d+)$') { $port = [int]$Matches[1] }
    $old = $internet.proxy
    $config = @{ proxy = "${Address}:$port" } | ConvertTo-Json -Compress
    Set-Content -Path $internetFile -Value $config -Encoding ascii
    Write-Host "Internet backup: $old -> ${Address}:$port"
    $changed++
    $task = 'DK Remote Internet Backup'
    if (Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue) {
        # (it reads pi_internet.json when it starts)
        Stop-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
        # (if it had pointed Windows at the old address, Windows' own setting comes back first)
        $python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
        if (Test-Path $python) { & $python (Join-Path $PSScriptRoot 'pi_internet.py') off | Out-Null }
        Start-ScheduledTask -TaskName $task
        Write-Host "  Restarted the '$task' task."
    }
}

# The tunnel backup on the Pi reaches DK Remote on port 8765
$rule = 'DK Remote (Pi relay)'
if (Get-NetFirewallRule -DisplayName $rule -ErrorAction SilentlyContinue) {
    Get-NetFirewallRule -DisplayName $rule | Remove-NetFirewallRule
    New-NetFirewallRule -DisplayName $rule -Direction Inbound -Protocol TCP -LocalPort 8765 `
        -RemoteAddress $Address -Action Allow -Profile Any | Out-Null
    Write-Host "Firewall: only $Address may reach DK Remote on port 8765."
    $changed++
}

if ($changed -eq 0) {
    Write-Host 'Nothing to change: this PC has no Pi relay, internet backup or firewall rule set up (setup_pi_relay.ps1 makes them).' -ForegroundColor Yellow
    return
}
Write-Host ''
Write-Host 'Done. Restart DK Remote (close its window and start it again).' -ForegroundColor Green
Write-Host 'Give the Pi a fixed address in your router (DHCP reservation) so it keeps this one.'
