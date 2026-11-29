#!/usr/bin/env bash
# Optional upgrade for DK Remote: a media relay (TURN) on a Raspberry Pi at home.
# setup_pi_relay.ps1 on the PC runs this over SSH; it can also run by hand.
#
# With it, the PC sends its video to the Pi over the home network and the Pi
# forwards it to the receiver. That helps when:
#   - the receiver's network can't link to the PC directly (phones on mobile
#     data, strict Wi-Fi), and
#   - the PC's own internet connection is unreliable but the Pi's isn't.
#
# It is a separate relay from the DASH Parkour one (that one is limited to game
# traffic) and does not change it:
#   - its own coturn instance (service dk-remote-turn) on port 3490, listening
#     only on the home network, so only devices at home can log in;
#   - relay ports 49210-49250 (UDP) opened on the router with UPnP, so the
#     receiver can reach it (it never relays into the home network);
#   - a check every 15 minutes keeps the router ports open and follows the home
#     internet address when it changes.
# The login secret is in /etc/dk-remote-turn (root only) and in
# ~/.dk-remote-turn-secret for the PC setup to copy.
#
# Turn it off: sudo systemctl disable --now dk-remote-turn dk-remote-turn-check.timer

set -euo pipefail

PORT="${DK_TURN_PORT:-3490}"
PMIN=49210
PMAX=49250
DIR=/etc/dk-remote-turn
CHECK=/usr/local/sbin/dk-remote-turn-check

