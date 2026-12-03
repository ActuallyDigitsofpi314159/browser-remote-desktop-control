#!/usr/bin/env bash
# Optional upgrade for DK Remote: a permanent Cloudflare tunnel address for the
# Windows host. Without it DK Remote uses a free quick tunnel and needs no setup.
#
# For a Pi that already has a Cloudflare login from the DASH Parkour setup.
# Run once on the Pi (no questions asked; safe to run again):
#   curl -fsSL https://raw.githubusercontent.com/ActuallyDigitsofpi314159/browser-remote-desktop-control/main/setup_remote_tunnel.sh | bash
#
# It creates the tunnel "dk-remote", points remote.<your domain> at it, and
# prints a command for PowerShell in the DK Remote folder on the PC. The tunnel
# then runs from the PC. The party server's address is not touched.
#
# The domain comes from the DASH Parkour setup. Without that setup, choose the
# address yourself (note the variable goes after the pipe):
#   curl -fsSL .../setup_remote_tunnel.sh | DK_REMOTE_HOSTNAME=remote.example.com bash
#
# More options, also placed right before "bash":
#   DK_REMOTE_OVERWRITE=1    take over the address if it still points at an old,
#                            deleted DK Remote tunnel
#   DK_RELAY_TARGET=192.168.1.20  also run a backup connector on this Pi that
#                            forwards to DK Remote at that LAN address, so new
#                            connections still work while the PC's internet is
#                            down (setup_pi_relay.ps1 on the PC sets this up)

set -eEuo pipefail

TUNNEL="${DK_REMOTE_TUNNEL:-dk-remote}"
TMP_CERT=""

ok()   { printf '  \033[32m✓\033[0m %s\n' "$*"; }
info() { printf '  · %s\n' "$*"; }
bad()  { printf '  \033[31m✗\033[0m %s\n' "$*" >&2; }
# (an if, not "[ ... ] && rm": with set -e the false test became the script's exit
# code, so a setup that had worked reported failure and setup_pi_relay.ps1 stopped)
cleanup() { if [ -n "$TMP_CERT" ]; then rm -f "$TMP_CERT"; fi; }
trap cleanup EXIT
# Anything that fails without its own message says what it was.
# ($BASH_COMMAND is the command as written: variables such as the token are not expanded.)
trap 'bad "Stopped on line $LINENO of setup_remote_tunnel.sh: $BASH_COMMAND (exit code $?)"' ERR

if ! command -v cloudflared >/dev/null 2>&1; then
  bad "cloudflared is not installed. Run the DASH Parkour setup on this Pi first."
  exit 1
fi

# The DASH Parkour setup records the domain and the party server's address.
# /etc/dash-party is readable only by root, so this may ask for the Pi password.
setup_value() {
  local conf=/etc/dash-party/setup.conf
  if [ -r "$conf" ]; then grep -E "^$1=" "$conf" | cut -d= -f2- || true
  elif sudo test -e "$conf" </dev/tty 2>/dev/null; then sudo grep -E "^$1=" "$conf" </dev/tty | cut -d= -f2- || true; fi
}
DOMAIN="$(setup_value DOMAIN)"
PARTY_HOST="$(setup_value PARTY_HOST)"
HOSTNAME_WANTED="${DK_REMOTE_HOSTNAME:-${DOMAIN:+remote.$DOMAIN}}"
if [ -z "$HOSTNAME_WANTED" ]; then
  bad "No domain found. Run it as: curl -fsSL <script URL> | DK_REMOTE_HOSTNAME=remote.yourdomain.com bash"
  exit 1
fi
echo "DK Remote tunnel setup for $HOSTNAME_WANTED"

# Never take over the party server's address.
if [ -n "$PARTY_HOST" ] && [ "$HOSTNAME_WANTED" = "$PARTY_HOST" ]; then
  bad "$HOSTNAME_WANTED is the DASH Parkour party server. Choose another DK_REMOTE_HOSTNAME."
  exit 1
fi

# The Cloudflare login (cert.pem) from the DASH Parkour setup.
CERT=""
for candidate in "${TUNNEL_ORIGIN_CERT:-}" "$HOME/.cloudflared/cert.pem"; do
  [ -n "$candidate" ] && [ -r "$candidate" ] && { CERT="$candidate"; break; }
