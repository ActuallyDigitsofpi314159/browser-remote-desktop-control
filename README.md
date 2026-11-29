# DK Remote

Stream and control a Windows or macOS desktop from a browser. The host captures a display, encodes H.264 in hardware, and sends it over WebRTC. The receiver needs no install. Windows hosts can use NVIDIA, AMD, or Intel graphics. MacBook hosts use Apple's VideoToolbox on Apple silicon or Intel.

## Quick start

### Windows host

Use Windows 10/11 with a current GPU driver and hardware H.264 encoder. In PowerShell, from this folder:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup_windows.ps1
```

The script installs Python 3.12, FFmpeg, cloudflared, and Python packages in `.venv`. It does **not** install a virtual display driver. Package installers may request administrator approval. Start the host:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\start_windows.ps1
```

Approve the Windows administrator prompt on the host PC. The Windows host and tunnel start automatically with **Capture display** set to `primary` by default. The host window shows one **Connection blob**. Copy that blob to the receiving device. Matching the host display to the receiver's pixel size in **Settings → System → Display → Display resolution** gives the sharpest picture, but other sizes still connect.

Setup reuses a working Python 3.12 (64-bit) installation. New Python installs include pip and Tcl/Tk, and omit the optional `py` launcher because DK Remote invokes `python.exe` directly. To select an existing runtime in another location, run `powershell -NoProfile -ExecutionPolicy Bypass -File .\setup_windows.ps1 -PythonPath 'C:\path\to\python.exe'`.

If Windows setup reports **1625 / organization policies**, the failing component is identified in the installer log. A per-user Python Launcher update can fail when the existing launcher is administrator assigned, rolling back the entire Python installation. The updated setup omits that optional launcher update; rerun setup after updating this repository. If another component is blocked, have the PC administrator approve its installation. `-ExecutionPolicy Bypass` controls PowerShell script execution and does not change Windows Installer policy. `start_windows.ps1` works only after setup completes and creates `.venv`.

### MacBook host (Intel or Apple silicon)

