#!/usr/bin/env bash
# DK Remote: internet backup for the PC, on the Raspberry Pi.
#
# When the PC's own new connections stop working (while old ones carry on), its
# watcher (pi_internet.py) points Windows at a small web proxy on this Pi, so new
# connections (gmail.com in the browser, apps that follow Windows' proxy setting)
# are made by the Pi and handed to the PC. It switches back by itself.
#
# This installs tinyproxy, listening on the home network only, and lets only the
# PC use it. Run by setup_pi_relay.ps1 on the PC:
#   curl -fsSL .../setup_pi_internet.sh | DK_PC_IP=192.168.1.20 bash
set -euo pipefail

ok() { printf '  \033[32m✓\033[0m %s\n' "$1"; }
bad() { printf '  \033[31m✗\033[0m %s\n' "$1" >&2; }

PC="${DK_PC_IP:-}"
PORT="${DK_PROXY_PORT:-3128}"
valid_ip() { [[ "$1" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]]; }
if ! valid_ip "$PC"; then bad "DK_PC_IP must be the PC's home-network address (e.g. 192.168.1.20)."; exit 1; fi
if ! [[ "$PORT" =~ ^[0-9]{2,5}$ ]]; then bad "DK_PROXY_PORT must be a port number."; exit 1; fi

# The Pi's own address on the home network (the side the PC reaches it on).
LAN="$(ip route get "$PC" 2>/dev/null | awk '{for (i = 1; i <= NF; i++) if ($i == "src") { print $(i + 1); exit }}')"
if ! valid_ip "${LAN:-}"; then bad "Couldn't tell which address this Pi uses to reach $PC."; exit 1; fi

echo "Internet backup for the PC ($PC) through this Pi ($LAN:$PORT)"
if ! command -v tinyproxy >/dev/null 2>&1; then
  sudo apt-get update -qq >/dev/null
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq tinyproxy >/dev/null ||
    { bad "Couldn't install tinyproxy (check the Pi's internet and try again)."; exit 1; }
fi
ok "tinyproxy installed"

# Only the PC (and the Pi itself, for the check below). No ConnectPort lines:
# HTTPS and other ports may all go through. No Via header: sites see a normal visit.
sudo tee /etc/tinyproxy/tinyproxy.conf >/dev/null <<EOF
# DK Remote: internet backup for the PC $PC (setup_pi_internet.sh). Rerun the setup to change it.
User tinyproxy
Group tinyproxy
Port $PORT
Listen $LAN
Timeout 600
MaxClients 300
Allow 127.0.0.1
Allow $LAN
Allow $PC
DisableViaHeader Yes
LogLevel Warning
LogFile "/var/log/tinyproxy/tinyproxy.log"
PidFile "/run/tinyproxy/tinyproxy.pid"
EOF
if command -v ufw >/dev/null 2>&1 && sudo ufw status 2>/dev/null | grep -q '^Status: active'; then
  sudo ufw allow from "$PC" to any port "$PORT" proto tcp >/dev/null
  ok "Firewall (ufw): the PC may use port $PORT"
fi
sudo systemctl enable tinyproxy >/dev/null 2>&1 || true
sudo systemctl restart tinyproxy
sleep 1
if ! systemctl is-active --quiet tinyproxy; then
  bad "tinyproxy didn't start: sudo journalctl -u tinyproxy -n 30"; exit 1
fi
ok "Proxy running on $LAN:$PORT (only $PC may use it)"

# Check it can reach the internet (through itself, as the PC will).
code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 -x "http://$LAN:$PORT" https://www.google.com/generate_204 || true)"
if [ "$code" = "204" ]; then
  ok "Checked: the Pi fetched a page through the proxy"
else
  bad "The proxy runs, but fetching a page through it failed (code ${code:-none}). Check the Pi's internet."
  exit 1
fi
echo "PROXY=$LAN:$PORT"
