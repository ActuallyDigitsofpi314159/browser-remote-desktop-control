# Optional upgrade: a TURN relay, so receivers on networks that cannot reach
# this PC peer-to-peer (phones on mobile data, strict school or hotel Wi-Fi)
# can still connect. Uses Cloudflare's TURN service (Realtime > TURN Server in
# the Cloudflare dashboard): 1,000 GB a month free, $0.05 per GB after that,
# and only relayed streams use it.
#
# Run from the DK Remote folder:
#   powershell -NoProfile -ExecutionPolicy Bypass -File .\setup_turn.ps1
# It asks for the TURN key's ID and API token and saves them in
# remote_turn.json (ignored by git). Restart DK Remote afterwards.
# To turn it off again, remove "cloudflareKeyId" and "cloudflareApiToken" from
# remote_turn.json (or delete the file if it has nothing else).
#
# If this Cloudflare account also runs the DASH Parkour relay, use a different
# account: the DASH server's budget guard counts all TURN traffic on the
# account, so streaming video would use up its daily share and switch the game
# relay off. The relay on the Pi (setup_pi_relay.ps1) has no such limit.

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

$keyId = (Read-Host 'TURN key ID (Turn Token ID)').Trim()
if ($keyId -notmatch '^[A-Za-z0-9]{16,64}$') { throw 'That does not look like a TURN key ID.' }
$secure = Read-Host 'TURN key API token (hidden)' -AsSecureString
$token = [Runtime.InteropServices.Marshal]::PtrToStringBSTR(
    [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)).Trim()
if (-not $token) { throw 'No API token given.' }

Write-Host 'Checking the key with Cloudflare...'
$headers = @{ Authorization = "Bearer $token" }
$body = '{"ttl": 600}'
$uri = "https://rtc.live.cloudflare.com/v1/turn/keys/$keyId/credentials/generate-ice-servers"
try {
    $reply = Invoke-RestMethod -Method Post -Uri $uri -Headers $headers -Body $body -ContentType 'application/json'
} catch {
    throw "Cloudflare refused the key: $($_.Exception.Message)"
}
if (-not $reply.iceServers) { throw 'Cloudflare answered without relay servers.' }

$turnFile = Join-Path $PSScriptRoot 'remote_turn.json'
$turn = [ordered]@{}
if (Test-Path $turnFile) {
    # Keep the Pi relay (piTurn) if setup_pi_relay.ps1 set one up.
    $old = Get-Content -Raw $turnFile | ConvertFrom-Json
    foreach ($property in $old.PSObject.Properties) {
        if ($property.Name -notin 'cloudflareKeyId', 'cloudflareApiToken', 'iceServers') { $turn[$property.Name] = $property.Value }
    }
}
$turn['cloudflareKeyId'] = $keyId
$turn['cloudflareApiToken'] = $token
Set-Content -Path $turnFile -Value ($turn | ConvertTo-Json -Depth 5 -Compress) -Encoding ascii
Write-Host 'Saved remote_turn.json. Restart DK Remote; the host window shows "TURN relay: Cloudflare TURN for receivers".'
