#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"

if [[ "$(uname -s)" != "Darwin" ]]; then
    echo 'Run this script on a Mac.' >&2
    exit 1
fi
if ! command -v brew >/dev/null 2>&1; then
    echo 'Homebrew is required. Install it from https://brew.sh/ and rerun this script.' >&2
    exit 1
fi

# Intel Macs work too (macOS 11 or newer: the Python packages need it). An Apple
# silicon Mac with the Intel Homebrew (/usr/local, under Rosetta) gets Intel Python and
# FFmpeg, which run slower: warn about it.
macos_major="$(sw_vers -productVersion | cut -d. -f1)"
if [[ "$macos_major" -lt 11 ]]; then
    echo "This Mac has macOS $(sw_vers -productVersion). DK Remote needs macOS 11 (Big Sur) or newer." >&2
    exit 1
fi
if [[ "$(sysctl -n hw.optional.arm64 2>/dev/null || echo 0)" == "1" ]]; then
    chip='Apple silicon'
    if [[ "$(brew --prefix)" != /opt/homebrew* ]]; then
        echo "Warning: this is an Apple silicon Mac, but this Homebrew is the Intel one ($(brew --prefix))."
        echo "         Install Homebrew in /opt/homebrew (https://brew.sh/) for the full speed."
    fi
else
    chip='Intel'
fi
echo "Setting up DK Remote on an $chip Mac (macOS $(sw_vers -productVersion))."

brew install python@3.12 python-tk@3.12 ffmpeg cloudflared
# The hardware H.264 encoder (VideoToolbox) is what the host streams with. Intel Macs
# from before 2011 don't have one.
if ffmpeg -hide_banner -loglevel error -f lavfi -i testsrc=size=1280x720:rate=30 -frames:v 15 \
        -c:v h264_videotoolbox -allow_sw 0 -realtime 1 -f null - >/dev/null 2>&1; then
    echo 'Hardware H.264 encoder: ready'
else
    echo 'Warning: the hardware H.264 encoder (VideoToolbox) did not start. The host needs one;'
    echo '         Intel Macs from before 2011 do not have it. See README.md (Mac).'
fi
python312="$(brew --prefix python@3.12)/bin/python3.12"
# Homebrew's Python exposes its separately packaged tkinter only to venvs
# that include the brewed site-packages paths.
"$python312" -m venv --system-site-packages .venv
./.venv/bin/python -m pip install --upgrade pip
./.venv/bin/python -m pip install -r requirements.txt
./.venv/bin/python -c 'import tkinter; print("Tkinter ready")'
chmod +x start_mac.command

echo
echo 'Setup complete. Grant Screen & System Audio Recording and Accessibility to Terminal/Python in macOS Privacy & Security.'
echo 'Set the selected Mac display to the receiving device exact pixel size, then run ./start_mac.command.'
echo 'See README.md for virtual screen and permission instructions.'
