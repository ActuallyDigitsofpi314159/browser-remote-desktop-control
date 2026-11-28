#!/usr/bin/env bash
# DK Remote: create a permanent Cloudflare tunnel address for the Windows host,
# using the Cloudflare login the Pi already has from the DASH Parkour setup.
#
# Run once on the Pi (no questions asked; safe to run again):
#   curl -fsSL https://raw.githubusercontent.com/ActuallyDigitsofpi314159/browser-remote-desktop-control/main/setup_remote_tunnel.sh | bash
#
# It creates the tunnel "dk-remote", points remote.digitsandkineto.com at it,
# and prints one line to paste into PowerShell in the DK Remote folder on the
# PC. The tunnel then runs from the PC; nothing new runs on the Pi.
# The party server (party.digitsandkineto.com) is not touched.
#
# Optional: DK_REMOTE_HOSTNAME=remote.example.com DK_REMOTE_TUNNEL=name

set -euo pipefail

HOSTNAME_WANTED="${DK_REMOTE_HOSTNAME:-remote.digitsandkineto.com}"
TUNNEL="${DK_REMOTE_TUNNEL:-dk-remote}"
TMP_CERT=""

ok()   { printf '  \033[32m✓\033[0m %s\n' "$*"; }
info() { printf '  · %s\n' "$*"; }
bad()  { printf '  \033[31m✗\033[0m %s\n' "$*" >&2; }
cleanup() { [ -n "$TMP_CERT" ] && rm -f "$TMP_CERT"; }
trap cleanup EXIT

echo "DK Remote tunnel setup for $HOSTNAME_WANTED"

if ! command -v cloudflared >/dev/null 2>&1; then
  bad "cloudflared is not installed. Run the DASH Parkour setup on this Pi first."
  exit 1
fi

# Never take over the party server's address.
PARTY_HOST=""
if [ -r /etc/dash-party/setup.conf ]; then
  PARTY_HOST="$(grep -E '^PARTY_HOST=' /etc/dash-party/setup.conf | cut -d= -f2- || true)"
elif sudo -n test -r /etc/dash-party/setup.conf 2>/dev/null; then
  PARTY_HOST="$(sudo -n grep -E '^PARTY_HOST=' /etc/dash-party/setup.conf | cut -d= -f2- || true)"
fi
if [ "$HOSTNAME_WANTED" = "${PARTY_HOST:-party.digitsandkineto.com}" ]; then
  bad "$HOSTNAME_WANTED is the DASH Parkour party server. Choose another DK_REMOTE_HOSTNAME."
  exit 1
fi

# The Cloudflare login (cert.pem) from the DASH Parkour setup.
CERT=""
for candidate in "${TUNNEL_ORIGIN_CERT:-}" "$HOME/.cloudflared/cert.pem"; do
  [ -n "$candidate" ] && [ -r "$candidate" ] && { CERT="$candidate"; break; }
done
if [ -z "$CERT" ]; then
  SETUP_USER="$(sudo -n grep -sE '^SETUP_USER=' /etc/dash-party/setup.conf 2>/dev/null | cut -d= -f2- || true)"
  OTHER_HOME="$(getent passwd "${SETUP_USER:-}" 2>/dev/null | cut -d: -f6 || true)"
  if [ -n "$OTHER_HOME" ] && sudo -n test -r "$OTHER_HOME/.cloudflared/cert.pem" 2>/dev/null; then
    TMP_CERT="$(mktemp)"; chmod 600 "$TMP_CERT"
    sudo -n cat "$OTHER_HOME/.cloudflared/cert.pem" >"$TMP_CERT"
    CERT="$TMP_CERT"
  fi
fi
if [ -z "$CERT" ]; then
  bad "No Cloudflare login found (~/.cloudflared/cert.pem). Run this as the user that ran the DASH Parkour setup."
  exit 1
fi
if [ -n "$TMP_CERT" ]; then ok "Using the DASH Parkour setup user's Cloudflare login"; else ok "Using the Cloudflare login in $CERT"; fi
cf() { cloudflared tunnel --origincert "$CERT" "$@"; }

tunnel_id() {
  cf list --name "$TUNNEL" --output json 2>/dev/null |
    python3 -c 'import json,sys; d=json.load(sys.stdin) or []; print(d[0]["id"] if d else "")' 2>/dev/null || true
}

ID="$(tunnel_id)"
if [ -n "$ID" ]; then
  ok "Tunnel $TUNNEL already exists ($ID)"
else
  info "Creating tunnel $TUNNEL"
  cf create "$TUNNEL" >/dev/null
  ID="$(tunnel_id)"
  [ -n "$ID" ] || { bad "Cloudflare did not report the new tunnel."; exit 1; }
  ok "Created tunnel $TUNNEL ($ID)"
fi

# Point the address at the tunnel. Re-running is fine; an address that already
# belongs to something else is left alone.
if ROUTE="$(cf route dns "$TUNNEL" "$HOSTNAME_WANTED" 2>&1)"; then
  ok "$HOSTNAME_WANTED → tunnel $TUNNEL"
else
  if printf '%s' "$ROUTE" | grep -qi "already configured to route to your tunnel"; then
    ok "$HOSTNAME_WANTED already points at tunnel $TUNNEL"
  else
    bad "Could not point $HOSTNAME_WANTED at the tunnel:"
    printf '%s\n' "$ROUTE" | sed 's/^/      /' >&2
    bad "If that address is used by something else, pick another with DK_REMOTE_HOSTNAME=..."
    exit 1
  fi
fi

TOKEN="$(cf token "$TUNNEL" 2>/dev/null | tr -d '[:space:]')"
[ -n "$TOKEN" ] || { bad "Could not read the tunnel token (cloudflared may be too old: sudo apt upgrade cloudflared)."; exit 1; }
ok "Tunnel token ready"

cat <<EOF

Done on the Pi. On the Windows PC, open PowerShell in the DK Remote folder and paste:

  Set-Content -Path .\\remote_tunnel.json -Encoding ascii -Value '{"token":"$TOKEN","hostname":"$HOSTNAME_WANTED"}'

Then restart DK Remote. Its connection blob will stay the same from now on
(https://$HOSTNAME_WANTED). Keep that line private: the token runs the tunnel.
EOF
