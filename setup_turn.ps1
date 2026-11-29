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
# To turn the relay off again, delete remote_turn.json.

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

$config = @{ cloudflareKeyId = $keyId; cloudflareApiToken = $token } | ConvertTo-Json -Compress
Set-Content -Path (Join-Path $PSScriptRoot 'remote_turn.json') -Value $config -Encoding ascii
Write-Host 'Saved remote_turn.json. Restart DK Remote; the host window shows "TURN relay: Cloudflare TURN".'
