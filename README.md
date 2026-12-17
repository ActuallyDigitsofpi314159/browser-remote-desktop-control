# DK Remote

Stream and control a Windows or macOS desktop from a web browser, with low latency at up to 60 FPS. The receiver is a single HTML page with nothing to install, so it works on Chromebooks, other computers, phones and tablets.

- **Host:** captures a display, encodes H.264 on the graphics card (NVIDIA, AMD or Intel on Windows; VideoToolbox on Macs) and sends it over WebRTC with speaker audio.
- **Receiver:** keyboard, mouse (including a locked "game mouse"), scrolling, and on phones and tablets a real Windows touchscreen.
- **Connection:** a Cloudflare tunnel carries the setup, so no router changes are needed. Video goes directly between the two devices when the networks allow it, or through a relay when they don't.

## Contents

- [Quick start](#quick-start)
- [Phones and tablets](#phones-and-tablets)
- [Choosing what to stream](#choosing-what-to-stream)
- [Connecting from outside your home](#connecting-from-outside-your-home)
- [Latency and picture quality](#latency-and-picture-quality)
- [Settings](#settings)
- [Troubleshooting](#troubleshooting)
- [Updating, files and tests](#updating-files-and-tests)

## Quick start

### 1. Set up the host

**Windows 10 or 11** (with a current graphics driver). In PowerShell, in this folder:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup_windows.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\start_windows.ps1
```

Setup installs Python 3.12, FFmpeg, cloudflared and the Python packages (in `.venv`). It reuses a working 64-bit Python 3.12; to point it at another one, add `-PythonPath 'C:\path\to\python.exe'`. Add `-VirtualDisplay` to also install the virtual display driver ([below](#windows-virtual-display)). Approve the administrator prompt when the host starts: it needs administrator rights to control elevated apps.

**Mac** (Apple silicon, or an Intel Mac from 2011 or later; macOS 11 or newer). Install [Homebrew](https://brew.sh/), then in Terminal, in this folder:

```bash
bash setup_mac.sh
./start_mac.command
```

In **System Settings → Privacy & Security**, allow [Screen & System Audio Recording](https://support.apple.com/guide/mac-help/control-access-screen-system-audio-recording-mchld6aa7d23/mac) for the app that runs FFmpeg and [Accessibility](https://support.apple.com/guide/mac-help/allow-accessibility-apps-to-access-your-mac-mh43185/mac) for the app that runs Python (usually Terminal), then restart the host.

The host window shows a **Connection blob**. Treat it like a password: it contains the host's address and access code.

**One window:** the host's log is on the right of the host window (**Copy log** copies it for a bug report; it is also kept in `%LOCALAPPDATA%\DKRemote\host.log`, or `~/Library/Logs/DKRemote/host.log` on a Mac). On Windows, `start_windows.ps1` starts the host without a console window (`$env:DK_CONSOLE='1'` brings the console back). Under the display, the **Internet** line says whether this PC's internet goes direct or **through the Pi** (the internet backup from `setup_pi_relay.ps1`).

**Updating:** press **Update** in the host window. It runs `git pull`, installs new Python packages if `requirements.txt` changed, and starts the host again by itself. A receiver on a fixed address (named tunnel) reconnects on its own; with a quick tunnel, copy the new blob. The button also says when GitHub has a newer version (it checks every 30 minutes).

### 2. Connect

1. Open `remote_client_low_latency.html` on the receiving device, or open the host's address in a browser (the host serves the page itself).
2. Paste the connection blob into **Connection code** and press **Connect**. The page remembers it, so next time just press **Connect**.
   - Opened from a web address (such as the host's own address), the stream plays in the same tab, fullscreen on a computer.
   - Opened inside an HTML editor's preview or from a local file, it opens a new tab titled **Loading...** (allow pop-ups if asked).
3. Open the menu with **⋮** at the top right (on touch screens, at the right edge). **Diagnostics** in the menu shows the connection path, latency, frame rate and bitrate.

**Settings** on the connect page has sound, bandwidth (stable or adaptive), Windows text size, video decoder, frame rate, a connection speed test, and **Show the ⋮ menu button**. With the button off, open the menu by holding **Alt** for half a second, or by touching the screen with four fingers.

## Phones and tablets

On an iPhone, iPad or Android device, Windows behaves like a touchscreen. The stream matches the device's resolution and turns with it.

- **Touch:** tap to click, drag, long-press for right-click, and two-finger scroll and pinch where apps support them.
- **Rotation:** turn the device and Windows turns with it (with **virtual-auto**). The first time a device turns to a new size, the virtual display learns that size and the stream reconnects once; after that it turns without reconnecting.
- **Screen edges:** the stream stays inside the safe area, clear of the rounded corners, the camera cut-out and the home bar, so nothing is hidden and taps land where they look. Windows gets exactly that size, so nothing is squashed; the edges stay black.
- **Text size:** Windows scaling on the streamed display is raised so text is readable (250% on a 3× iPhone, 150% on a 2× screen). For smaller text and more room, choose a size under **Settings → Windows text size** before connecting. Sizes under 100% (down to 25%) go below Windows' own smallest scale: Windows runs at a higher resolution (at 100%) and the picture is shrunk to fit, so 50% on a 1280×720 Chromebook gives Windows 2560×1440. The size is capped at 4096×2304, which encoders can take, so on bigger screens the smallest choices look the same (25% on 1280×720 comes out at about 31%). The PC does a little more work at these sizes. Computers and Chromebooks get their own screen's scale (100% on an ordinary screen, 200% on a 2× laptop), so a phone's 250% doesn't carry over to them; the same setting changes it.
- **Tablet posture:** while a phone or tablet streams, Windows is told it's a tablet, like a 2-in-1 with its keyboard folded away, so it uses its touch-friendly taskbar and spacing. It goes back a few seconds after the stream ends. Some desktop PCs ignore it. The setting needs administrator rights, so the display manager makes the change (install it with `install_display_manager.ps1`). Turn it off with `DK_TABLET_POSTURE=0`.
- **Typing:** use the Windows touch keyboard. In Windows 11, set **Settings → Time & language → Typing → Touch keyboard → Show the touch keyboard** to **Always**.
- **Opening it:** open the host's address (your tunnel address) and paste the blob once. Opened from the Home Screen icon (below), it then connects by itself every time.

**Fullscreen on iPhone:** Safari on iPhone can't make web pages fullscreen. Instead, open the host's address and tap **Share → Add to Home Screen**, then paste the blob once in the app it opens (it keeps its own storage, separate from Safari's). Opened from that icon, DK Remote fills the screen, apart from the status bar in portrait. iPads and Android phones also have the **Fullscreen** control.

Matching the device's size and orientation needs the Windows virtual display with **virtual-auto** ([below](#automatic-switching-virtual-auto)). It adds the device's resolutions by itself. On a physical monitor, the picture is fitted to the phone with black bars.

## Choosing what to stream

Pick the display under **Capture display** in the host window. The choice is remembered.

| Choice | Streams |
|---|---|
| `primary` | The main Windows display (the default without the MTT driver) |
| `virtual` | The MTT virtual display, while your monitors stay as they are |
| `virtual-auto` | The MTT virtual display at the receiver's exact resolution, turned on only while someone is connected, with the physical monitors off (the default once the MTT driver is installed) |
| `manual` | A specific display (`DK_DISPLAY_ADAPTER_INDEX`, `DK_DISPLAY_OUTPUT_INDEX`) |

The receiver asks for its own resolution (screen size × pixel ratio). If the streamed display matches, the picture is pixel-for-pixel. Otherwise the picture is scaled to fit. The virtual display can always match the receiver.

### Windows virtual display

1. Install the [MTT Virtual Display Driver](https://github.com/VirtualDrivers/Virtual-Display-Driver): `setup_windows.ps1 -VirtualDisplay`, or `winget install --exact --id VirtualDrivers.Virtual-Display-Driver`.
2. With `virtual`, add your receivers' resolutions (at 60 Hz or more) in [Virtual Driver Control](https://github.com/VirtualDrivers/Virtual-Driver-Control) and activate one virtual monitor. With `virtual-auto` this happens automatically.

### Automatic switching (virtual-auto)

While anyone is connected, the virtual display is the only display; when the last receiver leaves, your monitors come back. It also works with Sunshine/Moonlight. Set it up once, in an administrator PowerShell:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install_display_manager.ps1
```

This installs `display_manager.py` as two scheduled tasks: the manager at sign-in, and a startup recovery task. Then choose **virtual-auto** in DK Remote. For Sunshine, add the *Do* and *Undo* commands the script prints under **Configuration → General → Command Preparations**, set **Display Device configuration** to *Disabled*, and leave **Output Name** empty.

DK Remote always sets the display size when it connects, even if Sunshine still holds the display. (Sunshine only runs *Undo* when the app is quit in Moonlight, so after a plain disconnect it still holds it.) A Moonlight stream that is really live at the same time changes size with it.

**It always comes back:**
- Each app holds a lease, and the monitors return when the last lease ends, including when an app crashes.
- The streaming layout is never saved, so a restart brings the normal layout back.
- The sign-in screen is always on the physical monitors.
- **Ctrl+Alt+Shift+F12** restores the monitors at any time and pauses switching for 5 minutes.

**Away mode:** press **Ctrl+Alt+Shift+F11** before you leave. The monitors go dark and stay off, and the virtual display stays on between streams, so the monitors don't flash on and off each time someone connects or leaves (and nothing burns in on an OLED). DK Remote and Moonlight/Sunshine both stream it at their own resolution, and connecting is quicker because no switch is needed. Press **Ctrl+Alt+Shift+F11** again when you're back (or **F12**, or restart the PC). The PC beeps twice each time: falling tones for on, rising for off. The host window also has an **Away mode** button, and from a command line: `display_manager.py away on`, `away off`. Keep the PC from sleeping while you're away. (On some keyboards the F keys need the **Fn** key.)

With no monitor plugged in at all, the virtual display is the only one while someone streams, and nothing is shown in between.

`display_manager.py test 10` tries a switch for 10 seconds, and `display_manager.py status` lists displays and leases. The log is `%ProgramData%\DKRemote\display\manager.log`. On first use from a phone, the manager adds the phone's size to `C:\VirtualDisplayDriver\vdd_settings.xml` and restarts the driver.

### Mac

The Mac host streams the selected screen at its current resolution; enter its **Mac screen index** in the host window. For a screen sized to your receiver, create a virtual screen with [BetterDisplay](https://github.com/waydabber/BetterDisplay) and pick a mode with the receiver's pixel size (turn off HiDPI if the native pixel size differs).

**Intel Macs:** the host sees the Intel chip and lightens the work. The screen is captured straight in the encoder's format (NV12, no CPU conversion), VideoToolbox runs in its speed mode, and on a screen bigger than 1920×1200 pixels (a Retina MacBook's own screen, for example 2880×1800) it streams at **30 FPS**, which the Intel encoder keeps up with. A 60 FPS stream there stutters and falls behind. For 60 FPS, pick a smaller mode, or a BetterDisplay screen the receiver's size, or start with `DK_FPS=60 ./start_mac.command`. The receiver's status line shows the chip and this note. Setup checks the hardware H.264 encoder; Intel Macs from before 2011 have none. On a MacBook, plug in the charger: on battery, macOS slows the Intel chip down.

On every Mac, the host keeps the Mac from sleeping while it runs (`caffeinate`; the screen may still turn off). An Apple silicon Mac set up with the Intel Homebrew (in `/usr/local`) runs FFmpeg and Python under Rosetta, which is slower; setup and the host warn about it.

For Mac system audio, install [BlackHole 2ch](https://github.com/ExistentialAudio/BlackHole) (`brew install --cask blackhole-2ch`). In Audio MIDI Setup, make a Multi-Output Device with your speakers and BlackHole, and select it as the Mac's output. Then turn on **Send host speaker audio**. Without it, video and input still work.

## Connecting from outside your home

### A permanent address

By default the host uses a free Cloudflare quick tunnel, whose address (and connection blob) changes whenever it restarts. With a domain on Cloudflare you can keep one address:

- **By hand:** in the Cloudflare dashboard, go to **Zero Trust → Networks → Tunnels → Create a tunnel** and add a public hostname (for example `remote.example.com`) pointing to `http://127.0.0.1:8765`. Then put `{"token": "<tunnel token>", "hostname": "remote.example.com"}` in `remote_tunnel.json` next to `remote_host.py`.
- **From a Linux machine or Raspberry Pi with `cloudflared tunnel login` done:**
  ```bash
  curl -fsSL https://raw.githubusercontent.com/ActuallyDigitsofpi314159/browser-remote-desktop-control/main/setup_remote_tunnel.sh | DK_REMOTE_HOSTNAME=remote.example.com bash
  ```
  It prints a PowerShell command that copies the token to the PC. On a Pi running the DASH Parkour party server, the domain is found automatically.

The host restarts the tunnel if it stops, switches to HTTP/2 after repeated failures, and checks every 30 seconds that its address still answers.

### With a Raspberry Pi at home (recommended)

If you have a Pi (or other Linux box) at home with a Cloudflare login, run this once in an administrator PowerShell in the DK Remote folder on the PC:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup_pi_relay.ps1 -Pi you@yourpi.local -Hostname remote.example.com
```

Over SSH it sets up four things:

1. **The permanent address** (as above).
2. **A backup connector on the Pi.** New connections still arrive while the PC's internet is down, through the Pi over the home network. A firewall rule lets only the Pi reach DK Remote.
3. **A video relay on the Pi** (TURN, see below). Skip it with `-NoMediaRelay`.
4. **An internet backup for the PC** (below). Skip it with `-NoInternetBackup`; add `-InternetBackupOnly` to set up just this.

Give the PC and the Pi fixed addresses in your router, or run the script again if one changes. Add `-Overwrite` if the address still points to an old, deleted DK Remote tunnel.

**The Pi moved** (a new address, or its jobs moved to another Pi with the same relay secret, like the move from the Pi 3B to the Pi 4B): point the PC at it without logging in to the Pi, in an administrator PowerShell, then restart DK Remote. It updates the video relay, the internet backup and the firewall rule, and checks that the relay answers:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\pi_moved.ps1 -Address 192.168.1.40
```

The host's log says `The relay on the Pi isn't answering` while the PC still points at the old address.

### Internet backup through the Pi

Some home connections get into a state where the PC's **new** connections fail while the ones already open carry on: the router stops taking new connections from the PC, or DNS stops answering. The Pi, on the same network, is often fine. The internet backup uses it:

- **On the Pi:** a small web proxy (`tinyproxy`, port 3128, home network only) that only the PC may use (`setup_pi_internet.sh`).
- **On the PC:** a watcher (`pi_internet.py`, the **DK Remote Internet Backup** task, started at sign-in, no window). Every 5 seconds it tries new connections to the internet (by address, and by name). After two failed checks in a row (about 7 seconds), if the Pi's proxy works, it sets Windows' proxy setting to the Pi. New connections (gmail.com in the browser, Windows Update, and the many apps that follow Windows' setting) are then made by the Pi and handed to the PC. Connections that are already open aren't touched. After 30 seconds of the PC's own connection working again, the old setting comes back.
- **DK Remote** itself: while the backup is in use, the host skips its internet address lookup (STUN) and sends the video through the Pi's relay, so connecting doesn't wait on a lookup that can't work. Signaling already arrives through the Pi's tunnel connector.
- **Not covered:** apps that ignore Windows' proxy setting (many games, and voice or video calls over UDP), and a PC that has lost its link to the router altogether (the Pi is reached over that same link).
- **The buttons** under the Internet line in the host window: **Turn the Pi backup on** starts the watcher (no command needed); **Turn the Pi backup off** puts Windows' proxy setting back and stops it, and it stays off at the next sign-in until turned on again. **Force through the Pi now** sends new connections through the Pi even while the PC's own internet works, until **Stop forcing** is pressed (if the Pi stops answering meanwhile, the PC goes direct until it answers again).
- **Check it:** `.\.venv\Scripts\python.exe pi_internet.py status` (it says why the Pi isn't answering: off or on another network, its proxy not running, this PC's address not on its list, or no internet on the Pi either; and this PC's address). Log: `%LOCALAPPDATA%\DKRemote\internet.log`. `pi_internet.py off` puts Windows' proxy setting back by hand. After a `git pull`, the watcher restarts itself with the new code.
- If it isn't the router or DNS, but Windows itself running out of connections (an app leaking them), routing through the Pi can't help: reaching the Pi needs a new connection too. The `Internet check` script tells these apart.

### When the receiver says "ICE failed" (TURN relays)

Video normally goes straight between the two devices. Some networks can't link directly, most often phones on mobile data and strict school, work or hotel Wi-Fi. A relay fixes that, and it is only used when the direct link fails.

**Relay on the Pi** (set up by `setup_pi_relay.ps1`):
- **Route:** the PC sends to the Pi over the home network, and the Pi forwards to the receiver. It also helps when the PC's own internet connection is unreliable but the Pi's isn't. It doesn't help if the PC loses its connection to the router; a network cable for the PC does.
- **Cost:** free, with no data cap. It uses your home upload, like a direct stream.
- **Setup:** its own `coturn` service on the Pi (`dk-remote-turn`, port 3490), separate from any other TURN server there.
- **Safety:** only devices at home can log in, and it never relays into your network.
- **Router:** it opens UDP ports 49210–49250 with UPnP and re-checks them every 15 minutes. Without UPnP, the script tells you which port forward to add.
- **Doesn't work** if your internet provider shares one public address between homes (CGNAT). The script detects this; use Cloudflare instead.

**Cloudflare's TURN service** (used by the receiver):
- **Cost:** 1,000 GB a month free, then $0.05 per GB. A 60 FPS stream uses roughly 5–9 GB an hour through it.
- **Setup:**
  1. Run `powershell -NoProfile -ExecutionPolicy Bypass -File .\setup_turn.ps1` in the DK Remote folder. It opens Cloudflare in the browser and says what to click (**Realtime → TURN Server → Create**).
  2. Paste the **Turn Token ID** and **API Token** Cloudflare shows. The script checks them with Cloudflare before saving.
  3. Restart DK Remote.
- **Security:** receivers only get short-lived logins; the API token stays on the PC.
- **Shared allowance:** the free 1,000 GB covers the whole Cloudflare account. If other apps on the same account use TURN (with their own budget limits), use a separate account for DK Remote.

**The D&K party server's Cloudflare relay** (no setup): when the PC has the Pi relay (`piTurn` in `remote_turn.json`) and no Cloudflare key or relay of its own for receivers, DK Remote asks the D&K party server on the Pi for the receivers' relay logins instead. Each request is signed with the Pi relay's secret, so only this PC can get them. The party server gives DK Remote its own share of the account's free traffic: 20 GB a day and 200 GB in any 30 days (about 2–4 hours a day of relayed video); past that, only DK Remote's relay stops for the day. Its answer also says the Pi's home address, so DK Remote follows the Pi when it moves (the video relay and the internet backup, as `pi_moved.ps1` does, and the display manager points the `DK Remote (Pi relay)` firewall rule at it), and whether the Pi can reach this PC's port 8765; if it can't, the host's log says so (a `[backup]` line with the command that fixes it). Put `"partyTurn": false` in `remote_turn.json` to turn it off.

Both relays can be on at once. The host window's **TURN relay** line shows what is set up, and **Diagnostics → Connection path** shows `relay` when a stream uses one. Any TURN server works for receivers: put `{"iceServers": [{"urls": ["turn:turn.example.com:3478"], "username": "…", "credential": "…"}]}` in `remote_turn.json`.

## Latency and picture quality

DK Remote keeps every stage short:

- **Capture:** native display capture.
- **Encoding:** hardware H.264 with no B-frames, using the encoders' lowest-latency settings (single-pass NVENC at the fastest preset, AMF *speed*, QSV *veryfast*).
- **Delivery:** small host queues and complete frames handed straight to WebRTC.
- **Playback:** the browser shows each frame as soon as it is decoded (zero playout delay; Chrome and Edge honour it). On the home network that is the whole story. Over the internet or a relay, where frames arrive in uneven bursts, or when the browser starts dropping frames, the receiver allows up to 40 ms of smoothing (`DK_PLAYOUT_MAX_MS`). Shown the moment they arrive, those bursts look like 20 FPS even when 60 arrive. Diagnostics → Playback says which is in use.
- **On Windows:** the host opts out of background power throttling, runs above normal priority with 1 ms timers, and keeps the PC awake while it runs (`DK_KEEP_AWAKE=0` allows sleep).

**Slow devices (GPU decoder):** a cheap Chromebook (a 2-core Celeron, for example) can receive 60 frames a second, but if Chrome decodes WebRTC video in software it only manages 10 or so, and the picture stutters and falls behind. A page can't make Chrome's WebRTC decoder use the GPU, but it can decode itself with WebCodecs, which does. **Settings → Video decoder**:
- **Automatic** (the default) starts with the browser's own decoder. If fewer than 70% of the arriving frames reach the screen for 4 seconds, it switches to the GPU decoder (one reconnect) and remembers that for this device.
- **Hardware (GPU, WebCodecs)** always uses it. **Browser** never does. Chrome and Edge only; Safari and Firefox always use the browser's decoder.
- How it works: the frames are taken from WebRTC before its decoder (an encoded-frame transform), decoded on the GPU, and shown in the same video element, with no jitter buffer. An earlier build tried this and froze after packet loss: Chrome hands frames over before checking that the ones they depend on arrived, and its GPU decoder stops at a gap. Now each keyframe is marked to allow gaps (`gaps_in_frame_num_value_allowed_flag`), so the decoder carries on and the encoder's intra-refresh repairs the picture within a second. When a frame is missing, the frames after it wait for it (about one and a half round trips, 40 to 160 ms): Chrome asks the PC to send the lost packets again (NACK), and the resent frame usually arrives in that time, so it is decoded first and the picture never breaks (Diagnostics: "lost frames resent in time"). When the resent frames keep coming too late (3 of the last 4 waits), waiting only freezes the picture and then jumps, so for 30 seconds the frames are decoded at once again (Diagnostics: "waiting for resends paused"). Before 2026.12.09.2 the frames after it were decoded at once and the resent one was thrown away as late, so every lost packet smeared the picture until the refresh sweep came down. A frame that doesn't come in time is given up on, and the rest are decoded. Frames that arrive later than that are dropped. The receiver notices a lost frame from the frame numbers (`frame_num`) and, when the PC's encoder has no intra-refresh, asks for a keyframe over the control channel. Chrome's own keyframe requests (PLI) are ignored for this receiver: its decoder gets no frames, so Chrome asks about twice a second, and each answer used to be a new capture (dips to a few frames a second and a blocky picture). If the screen can't keep up, decoded pictures are skipped rather than queued. After repeated decoder errors it goes back to the browser's decoder.
- Diagnostics → **Codec / decoder** says which decoder is in use and what this device supports (`WebRTC hardware/software`, `WebCodecs GPU yes/no`).
- **More bits per frame doesn't help.** Decoding work grows with the picture size and the number of frames, and a little with the bitrate, so a higher bitrate makes decoding slower, not faster. The GPU decoder takes it off the CPU instead.

**Frame rate:** **Settings → Frame rate → Automatic** keeps 60 FPS. Only if frames still pile up with the GPU decoder (or where it isn't available) does it ask the PC for fewer (60 → 30 → 20 → 15). It remembers the rate on that device, and after 2 minutes of easy decoding it tries one step higher. You can also pick 60, 45, 30, 20 or 15 yourself. Signs a device is too slow: **Decoded / presented FPS** far below **Host send / received FPS**, and **Decode** above about 16 ms. (**Page callbacks / s** is how often the page's script gets a turn, not the video's frame rate: the video is put on the screen without it.)

**Picture:** the default is 14 Mbps, with peaks of 20 Mbps. With room on your network, raise it before starting the host, for example `$env:DK_BITRATE='30M'; $env:DK_MAXRATE='40M'` in PowerShell or `DK_BITRATE=30M DK_MAXRATE=40M ./start_mac.command` on a Mac.

**Quality vs. bandwidth:** **Stable quality** keeps the bitrate, and **Adaptive bandwidth** lowers it when the network can't keep up. Both start at the full bitrate (adaptive used to start at 8 Mbps peak, which looked blocky from the first second). Each change restarts the encoder, which shows as a brief softening, so adaptive lowers it only for congestion that lasts several seconds, at most every 20 seconds, and raises it again by a quarter after 30 clear seconds (waiting longer each time a raise brings the congestion back). Use stable unless the network really can't carry the stream. **Sharp** in the host window gives the cleanest text.

**Keyframes:** a keyframe is a complete picture, and in the small burst budget used for low latency each one makes the picture soften for a moment. So there are no routine keyframes: NVIDIA GPUs refresh the picture gradually (intra-refresh), and other encoders send one every 10 seconds. When the receiver loses part of the picture, it asks for a keyframe and gets one within about half a second. **Diagnostics → Capture / encoder** shows `intra-refresh` when it is on, and how many keyframe captures were made (each is a new capture: a few a session is normal, one every second or two is not).

**On the same network:** for the shortest path, start the host with `DK_BIND_HOST=0.0.0.0` and connect to it by its LAN address. Allow port 8765 in the firewall.

**Diagnostics:**
- **Network RTT** is the network alone; **Control channel RTT** includes the host app.
- **Connection path** shows direct (`host`/`srflx`) or `relay`.
- **Receive → display** is the browser's own timing.
- **End-to-end (capture → screen)** is the number to compare with other apps. The time from the host sending a frame to it being on the screen is measured: the receiver lines its clock up with the host's over the control channel, and the host lists each frame's RTP timestamp and send time. Capture and encode on the host are added as an estimate: about 5 ms, plus any extra delay measured for that frame. It needs Chrome or Edge (they say which frame is on screen). Other browsers show a sum of the parts, marked "added up".
- Input-to-screen latency also includes the input's trip to the host (about half the RTT).

**Pointer shapes:** the pointer over the picture follows Windows: a hand over links, a text cursor over text boxes, resize arrows on window edges, and hidden when a game or video hides it. An app's own custom pointer shows as the normal arrow.

### DK Remote or Moonlight Web?
[Moonlight Web](https://github.com/MrCreativ3001/moonlight-web-stream) streams Sunshine to a browser. It's a good project, but it doesn't fit how DK Remote is used here:
- **It isn't a single page.** It's a server program on the PC (next to Sunshine) with a multi-file web app, WebAssembly and its own user logins. The browser has to load that app from the server. It can sit behind the Cloudflare tunnel, but it can't be one pasted HTML file that only talks to the tunnel and a relay.
- **Latency is about the same.** Both capture the desktop on the GPU, encode with NVENC at ultra-low-latency settings, and play through the browser's WebRTC decoder. Moonlight Web adds a hop (Sunshine → its server → the browser), and DK Remote now uses Sunshine's fastest NVENC preset too. Compare them yourself: DK Remote's **Diagnostics → End-to-end** gives a real number in ms.
- **What you'd lose:** the per-receiver virtual display, phone sizes and safe areas, tablet posture, away mode, text sizes and the Pi relay fallback. What it has that DK Remote doesn't: game controllers and keyboard lock.

## Settings

Set these as environment variables before starting the host (for example `$env:DK_FPS='120'` in PowerShell).

| Variable | Default | What it does |
|---|---|---|
| `DK_FPS` | `60` | Frame rate; no higher than the display's refresh rate. A receiver can ask for less (Settings → Frame rate), never more |
| `DK_BITRATE` / `DK_MAXRATE` | `14M` / `20M` | Video bitrate target and peak |
| `DK_ENCODER` | `auto` | `nvenc`, `amf`, `mf`, `qsv` or `videotoolbox` |
| `DK_CAPTURE_DISPLAY` | saved choice | `primary`, `virtual`, `virtual-auto` or `manual` |
| `DK_GOP` | `600` (10 s) | Frames between routine keyframes (encoders without intra-refresh) |
| `DK_INTRA_REFRESH` | `1` | `0` turns off NVENC's gradual refresh and uses `DK_GOP` keyframes |
| `DK_ICE_GATHER_SECONDS` | `1.5` | How long the host waits for its internet address (STUN) and relay replies when a receiver connects. A network adapter with no internet (WSL, Hyper-V, a VPN that's off) never replies; aioice's own wait is 5 s |
| `DK_NVENC_PRESET` | `p1` | NVENC preset for fast playback (the default). `p1` is the fastest, the same as Sunshine; `p4` trades about 1-2 ms per frame for slightly cleaner text |
| `DK_TABLET_POSTURE` | `1` | `0` leaves Windows out of tablet posture for touch receivers |
| `DK_DISPLAY_ADAPTER_INDEX` / `DK_DISPLAY_OUTPUT_INDEX` | `0` / `0` | The display for `manual` |
| `DK_MAC_SCREEN_INDEX` | `0` | The Mac screen to stream |
| `DK_MAC_AUDIO_DEVICE` | `BlackHole 2ch` | Mac audio input for system sound |
| `DK_BIND_HOST` | `127.0.0.1` | `0.0.0.0` accepts LAN connections directly |
| `DK_PLAYOUT_MAX_MS` | `40` | Jitter smoothing over the internet and relays |
| `DK_KEEP_AWAKE` | `1` | `0` lets the PC or Mac sleep while the host runs |
| `DK_INTEL_MAC_60FPS_PIXELS` | `2304000` | Intel Macs: above this many screen pixels (1920×1200), 30 FPS unless `DK_FPS` is set |
| `DK_TUNNEL_TOKEN` / `DK_TUNNEL_HOSTNAME` | | A named tunnel without `remote_tunnel.json` |
| `DK_TUNNEL_PROTOCOL` | `auto` | `http2` if QUIC is blocked |

## Troubleshooting

- **Not sure what's wrong:** press **Check for problems** (under **Connect**, or in the **⋮** menu while streaming). It checks each step in turn: this browser, the connection code, the host's address, the access code, the PC's own checks (FFmpeg, the encoder, the display, its streams, the Pi relay, its internet, recent errors in its log), the relays from this device, and while streaming the picture (frame rate, packet loss, freezes), the decoder, the connection path and the input channels. Red is a problem, yellow is worth knowing. **Copy report** copies everything to send.
- **"Tunnel unavailable or host is down":** check that the host is running, and paste its current blob. **Settings → Test connection speed** checks the connection without streaming.
- **"Connection link was rejected":** copy a fresh blob from the host window.
- **"ICE failed":** the two networks can't link directly; set up a [relay](#when-the-receiver-says-ice-failed-turn-relays).
- **Picture is scaled or has black bars:** match the display to the receiver, or use the virtual display. On a phone, use **virtual-auto** and open DK Remote from the Home Screen.
- **Touch or input does nothing in one app:** apps running as administrator only accept input from a host that is also running as administrator. Games that read raw input (Roblox, for example) get real mouse moves and scan-code key presses, the same as from a USB mouse and keyboard.
- **Encoder failed:** update the graphics driver; `ffmpeg -hide_banner -encoders` should list `h264_nvenc`, `h264_amf`, `h264_mf`, `h264_qsv` or `h264_videotoolbox`.
- **Monitors stay off after streaming:** press **Ctrl+Alt+Shift+F12**, or restart the PC.
- **virtual-auto can't find the virtual display:** check that the driver is listed under Display adapters in Device Manager, and run `display_manager.py status`.
- **Mac: black picture or input ignored:** grant Screen Recording and Accessibility (see Quick start), then restart Terminal and the host.
- **Colours look washed out:** Windows HDR is on for the streamed display (the host window and the receiver say so). Turn it off in **Settings → System → Display → HDR**; the stream is 8-bit.
- **A phone gets black bars and doesn't turn:** the host streams a physical monitor. Set **Capture display** to **virtual-auto** in the host window (the receiver shows a reminder).
- **Choppy video:** look at Diagnostics for lost packets and dropped frames. Use a wired connection for the host if you can, or lower `DK_BITRATE`/`DK_MAXRATE`.
- **No sound:** tap or click the stream once; browsers start audio only after a tap or click. The host captures Windows' default speaker and follows it when it changes (turning the monitors off removes their HDMI/DisplayPort speakers, and Windows picks another default); the host window says `Capturing host audio source: ...`. If that's a device you can't hear, choose your speakers in Windows' sound settings. When nothing is playing, Windows hands over no sound at all; the host then sends silence (a few bytes a frame) so the receiver's audio buffer stays small (Diagnostics → Audio jitter buffer, about 20–60 ms) instead of growing to a second, and sound that starts again isn't delayed.

## Updating, files and tests

**Updating:** run `git pull` in this folder, then restart the host. When it starts, the host checks that the display manager runs the new `display_manager.py`, and restarts it with the new file if not. The first time, an older manager can't restart itself, so the host stops it and starts it again through its scheduled task, which keeps its administrator rights. While something is streaming it waits until the stream ends. `install_display_manager.ps1` also stops the old copy before starting the new one; you only need to run it again when the installer itself changes.

**Private files** (ignored by git; keep them private):

| File | Holds |
|---|---|
| `remote_secret.txt` | The access code's secret |
| `remote_settings.json` | Host window choices |
| `remote_tunnel.json` | The named tunnel's token |
| `remote_turn.json` | Relay keys and the Pi relay's secret |
| `pi_internet.json` | The address of the internet backup proxy on the Pi |

**Tests:** `python -m unittest discover -s tests -p "*_test.py"` (the media packages are stubbed) and `node --test tests/*.cjs`.
