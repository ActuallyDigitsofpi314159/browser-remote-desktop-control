param(
    [Parameter(Mandatory = $true)][string]$Pi,        # The Pi's SSH login, e.g. pi@raspberrypi.local
    [Parameter(Mandatory = $true)][string]$Hostname,  # The permanent address, e.g. remote.example.com
    [switch]$Overwrite,                               # Reclaim an address left by a deleted DK Remote tunnel
    [switch]$NoMediaRelay                             # Only the tunnel backup, no video relay on the Pi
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

$script = 'https://raw.githubusercontent.com/ActuallyDigitsofpi314159/browser-remote-desktop-control/main/setup_remote_tunnel.sh'
$options = "DK_REMOTE_HOSTNAME=$Hostname DK_RELAY_TARGET=$localIp DK_QUIET=1"
if ($Overwrite) { $options += ' DK_REMOTE_OVERWRITE=1' }
Write-Host 'Setting up the tunnel and the backup connector on the Pi...'
ssh -t $Pi "curl -fsSL $script | $options bash"
if ($LASTEXITCODE -ne 0) { throw 'The Pi setup failed; see the messages above.' }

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
    $turnScript = 'https://raw.githubusercontent.com/ActuallyDigitsofpi314159/browser-remote-desktop-control/main/setup_pi_turn.sh'
    ssh -t $Pi "curl -fsSL $turnScript | bash"
    if ($LASTEXITCODE -ne 0) { throw 'The video relay setup on the Pi failed; see the messages above.' }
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

Write-Host ''
Write-Host "Done. Restart DK Remote; its address is now https://$Hostname." -ForegroundColor Green
Write-Host 'Give the PC and the Pi fixed addresses in your router (DHCP reservation), or rerun'
Write-Host 'this script if either address changes.'