Use a macOS version supported by current Homebrew and its Python packages. The pinned PyAV wheel needs macOS 14 or newer on Apple silicon. Install [Homebrew](https://brew.sh/) first. In Terminal, from this folder:

```bash
bash setup_mac.sh
./start_mac.command
```

The script installs Python 3.12, Tk, FFmpeg, cloudflared, and Python packages in `.venv`. It does not install a virtual display app. Allow [**Screen & System Audio Recording**](https://support.apple.com/guide/mac-help/control-access-screen-system-audio-recording-mchld6aa7d23/mac) for the app running FFmpeg and [**Accessibility**](https://support.apple.com/guide/mac-help/allow-accessibility-apps-to-access-your-mac-mh43185/mac) for the app running Python (usually Terminal) in **System Settings → Privacy & Security**. Restart the host after granting permissions. The host window shows one **Connection blob** and the selected screen's native pixel size.

For a virtual screen, follow the Mac instructions below. Enter its **Mac screen index** in the host window, click **Refresh display status**, then press **Start host**. Screen index 0 is normally the built-in display. Mac system audio is optional; see the BlackHole instructions below.

### Connect from any browser device

1. Open `remote_client_low_latency.html` on the receiving device. The black terminal stays in the current tab and starts with **Welcome!**. There are no setup buttons.
2. Copy the single **Connection blob** from the Python host window and paste it into the terminal prompt. Pasting automatically opens an `about:blank` tab titled **Loading...**, unpacks the blob, and starts connecting. Legacy connection links still work. If popups are blocked, allow popups for the receiver and type `connect` or paste again.
3. Type commands and press Enter: `s` toggles sound, `a` chooses adaptive bandwidth, and `q` or `stable` chooses stable quality. Defaults are sound on and stable quality; a saved bandwidth preference is respected. `help` lists all commands, `status` shows settings, and `cancel` stops connection attempts and automatic retries.
4. Enter `es <blob>` to estimate latency without starting a stream. It runs one warm-up and five timed HTTP health requests, then reports median/best/worst round-trip time and a rough half-RTT estimate. These samples include tunnel and host processing, do not validate the access proof, and do not measure the WebRTC media route or input-to-screen latency. Pasting a complete `es <blob>` command also runs it immediately.
5. The connection terminal records decoding, host address, receiver settings, ICE candidates, signaling timing, build versions, peer state, and incoming tracks. Errors include host/tunnel/network checks and retry information. The terminal gives way to the stream when video starts playing. Hold **Alt for half a second** to show or hide the controls menu; **Diagnostics** shows stream and latency details.

Treat the connection blob or legacy link as a password: it contains the tunnel address and access proof. The blob uses zlib compression and URL-safe base64; compression does not encrypt it. The proof is checked by the host before WebRTC setup. The tunnel carries signaling; media uses the WebRTC network path. If the two networks cannot connect peer-to-peer, see [Connecting from anywhere](#connecting-from-anywhere-turn-relay).

### iPhone, iPad or Android phone

Phones and tablets get Windows as a touchscreen, sized and turned to match the device.

1. On the phone, open the host's address (the connection link, for example `https://remote.example.com/#dk1.…`) in Safari or Chrome. On a touch screen the stream opens in the same tab, and a link with the access code connects right away. Pasting the blob into the terminal also works.
2. **iPhone: tap Share → Add to Home Screen.** Opened from the Home Screen, DK Remote fills the whole screen; in a Safari tab the toolbars take some of it. iPhone Safari has no fullscreen button for web pages.
3. Your fingers are a Windows touchscreen: tap to click, drag, long-press for right-click, and two-finger scroll and pinch where apps support them. Windows shows its touch circles. Tap **⋮** at the right edge for the controls.
4. Turning the phone reconnects in a few seconds at the new orientation.
5. For text, use the Windows touch keyboard: **Settings → Time & language → Typing → Touch keyboard → Show the touch keyboard: Always** (Windows 11), or tap the keyboard icon in the taskbar.

Matching the phone's size and orientation needs the virtual display (**Capture display: virtual** or **virtual-auto**, below). With **virtual-auto**, the display manager adds the phone's size, in both orientations, to MTT's resolution list the first time, so nothing has to be added by hand. A physical monitor is fitted to the phone instead, with black bars. Windows scaling on the virtual display is set so text is readable on a phone (250% on a 3× iPhone, 150% on a 2× screen). Type `scale 200` in the receiver terminal for smaller text and more room, or `scale auto` to go back. Desktops and Chromebooks keep the scale Windows already uses.

## Display size and picture quality

The browser reports `screen.width × devicePixelRatio` and `screen.height × devicePixelRatio`, rounded to whole physical pixels. If the host display matches, the receiver uses native pixels. If it differs, the stream still connects and the receiver fits the host picture to its screen, with black space where the aspect ratios differ. Matching resolutions is recommended for the sharpest text. H.264 4:2:0 encoders normally need even encoded dimensions; an odd receiver dimension is allowed, but it cannot be an exact encoded match in this pipeline.

### Windows virtual monitor (optional)

1. To install the driver along with the host dependencies, run `powershell -NoProfile -ExecutionPolicy Bypass -File .\setup_windows.ps1 -VirtualDisplay`. If the host is already set up, you can install just the driver with `winget install --exact --id VirtualDrivers.Virtual-Display-Driver --accept-package-agreements --accept-source-agreements`. In [Virtual Driver Control](https://github.com/VirtualDrivers/Virtual-Driver-Control), add and activate **one** virtual monitor. Use Windows display mode **Extend** so the virtual desktop has its own content.
2. For the sharpest picture, add a mode whose width and height equal the **Receiver** numbers. The driver configuration is normally `C:\VirtualDisplayDriver\vdd_settings.xml`; Virtual Driver Control can edit its available resolutions. Add a refresh rate at least as high as the host's `DK_FPS` (60 by default), then apply the change.
3. Open DK Remote. Once the host starts, press **Stop host**, choose `virtual` under **Capture display**, then press **Start host**. DK Remote remembers that choice and starts with it automatically next time. It finds MttVDD by identity and selects a matching mode when available; otherwise it streams the current virtual display mode.
4. Move the apps you want to stream onto the virtual monitor. In receiver **Diagnostics**, compare **Requested → host mode** and **Resolution**. Matching sizes give the sharpest picture; a different mode still streams.

The Windows encoder order is NVIDIA NVENC, AMD AMF, Media Foundation hardware H.264, then Intel QSV. The host tries the next available encoder if one fails to start. Media Foundation can use a compatible hardware encoder on AMD or Intel systems. To choose one explicitly, set `$env:DK_ENCODER='amf'`, `'mf'`, `'qsv'`, or `'nvenc'` in PowerShell before starting. For a physical display other than the primary one, choose `manual` and set its DXGI adapter/output indexes with `DK_DISPLAY_ADAPTER_INDEX` and `DK_DISPLAY_OUTPUT_INDEX`. The `DK_CAPTURE_DISPLAY` environment variable can also select `primary`, `virtual`, or `manual` and overrides the saved host-window choice.

### Automatic virtual display (Windows, works with Sunshine)

Choose **virtual-auto** under **Capture display** and the host switches displays for you:

| | Physical monitors | MTT virtual display |
|---|---|---|
| Nobody connected | On, normal layout | Disabled; the mouse cannot reach it |
| DK Remote or Moonlight (Sunshine) connected | Off | On, at the requested resolution |
| Last connection ends | Back on | Disabled again |

A small shared component, `display_manager.py`, tracks which apps are streaming. DK Remote and Sunshine each hold a *lease*, and the layout only returns to normal when the last lease ends. Set it up once:

1. Install the MTT Virtual Display Driver (`setup_windows.ps1 -VirtualDisplay`) and add the receiver resolutions in Virtual Display Control, as above. You will not need Virtual Display Control after that.
2. In an administrator PowerShell, run `powershell -NoProfile -ExecutionPolicy Bypass -File .\install_display_manager.ps1`. It registers two scheduled tasks: the manager (at sign-in, with administrator rights, restarted if it stops) and a startup recovery task. At the end it prints the exact Sunshine commands for this folder.
3. In the Sunshine web UI, **Configuration → General → Command Preparations**, add the printed commands (*Do*: `... display_manager.py acquire sunshine`, *Undo*: `... display_manager.py release sunshine`, not elevated). Remove older commands that toggle MTT or monitors. In **Audio/Video**, set **Display Device configuration** to *Disabled* and leave **Output Name** empty: while streaming, MTT is the only display, so it is the primary one. Sunshine passes the client's resolution and frame rate to the *Do* command.
4. In DK Remote, choose **virtual-auto**, then start DK Remote and Sunshine as usual.

To test without a client, run `.\.venv\Scripts\python.exe display_manager.py test 10`. It switches to MTT and switches back after 10 seconds. `display_manager.py status` lists the monitors and the current lease holders.

**Unexpected disconnects and restarts.**

- A lease ends when its app releases it or when that app's process exits. A crashed DK Remote or Sunshine therefore returns the desktop within a few seconds.
- The streaming layout is never saved to Windows' display database, so after a restart Windows comes back with the normal layout.
- The startup task also disables the MTT device before sign-in, so the sign-in screen is always on the physical monitors.
- If the manager itself stops, the scheduled task restarts it and it restores the monitors when no lease is live.
- **Ctrl+Alt+Shift+F12** restores the physical monitors at any time and pauses switching for 5 minutes.
- If the keyboard shortcut is unavailable, restarting the PC always brings the monitors back.

`%ProgramData%\DKRemote\display\manager.log` records every switch. `config.json` in that folder can change the defaults, for example `{"disable_device_when_idle": false}` to keep the device enabled but detached.

Sunshine runs its *Undo* command when the streamed app ends, so if a Moonlight client disconnects without quitting, Sunshine's lease stays until Sunshine ends that session.

### Mac virtual screen

The host captures the selected macOS display and does not change its resolution automatically. Use a physical display, or create a virtual screen with [BetterDisplay](https://github.com/waydabber/BetterDisplay): **App menu → Tools → Displays and Virtual Screens → Create New Virtual Screen** (or **Settings → Displays → Overview**). For the sharpest image, choose or add the receiver's pixel dimensions. Check the **native pixel size** shown in DK Remote, because a macOS “looks like”/HiDPI setting can have different physical pixels. If needed, turn off HiDPI for that virtual screen and choose a native mode.

Select the virtual screen's index in DK Remote and refresh its status. The host reports the screen size at connection time and the receiver fits the picture if it differs. Arrange the virtual screen in macOS Displays settings and move the desired apps onto it. Some macOS/BetterDisplay combinations do not offer very small custom modes; an exact match may therefore be unavailable. Changing the screen or mode during a session requires reconnecting.

### Optional Mac system audio

macOS does not offer the Windows WASAPI speaker loopback used by this host. To send Mac system audio, install [BlackHole 2ch](https://github.com/ExistentialAudio/BlackHole) with `brew install --cask blackhole-2ch`, then restart the Mac if prompted. In **Audio MIDI Setup**, create a **Multi-Output Device** containing your speakers/headphones and **BlackHole 2ch**, enable drift correction for BlackHole, and select that Multi-Output Device as the Mac's sound output. [BlackHole's guide](https://github.com/ExistentialAudio/BlackHole/wiki/Getting-Started%3A-Creating-a-Multi-Output-Device) shows each step. Restart DK Remote, turn on **Send host speaker audio**, and grant Microphone access to Terminal/Python if macOS requests it. The input name defaults to `BlackHole 2ch`; set `DK_MAC_AUDIO_DEVICE` before starting if you renamed it. Without BlackHole, the host leaves Mac audio off while video and input still work.

## Latency and image quality

There is no single fixed “theoretical minimum” for an interactive stream. Capture scheduling, hardware encode and decode, network RTT/jitter, browser buffering, and display refresh each add time. Removing all buffering can cause stalls and lost frames; pushing compression harder can lower image quality. DK Remote uses native host capture, hardware H.264, no B frames, short host queues, low delay muxing, and zero-delay browser playback. **Stable quality** keeps the configured bitrate budget; **Adaptive bandwidth** can reduce it when the network cannot sustain it. For the cleanest picture, use **Sharp** in the host window and **Stable quality** in the browser.

Playback asks the browser for a zero playout delay. The browser's own WebRTC decoder shows each frame as soon as it is decoded, with no jitter smoothing, and the host encodes with its lowest-latency settings: single-pass NVENC, AMF *speed*, QSV *veryfast*. There used to be a **Standard playback** mode with up to 40 ms of smoothing and slower encoder settings; it is gone, because fast playback now matches or beats it. The one case where smoothing still helps is a stream going through a TURN relay, which adds jitter: then the receiver asks for up to 40 ms automatically (`DK_PLAYOUT_MAX_MS` changes it), and **Diagnostics → Playback** says so. Receiver buffering hints request 0 ms for video and 20 ms for audio. The zero-delay request is supported by Chrome and Edge; other browsers use their normal buffering.

Earlier builds' fast playback decoded frames in a worker with WebCodecs. Chrome hands those frames over before checking that the frames they depend on have arrived. After packet loss, frames were decoded out of order or with gaps, which caused the corruption, freezes and fallbacks. Fast playback now uses the browser decoder, which waits for complete frames.

To keep frame pacing steady at 60 FPS, the Windows host opts out of Windows' background power throttling (EcoQoS) and runs above normal priority, with 1 ms timers. It also keeps the PC from sleeping while it runs (set `DK_KEEP_AWAKE=0` to allow sleep). These changes preserve the resolution and encoder quality settings. If speaker audio is suspended, click the stream or a control once to enable it.

H.264 is lossy and normally uses 4:2:0 chroma. When display sizes differ, the receiver scales the picture to fit. The default sharp budget is 14 Mbps target / 20 Mbps peak. Higher resolutions or detailed motion can benefit from more bitrate, provided the connection has room for it. Before starting the host, for example:

```powershell
$env:DK_BITRATE='30M'; $env:DK_MAXRATE='40M'  # Windows PowerShell
```

```bash
DK_BITRATE=30M DK_MAXRATE=40M ./start_mac.command  # macOS
```

Increase both while watching **Diagnostics** for packet loss, bitrate, dropped frames, and RTT. Set `DK_FPS` no higher than the selected display's refresh rate or the receiver's display rate. For the shortest network path on a trusted LAN, start the host with `DK_BIND_HOST=0.0.0.0`. To make a LAN connection link, run `.\.venv\Scripts\python.exe -c "import remote_host; h='192.168.1.2:8765'; print('http://'+h+'/#'+remote_host.connection_code(h))"` on Windows or replace the interpreter with `./.venv/bin/python` on macOS. Replace the sample IP with the host's LAN IP. Firewall access may be needed. The cloudflared link is convenient across networks but does not guarantee a direct or low RTT media path. Zero-delay playback depends on browser support.

Diagnostics shows **Network RTT (ICE)** separately from **Control channel RTT**, which measures ping replies through the host application. Compare both when investigating unexpectedly high RTT, including on a home network. **Receive → display** uses the browser's own timing. Diagnostics cannot directly measure capture and encode or true input-to-pixel latency; that needs an external high-speed camera or similar timing setup. The practical goal is the lowest measured latency at a resolution and bitrate the connection holds without visible quality loss or frame drops.

### Keeping the tunnel up

The host now restarts `cloudflared` when it exits, waiting 2–30 seconds between attempts. After repeated failures it switches from QUIC to HTTP/2. It also runs cloudflared with `--no-autoupdate`, because cloudflared's self-updater exits after updating and expects a service manager to restart it. Every 30 seconds the host checks its own `/health` through the tunnel and restarts a tunnel that stopped answering.

A quick tunnel (`*.trycloudflare.com`) needs no setup, but it gets a new address each time it restarts, so the receiver then needs the new connection blob. **Optional upgrade:** a named tunnel on a domain you manage in Cloudflare keeps one address forever. Without `remote_tunnel.json`, DK Remote keeps using quick tunnels.

**From a Pi set up for the DASH Parkour party server** (it already has a Cloudflare login), run once on the Pi:

```bash
curl -fsSL https://raw.githubusercontent.com/ActuallyDigitsofpi314159/browser-remote-desktop-control/main/setup_remote_tunnel.sh | bash
```

It creates the tunnel `dk-remote` and points `remote.<your domain>` at it, without touching the party server's address. It ends by printing a PowerShell command for the DK Remote folder on the PC, which copies the token over SSH (it asks for the Pi's password). Restart DK Remote afterwards. The tunnel runs from the PC, and the Pi only did the setup. On another Linux machine with `cloudflared tunnel login` done, set `DK_REMOTE_HOSTNAME=remote.yourdomain.com` before running it.

**With a Pi backup (recommended if this PC's internet drops sometimes).** Instead of the two steps above, run this once in an administrator PowerShell in the DK Remote folder:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup_pi_relay.ps1 -Pi you@yourpi.local -Hostname remote.yourdomain.com
```

It does the Pi setup over SSH, copies the token, and also runs a backup connector for the same tunnel on the Pi. Cloudflare sends new connections to whichever connector is online. While the PC's internet is down they arrive through the Pi, which forwards them over the home network; established streams are unaffected. A Windows Firewall rule lets only the Pi reach DK Remote on port 8765. Give both devices fixed addresses in your router, or rerun the script if one changes. Add `-Overwrite` if the address still points at a DK Remote tunnel you deleted.

The relay carries only connection setup. Video still goes directly between the devices, so while the PC is offline, new streams work for receivers on the same home network.

**By hand, in the Cloudflare dashboard:**

1. In the Cloudflare dashboard, **Zero Trust → Networks → Tunnels → Create a tunnel** (Cloudflared). Copy the tunnel token.
2. Add a public hostname, for example `remote.example.com`, with service `http://127.0.0.1:8765`.
3. Create `remote_tunnel.json` next to `remote_host.py` containing `{"token": "<tunnel token>", "hostname": "remote.example.com"}`. It is ignored by git; keep it private, because the token runs your tunnel. Alternatively set `DK_TUNNEL_TOKEN` and `DK_TUNNEL_HOSTNAME`.

The connection blob then stays the same across tunnel and host restarts. `DK_TUNNEL_PROTOCOL=http2` forces HTTP/2 from the start.

### Connecting from anywhere (TURN relay)

The tunnel carries only the one-time connection setup. Video, audio and input travel directly between the two devices over WebRTC (peer to peer, found with STUN). Some networks can't connect directly to each other, mostly phones on mobile data and strict school or hotel Wi-Fi. The receiver then says **ICE failed**. A TURN relay fixes that: the stream goes through the relay, but only when direct fails, so home and LAN streams stay direct.

**Optional upgrade, with Cloudflare's TURN service** (1,000 GB a month free, then $0.05 per GB; a 60 fps stream uses roughly 5–9 GB an hour, and only relayed streams count):

1. In the Cloudflare dashboard, open **Realtime** (it may still be called **Calls**) → **TURN Server** → **Create**. Keep the page with the **Turn Token ID** and **API Token** open.
2. In the DK Remote folder on the PC, run `powershell -NoProfile -ExecutionPolicy Bypass -File .\setup_turn.ps1` and paste the two values. It checks them with Cloudflare and saves `remote_turn.json`, which is ignored by git. Keep it private.
3. Restart DK Remote. The host window shows **TURN relay: Cloudflare TURN**. Receivers get short-lived relay logins from the host (the API token never leaves the PC). **Diagnostics → Connection path** shows `relay` when a stream uses it.

Any other TURN server works too: put `{"iceServers": [{"urls": ["turn:turn.example.com:3478"], "username": "…", "credential": "…"}]}` in `remote_turn.json`.

**Why not the Raspberry Pi?** The Pi sits behind the same home router as the PC, so a phone on mobile data can't reach it any better than it reaches the PC. It could only relay with ports forwarded on the router to a TURN server on the Pi, and the stream would then cross your home upload twice. Cloudflare's relay needs no router changes and runs close to both ends. The Pi stays useful as the tunnel's backup connector (above), which carries connection setup while the PC's own connection is down.

## Troubleshooting

- **Tunnel unavailable or host is down:** Check that DK Remote is running and showing a fresh connection blob. Paste it into the HTML receiver terminal. The log shows connection progress and retry details; type `cancel` to stop retrying. `es <blob>` checks host reachability and HTTP latency without starting a stream.
- **Connection link rejected:** Copy a fresh connection blob from the host window. It contains the access proof; no separate secret entry is needed.
- **Windows: picture is scaled:** Match the primary display to the receiver's width and height for sharper text, or use the optional virtual monitor. A mismatch still streams.
- **Windows: virtual display not found:** Activate one MttVDD monitor in Virtual Driver Control. If its exact mode is unavailable, the host streams its current mode.
- **Mac: picture is scaled:** Read the native pixel size in the host window and select a matching mode for sharper text. HiDPI “looks like” values are not the native pixel count.
- **Mac: blank or black capture / input ignored:** Grant Screen & System Audio Recording and Accessibility in Privacy & Security to Terminal, Python, and FFmpeg as listed, then restart the host/Terminal.
- **Encoder failed:** Check `ffmpeg -hide_banner -encoders` for `h264_nvenc`, `h264_amf`, `h264_mf`, `h264_qsv`, or `h264_videotoolbox`. Update the GPU driver or FFmpeg. The host logs each attempt and rejects software fallback.
- **Connection fails after signaling (ICE failed):** the networks could not connect peer-to-peer. Set up the [TURN relay](#connecting-from-anywhere-turn-relay). The tunnel only carries signaling.
- **Phone shows black bars or the wrong orientation:** use Capture display **virtual-auto** (or **virtual** with the phone's size added in MTT), and open DK Remote from the Home Screen.
- **Touch does nothing in one app:** apps running as administrator only accept touch from a host that also runs as administrator.
- **Physical monitors stay off:** press **Ctrl+Alt+Shift+F12**, or restart the PC; see `%ProgramData%\DKRemote\display\manager.log`.
- **virtual-auto cannot find MTT:** check that the driver shows in Device Manager under Display adapters, and run `display_manager.py status` from this folder.
- **Choppy video:** Check Diagnostics for lost packets, queue skips, bitrate, and decode time. Try the direct LAN path, or lower `DK_BITRATE`/`DK_MAXRATE` if the network is saturated. Lowering bitrate can reduce image quality.

The host keeps its underlying secret in `remote_secret.txt` and UI choices, including the Windows display choice, in `remote_settings.json`. Keep the secret and every connection link private. Python packages install into `.venv` in this folder.