done
if [ -z "$CERT" ]; then
  SETUP_USER="$(setup_value SETUP_USER)"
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
# belongs to something else is left alone unless DK_REMOTE_OVERWRITE=1.
ROUTE_ARGS=()
[ "${DK_REMOTE_OVERWRITE:-}" = 1 ] && ROUTE_ARGS=(--overwrite-dns)
if ROUTE="$(cf route dns ${ROUTE_ARGS[@]+"${ROUTE_ARGS[@]}"} "$TUNNEL" "$HOSTNAME_WANTED" 2>&1)"; then
  ok "$HOSTNAME_WANTED → tunnel $TUNNEL"
else
  if printf '%s' "$ROUTE" | grep -qi "already configured to route to your tunnel"; then
    ok "$HOSTNAME_WANTED already points at tunnel $TUNNEL"
  else
    bad "Could not point $HOSTNAME_WANTED at the tunnel:"
    printf '%s\n' "$ROUTE" | sed 's/^/      /' >&2
    if printf '%s' "$ROUTE" | grep -qi "already exists"; then
      bad "The address still has a DNS record. If it was an earlier DK Remote tunnel you deleted,"
      bad "run again with DK_REMOTE_OVERWRITE=1 right before \"bash\". Otherwise pick another DK_REMOTE_HOSTNAME."
    else
      bad "If that address is used by something else, pick another with DK_REMOTE_HOSTNAME=..."
    fi
    exit 1
  fi
fi

TOKEN="$(cf token "$TUNNEL" 2>/dev/null | tr -d '[:space:]' || true)"
[ -n "$TOKEN" ] || { bad "Could not read the tunnel token (cloudflared may be too old: sudo apt upgrade cloudflared)."; exit 1; }
ok "Tunnel token ready"

# Backup connector: a second connector for the same tunnel. Cloudflare sends new
# connections to whichever connector is online, so when the PC's internet drops,
# they arrive here and go on to the PC over the home network.
if [ -n "${DK_RELAY_TARGET:-}" ]; then
  if ! printf '%s' "$DK_RELAY_TARGET" | grep -qE '^[A-Za-z0-9.-]+(:[0-9]{1,5})?$'; then
    bad "DK_RELAY_TARGET must look like 192.168.1.20 or 192.168.1.20:8765"; exit 1
  fi
  TARGET="$DK_RELAY_TARGET"
  case "$TARGET" in *:*) ;; *) TARGET="$TARGET:8765" ;; esac
  CF_BIN="$(command -v cloudflared)"
  sudo install -d -m 700 /etc/dk-remote-relay </dev/tty
  printf 'TUNNEL_TOKEN=%s\n' "$TOKEN" | sudo tee /etc/dk-remote-relay/env >/dev/null
  sudo chmod 600 /etc/dk-remote-relay/env
  sudo tee /etc/systemd/system/dk-remote-relay.service >/dev/null <<UNIT
[Unit]
Description=DK Remote backup tunnel connector (forwards to the PC at $TARGET)
After=network-online.target
Wants=network-online.target

[Service]
EnvironmentFile=/etc/dk-remote-relay/env
ExecStart=$CF_BIN --no-autoupdate tunnel --url http://$TARGET run
Restart=always
RestartSec=5
DynamicUser=yes

[Install]
WantedBy=multi-user.target
UNIT
  sudo systemctl daemon-reload
  sudo systemctl enable dk-remote-relay.service >/dev/null 2>&1
  sudo systemctl restart dk-remote-relay.service
  sleep 3
  if systemctl is-active --quiet dk-remote-relay.service; then
    ok "Backup connector running on this Pi → http://$TARGET"
  else
    bad "The backup connector did not start (see: journalctl -u dk-remote-relay)"
  fi
fi
# setup_pi_relay.ps1 fetches the token itself; it does not need the text below.
[ -n "${DK_QUIET:-}" ] && exit 0

cat <<EOF

Done on the Pi. On the Windows PC, open PowerShell in the DK Remote folder and
run this. It asks for the Pi's password once and copies the token over SSH:

  \$t = ssh $(whoami)@$(hostname -s).local cloudflared tunnel token $TUNNEL; Set-Content .\\remote_tunnel.json -Encoding ascii -Value ('{"token":"' + ((\$t -join '') -replace '\\s','') + '","hostname":"$HOSTNAME_WANTED"}')

Or paste the token yourself:

  Set-Content -Path .\\remote_tunnel.json -Encoding ascii -Value '{"token":"$TOKEN","hostname":"$HOSTNAME_WANTED"}'

Then restart DK Remote. Its connection blob will stay the same from now on
(https://$HOSTNAME_WANTED). Keep the token private: it runs the tunnel.
EOF