ok()   { printf '  \033[32m✓\033[0m %s\n' "$*"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$*"; }
bad()  { printf '  \033[31m✗\033[0m %s\n' "$*" >&2; }

echo "DK Remote media relay on this Pi"
sudo -v </dev/tty

if ! command -v turnserver >/dev/null 2>&1 || ! command -v upnpc >/dev/null 2>&1; then
  had_coturn=0
  command -v turnserver >/dev/null 2>&1 && had_coturn=1
  echo "  Installing coturn and miniupnpc..."
  sudo env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends coturn miniupnpc >/dev/null 2>&1 ||
    { sudo apt-get update >/dev/null 2>&1 &&
      sudo env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends coturn miniupnpc >/dev/null 2>&1; } ||
    { bad "Couldn't install coturn (check the Pi's internet and try again)."; exit 1; }
  # The package's own service is DASH Parkour's relay when that is set up
  # (dash-party turn pi). If it wasn't installed before, keep it off.
  if [ "$had_coturn" = 0 ]; then sudo systemctl disable --now coturn >/dev/null 2>&1 || true; fi
fi
ok "coturn $(turnserver --version 2>/dev/null | head -n1 | tr -d '\r' || echo installed)"

sudo install -d -m 750 -o root -g turnserver "$DIR"
if ! sudo test -s "$DIR/secret"; then
  head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n' | sudo tee "$DIR/secret" >/dev/null
  sudo chmod 600 "$DIR/secret"
fi
sudo cat "$DIR/secret" >"$HOME/.dk-remote-turn-secret"
chmod 600 "$HOME/.dk-remote-turn-secret"

# The check writes the config for the current addresses, keeps the router's
# ports open, and restarts the relay when the home address changes.
sudo tee "$CHECK" >/dev/null <<'CHECKEOF'
#!/usr/bin/env bash
# dk-remote-turn-check [--config-only]: written by setup_pi_turn.sh (DK Remote)
set -u
DIR=/etc/dk-remote-turn
PORT=__PORT__
PMIN=__PMIN__
PMAX=__PMAX__
lan="$(ip route get 1.1.1.1 2>/dev/null | awk '{for (i = 1; i <= NF; i++) if ($i == "src") { print $(i + 1); exit }}')"
pub="$(curl -fsS -m 8 https://api.ipify.org 2>/dev/null || curl -fsS -m 8 https://ifconfig.me/ip 2>/dev/null || true)"
if [ -z "$lan" ] || ! printf '%s' "$pub" | grep -qE '^[0-9]+(\.[0-9]+){3}$'; then
  echo "dk-remote-turn: no network yet (lan=$lan pub=$pub)"; exit 0
fi
secret="$(cat "$DIR/secret")"
cat >"$DIR/turnserver.conf.new" <<CONFEOF
# DK Remote media relay (written by dk-remote-turn-check)
listening-port=$PORT
listening-ip=$lan
relay-ip=$lan
external-ip=$pub/$lan
min-port=$PMIN
max-port=$PMAX
fingerprint
use-auth-secret
static-auth-secret=$secret
realm=dkremote
no-tls
no-dtls
no-cli
no-tcp-relay
no-multicast-peers
no-rfc5780
user-quota=6
total-quota=12
stale-nonce=600
# Receivers are outside the home; never relay into it.
denied-peer-ip=0.0.0.0-0.255.255.255
denied-peer-ip=10.0.0.0-10.255.255.255
denied-peer-ip=100.64.0.0-100.127.255.255
denied-peer-ip=127.0.0.0-127.255.255.255
denied-peer-ip=169.254.0.0-169.254.255.255
denied-peer-ip=172.16.0.0-172.31.255.255
denied-peer-ip=192.168.0.0-192.168.255.255
denied-peer-ip=$pub
denied-peer-ip=::1
denied-peer-ip=fc00::-fdff:ffff:ffff:ffff:ffff:ffff:ffff:ffff
denied-peer-ip=fe80::-febf:ffff:ffff:ffff:ffff:ffff:ffff:ffff
syslog
simple-log
CONFEOF
chgrp turnserver "$DIR/turnserver.conf.new"; chmod 640 "$DIR/turnserver.conf.new"
changed=0
if ! cmp -s "$DIR/turnserver.conf.new" "$DIR/turnserver.conf" 2>/dev/null; then
  mv "$DIR/turnserver.conf.new" "$DIR/turnserver.conf"; changed=1
else
  rm -f "$DIR/turnserver.conf.new"
fi
printf '{"lan":"%s","pub":"%s","port":%s}\n' "$lan" "$pub" "$PORT" >"$DIR/state.json"
[ "${1:-}" = --config-only ] && exit 0
args=""
for p in $(seq "$PMIN" "$PMAX"); do args="$args $p UDP"; done
# shellcheck disable=SC2086
if timeout 60 upnpc -e "DK Remote relay" -r $args >/dev/null 2>&1 &&
   timeout 20 upnpc -l 2>/dev/null | grep -qE "UDP +$PMAX->$lan:$PMAX "; then
  echo ok >"$DIR/upnp"
else
  echo no >"$DIR/upnp"
fi
if [ "$changed" = 1 ] && systemctl is-active --quiet dk-remote-turn; then
  systemctl restart dk-remote-turn
fi
CHECKEOF
sudo sed -i "s/__PORT__/$PORT/; s/__PMIN__/$PMIN/; s/__PMAX__/$PMAX/" "$CHECK"
sudo chmod 755 "$CHECK"

sudo tee /etc/systemd/system/dk-remote-turn.service >/dev/null <<EOF
[Unit]
Description=DK Remote media relay (coturn, home network only)
After=network-online.target
Wants=network-online.target

[Service]
ExecStartPre=+$CHECK --config-only
ExecStart=$(command -v turnserver) -c $DIR/turnserver.conf --pidfile /run/dk-remote-turn/turnserver.pid
User=turnserver
Group=turnserver
RuntimeDirectory=dk-remote-turn
NoNewPrivileges=yes
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
sudo tee /etc/systemd/system/dk-remote-turn-check.service >/dev/null <<EOF
[Unit]
Description=DK Remote media relay: router ports and home address
After=network-online.target

[Service]
Type=oneshot
ExecStart=$CHECK
EOF
sudo tee /etc/systemd/system/dk-remote-turn-check.timer >/dev/null <<EOF
[Unit]
Description=DK Remote media relay check every 15 minutes

[Timer]
OnBootSec=1min
OnUnitActiveSec=15min

[Install]
WantedBy=timers.target
EOF

sudo systemctl daemon-reload
sudo "$CHECK" --config-only
sudo systemctl enable --now dk-remote-turn.service >/dev/null 2>&1
sudo systemctl restart dk-remote-turn.service
echo "  Opening the relay ports on the router (UPnP, up to a minute)..."
sudo "$CHECK"
sudo systemctl enable --now dk-remote-turn-check.timer >/dev/null 2>&1

sleep 1
if systemctl is-active --quiet dk-remote-turn; then
  ok "Relay running on $(sudo sed -n 's/.*"lan":"\([^"]*\)".*/\1/p' "$DIR/state.json"):$PORT (home network only)"
else
  bad "The relay didn't start. See: journalctl -u dk-remote-turn -n 30"; exit 1
fi
lan="$(sudo sed -n 's/.*"lan":"\([^"]*\)".*/\1/p' "$DIR/state.json")"
pub="$(sudo sed -n 's/.*"pub":"\([^"]*\)".*/\1/p' "$DIR/state.json")"
router="$(timeout 20 upnpc -s 2>/dev/null | awk -F'= ' '/ExternalIPAddress/ {print $2; exit}' | tr -d '[:space:]' || true)"
if [ "$(sudo cat "$DIR/upnp")" = ok ]; then
  ok "Router ports $PMIN-$PMAX (UDP) open for the relay"
else
  warn "The router didn't open the relay ports by itself (UPnP is off or unsupported)."
  warn "In the router's port forwarding page, add: UDP $PMIN-$PMAX -> $lan (same ports)."
fi
if [ -n "$router" ] && [ "$router" != "$pub" ]; then
  warn "The router's internet address ($router) isn't your public address ($pub):"
  warn "your provider shares one address between homes, so receivers can't reach a relay at home."
  warn "Use a Cloudflare relay instead (README: Connecting from anywhere)."
fi
echo "DK_TURN_READY lan=$lan port=$PORT"
