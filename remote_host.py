import asyncio
import base64
import ctypes
import fractions
import hashlib
import hmac
import json
import math
import os
import platform
import queue
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
import zlib
from collections import deque
from pathlib import Path

from aiohttp import web
from av import AudioFrame
from aiortc import MediaStreamTrack, RTCConfiguration, RTCIceServer, RTCPeerConnection, RTCRtpSender, RTCSessionDescription
from aiortc.mediastreams import MediaStreamError
from aiortc.contrib.media import MediaPlayer
from pynput.keyboard import Controller as KeyboardController, Key, KeyCode
from pynput.mouse import Controller as MouseController, Button

try:
    import display_manager
except ImportError:  # Older checkouts without the display manager.
    display_manager = None

HOST = "127.0.0.1"
BIND_HOST = os.environ.get("DK_BIND_HOST", HOST)
PORT = 8765
BUILD_VERSION = "2026.12.16.1"
IS_MAC = sys.platform == "darwin"


def mac_chip():
    """[2026.12.03.2] "intel", "apple", or "rosetta" (Intel Python on an Apple silicon Mac)."""
    if not IS_MAC:
        return ""
    if platform.machine() == "arm64":
        return "apple"
    try:
        translated = subprocess.run(["sysctl", "-n", "sysctl.proc_translated"], capture_output=True,
                                    text=True, timeout=5).stdout.strip() == "1"
    except Exception:
        translated = False
    return "rosetta" if translated else "intel"


MAC_CHIP = mac_chip()
IS_INTEL_MAC = MAC_CHIP == "intel"
FPS = int(os.environ.get("DK_FPS", "60"))
FPS_CHOSEN = "DK_FPS" in os.environ
# [2026.12.03.2] Intel Macs: Quick Sync (through VideoToolbox) and the CPU can't keep up
# with a big Retina screen at 60 FPS, which shows up as stutter and growing delay. Above
# this many pixels an Intel Mac streams at 30 FPS unless DK_FPS is set.
INTEL_MAC_60FPS_PIXELS = int(os.environ.get("DK_INTEL_MAC_60FPS_PIXELS", str(1920 * 1200)))
INTEL_MAC_BIG_FPS = 30
MAC_CHIP_LABEL = {"intel": "Intel", "apple": "Apple silicon", "rosetta": "Apple silicon (Intel Python, Rosetta)"}.get(MAC_CHIP, "")
# [2026.12.02] Frame rates a receiver may ask for (a slow Chromebook can't
# decode 60 a second; sending fewer frames keeps it smooth instead of stuttering).
RECEIVER_FPS = (15, 20, 30, 45, 60)
WIDTH = 1366
HEIGHT = 768
# Capture the physical primary display by default. Virtual mode identifies the
# MttVDD monitor by PnP identity; manual mode selects a DXGI adapter/output.
# virtual-auto asks display_manager.py to turn MTT on (and the physical
# monitors off) while a receiver is connected, and back when it leaves.
MANAGED_DISPLAY = "virtual-auto"
DISPLAY_CHOICES = ("primary", "virtual", MANAGED_DISPLAY, "manual")
CAPTURE_DISPLAY = os.environ.get("DK_CAPTURE_DISPLAY", "primary").lower()
if CAPTURE_DISPLAY not in DISPLAY_CHOICES:
    raise ValueError("DK_CAPTURE_DISPLAY must be 'primary', 'virtual', 'virtual-auto', or 'manual'")
DISPLAY_OUTPUT_INDEX = int(os.environ.get("DK_DISPLAY_OUTPUT_INDEX", "0"))
DISPLAY_ADAPTER_INDEX = int(os.environ.get("DK_DISPLAY_ADAPTER_INDEX", "0"))
MAC_SCREEN_INDEX = int(os.environ.get("DK_MAC_SCREEN_INDEX", "0"))
# Direct mode keeps D3D11 capture frames on the GPU. Only virtual capture
# changes the Windows display mode; other displays must already match.
CAPTURE_MODE = os.environ.get("DK_CAPTURE_MODE", "direct").lower()
if CAPTURE_MODE not in ("direct", "scale"):
    raise ValueError("DK_CAPTURE_MODE must be 'direct' or 'scale'")
CAPTURE_LABEL = "avfoundation" if IS_MAC else CAPTURE_MODE
BITRATE = os.environ.get("DK_BITRATE", "14M")
MAXRATE = os.environ.get("DK_MAXRATE", "20M")
# Four frames of peak bitrate leave more room for keyframes, reducing the
# quality swing at each IDR. This is a burst budget, not a playback delay.
VBV_BUFFER = os.environ.get("DK_VBV_BUFFER")
RATE_MODE = os.environ.get("DK_RATE_MODE", "vbr").lower()
if RATE_MODE not in ("vbr", "cbr"):
    raise ValueError("DK_RATE_MODE must be 'vbr' or 'cbr'")
# Quarter-resolution multipass gives NVENC more information for bit allocation
# within the small VBV. Single-pass remains available for measured bottlenecks.
NVENC_MULTIPASS = os.environ.get("DK_NVENC_MULTIPASS", "qres").lower()
# Fast playback (the default) encodes with NVENC's fastest preset, like Sunshine
# (Moonlight's host) does: about 1-2 ms less per frame than p4, with a small
# quality cost at the same bitrate. DK_NVENC_PRESET=p4 brings back the old one.
NVENC_FAST_PRESET = os.environ.get("DK_NVENC_PRESET", "p1").lower()
if NVENC_FAST_PRESET not in ("p1", "p2", "p3", "p4", "p5", "p6", "p7"):
    raise ValueError("DK_NVENC_PRESET must be p1 to p7")
if NVENC_MULTIPASS not in ("disabled", "qres"):
    raise ValueError("DK_NVENC_MULTIPASS must be 'disabled' or 'qres'")
ENCODER_PREFERENCE = os.environ.get("DK_ENCODER", "auto").lower()
ENCODER_NAMES = {"nvenc": "h264_nvenc", "amf": "h264_amf",
                 "mf": "h264_mf", "qsv": "h264_qsv",
                 "videotoolbox": "h264_videotoolbox"}
if ENCODER_PREFERENCE not in ("auto", *ENCODER_NAMES):
    raise ValueError("DK_ENCODER must be auto, nvenc, amf, mf, qsv, or videotoolbox")
ENCODER_CANDIDATES = []
# Historical DK_CQ now selects the initial VBR quantizer. FFmpeg's -cq mode
# disables the explicitly configured VBV, which is unsuitable for this path.
CQ = int(os.environ.get("DK_CQ", "14"))
if not 0 <= CQ <= 51:
    raise ValueError("DK_CQ must be between 0 and 51")
EFFECTIVE_RATE_MODE = RATE_MODE
QUALITY_MODE = "sharp"
MAC_AUDIO_DEVICE = os.environ.get("DK_MAC_AUDIO_DEVICE", "BlackHole 2ch")
AUDIO_ENABLED = not IS_MAC
# Keyframes are big, and in the small burst budget each one makes the picture
# soften for a moment. Lost packets are repaired by NACK or by a keyframe the
# receiver asks for (PLI), so routine keyframes are rare: NVENC refreshes the
# picture gradually instead (intra-refresh, one sweep per second) and other
# encoders send a keyframe every 10 seconds.
GOP = int(os.environ.get("DK_GOP", str(max(1, FPS * 10))))
INTRA_REFRESH = os.environ.get("DK_INTRA_REFRESH", "1") != "0"
NVENC_INTRA_REFRESH = False  # Set when FFmpeg's NVENC supports it.
VT_PRIO_SPEED = False  # [2026.12.03.2] Set when FFmpeg's VideoToolbox has -prio_speed.
if FPS < 1 or GOP < 1:
    raise ValueError("DK_FPS and DK_GOP must be positive integers")
BASE = Path(__file__).resolve().parent
DISPLAY_CHOSEN = "DK_CAPTURE_DISPLAY" in os.environ
SECRET_FILE = BASE / "remote_secret.txt"
SETTINGS_FILE = BASE / "remote_settings.json"
# Optional named Cloudflare tunnel (stable address). Kept out of git.
TUNNEL_FILE = BASE / "remote_tunnel.json"
# Optional TURN relay for networks where peer-to-peer fails. Kept out of git.
TURN_FILE = BASE / "remote_turn.json"
FFMPEG_EXE = None
SECRET = SECRET_FILE.read_text(encoding="utf-8").strip() if SECRET_FILE.exists() else secrets.token_urlsafe(32)
if not SECRET_FILE.exists():
    SECRET_FILE.write_text(SECRET, encoding="utf-8")
try:
    saved_settings = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    if isinstance(saved_settings, dict) and saved_settings.get("quality") in ("sharp", "balanced"):
        QUALITY_MODE = saved_settings["quality"]
    if isinstance(saved_settings, dict) and isinstance(saved_settings.get("audio"), bool):
        AUDIO_ENABLED = saved_settings["audio"]
    # Before settings version 2 the host window saved "primary" even when
    # nobody chose it, so that value only counts once it was picked again.
    if (not IS_MAC and "DK_CAPTURE_DISPLAY" not in os.environ and
            isinstance(saved_settings, dict) and saved_settings.get("display") in DISPLAY_CHOICES and
            (saved_settings.get("version") == 2 or saved_settings["display"] != "primary")):
        CAPTURE_DISPLAY = saved_settings["display"]
        DISPLAY_CHOSEN = True
except (OSError, ValueError, TypeError):
    pass

TABLET_POSTURE = os.environ.get("DK_TABLET_POSTURE", "1") != "0"
TABLET_RESTORE_FILE = BASE / "remote_tablet_restore.json"
SLATE_KEY = r"SYSTEM\CurrentControlSet\Control\PriorityControl"


tablet_state = {"on": False}


def _set_tablet_direct(on, restore_file=None):
    # Older setups without the display manager. Needs administrator rights.
    if display_manager is None:
        return False
    return display_manager.set_tablet_posture(on, restore_file or TABLET_RESTORE_FILE)


def set_tablet_posture(on):
    """Windows' tablet posture (bigger, touch-friendly taskbar and spacing)
    while a phone streams. The setting is in HKLM, so the display manager,
    which runs with administrator rights, changes it. Returns True if it is
    now in the requested state."""
    if os.name != "nt" or display_manager is None:
        return False
    errors = []
    for change in (display_manager.tablet, _set_tablet_direct):
        try:
            change(on)
            tablet_state["on"] = bool(on)
            if on:
                print("[display] Windows tablet posture on for the touch receiver")
            return True
        except (OSError, RuntimeError, ValueError) as exc:
            errors.append(exc)
    if on:
        print("[display] Could not turn on Windows' tablet posture (it needs administrator rights). "
              "Run install_display_manager.ps1 as administrator so the display manager can do it:",
              errors[-1])
    return False


async def tablet_posture_off_soon():
    # Reconnects keep the posture; it ends a few seconds after the last stream.
    await asyncio.sleep(4)
    if not sessions:
        await asyncio.to_thread(set_tablet_posture, False)


def default_capture_display():
    """virtual-auto when the MTT driver is installed: a receiver then gets
    Windows at its own resolution, with the physical monitors off."""
    if os.name != "nt" or display_manager is None:
        return "primary"
    try:
        return MANAGED_DISPLAY if display_manager.vdd_settings_path().exists() else "primary"
    except Exception:
        return "primary"


if not DISPLAY_CHOSEN and not IS_MAC:
    CAPTURE_DISPLAY = default_capture_display()

if os.name == "nt":
    # Per-monitor DPI awareness: cursor and touch positions stay in physical
    # pixels even when Windows scaling changes while streaming to a phone.
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass

pcs = set()
sessions = {}
keyboard = KeyboardController()
mouse = MouseController()
escape_task = None
PLAYOUT_URI = "http://www.webrtc.org/experiments/rtp-hdrext/playout-delay"
# Playback renders each frame as soon as it is decoded (zero playout delay).
# Over the internet, a TURN relay, or when frames drop, the receiver asks for
# up to this much jitter smoothing.
# This is a browser hint, not a fixed queue or an enforced latency ceiling.
PLAYOUT_MAX_MS = max(0, min(40950, int(os.environ.get("DK_PLAYOUT_MAX_MS", "40")))) // 10 * 10
HOST_QUEUE_MS = max(0, int(os.environ.get("DK_HOST_QUEUE_MS", "50")))
HOST_QUEUE_FRAMES = max(2, math.ceil(FPS * HOST_QUEUE_MS / 1000))
# Capture + encode time that can't be measured (ddagrab copy and NVENC at
# 1080p60 are each a few ms); the extra per-frame delay on top is measured.
HOST_PIPELINE_BASE_MS = 5.0
# One FFmpeg video frame per PES packet, with its own timestamp. Avoid the
# general H.264 parser's next-frame lookahead before handing packets to RTP.
# The legacy path remains available for unusual FFmpeg/PyAV builds.
LOW_DELAY_DEMUX = os.environ.get("DK_LOW_DELAY_DEMUX", "1") != "0"
H264_NAL_HEADER = re.compile(rb"\x00\x00\x01(.)", re.DOTALL)


def mark_h264_keyframe(packet):
    # With noparse, the container does not reliably mark IDRs. Detect them
    # directly so backlog recovery still skips only to a decodable frame.
    # Stop at the first slice: P frames are recognised in a few bytes instead
    # of a scan of the whole frame, which ran for every packet at 60 FPS.
    if LOW_DELAY_DEMUX and not packet.is_keyframe:
        try:
            data = memoryview(packet)
        except TypeError:
            data = bytes(packet)
        for match in H264_NAL_HEADER.finditer(data):
            nal_type = match[1][0] & 31
            if nal_type == 5:
                packet.is_keyframe = True
                break
            if nal_type == 1:
                break
    return packet


def tune_windows_process(handle=None):
    """Keep Windows from treating streaming work as background work.

    Windows 11 applies power throttling (EcoQoS) to processes whose window is
    not in front: efficiency cores and coalesced timers, which show up as
    uneven frame pacing. Opt out, and raise the priority above normal apps.
    """
    if os.name != "nt":
        return
    try:
        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        target = ctypes.c_void_p(handle) if handle is not None else ctypes.c_void_p(kernel32.GetCurrentProcess())

        class PowerThrottling(ctypes.Structure):
            _fields_ = [("Version", ctypes.c_ulong), ("ControlMask", ctypes.c_ulong),
                        ("StateMask", ctypes.c_ulong)]

        # EXECUTION_SPEED | IGNORE_TIMER_RESOLUTION, with both turned off.
        state = PowerThrottling(1, 0x1 | 0x4, 0)
        set_information = getattr(kernel32, "SetProcessInformation", None)
        if set_information:
            set_information.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong]
            set_information(target, 4, ctypes.byref(state), ctypes.sizeof(state))  # ProcessPowerThrottling
        kernel32.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        kernel32.SetPriorityClass(target, 0x8000)  # ABOVE_NORMAL_PRIORITY_CLASS
    except Exception as exc:
        print("[latency] Could not adjust Windows scheduling:", exc)


def tune_host_runtime():
    # The FFmpeg reader, audio capture and network sender are separate Python
    # threads. A 1 ms GIL switch interval lets a waiting frame through sooner
    # than the 5 ms default.
    sys.setswitchinterval(0.001)
    if os.name == "nt":
        try:
            ctypes.windll.winmm.timeBeginPeriod(1)
        except Exception:
            pass
        tune_windows_process()


_caffeinate = None


def keep_system_awake(enabled):
    """Stop Windows or the Mac from sleeping (which drops the tunnel) while hosting."""
    global _caffeinate
    if os.environ.get("DK_KEEP_AWAKE", "1") == "0":
        return
    if IS_MAC:
        # [2026.12.03.2] caffeinate -i: no idle sleep (the screen may still turn off),
        # and -w ends it with this process even if the host crashes
        try:
            if enabled and not (_caffeinate and _caffeinate.poll() is None):
                _caffeinate = subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())],
                                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            elif not enabled and _caffeinate:
                if _caffeinate.poll() is None:
                    _caffeinate.terminate()
                _caffeinate = None
        except Exception:
            _caffeinate = None
        return
    if os.name != "nt":
        return
    try:
        # ES_CONTINUOUS | ES_SYSTEM_REQUIRED; the display may still turn off.
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | (0x00000001 if enabled else 0))
    except Exception:
        pass


def is_admin():
    try:
        return os.name == "nt" and bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def request_admin_restart():
    """Use Windows' normal UAC prompt at startup or from the local host button."""
    shell = ctypes.windll.shell32.ShellExecuteW
    shell.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p,
                      ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_int]
    shell.restype = ctypes.c_void_p
    args = [str(Path(__file__).resolve()), *sys.argv[1:]]
    if "--wait-for-host" not in args:
        args.append("--wait-for-host")
    result = shell(None, "runas", sys.executable, subprocess.list2cmdline(args), str(BASE), 1)
    return result is not None and result > 32


def quick_tunnel_url(message):
    match = re.search(r"https://([a-zA-Z0-9-]+)\.trycloudflare\.com\b", message)
    if match and match.group(1).lower() not in ("api", "www"):
        return match.group(0)
    return None


def connection_code(hostname):
    hostname = hostname.lower()
    if len(hostname) > 253 or not re.fullmatch(r"[a-z0-9.-]+(?::[0-9]{1,5})?", hostname):
        raise ValueError("Invalid connection host")
    proof = hmac.new(SECRET.encode("utf-8"), b"dk1\0" + hostname.encode("ascii"),
                     hashlib.sha256).digest()[:16]
    return "dk1." + base64.urlsafe_b64encode(proof).decode("ascii").rstrip("=")


def connection_link(address):
    # A quick tunnel (*.trycloudflare.com) or a named tunnel's own hostname.
    match = re.fullmatch(r"https://((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63})/?",
                         address.lower())
    if not match:
        raise ValueError("Expected an HTTPS tunnel address")
    return "https://" + match.group(1) + "/#" + connection_code(match.group(1))


def connection_blob(address):
    """One portable value containing the tunnel address and its access proof."""
    compressed = zlib.compress(connection_link(address).encode("utf-8"), level=9)
    return "dk2." + base64.urlsafe_b64encode(compressed).decode("ascii").rstrip("=")


class LowDelayExtensions:
    """Keep aiortc's negotiated RTP extensions and add a playout-delay hint.

    max_ms=0 asks Chrome for zero playout delay: each frame is rendered as soon
    as it is decoded, without jitter smoothing (fast playback).
    """

    def __init__(self, original, max_ms=PLAYOUT_MAX_MS):
        self.original = original
        self.max_ms = max(0, min(40950, int(max_ms))) // 10 * 10
        self.extension_id = None

    def configure(self, parameters):
        self.original.configure(parameters)
        self.extension_id = next((ext.id for ext in parameters.headerExtensions
                                  if ext.uri == PLAYOUT_URI), None)

    def get(self, profile, data):
        return self.original.get(profile, data)

    def set(self, values):
        from aiortc.rtp import pack_header_extensions, unpack_header_extensions
        profile, data = self.original.set(values)
        if self.extension_id is None:
            return profile, data
        extensions = [(ext_id, payload) for ext_id, payload in
                      unpack_header_extensions(profile, data) if ext_id != self.extension_id]
        # Twelve-bit minimum/maximum, in units of 10 ms. Minimum is zero.
        extensions.append((self.extension_id, (self.max_ms // 10).to_bytes(3, "big")))
        return pack_header_extensions(extensions)


def install_low_delay_sender(sender, max_ms=PLAYOUT_MAX_MS):
    # aiortc does not expose this extension as a public sender option. Guard
    # the adapter so an incompatible future version keeps ordinary WebRTC.
    try:
        from aiortc.codecs import HEADER_EXTENSIONS
        from aiortc.rtcrtpparameters import RTCRtpHeaderExtensionParameters
        from aiortc.rtp import pack_header_extensions, unpack_header_extensions  # noqa: F401
        attribute = "_RTCRtpSender__rtp_header_extensions_map"
        original = getattr(sender, attribute)
        if not all(hasattr(original, method) for method in ("configure", "get", "set")):
            raise RuntimeError("Unrecognized RTP extension map")
        if not any(ext.uri == PLAYOUT_URI for ext in HEADER_EXTENSIONS["video"]):
            used = {ext.id for group in HEADER_EXTENSIONS.values() for ext in group}
            identifier = next(i for i in range(1, 15) if i not in used)
            HEADER_EXTENSIONS["video"].append(RTCRtpHeaderExtensionParameters(
                id=identifier, uri=PLAYOUT_URI))
        adapter = LowDelayExtensions(original, max_ms)
        setattr(sender, attribute, adapter)
        return adapter
    except (ImportError, AttributeError, RuntimeError, StopIteration) as exc:
        print("[latency] Sender playout hint unavailable:", exc)
        return None


class DisplayDevice(ctypes.Structure):
    _fields_ = [("cb", ctypes.c_ulong), ("DeviceName", ctypes.c_wchar * 32),
                ("DeviceString", ctypes.c_wchar * 128), ("StateFlags", ctypes.c_ulong),
                ("DeviceID", ctypes.c_wchar * 128), ("DeviceKey", ctypes.c_wchar * 128)]


class Rect(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class DxgiOutputDesc(ctypes.Structure):
    _fields_ = [("DeviceName", ctypes.c_wchar * 32), ("DesktopCoordinates", Rect),
                ("AttachedToDesktop", ctypes.c_int), ("Rotation", ctypes.c_uint),
                ("Monitor", ctypes.c_void_p)]


class Guid(ctypes.Structure):
    _fields_ = [("data", ctypes.c_byte * 16)]


class DisplayMode(ctypes.Structure):
    """DEVMODEW; retain the position/orientation union when changing size."""

    _fields_ = [("dmDeviceName", ctypes.c_wchar * 32),
                ("dmSpecVersion", ctypes.c_ushort), ("dmDriverVersion", ctypes.c_ushort),
                ("dmSize", ctypes.c_ushort), ("dmDriverExtra", ctypes.c_ushort),
                ("dmFields", ctypes.c_uint32), ("displayUnion", ctypes.c_byte * 16),
                ("dmColor", ctypes.c_short), ("dmDuplex", ctypes.c_short),
                ("dmYResolution", ctypes.c_short), ("dmTTOption", ctypes.c_short),
                ("dmCollate", ctypes.c_short), ("dmFormName", ctypes.c_wchar * 32),
                ("dmLogPixels", ctypes.c_ushort), ("dmBitsPerPel", ctypes.c_uint32),
                ("dmPelsWidth", ctypes.c_uint32), ("dmPelsHeight", ctypes.c_uint32),
                ("dmDisplayFlags", ctypes.c_uint32), ("dmDisplayFrequency", ctypes.c_uint32),
                ("dmICMMethod", ctypes.c_uint32), ("dmICMIntent", ctypes.c_uint32),
                ("dmMediaType", ctypes.c_uint32), ("dmDitherType", ctypes.c_uint32),
                ("dmReserved1", ctypes.c_uint32), ("dmReserved2", ctypes.c_uint32),
                ("dmPanningWidth", ctypes.c_uint32), ("dmPanningHeight", ctypes.c_uint32)]


def controller_resolution(screen):
    if screen is None:
        return WIDTH, HEIGHT  # Previous HTML clients still work.
    if not isinstance(screen, dict):
        raise ValueError("Controller screen must contain width and height")
    width, height = screen.get("width"), screen.get("height")
    if (type(width) not in (int, float) or type(height) not in (int, float) or
            not 320 <= width <= 8192 or not 200 <= height <= 4320):
        raise ValueError("Controller screen dimensions are invalid")
    if int(width) != width or int(height) != height:
        raise ValueError("Receiver screen dimensions must be whole pixels")
    return int(width), int(height)


def ranked_display_modes(modes, requested):
    width, height = requested
    ratio = width / height

    def score(mode):
        size_error = abs(mode.dmPelsWidth - width) / width + abs(mode.dmPelsHeight - height) / height
        aspect_error = abs(mode.dmPelsWidth / mode.dmPelsHeight - ratio) / ratio
        return (size_error + 3 * aspect_error, abs(mode.dmDisplayFrequency - FPS))

    return sorted((mode for mode in modes if mode.dmBitsPerPel == 32 and
                   mode.dmPelsWidth >= 320 and mode.dmPelsHeight >= 200 and
                   mode.dmPelsWidth % 2 == 0 and mode.dmPelsHeight % 2 == 0 and
                   mode.dmDisplayFrequency >= min(60, FPS)), key=score)


def set_virtual_resolution(selected, requested):
    """Choose only driver-supported modes on the identified virtual monitor."""
    user32 = ctypes.windll.user32
    enum = user32.EnumDisplaySettingsW
    enum.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.POINTER(DisplayMode)]
    enum.restype = ctypes.c_int
    change = user32.ChangeDisplaySettingsExW
    change.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(DisplayMode), ctypes.c_void_p,
                       ctypes.c_uint32, ctypes.c_void_p]
    change.restype = ctypes.c_int32
    current = DisplayMode()
    current.dmSize = ctypes.sizeof(current)
    if not enum(selected["name"], 0xffffffff, ctypes.byref(current)):
        raise RuntimeError("Could not read the virtual monitor's current mode")
    if ((current.dmPelsWidth, current.dmPelsHeight) == requested and
            current.dmDisplayFrequency >= min(60, FPS)):
        return requested
    modes = []
    index = 0
    while True:
        mode = DisplayMode()
        mode.dmSize = ctypes.sizeof(mode)
        if not enum(selected["name"], index, ctypes.byref(mode)):
            break
        modes.append(mode)
        index += 1
    exact_modes = [mode for mode in ranked_display_modes(modes, requested)
                   if (mode.dmPelsWidth, mode.dmPelsHeight) == requested]
    if not exact_modes:
        raise RuntimeError(f"Virtual display has no exact {requested[0]}x{requested[1]} mode. "
                           "Add that resolution in Virtual Driver Control, then reconnect.")
    for mode in exact_modes:
        # Retain desktop position and orientation from the current mode.
        target = DisplayMode.from_buffer_copy(current)
        target.dmPelsWidth, target.dmPelsHeight = mode.dmPelsWidth, mode.dmPelsHeight
        target.dmDisplayFrequency = mode.dmDisplayFrequency
        target.dmBitsPerPel = 32
        target.dmFields |= 0x00040000 | 0x00080000 | 0x00100000 | 0x00400000
        if change(selected["name"], ctypes.byref(target), None, 2, None) != 0:  # CDS_TEST
            continue
        if change(selected["name"], ctypes.byref(target), None, 0, None) == 0:
            return target.dmPelsWidth, target.dmPelsHeight
    raise RuntimeError(f"Windows could not apply exact virtual display mode {requested[0]}x{requested[1]}. "
                       "Check Virtual Driver Control and reconnect.")


class ManagedDisplay:
    """DK Remote's lease on the shared display manager (Capture display: virtual-auto).

    The first receiver turns MTT on and the physical monitors off; a few
    seconds after the last receiver leaves they come back. If this process
    dies, the manager notices and restores the monitors itself.
    """

    NAME = "dk-remote"
    RELEASE_DELAY = 4.0  # Reconnects (mode changes, layout moves) keep the lease.

    def __init__(self):
        self.held = False
        self.first = True
        self.lock = asyncio.Lock()
        self.release_task = None

    async def acquire(self, requested, extra=None):
        if self.release_task and not self.release_task.done():
            self.release_task.cancel()
        self.release_task = None
        async with self.lock:
            if self.held:
                return
            if display_manager is None:
                raise RuntimeError("display_manager.py is missing next to remote_host.py.")
            width, height = requested
            try:
                reply = await asyncio.to_thread(display_manager.acquire, self.NAME, pid=os.getpid(),
                                                width=width, height=height, fps=FPS,
                                                modes=extra)
            except RuntimeError as exc:
                raise RuntimeError("Automatic virtual display: " + str(exc)) from exc
            self.held = True
            # [2026.12.08] DK Remote sets the size even when another app holds the display too.
            # Sunshine keeps its lease after Moonlight disconnects without quitting the app
            # (its Undo command only runs on quit), so DK Remote was stuck at the size
            # Moonlight last used. Kineto's choice: DK Remote always wins (a Moonlight stream
            # that really is live at the same time changes size with it).
            self.first = True
            others = [name for name in reply.get("holders", []) if name != self.NAME]
            print(f"[display] Streaming layout on ({reply.get('display')})" +
                  (f"; also used by {', '.join(others)}" if others else ""))

    def release_soon(self):
        if self.held and not (self.release_task and not self.release_task.done()):
            self.release_task = asyncio.create_task(self._release_later())

    async def _release_later(self):
        await asyncio.sleep(self.RELEASE_DELAY)
        if not sessions:
            await self.release()

    async def release(self):
        async with self.lock:
            if not self.held:
                return
            self.held = False
            try:
                await asyncio.to_thread(display_manager.release, self.NAME)
                print("[display] Last receiver left; display manager restores the monitors when no other app streams.")
            except Exception as exc:
                print("[display] Could not release the display lease (the manager will notice this "
                      "process exit):", exc)


async def select_managed_display():
    # DXGI can lag the display switch by a moment.
    deadline = time.monotonic() + 8
    while True:
        try:
            return await asyncio.to_thread(select_capture_display)
        except RuntimeError:
            if time.monotonic() > deadline:
                raise
            await asyncio.sleep(0.25)


async def apply_receiver_scale(selected, screen, managed=None):
    """Phones get Windows text at a readable size (virtual displays only)."""
    if (IS_MAC or display_manager is None or CAPTURE_DISPLAY not in ("virtual", MANAGED_DISPLAY)
            or (managed is not None and not managed.first)):
        return None
    scale = display_manager.receiver_scale(screen)
    shrink = screen.get("shrink") if isinstance(screen, dict) else None
    if type(shrink) is int and 10 <= shrink < 100:
        print(f"[display] Text size {shrink}%: Windows runs at {screen.get('width')}x{screen.get('height')} "
              "(100%) and the receiver shrinks the picture to fit")
    if not scale:
        return None
    try:
        applied = await asyncio.to_thread(display_manager.set_scale, selected["name"], scale)
    except Exception as exc:
        print("[display] Could not change Windows scale:", exc)
        return None
    if applied:
        selected["scale"] = applied
        print(f"[display] Windows scale {applied}% for this receiver")
    return applied


def receiver_modes(screen):
    """The receiver's other likely sizes (it may turn), to add to MTT up front."""
    modes = screen.get("modes") if isinstance(screen, dict) else None
    result = []
    for item in modes[:4] if isinstance(modes, list) else []:
        if (isinstance(item, list) and len(item) == 2 and all(type(v) is int for v in item) and
                320 <= item[0] <= 8192 and 200 <= item[1] <= 8192 and not item[0] % 2 and not item[1] % 2):
            result.append(item)
    return result


async def check_display_colors(selected):
    """Windows HDR on the streamed display makes an 8-bit capture look washed out."""
    if IS_MAC or display_manager is None or not hasattr(display_manager, "hdr_enabled"):
        return
    try:
        enabled = await asyncio.to_thread(display_manager.hdr_enabled, selected["name"])
    except Exception as exc:
        print("[display] Could not check HDR:", exc)
        return
    if enabled:
        selected["colorNote"] = ("Windows HDR is on for the streamed display, which makes the stream "
                                 "look washed out. Turn it off: Settings > System > Display > HDR.")
        print("[display]", selected["colorNote"])
    else:
        selected.pop("colorNote", None)


async def capture_for_controller(requested, managed=None, extra=None):
    if managed is not None:
        await managed.acquire(requested, extra)
        selected = await select_managed_display()
    else:
        selected = await asyncio.to_thread(select_capture_display)
    # Another app (Sunshine) streaming the same virtual display keeps its mode.
    may_change_mode = managed is None or managed.first
    if (not IS_MAC and CAPTURE_DISPLAY in ("virtual", MANAGED_DISPLAY) and not sessions and may_change_mode
            and all(size % 2 == 0 for size in requested)):
        try:
            target = await asyncio.to_thread(set_virtual_resolution, selected, requested)
        except RuntimeError as exc:
            print("[display] Exact virtual mode unavailable; using current mode:", exc)
        else:
            # DXGI output indexes/bounds can change when Windows changes a mode.
            for _ in range(30):
                selected = await asyncio.to_thread(select_capture_display)
                if (selected["width"], selected["height"]) == target:
                    break
                await asyncio.sleep(0.1)
    selected["requestedWidth"], selected["requestedHeight"] = requested
    actual = selected["width"], selected["height"]
    if actual != requested:
        selected["resolutionNote"] = (f"Host {actual[0]}x{actual[1]} differs from receiver "
                                      f"{requested[0]}x{requested[1]}; fitting the picture. "
                                      "Matching resolutions gives the sharpest image.")
    else:
        selected["resolutionNote"] = "Host and receiver pixel dimensions match"
    print(f'[display] Controller {requested[0]}x{requested[1]} -> stream {actual[0]}x{actual[1]}')
    return selected


def _com_method(pointer, index, result, *arguments):
    table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(result, ctypes.c_void_p, *arguments)(table[index])


def _com_release(pointer):
    _com_method(pointer, 2, ctypes.c_ulong)(pointer)


def windows_virtual_monitors():
    user32 = ctypes.windll.user32
    enum = user32.EnumDisplayDevicesW
    enum.argtypes = [ctypes.c_wchar_p, ctypes.c_ulong,
                     ctypes.POINTER(DisplayDevice), ctypes.c_ulong]
    enum.restype = ctypes.c_int
    monitors = {}
    adapter_index = 0
    while True:
        adapter = DisplayDevice()
        adapter.cb = ctypes.sizeof(adapter)
        if not enum(None, adapter_index, ctypes.byref(adapter), 0):
            break
        monitor_index = 0
        while True:
            monitor = DisplayDevice()
            monitor.cb = ctypes.sizeof(monitor)
            if not enum(adapter.DeviceName, monitor_index, ctypes.byref(monitor), 0):
                break
            identity = (monitor.DeviceID + " " + monitor.DeviceString + " " +
                        adapter.DeviceString).lower()
            if any(marker in identity for marker in ("mtt1337", "mttvdd", "vdd by mtt", "virtual display driver")):
                monitors[adapter.DeviceName.upper()] = monitor.DeviceID or monitor.DeviceString
            monitor_index += 1
        adapter_index += 1
    return monitors


def windows_primary_display_name():
    user32 = ctypes.windll.user32
    enum = user32.EnumDisplayDevicesW
    enum.argtypes = [ctypes.c_wchar_p, ctypes.c_ulong,
                     ctypes.POINTER(DisplayDevice), ctypes.c_ulong]
    enum.restype = ctypes.c_int
    names = []
    index = 0
    while True:
        adapter = DisplayDevice()
        adapter.cb = ctypes.sizeof(adapter)
        if not enum(None, index, ctypes.byref(adapter), 0):
            break
        if adapter.StateFlags & 0x4:  # DISPLAY_DEVICE_PRIMARY_DEVICE
            names.append(adapter.DeviceName.upper())
        index += 1
    if len(names) != 1:
        raise RuntimeError("Windows did not identify exactly one primary display. Check Display settings.")
    return names[0]


def dxgi_outputs():
    iid = Guid((ctypes.c_byte * 16).from_buffer_copy(
        uuid.UUID("770aae78-f26f-4dba-a829-253c83d1b387").bytes_le))
    factory = ctypes.c_void_p()
    create = ctypes.windll.dxgi.CreateDXGIFactory1
    create.argtypes = [ctypes.POINTER(Guid), ctypes.POINTER(ctypes.c_void_p)]
    create.restype = ctypes.c_long
    result = create(ctypes.byref(iid), ctypes.byref(factory))
    if result < 0:
        raise RuntimeError(f"CreateDXGIFactory1 failed (0x{result & 0xffffffff:08x})")
    outputs = []
    try:
        adapter_index = 0
        while True:
            adapter = ctypes.c_void_p()
            hr = _com_method(factory, 7, ctypes.c_long, ctypes.c_uint,
                             ctypes.POINTER(ctypes.c_void_p))(
                                 factory, adapter_index, ctypes.byref(adapter))
            if hr < 0:
                break
            try:
                output_index = 0
                while True:
                    output = ctypes.c_void_p()
                    hr = _com_method(adapter, 7, ctypes.c_long, ctypes.c_uint,
                                     ctypes.POINTER(ctypes.c_void_p))(
                                         adapter, output_index, ctypes.byref(output))
                    if hr < 0:
                        break
                    try:
                        desc = DxgiOutputDesc()
                        hr = _com_method(output, 7, ctypes.c_long,
                                         ctypes.POINTER(DxgiOutputDesc))(
                                             output, ctypes.byref(desc))
                        if hr >= 0 and desc.AttachedToDesktop:
                            bounds = desc.DesktopCoordinates
                            outputs.append({"adapter": adapter_index, "output": output_index,
                                            "name": desc.DeviceName.upper(),
                                            "bounds": (bounds.left, bounds.top, bounds.right, bounds.bottom)})
                    finally:
                        _com_release(output)
                    output_index += 1
            finally:
                _com_release(adapter)
            adapter_index += 1
    finally:
        _com_release(factory)
    return outputs


def select_capture_display():
    if IS_MAC:
        return select_mac_display()
    if CAPTURE_DISPLAY == "primary":
        primary_name = windows_primary_display_name()
        matches = [output for output in dxgi_outputs()
                   if output["name"] == primary_name]
        if len(matches) != 1:
            raise RuntimeError("Could not identify the primary Windows display. Check Display settings "
                               "or choose a display manually.")
        selected = dict(matches[0], identity="primary display")
        bounds = selected["bounds"]
        selected["width"], selected["height"] = bounds[2] - bounds[0], bounds[3] - bounds[1]
        return selected
    if CAPTURE_DISPLAY == "manual":
        matches = [output for output in dxgi_outputs()
                   if output["adapter"] == DISPLAY_ADAPTER_INDEX and
                   output["output"] == DISPLAY_OUTPUT_INDEX]
        if len(matches) != 1:
            raise RuntimeError("Manual DXGI adapter/output was not found. Check DK_DISPLAY_ADAPTER_INDEX "
                               "and DK_DISPLAY_OUTPUT_INDEX.")
        selected = dict(matches[0], identity="manual display")
        bounds = selected["bounds"]
        selected["width"], selected["height"] = bounds[2] - bounds[0], bounds[3] - bounds[1]
        return selected
    monitors = windows_virtual_monitors()
    matches = [dict(output, identity=monitors[output["name"]])
               for output in dxgi_outputs() if output["name"] in monitors]
    if len(matches) != 1:
        detail = "not found" if not matches else "multiple virtual monitors active"
        raise RuntimeError("MttVDD virtual display " + detail +
                           ". Activate exactly one virtual display; "
                           "refusing to stream a physical monitor.")
    selected = matches[0]
    bounds = selected["bounds"]
    selected["width"], selected["height"] = bounds[2] - bounds[0], bounds[3] - bounds[1]
    return selected


class MacPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class MacSize(ctypes.Structure):
    _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double)]


class MacRect(ctypes.Structure):
    _fields_ = [("origin", MacPoint), ("size", MacSize)]


def select_mac_display():
    """Use the same CoreGraphics screen order as FFmpeg's AVFoundation input."""
    core = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    core.CGGetActiveDisplayList.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32),
                                            ctypes.POINTER(ctypes.c_uint32)]
    core.CGGetActiveDisplayList.restype = ctypes.c_int32
    core.CGDisplayPixelsWide.argtypes = [ctypes.c_uint32]
    core.CGDisplayPixelsWide.restype = ctypes.c_size_t
    core.CGDisplayPixelsHigh.argtypes = [ctypes.c_uint32]
    core.CGDisplayPixelsHigh.restype = ctypes.c_size_t
    core.CGDisplayBounds.argtypes = [ctypes.c_uint32]
    core.CGDisplayBounds.restype = MacRect
    count = ctypes.c_uint32()
    displays = (ctypes.c_uint32 * 32)()
    if core.CGGetActiveDisplayList(32, displays, ctypes.byref(count)) != 0:
        raise RuntimeError("Could not list Mac displays")
    if not 0 <= MAC_SCREEN_INDEX < count.value:
        raise RuntimeError(f"DK_MAC_SCREEN_INDEX={MAC_SCREEN_INDEX} is unavailable; "
                           f"this Mac has {count.value} active display(s).")
    display = displays[MAC_SCREEN_INDEX]
    rect = core.CGDisplayBounds(display)
    left, top = round(rect.origin.x), round(rect.origin.y)
    right, bottom = round(rect.origin.x + rect.size.width), round(rect.origin.y + rect.size.height)
    selected = {"adapter": 0, "output": MAC_SCREEN_INDEX, "name": f"Capture screen {MAC_SCREEN_INDEX}",
                "identity": f"CoreGraphics display {display}", "bounds": (left, top, right, bottom),
                "width": int(core.CGDisplayPixelsWide(display)),
                "height": int(core.CGDisplayPixelsHigh(display))}
    pixels = mac_display_pixels(core, display) or (selected["width"], selected["height"])
    selected["pixelWidth"], selected["pixelHeight"] = pixels
    cap = intel_mac_fps_cap(pixels)
    if cap:
        selected["fpsCap"] = cap
        selected["intelNote"] = (f"Intel Mac: {cap} FPS for this {pixels[0]}x{pixels[1]} screen. For 60 FPS, set it to "
                                 f"1920x1200 or smaller (or a BetterDisplay screen the receiver's size), or start with DK_FPS=60.")
    return selected


def mac_display_pixels(core, display):
    """[2026.12.03.2] The screen's real pixels (what AVFoundation captures; twice the points on Retina)."""
    try:
        core.CGDisplayCopyDisplayMode.argtypes = [ctypes.c_uint32]
        core.CGDisplayCopyDisplayMode.restype = ctypes.c_void_p
        core.CGDisplayModeGetPixelWidth.argtypes = [ctypes.c_void_p]
        core.CGDisplayModeGetPixelWidth.restype = ctypes.c_size_t
        core.CGDisplayModeGetPixelHeight.argtypes = [ctypes.c_void_p]
        core.CGDisplayModeGetPixelHeight.restype = ctypes.c_size_t
        core.CGDisplayModeRelease.argtypes = [ctypes.c_void_p]
        mode = core.CGDisplayCopyDisplayMode(display)
        if not mode:
            return None
        try:
            size = int(core.CGDisplayModeGetPixelWidth(mode)), int(core.CGDisplayModeGetPixelHeight(mode))
        finally:
            core.CGDisplayModeRelease(mode)
        return size if all(size) else None
    except Exception:
        return None


def intel_mac_fps_cap(pixels):
    """[2026.12.03.2] The frame rate an Intel Mac keeps up with at this size (None: no limit)."""
    if not IS_INTEL_MAC or FPS_CHOSEN or FPS <= INTEL_MAC_BIG_FPS:
        return None
    width, height = pixels
    return INTEL_MAC_BIG_FPS if width * height > INTEL_MAC_60FPS_PIXELS else None


class MouseInput(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long),
                ("mouseData", ctypes.c_ulong), ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong), ("dwExtraInfo", ctypes.c_size_t)]


class InputUnion(ctypes.Union):
    _fields_ = [("mi", MouseInput)]


class Input(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ulong), ("data", InputUnion)]


class KeyboardInput(ctypes.Structure):
    _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort),
                ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong),
                ("dwExtraInfo", ctypes.c_size_t)]


class KeyInputUnion(ctypes.Union):
    _fields_ = [("mi", MouseInput), ("ki", KeyboardInput)]


class KeyInput(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ulong), ("data", KeyInputUnion)]


def inject_event(event):
    user32 = ctypes.windll.user32
    if user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(event)) != 1:
        if is_admin():
            raise RuntimeError("Windows rejected input while the host is already administrator. "
                               "UAC screens still require approval on the PC. "
                               "If this is Task Manager, send the host's [input] error log.")
        raise RuntimeError("Windows blocked input: the host is not administrator. "
                           "Restart it and approve the Windows prompt on the PC before connecting.")


def inject_virtual_key(vk, down):
    if os.name != "nt":
        (keyboard.press if down else keyboard.release)(KeyCode.from_vk(vk))
        return
    scan = ctypes.windll.user32.MapVirtualKeyW(vk, 0)  # MAPVK_VK_TO_VSC
    extended = vk in {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28,
                      0x2D, 0x2E, 0x5B, 0x5C, 0x5D, 0x6F, 0x90, 0xA3, 0xA5}
    flags = (0 if down else 0x0002) | (0x0001 if extended else 0)
    # Games such as Roblox read the keyboard's scan codes (raw input), and
    # ignore keys sent only as virtual-key codes: send it as a key press,
    # the way a real keyboard does. Keys without a scan code keep the VK, as
    # do Pause, Print Screen and Num Lock, whose scan codes are ambiguous.
    if vk in (0x13, 0x2C, 0x90):
        scan_only = False
    else:
        scan_only = bool(scan)
    if scan_only:
        flags |= 0x0008  # KEYEVENTF_SCANCODE
    event = KeyInput(1, KeyInputUnion(ki=KeyboardInput(0 if scan_only else vk, scan, flags, 0, 0)))
    inject_event(event)


CODE_VK = {
    "Escape": 0x1B, "Backquote": 0xC0, "Backspace": 0x08, "Tab": 0x09,
    "Enter": 0x0D, "Space": 0x20, "CapsLock": 0x14,
    "ShiftLeft": 0xA0, "ShiftRight": 0xA1, "ControlLeft": 0xA2, "ControlRight": 0xA3,
    "AltLeft": 0xA4, "AltRight": 0xA5, "MetaLeft": 0x5B, "MetaRight": 0x5C,
    "ArrowLeft": 0x25, "ArrowUp": 0x26, "ArrowRight": 0x27, "ArrowDown": 0x28,
    "PageUp": 0x21, "PageDown": 0x22, "End": 0x23, "Home": 0x24,
    "Insert": 0x2D, "Delete": 0x2E, "PrintScreen": 0x2C, "Pause": 0x13,
    "ScrollLock": 0x91, "NumLock": 0x90, "ContextMenu": 0x5D,
    "Minus": 0xBD, "Equal": 0xBB, "BracketLeft": 0xDB, "BracketRight": 0xDD,
    "Backslash": 0xDC, "Semicolon": 0xBA, "Quote": 0xDE, "Comma": 0xBC,
    "Period": 0xBE, "Slash": 0xBF, "NumpadAdd": 0x6B, "NumpadSubtract": 0x6D,
    "NumpadMultiply": 0x6A, "NumpadDivide": 0x6F, "NumpadDecimal": 0x6E,
}
CODE_VK.update({"Key" + chr(i): i for i in range(ord("A"), ord("Z") + 1)})
CODE_VK.update({"Digit" + str(i): ord(str(i)) for i in range(10)})
CODE_VK.update({"Numpad" + str(i): 0x60 + i for i in range(10)})
CODE_VK.update({"F" + str(i): 0x6F + i for i in range(1, 25)})


def inject_button(button, down):
    if os.name == "nt":
        flags = {Button.left: (0x0002, 0x0004), Button.right: (0x0008, 0x0010),
                 Button.middle: (0x0020, 0x0040)}[button][not down]
        inject_event(Input(0, InputUnion(mi=MouseInput(0, 0, 0, flags, 0, 0))))
    else:
        (mouse.press if down else mouse.release)(button)


def windows_scroll_amount(horizontal=False):
    if os.name != "nt":
        return 3
    value = ctypes.c_uint(3)
    # SPI_GETWHEELSCROLLCHARS / SPI_GETWHEELSCROLLLINES.
    command = 0x006C if horizontal else 0x0068
    if not ctypes.windll.user32.SystemParametersInfoW(command, 0, ctypes.byref(value), 0):
        return 3
    return value.value


class HostInputState:
    """Inject the HTML's requested keys verbatim and retain fractional scroll."""

    def __init__(self, page_height=HEIGHT):
        self.keys = {}
        self.buttons = set()
        self.last_error = 0
        self.scroll_remainder = [0.0, 0.0]
        self.page_height = page_height
        self.touch = None

    def key(self, name, code, down):
        identity = code or name
        token = self.keys.get(identity) if not down else None
        if token is None:
            if os.name == "nt" and code in CODE_VK:
                token = ("vk", CODE_VK[code])
            elif os.name == "nt" and name == "Escape":
                token = ("vk", 0x1B)
            elif os.name == "nt" and name in ("`", "~"):
                token = ("vk", 0xC0)
            else:
                key = resolve_key(name)
                if key is None:
                    return
                value = getattr(key, "value", key)
                vk = getattr(value, "vk", None)
                token = ("vk", vk) if os.name == "nt" and vk is not None else ("key", key)
        if token[0] == "vk":
            inject_virtual_key(token[1], down)
        else:
            (keyboard.press if down else keyboard.release)(token[1])
        if down:
            self.keys[identity] = token
        else:
            self.keys.pop(identity, None)

    def release_all(self):
        for token in list(self.keys.values()):
            try:
                if token[0] == "vk":
                    inject_virtual_key(token[1], False)
                else:
                    keyboard.release(token[1])
            except Exception:
                pass
        self.keys.clear()
        for button in list(self.buttons):
            try:
                inject_button(button, False)
            except Exception:
                pass
        self.buttons.clear()
        self.scroll_remainder = [0.0, 0.0]
        if self.touch:
            self.touch.release_all()

    def scroll_pixels(self, dx, dy, line_pixels=16):
        line_pixels = max(8.0, min(64.0, float(line_pixels)))
        for axis, pixels in enumerate((dx, dy)):
            pixels = max(-10000.0, min(10000.0, float(pixels)))
            if os.name != "nt":
                total = self.scroll_remainder[axis] + pixels / line_pixels
                steps = int(total)
                self.scroll_remainder[axis] = total - steps
                if steps:
                    mouse.scroll(steps if axis == 0 else 0, -steps if axis == 1 else 0)
                continue
            amount = windows_scroll_amount(horizontal=axis == 0)
            if amount == 0:
                continue
            pixels_per_notch = self.page_height if amount == 0xFFFFFFFF else max(1, amount) * line_pixels
            # Browser +Y is down; Windows positive WHEEL is up. Positive
            # browser +X and Windows HWHEEL both scroll to the right.
            units = pixels * 120.0 / pixels_per_notch * (1 if axis == 0 else -1)
            total = units + self.scroll_remainder[axis]
            whole = int(total)
            self.scroll_remainder[axis] = total - whole
            if not whole:
                continue
            flags = 0x1000 if axis == 0 else 0x0800
            inject_event(Input(0, InputUnion(mi=MouseInput(0, 0, whole & 0xFFFFFFFF, flags, 0, 0))))


class CursorInfo(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint32), ("flags", ctypes.c_uint32), ("hCursor", ctypes.c_void_p),
                ("ptScreenPos", ctypes.c_int32 * 2)]


# Windows' standard pointers (IDC_*) and the browser cursor that looks the same.
CURSOR_NAMES = {32512: "default", 32513: "text", 32514: "wait", 32515: "crosshair", 32516: "default",
                32642: "nwse-resize", 32643: "nesw-resize", 32644: "ew-resize", 32645: "ns-resize",
                32646: "move", 32648: "not-allowed", 32649: "pointer", 32650: "progress", 32651: "help",
                32671: "pointer", 32672: "pointer"}
_cursor_handles = None


def host_cursor_shape():
    """The pointer Windows shows now, as a CSS cursor name: "pointer" over links,
    "text" over text boxes, resize arrows on window edges... "none" when an app
    hides it, "default" for an app's own drawn pointer."""
    global _cursor_handles
    if os.name != "nt":
        return None
    user32 = ctypes.windll.user32
    if _cursor_handles is None:
        user32.LoadCursorW.restype = ctypes.c_void_p
        user32.LoadCursorW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        _cursor_handles = {}
        for ident, name in CURSOR_NAMES.items():
            handle = user32.LoadCursorW(None, ctypes.c_void_p(ident))  # shared system handles
            if handle:
                _cursor_handles[handle] = name
    info = CursorInfo()
    info.cbSize = ctypes.sizeof(info)
    if not user32.GetCursorInfo(ctypes.byref(info)):
        return None  # (the sign-in or UAC screen)
    if not info.flags & 0x1:  # CURSOR_SHOWING
        return "default" if info.flags & 0x2 else "none"  # (suppressed for touch input: keep an arrow)
    return _cursor_handles.get(info.hCursor, "default")


def host_mouse_state(selected=None):
    """Clipping indicates many games' mouse capture; raw-input-only games may not clip."""
    if os.name != "nt":
        return {"locked": None, "method": "unavailable"}
    user32 = ctypes.windll.user32
    clip = Rect()
    if not user32.GetClipCursor(ctypes.byref(clip)):
        return {"locked": None, "method": "unavailable"}
    left, top = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)
    width, height = user32.GetSystemMetrics(78), user32.GetSystemMetrics(79)
    full = (left, top, left + width, top + height)
    rectangle = (clip.left, clip.top, clip.right, clip.bottom)
    confined = width > 0 and height > 0 and rectangle != full
    bounds = selected["bounds"] if selected else full
    on_stream = (clip.right > bounds[0] and clip.left < bounds[2] and
                 clip.bottom > bounds[1] and clip.top < bounds[3])
    state = {"locked": bool(confined and on_stream), "method": "Windows cursor clipping"}
    try:
        state["cursor"] = host_cursor_shape()
    except Exception:
        pass
    return state


def move_mouse_to(position):
    """Move the cursor the way a mouse (or tablet) does.

    SetCursorPos only places the cursor: games that read raw mouse input,
    such as Roblox, never see it move and ignore clicks on their buttons.
    An absolute SendInput move is a real mouse event; SetCursorPos after it
    corrects the rounding of Windows' 0-65535 coordinates."""
    if os.name != "nt":
        mouse.position = position
        return
    user32 = ctypes.windll.user32
    left, top = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)
    width, height = user32.GetSystemMetrics(78), user32.GetSystemMetrics(79)
    if width > 1 and height > 1:
        nx = round((position[0] - left) * 65535 / (width - 1))
        ny = round((position[1] - top) * 65535 / (height - 1))
        flags = 0x0001 | 0x8000 | 0x4000  # MOVE | ABSOLUTE | VIRTUALDESK
        inject_event(Input(0, InputUnion(mi=MouseInput(max(0, min(65535, nx)), max(0, min(65535, ny)),
                                                       0, flags, 0, 0))))
    if not user32.SetCursorPos(*position):
        raise RuntimeError("Windows blocked cursor movement; run the host as administrator.")


def move_mouse_relative(dx, dy):
    dx = max(-2048, min(2048, int(dx)))
    dy = max(-2048, min(2048, int(dy)))
    if dx or dy:
        if os.name == "nt":
            event = Input(0, InputUnion(mi=MouseInput(dx, dy, 0, 0x0001, 0, 0)))
            inject_event(event)
        else:
            mouse.move(dx, dy)


class PointerInfo(ctypes.Structure):
    _fields_ = [("pointerType", ctypes.c_uint32), ("pointerId", ctypes.c_uint32),
                ("frameId", ctypes.c_uint32), ("pointerFlags", ctypes.c_uint32),
                ("sourceDevice", ctypes.c_void_p), ("hwndTarget", ctypes.c_void_p),
                ("ptPixelLocation", ctypes.c_int32 * 2), ("ptHimetricLocation", ctypes.c_int32 * 2),
                ("ptPixelLocationRaw", ctypes.c_int32 * 2), ("ptHimetricLocationRaw", ctypes.c_int32 * 2),
                ("dwTime", ctypes.c_uint32), ("historyCount", ctypes.c_uint32),
                ("InputData", ctypes.c_int32), ("dwKeyStates", ctypes.c_uint32),
                ("PerformanceCount", ctypes.c_uint64), ("ButtonChangeType", ctypes.c_int32)]


class TouchRect(ctypes.Structure):
    _fields_ = [("left", ctypes.c_int32), ("top", ctypes.c_int32),
                ("right", ctypes.c_int32), ("bottom", ctypes.c_int32)]


class PointerTouchInfo(ctypes.Structure):
    _fields_ = [("pointerInfo", PointerInfo), ("touchFlags", ctypes.c_uint32),
                ("touchMask", ctypes.c_uint32), ("rcContact", TouchRect), ("rcContactRaw", TouchRect),
                ("orientation", ctypes.c_uint32), ("pressure", ctypes.c_uint32)]


class TouchInput:
    """The receiver's fingers as a real Windows touchscreen (InjectTouchInput).

    The receiver sends every finger that is touching, each time one changes.
    Windows needs all touching contacts in every injected frame, and cancels a
    contact that is not updated for a while, so held fingers are repeated.
    On macOS (no touch injection) the first finger drives the mouse instead.
    """

    MAX_CONTACTS = 10
    HOLD_REPEAT = 0.1
    PT_TOUCH = 2
    DOWN, UPDATE, UP = 0x10000, 0x20000, 0x40000
    IN_RANGE, IN_CONTACT, CANCELED = 0x2, 0x4, 0x8000
    TOUCH_MASK_CONTACTAREA = 0x1
    windows_ready = None

    def __init__(self, selected=None, inject=None):
        self.selected = selected
        self.inject = inject or self._windows_inject
        self.active = {}
        self.last_frame = 0.0
        self.mouse_id = None
        self.repeat_task = None

    def position(self, x, y):
        x = max(0.0, min(1.0, float(x)))
        y = max(0.0, min(1.0, float(y)))
        if self.selected and self.selected.get("bounds"):
            left, top, right, bottom = self.selected["bounds"]
        else:
            width, height = screen_size()
            left, top, right, bottom = 0, 0, width, height
        return (left + round(x * max(0, right - left - 1)),
                top + round(y * max(0, bottom - top - 1)))

    def frame(self, points):
        """points: [{"id": 0-9, "x": 0-1, "y": 0-1, "state": down|move|up|cancel}]"""
        contacts, ending = [], []
        for point in points[:self.MAX_CONTACTS] if isinstance(points, list) else []:
            if not isinstance(point, dict):
                continue
            ident = point.get("id")
            state = point.get("state")
            if type(ident) is not int or not 0 <= ident < self.MAX_CONTACTS:
                continue
            if state not in ("down", "move", "up", "cancel"):
                continue
            if state in ("down", "move"):
                position = self.position(point.get("x", 0), point.get("y", 0))
                if state == "down" and ident in self.active:
                    ending.append((ident, self.active[ident], "up"))  # A missed lift.
                    self.inject(ending)
                    ending = []
                    del self.active[ident]
                flag = "down" if ident not in self.active else "move"
                self.active[ident] = position
                contacts.append((ident, position, flag))
            elif ident in self.active:
                contacts.append((ident, self.active.pop(ident), state))
        # Fingers that are still touching but did not change are repeated as-is.
        changed = {ident for ident, _position, _state in contacts}
        contacts += [(ident, position, "move") for ident, position in self.active.items()
                     if ident not in changed]
        if contacts:
            self.inject(contacts)
            self.last_frame = time.monotonic()
        self._keep_alive()

    def release_all(self):
        if self.active:
            contacts = [(ident, position, "cancel") for ident, position in self.active.items()]
            self.active.clear()
            try:
                self.inject(contacts)
            except Exception:
                pass
        if self.repeat_task and not self.repeat_task.done():
            self.repeat_task.cancel()
        self.repeat_task = None

    def _keep_alive(self):
        if not self.active or (self.repeat_task and not self.repeat_task.done()):
            return
        try:
            self.repeat_task = asyncio.get_running_loop().create_task(self._repeat())
        except RuntimeError:
            self.repeat_task = None  # No event loop (tests).

    async def _repeat(self):
        while self.active:
            await asyncio.sleep(self.HOLD_REPEAT)
            if self.active and time.monotonic() - self.last_frame >= self.HOLD_REPEAT:
                try:
                    self.inject([(ident, position, "move") for ident, position in self.active.items()])
                except Exception as exc:
                    print("[touch]", exc)
                    self.active.clear()
                    return
                self.last_frame = time.monotonic()

    def _windows_inject(self, contacts):
        if os.name != "nt":
            self._mouse_fallback(contacts)
            return
        user32 = ctypes.windll.user32
        if TouchInput.windows_ready is None:
            # TOUCH_FEEDBACK_DEFAULT shows Windows' touch circles.
            TouchInput.windows_ready = bool(user32.InitializeTouchInjection(self.MAX_CONTACTS, 0x1))
        if not TouchInput.windows_ready:
            raise RuntimeError("Windows touch injection is unavailable (Windows 8 or newer is needed).")
        frame = (PointerTouchInfo * len(contacts))()
        for item, (ident, (x, y), state) in zip(frame, contacts):
            info = item.pointerInfo
            info.pointerType = self.PT_TOUCH
            info.pointerId = ident
            info.ptPixelLocation[0], info.ptPixelLocation[1] = x, y
            info.pointerFlags = {"down": self.DOWN | self.IN_RANGE | self.IN_CONTACT,
                                 "move": self.UPDATE | self.IN_RANGE | self.IN_CONTACT,
                                 "up": self.UP,
                                 "cancel": self.UP | self.CANCELED}[state]
            item.touchMask = self.TOUCH_MASK_CONTACTAREA
            item.rcContact = TouchRect(x - 2, y - 2, x + 2, y + 2)
        user32.InjectTouchInput.argtypes = [ctypes.c_uint32, ctypes.POINTER(PointerTouchInfo)]
        if not user32.InjectTouchInput(len(contacts), frame):
            error = ctypes.GetLastError()
            if contacts and all(state in ("up", "cancel") for _i, _p, state in contacts):
                return  # Windows already ended these contacts.
            raise RuntimeError(f"Windows rejected touch input (error {error}). "
                               "Run the host as administrator for elevated apps.")

    def _mouse_fallback(self, contacts):
        for ident, position, state in contacts:
            if self.mouse_id is None and state == "down":
                self.mouse_id = ident
            if ident != self.mouse_id:
                continue
            mouse.position = position
            if state == "down":
                mouse.press(Button.left)
            elif state in ("up", "cancel"):
                mouse.release(Button.left)
                self.mouse_id = None


class LatestH264Track(MediaStreamTrack):
    """Discard stale compressed packets only at a decodable keyframe."""

    kind = "video"

    def __init__(self, source):
        super().__init__()
        self.source = source
        self.pending = deque()
        self.skipped = 0
        self.peak_queue = 0
        self.sent_times = deque()
        self.changed = asyncio.Event()
        self.stopped = False
        self.last_pts = None
        self.last_send_time = None
        self.pts_offset = 0
        self.rebase = False
        # While the display changes size the old capture may end before its
        # replacement starts. Wait for the new source instead of ending the track.
        self.holding = False
        # End-to-end latency (Diagnostics): the RTP timestamp, host clock time and
        # capture + encode estimate of recent frames, sent to the receiver with
        # each pong. The receiver matches them to the frames it shows.
        self.sender = None
        self.rtp_origin = None
        self.stamps = deque(maxlen=90)
        self.stamps_sent = 0.0
        self.delay_floor = [None, None]  # lowest arrival delay, this and last half-minute
        self.delay_window = 0.0

    def host_delay_ms(self, raw_pts_seconds):
        """Capture + encode estimate for one frame: a fixed base (ddagrab copy and
        NVENC, about 5 ms) plus how much later it arrived than the fastest recent
        frame. FFmpeg's timestamps are capture times on a shifted clock, so only
        the extra part can be measured."""
        delay = time.perf_counter() - raw_pts_seconds
        now = time.monotonic()
        if now - self.delay_window > 30:
            self.delay_floor = [None, self.delay_floor[0]]
            self.delay_window = now
        if self.delay_floor[0] is None or delay < self.delay_floor[0]:
            self.delay_floor[0] = delay
        floor = min(value for value in self.delay_floor if value is not None)
        return HOST_PIPELINE_BASE_MS + min(250.0, max(0.0, (delay - floor) * 1000))

    def take_stamps(self):
        """Frames handed to WebRTC since the last call: [[rtp, host ms, capture+encode ms]]."""
        fresh = [item for item in self.stamps if item[1] > self.stamps_sent]
        if fresh:
            self.stamps_sent = fresh[-1][1]
        return fresh

    def replace_source(self, source, first_packet):
        # A new NVENC process begins with SPS/PPS/IDR. Switch at that IDR,
        # keeping the same RTP sender and its strictly increasing clock.
        self.delay_floor = [None, None]  # (a new FFmpeg has a new clock)
        self.skipped += self.queued()
        self.source = source
        self.pending.clear()
        self.pending.append(first_packet)
        self.rebase = True
        self.changed.set()

    async def source_packet(self):
        while not self.stopped:
            source = self.source
            self.changed.clear()
            read = asyncio.create_task(source.recv())
            changed = asyncio.create_task(self.changed.wait())
            ended = False
            try:
                await asyncio.wait((read, changed), return_when=asyncio.FIRST_COMPLETED)
                if source is self.source and not self.stopped:
                    ended = (self.holding and read.done() and not read.cancelled()
                             and read.exception() is not None)
                    if not ended:
                        return read.result()
            finally:
                for task in (read, changed):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(read, changed, return_exceptions=True)
            if ended:
                try:
                    await asyncio.wait_for(self.changed.wait(), timeout=10)
                except asyncio.TimeoutError:
                    break
            if self.pending:
                return self.pending.popleft()
        raise MediaStreamError

    def queued(self):
        return len(self.pending) + self.source._queue.qsize()

    def sent_rate(self):
        now = time.monotonic()
        while self.sent_times and self.sent_times[0] < now - 2:
            self.sent_times.popleft()
        if len(self.sent_times) < 2:
            return None
        return round((len(self.sent_times) - 1) / (self.sent_times[-1] - self.sent_times[0]), 1)

    async def recv(self):
        # MediaPlayer's MPEG-TS demux queue is unbounded. Preserve dependencies
        # by seeking the newest IDR, then send every packet after that IDR.
        queued = self.queued()
        self.peak_queue = max(self.peak_queue, queued)
        if queued > HOST_QUEUE_FRAMES:
            packets = list(self.pending)
            self.pending.clear()
            while True:
                try:
                    item = self.source._queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                if item is None:
                    self.source._queue.put_nowait(None)
                    break
                packets.append(item)
            keyframes = [i for i, packet in enumerate(packets)
                         if mark_h264_keyframe(packet).is_keyframe]
            if keyframes:
                start = keyframes[-1]
                self.skipped += start
                self.pending.extend(packets[start:])
            else:
                self.pending.extend(packets)
        packet = self.pending.popleft() if self.pending else await self.source_packet()
        mark_h264_keyframe(packet)
        now = time.monotonic()
        # aiortc adds a random origin to our 90 kHz timestamps. By now it has sent
        # every packet of the previous frame, so its last RTP timestamp minus that
        # frame's pts is the origin.
        if self.sender is not None and self.last_pts is not None:
            last_rtp = getattr(self.sender, "_RTCRtpSender__rtp_timestamp", None)
            if isinstance(last_rtp, int) and last_rtp:
                self.rtp_origin = (last_rtp - self.last_pts) & 0xFFFFFFFF
        host_ms = None
        if hasattr(packet, "pts") and packet.pts is not None and packet.time_base is not None:
            try:
                host_ms = self.host_delay_ms(float(packet.pts * packet.time_base))
            except Exception:
                host_ms = None
            pts = round(packet.pts * packet.time_base * 90000)
            if self.rebase:
                gap = max(1, round((now - self.last_send_time) * 90000)) if self.last_send_time else 1500
                self.pts_offset = (self.last_pts + gap if self.last_pts is not None else 0) - pts
                self.rebase = False
            pts += self.pts_offset
            if self.last_pts is not None:
                pts = max(self.last_pts + 1, pts)
            packet.pts = packet.dts = pts
            packet.time_base = fractions.Fraction(1, 90000)
            self.last_pts = pts
            if self.rtp_origin is not None:
                self.stamps.append([(self.rtp_origin + pts) & 0xFFFFFFFF, round(time.time() * 1000, 1),
                                    round(host_ms, 1) if host_ms is not None else None])
        self.last_send_time = now
        self.sent_times.append(now)
        return packet

    def stop(self):
        super().stop()
        self.stopped = True
        self.changed.set()
        # CapturePipeline ends FFmpeg before joining MediaPlayer's pipe reader.


class SpeakerLoopbackTrack(MediaStreamTrack):
    """Capture the configured host audio source without blocking the event loop."""

    kind = "audio"
    RATE = 48000
    SAMPLES = 960  # 20 ms, matching aiortc's Opus packet cadence.

    def __init__(self, loop):
        super().__init__()
        self.loop = loop
        self.queue = asyncio.Queue(maxsize=2)
        self.stopping = threading.Event()
        self.started = False
        self.pts = 0
        self.error = None
        self.device = "starting"
        self.captured = 0
        self.filled = 0
        self.last_capture = None
        self.last_fill = None
        self.last_sent = None
        self.level = 0.0
        self.pending_audio = deque(maxlen=2)
        self.audio_lock = threading.Lock()
        self.wake_scheduled = False

    def status(self):
        if self.error:
            return self.error
        if self.last_capture is None and self.last_fill is None:
            return "starting"
        now = time.monotonic()
        if self.last_capture is not None and now - self.last_capture < 1:
            return "streaming"
        return "streaming (nothing playing)" if self.last_fill is not None and now - self.last_fill < 1 else "capture stalled"

    # [2026.12.03.2] When nothing plays, WASAPI loopback hands over no sound at all, so
    # the host sent (almost) no audio packets: the receiver's jitter buffer saw long
    # gaps and bursts and grew to 0.3-1 s, a delay that stayed when sound came back.
    # After SILENCE_AFTER s without sound, silent frames keep the stream going on the
    # clock (Opus sends them in a few bytes), 2 frames behind it.
    SILENCE_AFTER = 0.1

    def fill_silence(self, capture_pts, wall_pts, silence):
        """Silent frames up to 2 frames behind the clock (wall_pts); the new capture_pts."""
        if wall_pts - capture_pts > self.RATE // 10:
            capture_pts = wall_pts - 2 * self.SAMPLES  # (a stall: carry on from now)
        while wall_pts - capture_pts > 2 * self.SAMPLES:
            self.publish((capture_pts, silence))
            capture_pts += self.SAMPLES
            self.filled += 1
            self.last_fill = time.monotonic()
        return capture_pts

    def publish(self, data):
        # A bounded asyncio queue alone doesn't bound the callbacks queued
        # by a capture thread while the event loop is busy.
        with self.audio_lock:
            self.pending_audio.append(data)
            if self.wake_scheduled:
                return
            self.wake_scheduled = True
        self.loop.call_soon_threadsafe(self.drain_audio)

    def drain_audio(self):
        with self.audio_lock:
            pending = list(self.pending_audio)
            self.pending_audio.clear()
            self.wake_scheduled = False
        for data in pending:
            self._enqueue(data)

    def _enqueue(self, data):
        if self.stopping.is_set():
            return
        if self.queue.full():
            self.queue.get_nowait()
        self.queue.put_nowait(data)

    def _open_source(self, sc):
        if IS_MAC:
            microphone = sc.get_microphone(MAC_AUDIO_DEVICE)
            if microphone is None:
                raise RuntimeError(f"Mac audio input {MAC_AUDIO_DEVICE!r} was not found. Install BlackHole 2ch.")
            return microphone, microphone.name, None
        speaker = sc.default_speaker()
        if speaker is None:
            raise RuntimeError("Windows has no default playback device")
        microphone = sc.get_microphone(speaker.id, include_loopback=True)
        if microphone is None or not microphone.isloopback:
            raise RuntimeError("WASAPI loopback for the default speaker was not found")
        return microphone, speaker.name, speaker.id

    def _default_speaker_id(self, sc):
        try:
            speaker = sc.default_speaker()
            return speaker.id if speaker is not None else None
        except Exception:
            return None

    def _capture(self):
        """Capture the default speaker, and follow it when it changes.

        Turning the monitors off removes their HDMI/DisplayPort speakers, so
        Windows picks another default device; a capture left on the old one
        would be silent, or fail and end the sound for the whole stream. The
        capture reopens on the new default (and after errors) instead."""
        try:
            import soundcard as sc
            import numpy as np
        except Exception as exc:
            self.error = str(exc)
            print("[audio] Loopback unavailable:", repr(exc))
            self.publish(None)
            return
        capture_pts = 0
        clock_origin = time.monotonic()
        failures = 0
        while not self.stopping.is_set():
            try:
                microphone, name, device_id = self._open_source(sc)
                self.device = name
                print("[audio] Capturing host audio source:", self.device)
                # WASAPI may ignore the requested blocksize. Keep the queue bounded
                # so delayed capture never accumulates stale sound.
                with microphone.recorder(samplerate=self.RATE, channels=2, blocksize=960) as recorder:
                    self.error = None
                    failures = 0
                    pending = np.empty((0, 2), dtype="float32")
                    silence = bytes(self.SAMPLES * 4)  # (s16 stereo)
                    last_sound = time.monotonic()
                    next_check = time.monotonic() + 2
                    while not self.stopping.is_set():
                        if device_id is not None and time.monotonic() >= next_check:
                            next_check = time.monotonic() + 2
                            current = self._default_speaker_id(sc)
                            if current is not None and current != device_id:
                                print("[audio] Windows changed the default speaker; following it.")
                                break
                        # Read the available WASAPI data, rather than building an
                        # additional fixed-size SoundCard backlog under host load.
                        samples = recorder.record(numframes=None)
                        if not len(samples):
                            now = time.monotonic()
                            if now - last_sound > self.SILENCE_AFTER:
                                pending = pending[:0]  # (under one frame left of the last sound)
                                self.level = 0.0
                                capture_pts = self.fill_silence(capture_pts, round((now - clock_origin) * self.RATE), silence)
                            time.sleep(0.002)
                            continue
                        samples = np.nan_to_num(samples, copy=False, nan=0.0, posinf=1.0, neginf=-1.0)
                        now = time.monotonic()
                        self.last_capture = last_sound = now
                        self.level = min(1.0, float(np.max(np.abs(samples))))
                        pending = np.concatenate((pending, samples), axis=0)
                        # Keep the audio clock advancing across discarded chunks.
                        # Re-anchor after a device/capture stall, not every read.
                        wall_pts = round((now - clock_origin) * self.RATE) - len(pending)
                        if wall_pts - capture_pts > self.RATE // 10:
                            capture_pts = wall_pts
                        discard = max(0, len(pending) // self.SAMPLES - 2) * self.SAMPLES
                        if discard:
                            pending = pending[discard:]
                            capture_pts += discard
                        while len(pending) >= self.SAMPLES:
                            block, pending = pending[:self.SAMPLES], pending[self.SAMPLES:]
                            pcm = (np.clip(block, -1, 1) * 32767).astype("<i2", copy=False)
                            self.publish((capture_pts, pcm.tobytes()))
                            capture_pts += self.SAMPLES
                            self.captured += 1
            except Exception as exc:
                if self.stopping.is_set():
                    break
                failures += 1
                self.error = str(exc)
                if failures in (1, 5) or failures % 30 == 0:
                    print("[audio] Loopback stopped, retrying:", repr(exc))
                self.stopping.wait(min(3.0, 0.5 * failures))

    async def recv(self):
        if not self.started:
            self.started = True
            threading.Thread(target=self._capture, name="DK speaker loopback", daemon=True).start()
        data = await self.queue.get()
        if data is None:
            raise RuntimeError(self.error or "Speaker loopback stopped")
        pts, pcm = data
        frame = AudioFrame(format="s16", layout="stereo", samples=self.SAMPLES)
        frame.planes[0].update(pcm)
        frame.sample_rate = self.RATE
        frame.pts = pts
        frame.time_base = fractions.Fraction(1, self.RATE)
        self.pts = pts + self.SAMPLES
        self.last_sent = time.monotonic()
        return frame

    def stop(self):
        self.stopping.set()
        super().stop()
KEY_MAP = {
    "Enter": Key.enter, "Backspace": Key.backspace, "Tab": Key.tab,
    "Escape": Key.esc, "Shift": Key.shift, "Control": Key.ctrl,
    "Alt": Key.alt, "Meta": Key.cmd, "CapsLock": Key.caps_lock,
    "Delete": Key.delete, "Insert": Key.insert, "Home": Key.home,
    "End": Key.end, "PageUp": Key.page_up, "PageDown": Key.page_down,
    "ArrowUp": Key.up, "ArrowDown": Key.down, "ArrowLeft": Key.left,
    "ArrowRight": Key.right, "PrintScreen": Key.print_screen,
    "Pause": Key.pause, "ScrollLock": Key.scroll_lock, "NumLock": Key.num_lock,
}
for i in range(1, 13):
    KEY_MAP["F" + str(i)] = getattr(Key, "f" + str(i))


def resolve_key(name):
    if name in KEY_MAP:
        return KEY_MAP[name]
    if name == " ":
        return Key.space
    if isinstance(name, str) and len(name) == 1:
        return name
    return None


def screen_size():
    if IS_MAC:
        left, top, right, bottom = select_mac_display()["bounds"]
        return right - left, bottom - top
    user32 = ctypes.windll.user32
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass
    return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


def ffmpeg_path():
    path = shutil.which("ffmpeg")
    if not path:
        hint = "brew install ffmpeg" if IS_MAC else "winget install -e --id Gyan.FFmpeg"
        raise RuntimeError("ffmpeg not found. Install it with: " + hint)
    return path


def check_ffmpeg(exe):
    global ENCODER_CANDIDATES
    try:
        encoders = subprocess.run([exe, "-hide_banner", "-encoders"],
                                  capture_output=True, text=True, timeout=10)
        if IS_MAC:
            devices = subprocess.run([exe, "-hide_banner", "-devices"],
                                     capture_output=True, text=True, timeout=10)
            encoder_options = subprocess.run([exe, "-hide_banner", "-h", "encoder=h264_videotoolbox"],
                                             capture_output=True, text=True, timeout=10)
        else:
            filters = subprocess.run([exe, "-hide_banner", "-filters"],
                                     capture_output=True, text=True, timeout=10)
            encoder_options = subprocess.run([exe, "-hide_banner", "-h", "encoder=h264_nvenc"],
                                             capture_output=True, text=True, timeout=10)
    except Exception as exc:
        raise RuntimeError("Could not inspect FFmpeg: " + str(exc))
    encoder_text = encoders.stdout + encoders.stderr
    if IS_MAC:
        if "avfoundation" not in devices.stdout + devices.stderr:
            raise RuntimeError("FFmpeg is missing AVFoundation screen capture. Install Homebrew FFmpeg.")
        globals()["VT_PRIO_SPEED"] = bool(re.search(r"(?m)^\s+-prio_speed\s",
                                                   encoder_options.stdout + encoder_options.stderr))
    else:
        filter_text = filters.stdout + filters.stderr
        missing = []
        required_filters = ("ddagrab",)
        for name in required_filters:
            if name not in filter_text:
                missing.append(name)
        if missing:
            raise RuntimeError("FFmpeg is missing required support: " + ", ".join(missing))
    available = [name for name, codec in ENCODER_NAMES.items()
                 if re.search(r"(?m)^\s*V[^\n]*\s" + re.escape(codec) + r"\s", encoder_text)]
    available = [name for name in available if (name == "videotoolbox") == IS_MAC]
    if not IS_MAC and "nvenc" in available and RATE_MODE == "vbr":
        help_text = encoder_options.stdout + encoder_options.stderr
        if (encoder_options.returncode != 0 or
                not re.search(r"(?m)^\s+-init_qpP\s", help_text) or
                not re.search(r"(?m)^\s+vbr\s", help_text)):
            available.remove("nvenc")
            print("[capture] NVENC bounded VBR is unavailable in this FFmpeg build.")
    if not IS_MAC and "nvenc" in available:
        globals()["NVENC_INTRA_REFRESH"] = INTRA_REFRESH and bool(re.search(
            r"(?m)^\s+-intra-refresh\s", encoder_options.stdout + encoder_options.stderr))
    ENCODER_CANDIDATES = ([name for name in ENCODER_NAMES if name in available]
                          if ENCODER_PREFERENCE == "auto" else
                          [ENCODER_PREFERENCE] if ENCODER_PREFERENCE in available else [])
    if not ENCODER_CANDIDATES:
        if IS_MAC:
            raise RuntimeError("FFmpeg has no VideoToolbox H.264 encoder (h264_videotoolbox). Install Homebrew "
                               "FFmpeg: brew install ffmpeg. (Intel Macs from before 2011 have no hardware H.264 encoder.)")
        raise RuntimeError("No requested H.264 hardware encoder is available in FFmpeg. "
                           "Install the full FFmpeg build or choose DK_ENCODER=auto.")
    return True


def bitrate_bits(value):
    """Parse the decimal bit-rate units accepted by the encoder settings."""
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([kKmMgG]?)\s*", str(value))
    if not match:
        raise ValueError("Bitrate must be a number optionally followed by k, M, or G")
    bits = float(match[1]) * {"": 1, "k": 1000, "m": 1000000, "g": 1000000000}[match[2].lower()]
    if not math.isfinite(bits) or bits <= 0:
        raise ValueError("Bitrate must be positive")
    return math.ceil(bits)


def stream_fps(selected=None):
    """This stream's frame rate: the receiver's choice, never above DK_FPS (or an Intel Mac's limit)."""
    wanted = selected.get("fps") if isinstance(selected, dict) else None
    cap = selected.get("fpsCap") if isinstance(selected, dict) else None
    limit = min(FPS, cap) if isinstance(cap, int) and cap > 0 else FPS
    return min(limit, wanted) if isinstance(wanted, int) and wanted > 0 else limit


def receiver_fps(value):
    """A frame rate from the receiver, or None when it didn't ask (or asked oddly)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = int(value)
    return min(FPS, value) if value in RECEIVER_FPS else None


def video_settings(quality, bitrate_cap=None, fps=None):
    video = ({"bitrate": "8M", "maxrate": "12M", "cq": 20} if quality == "balanced" else
             {"bitrate": BITRATE, "maxrate": MAXRATE, "cq": CQ})
    if bitrate_cap is not None:
        peak = min(bitrate_bits(video["maxrate"]), max(1500000, int(bitrate_cap)))
        video["maxrate"] = str(peak)
        video["bitrate"] = str(min(bitrate_bits(video["bitrate"]), round(peak * .8)))
    ceiling = video["maxrate"] if EFFECTIVE_RATE_MODE == "vbr" else video["bitrate"]
    video["buffer"] = VBV_BUFFER or str(math.ceil(4 * bitrate_bits(ceiling) / (fps or FPS)))
    return video


def build_ffmpeg(selected, quality="sharp", bitrate_cap=None, fast=False):
    exe = FFMPEG_EXE or ffmpeg_path()
    fps = stream_fps(selected)
    video = video_settings(quality, bitrate_cap, fps)
    encoder = selected.get("encoder", ENCODER_CANDIDATES[0] if ENCODER_CANDIDATES else "nvenc")
    command = [exe, "-hide_banner", "-loglevel", "warning",
            "-fflags", "nobuffer", "-flags", "low_delay"]
    if IS_MAC:
        command += ["-f", "avfoundation", "-framerate", str(fps), "-capture_cursor", "0"]
        if IS_INTEL_MAC:
            # [2026.12.03.2] NV12 straight from the capture (converted by macOS), so the
            # CPU doesn't convert every frame (FFmpeg uses its default if it can't).
            command += ["-pixel_format", "nv12"]
        command += ["-i", f'Capture screen {selected["output"]}:none']
    elif selected["adapter"]:
        command += ["-init_hw_device", f'd3d11va=cap:{selected["adapter"]}',
                    "-filter_hw_device", "cap"]
    if not IS_MAC:
        command += ["-f", "lavfi", "-i",
                    f'ddagrab=output_idx={selected["output"]}:framerate={fps}:draw_mouse=0']
        if CAPTURE_MODE == "scale":
            # Software pixel-format conversion preserves the exact dimensions.
            command += ["-filter_threads", "1", "-vf", "hwdownload,format=bgra,format=nv12"]
        elif encoder == "qsv":
            # QSV accepts NV12 system memory on builds where D3D11-to-QSV mapping
            # is unavailable. Convert color format without changing pixel count.
            command += ["-filter_threads", "1", "-vf", "hwdownload,format=bgra,format=nv12"]
    # ddagrab timestamps are irregular microsecond capture times. Rounding
    # them to the default 1/FPS encoder clock can collapse adjacent frames
    # into one DTS tick under load. Preserve them on the RTP/MPEG-TS clock.
    command += ["-fps_mode", "vfr", "-enc_time_base:v", "1:90000",
            "-an", "-c:v", ENCODER_NAMES[encoder], "-profile:v", "baseline",
            "-b:v", video["bitrate"],
            "-maxrate", video["maxrate"] if EFFECTIVE_RATE_MODE == "vbr" else video["bitrate"],
            "-bufsize", video["buffer"], "-bf", "0"]
    if encoder == "nvenc" and NVENC_INTRA_REFRESH:
        # No routine keyframes: a column of fresh blocks sweeps the picture
        # once a second. -g is the sweep length here.
        command += ["-g", str(max(1, fps)), "-intra-refresh", "1"]
    else:
        # (the same keyframe spacing in seconds at a lower frame rate)
        command += ["-g", str(max(1, round(GOP * fps / FPS)))]
    if encoder == "nvenc":
        # Fast playback skips the quarter-resolution first pass (about 1 ms per
        # frame) and uses the fastest preset, in favour of encode latency.
        command += ["-preset", NVENC_FAST_PRESET if fast else "p4", "-tune", "ull", "-rc", EFFECTIVE_RATE_MODE,
                    "-rc-lookahead", "0", "-delay", "0", "-zerolatency", "1",
                    "-forced-idr", "1", "-multipass", nvenc_multipass(fast)]
        if EFFECTIVE_RATE_MODE == "vbr":
            # NVENC -cq clears explicit VBV settings in FFmpeg. Keep bounded
            # VBR and use the configured initial quantizer instead.
            command += ["-init_qpI", str(video["cq"]), "-init_qpP", str(video["cq"])]
    elif encoder == "amf":
        command += ["-usage", "lowlatency", "-quality", "speed" if fast else "quality", "-latency", "1",
                    "-rc", "vbr_latency" if EFFECTIVE_RATE_MODE == "vbr" else "cbr"]
    elif encoder == "mf":
        command += ["-hw_encoding", "1", "-scenario", "display_remoting",
                    "-rate_control", "ld_vbr" if EFFECTIVE_RATE_MODE == "vbr" else "cbr"]
    elif encoder == "qsv":
        command += ["-preset", "veryfast" if fast else "medium", "-low_delay_brc", "1"]
    elif encoder == "videotoolbox":
        # AVFoundation captures native display pixels; VT converts to NV12 for H.264.
        # Keep the default quality priority while requesting realtime hardware encode.
        command += ["-pix_fmt", "nv12", "-allow_sw", "0", "-realtime", "1"]
        if IS_INTEL_MAC and VT_PRIO_SPEED:
            # [2026.12.03.2] speed over compression: Quick Sync's quality mode can't keep up
            command += ["-prio_speed", "1"]
    command += [
            "-flush_packets", "1",
            "-f", "mpegts", "-mpegts_flags", "initial_discontinuity",
            "-omit_video_pes_length", "0" if LOW_DELAY_DEMUX else "1",
            "-muxdelay", "0", "-muxpreload", "0", "pipe:1"]
    return command


def nvenc_multipass(fast):
    return "disabled" if fast else NVENC_MULTIPASS


class VideoRateController:
    """Use un-clamped receiver feedback to budget the external encoder."""

    def __init__(self, quality):
        settings = video_settings(quality)
        self.maximum = bitrate_bits(settings["maxrate"] if EFFECTIVE_RATE_MODE == "vbr" else settings["bitrate"])
        # [2026.12.03.3] Adaptive starts at the full budget, like Stable, and only goes
        # down for congestion that lasts. It used to start at 8 Mbps peak (blocky text
        # from the first second) and hardly ever came back up.
        self.cap = self.maximum
        self.initial_cap = self.cap
        self.last_raise = None  # (when the budget last went up)
        self.raise_wait = 30  # (clear seconds before trying more; longer after a failed try)
        self.remb = None
        self.remb_time = 0
        self.baseline_rtt = None
        self.congested_until = 0
        self.congested_since = None
        self.clean_since = None
        self.last_change = time.monotonic()
        # A capture swap starts with a keyframe burst that briefly raises RTT.
        self.quiet_until = 0
        self.reason = "Stable quality / fixed bitrate budget"

    def observe(self, stats, now=None):
        now = time.monotonic() if now is None else now
        if now < self.quiet_until:
            return
        loss = float(stats.get("lossFraction", 0))
        loss = max(0.0, min(1.0, loss)) if math.isfinite(loss) else 0.0
        rtt = stats.get("rttMs")
        if isinstance(rtt, (int, float)) and math.isfinite(rtt) and rtt >= 0:
            self.baseline_rtt = rtt if self.baseline_rtt is None else min(self.baseline_rtt, rtt)
            queued = rtt > self.baseline_rtt + 100
        else:
            queued = False
        if loss >= .02 or queued:
            if self.congested_since is None:
                self.congested_since = now
                # congestion soon after a raise: that was too much; wait longer next time
                if self.last_raise is not None and now - self.last_raise < 30:
                    self.raise_wait = min(240, self.raise_wait * 2)
            self.congested_until = now + 4
            self.clean_since = None
            self.reason = "Reducing bitrate for packet loss" if loss >= .02 else "Reducing bitrate for network queueing"
        else:
            self.congested_since = None
            if self.clean_since is None:
                self.clean_since = now

    def observe_remb(self, bitrate, now=None):
        if bitrate > 0:
            self.remb = bitrate
            self.remb_time = time.monotonic() if now is None else now

    def suggested(self, now=None):
        now = time.monotonic() if now is None else now
        # Each change restarts the encoder, which shows as a brief pulse, so
        # changes are rare and only for congestion that lasts.
        if now - self.last_change < 20:
            return self.cap
        desired = self.cap
        fresh_remb = self.remb is not None and now - self.remb_time < 5
        sustained = (self.congested_since is not None and now - self.congested_since >= 5
                     and now < self.congested_until)
        # REMB alone may follow our current sending rate, especially on a
        # quiet desktop. Chasing it creates a self-induced bitrate staircase.
        if sustained:
            desired = min(desired, self.cap * .8)
            if fresh_remb:
                desired = min(desired, self.remb * .85)
        elif (self.cap < self.maximum and self.clean_since is not None
              and now - self.clean_since > self.raise_wait and now - self.last_change > self.raise_wait):
            # [2026.12.03.3] back up a step after a clear spell (not only when the browser's
            # estimate, which follows what is sent, shows room: it rarely did)
            desired = min(self.maximum, self.cap * 1.25)
            self.reason = "Recovering picture quality on a clear connection"
        return round(max(min(1500000, self.maximum), min(self.maximum, desired)))


class FFmpegPipe:
    def __init__(self, pipe): self.pipe = pipe
    def read(self, size=-1): return self.pipe.read(size)
    def seek(self, offset, whence=0): return -1
    def tell(self): return 0
    def readable(self): return True
    def seekable(self): return False


class CaptureProcess:
    def __init__(self, proc):
        self.proc = proc
        self.player = None
        self.log_task = asyncio.create_task(self.log())
        self.close_task = None

    async def log(self):
        while self.proc.poll() is None:
            line = await asyncio.to_thread(self.proc.stderr.readline)
            if line:
                print("[ffmpeg]", line.decode(errors="replace").rstrip())
            else:
                break

    @classmethod
    async def open(cls, selected, quality, cap, fast=False):
        flags = (subprocess.CREATE_NO_WINDOW | subprocess.ABOVE_NORMAL_PRIORITY_CLASS) if os.name == "nt" else 0
        capture = cls(subprocess.Popen(build_ffmpeg(selected, quality, cap, fast),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0, creationflags=flags))
        if os.name == "nt":
            tune_windows_process(int(capture.proc._handle))
        opening = asyncio.create_task(asyncio.to_thread(MediaPlayer,
            FFmpegPipe(capture.proc.stdout), format="mpegts", decode=False, options={
                "fflags": "noparse+nofillin" if LOW_DELAY_DEMUX else "nobuffer",
                "flags": "low_delay", "max_delay": "0", "probesize": "32768",
                "analyzeduration": "0", "max_packet_size": "4194304"}))
        try:
            capture.player = await asyncio.wait_for(asyncio.shield(opening), timeout=8)
            if capture.player.video is None:
                raise RuntimeError("Capture did not expose an H.264 video track")
            container = capture.player._MediaPlayer__container
            encoded = next((stream for stream in container.streams if stream.type == "video"), None)
            if encoded is not None:
                dimensions = encoded.codec_context.width, encoded.codec_context.height
                expected = selected["width"], selected["height"]
                if all(dimensions) and dimensions != expected:
                    selected["resolutionNote"] = (
                        f"Stream is {dimensions[0]}x{dimensions[1]}; host display is "
                        f"{expected[0]}x{expected[1]}. Streaming continues with the picture fitted to the receiver.")
                    print("[display] Warning:", selected["resolutionNote"])
            capture.player._throttle_playback = False
            return capture
        except BaseException:
            if capture.proc.poll() is None:
                capture.proc.kill()
            # Finish probing after ending its pipe, including cancellation.
            try:
                capture.player = await opening
            except Exception:
                pass
            await capture.close()
            raise

    async def close(self):
        if self.close_task is None:
            self.close_task = asyncio.create_task(self._close())
        await asyncio.shield(self.close_task)

    async def _close(self):
        if self.proc.poll() is None:
            self.proc.kill()
        await asyncio.to_thread(self.proc.wait, timeout=3)
        if self.player and self.player.video:
            await asyncio.to_thread(self.player.video.stop)
        self.log_task.cancel()
        await asyncio.gather(self.log_task, return_exceptions=True)
        self.proc.stdout.close()
        self.proc.stderr.close()


class CapturePipeline:
    def __init__(self, selected, quality, capture, rate, fast=False):
        self.selected, self.quality, self.fast = selected, quality, fast
        self.capture, self.rate = capture, rate
        self.track = LatestH264Track(capture.player.video)
        self.task = None
        self.closed = False
        self.restarts = 0
        self.retired = []
        self.swap = asyncio.Lock()
        self.request_keyframe = None  # (set by install_keyframe_requests)

    async def replace(self, cap):
        """Start a new capture (new bitrate or display size); switch at its first IDR."""
        replacement = await CaptureProcess.open(self.selected, self.quality, cap, self.fast)
        try:
            first = await asyncio.wait_for(replacement.player.video.recv(), timeout=3)
            if not mark_h264_keyframe(first).is_keyframe:
                raise RuntimeError("New capture did not start with an IDR")
        except BaseException:
            await replacement.close()
            raise
        old = self.capture
        self.retired.append(old)
        self.capture = replacement
        self.track.replace_source(replacement.player.video, first)
        await old.close()
        self.retired.remove(old)

    async def set_fps(self, fps):
        """[2026.12.02] The receiver asked for another frame rate: swap in a new
        capture at it (at its first keyframe, like a bitrate change)."""
        if fps == stream_fps(self.selected):
            return False
        before = self.selected.get("fps")
        self.selected["fps"] = fps
        try:
            async with self.swap:
                await self.replace(self.rate.cap)
        except BaseException:
            if before is None:
                self.selected.pop("fps", None)
            else:
                self.selected["fps"] = before
            raise
        self.restarts += 1
        return True

    @classmethod
    async def open(cls, selected, quality, stream_mode="stable", fast=False):
        rate = VideoRateController(quality)  # (both modes start at the full budget)
        errors = []
        for encoder in ENCODER_CANDIDATES:
            candidate = dict(selected, encoder=encoder)
            try:
                capture = await CaptureProcess.open(candidate, quality, rate.cap, fast)
            except Exception as exc:
                errors.append(f"{encoder}: {exc}")
                print(f"[capture] {encoder} unavailable: {exc}")
                continue
            selected["encoder"] = encoder
            print(f"[capture] Using {ENCODER_NAMES[encoder]} hardware encoder")
            return cls(selected, quality, capture, rate, fast)
        raise RuntimeError("No H.264 hardware encoder started. " + "; ".join(errors))

    async def adapt(self):
        while not self.closed:
            await asyncio.sleep(1)
            cap = self.rate.suggested()
            if abs(cap - self.rate.cap) < self.rate.cap * .1:
                continue
            try:
                async with self.swap:
                    await self.replace(cap)
                if cap > self.rate.cap:
                    self.rate.last_raise = time.monotonic()
                self.rate.cap = cap
                self.rate.last_change = time.monotonic()
                self.rate.quiet_until = time.monotonic() + 5
                self.restarts += 1
                print(f"[video] Peak budget {cap / 1000000:.1f} Mbps: {self.rate.reason}")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.rate.last_change = time.monotonic()
                print("[video] Could not change bitrate; retaining current capture:", exc)

    async def close(self):
        self.closed = True
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        self.track.stop()
        await self.capture.close()
        for retired in self.retired:
            await retired.close()
        self.retired.clear()


def install_bandwidth_feedback(sender, controller):
    # aiortc's H.264 target_bitrate affects encode(Frame), not pack(Packet).
    # Read REMB before its software-encoder clamp, then retain normal RTCP.
    from aiortc.rtp import RtcpPsfbPacket, RTCP_PSFB_APP, unpack_remb_fci
    original = sender._handle_rtcp_packet

    async def handle(packet):
        if isinstance(packet, RtcpPsfbPacket) and packet.fmt == RTCP_PSFB_APP:
            try:
                bitrate, ssrcs = unpack_remb_fci(packet.fci)
                if sender._ssrc in ssrcs:
                    controller.observe_remb(bitrate)
            except ValueError:
                pass
        await original(packet)

    sender._handle_rtcp_packet = handle


def install_keyframe_requests(sender, pipeline):
    """Answer the receiver's keyframe requests (PLI/FIR) with a fresh capture.

    aiortc ignores them for pre-encoded video, and FFmpeg can't be asked for a
    keyframe while it runs, so a new capture (which starts with one) is swapped
    in. At most one a second, and not right after the stream starts.

    [2026.12.03.2] Not the browser's PLIs while the receiver decodes on the GPU:
    its frames never reach the browser's own decoder, which then asks for a
    keyframe about twice a second ("no decodable frame"), and every answer was a
    new capture: dips in the frame rate and a starved, blocky keyframe each time.
    That receiver asks over the control channel instead, when it really lost a frame."""
    from aiortc.rtp import RtcpPsfbPacket
    original = sender._handle_rtcp_packet
    state = {"next": time.monotonic() + 2.0, "task": None, "rtcp": True, "ignored": 0}
    pipeline.keyframe_swaps = 0

    async def keyframe():
        try:
            async with pipeline.swap:
                await pipeline.replace(pipeline.rate.cap)
            pipeline.keyframe_swaps += 1
            print("[video] Keyframe sent for the receiver (it lost part of the picture)")
        except Exception as exc:
            print("[video] Could not send a keyframe:", exc)
        state["next"] = time.monotonic() + 1.0

    def request():
        if (not pipeline.closed and time.monotonic() >= state["next"] and not pipeline.swap.locked()
                and (state["task"] is None or state["task"].done())):
            state["task"] = asyncio.create_task(keyframe())
            return True
        return False

    async def handle(packet):
        if isinstance(packet, RtcpPsfbPacket) and packet.fmt in (1, 4):
            if state["rtcp"]:
                request()
            else:
                state["ignored"] += 1
        await original(packet)

    def browser_requests(on):
        state["rtcp"] = bool(on)

    sender._handle_rtcp_packet = handle
    # [2026.12.03] the receiver's hardware decoder asks over the control channel
    # (its frames skip the browser's own decoder, which would send the PLI)
    pipeline.request_keyframe = request
    pipeline.browser_keyframe_requests = browser_requests
    pipeline.keyframe_state = state


ICE_GATHER_SECONDS = float(os.environ.get("DK_ICE_GATHER_SECONDS", "1.5"))


def shorten_ice_gathering(seconds=None):
    """[2026.12.03.2] aioice waits up to 5 s for a STUN (and relay) reply on every
    network adapter. An adapter without internet (a WSL or Hyper-V switch, a VPN
    that's off) never answers, so every connection waited the full 5 s before the
    host could answer. Replies take well under 100 ms (the Pi relay even less)."""
    try:
        from aioice import ice
        original = ice.Connection.get_component_candidates
    except Exception as exc:  # (a different aioice: keep its own waiting)
        print("[ice] Could not shorten candidate gathering:", exc)
        return
    seconds = ICE_GATHER_SECONDS if seconds is None else seconds
    if getattr(original, "dk_short", False) or seconds <= 0:
        return

    async def get_component_candidates(self, component, addresses, timeout=5):
        return await original(self, component, addresses, timeout=min(timeout, seconds))

    get_component_candidates.dk_short = True
    ice.Connection.get_component_candidates = get_component_candidates


def retain_retransmissions():
    # The 128-packet default is shorter than one RTT on a busy WAN stream.
    # Keep NACK recovery available without adding a playout queue.
    import aiortc.rtcrtpsender as sender_module
    if isinstance(getattr(sender_module, "RTP_HISTORY_SIZE", None), int):
        sender_module.RTP_HISTORY_SIZE = max(sender_module.RTP_HISTORY_SIZE, 2048)


def force_h264(pc, sender):
    codecs = RTCRtpSender.getCapabilities("video").codecs
    h264 = [codec for codec in codecs if codec.mimeType.lower() == "video/h264"]
    if not h264:
        raise RuntimeError("aiortc reports no H.264 RTP capability.")
    transceiver = next(t for t in pc.getTransceivers() if t.sender == sender)
    transceiver.setCodecPreferences(h264)


async def release_host_pointer_and_escape(channel, input_state=None, key_name="Escape"):
    # The browser may consume Escape while unlocking pointer lock. Hold the
    # Windows Escape here so a game can see it even if the browser loses focus.
    try:
        if input_state:
            input_state.release_all()
        for button in (Button.left, Button.middle, Button.right):
            inject_button(button, False)
        if os.name == "nt":
            for vk in (0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x5B, 0x5C):
                inject_virtual_key(vk, False)
        else:
            for modifier in (Key.alt, Key.ctrl, Key.shift, Key.cmd):
                keyboard.release(modifier)
        if os.name == "nt":
            ctypes.windll.user32.ClipCursor(None)
        # The browser already mapped this key. The host never swaps it.
        escape_key = "`" if key_name in ("`", "~") else Key.esc
        if os.name == "nt":
            inject_virtual_key(0xC0 if key_name in ("`", "~") else 0x1B, True)
        else:
            keyboard.press(escape_key)
        try:
            await asyncio.sleep(0.16)
        finally:
            if os.name == "nt":
                inject_virtual_key(0xC0 if key_name in ("`", "~") else 0x1B, False)
            else:
                keyboard.release(escape_key)
            if os.name == "nt":
                ctypes.windll.user32.ClipCursor(None)
        if channel.readyState == "open":
            channel.send(json.dumps({"type": "escape_ack"}))
    except Exception as exc:
        print("[input] Could not release game input:", repr(exc))
        if channel.readyState == "open":
            channel.send(json.dumps({"type": "escape_error", "error": str(exc)}))


def handle_control_message(channel, raw, track=None, selected=None, audio=None, quality="sharp",
                           input_state=None, playout=None, pipeline=None, resize=None):
    try:
        _handle_control_message(channel, raw, track, selected, audio, quality, input_state, playout,
                                pipeline, resize)
    except Exception as exc:
        now = time.monotonic()
        if input_state is None or now - input_state.last_error >= 1:
            if input_state:
                input_state.last_error = now
            print("[input]", exc)
            if channel.readyState == "open":
                channel.send(json.dumps({"type": "input_error", "error": str(exc)}))


def _handle_control_message(channel, raw, track=None, selected=None, audio=None, quality="sharp",
                            input_state=None, playout=None, pipeline=None, resize=None):
    global escape_task
    try:
        msg = json.loads(raw)
    except Exception:
        return
    kind = msg.get("type")
    if kind == "network_stats" and pipeline:
        if pipeline.task is not None:
            pipeline.rate.observe(msg)
        return
    if kind == "release_all":
        if input_state:
            input_state.release_all()
        return
    if kind == "touch":
        if input_state and input_state.touch:
            input_state.touch.frame(msg.get("points"))
        return
    if kind == "screen":
        # The receiver turned, or asked for another Windows text size.
        if resize and isinstance(msg.get("screen"), dict):
            resize(msg["screen"])
        return
    if kind == "keyframe":
        # [2026.12.03] the receiver's hardware decoder (re)starts and needs a full picture
        if pipeline is not None and callable(getattr(pipeline, "request_keyframe", None)):
            pipeline.request_keyframe()
        return
    if kind == "decoder":
        # [2026.12.03.2] GPU decoder on the receiver: its browser's PLIs aren't real
        # (see install_keyframe_requests); it sends "keyframe" when it needs one
        if pipeline is not None and callable(getattr(pipeline, "browser_keyframe_requests", None)):
            hardware = msg.get("hardware") is True
            pipeline.browser_keyframe_requests(not hardware)
            print("[video] Receiver decodes on its GPU: it asks for keyframes itself"
                  if hardware else "[video] Receiver uses the browser's decoder")
        return
    if kind == "fps":
        # [2026.12.02] The receiver can't keep up (or the user picked a rate).
        fps = receiver_fps(msg.get("fps"))
        if fps is not None and pipeline is not None and selected is not None:
            async def change():
                try:
                    if await pipeline.set_fps(fps):
                        print(f"[video] Frame rate {fps} FPS for this receiver"
                              + (" (it couldn't keep up)" if msg.get("auto") else ""))
                except Exception as exc:
                    print("[video] Could not change the frame rate; keeping it:", exc)
                if channel.readyState == "open":
                    channel.send(json.dumps({"type": "fps", "fps": stream_fps(selected)}))
            asyncio.create_task(change())
        return
    if kind == "smoothing":
        # The receiver asks for jitter smoothing only on relayed (TURN) paths.
        if playout is not None:
            wanted = PLAYOUT_MAX_MS if msg.get("relay") is True else 0
            if playout.max_ms != wanted:
                playout.max_ms = wanted
                print(f"[latency] Playout hint 0-{wanted} ms ({'relayed' if wanted else 'direct'} path)")
        return
    if kind == "escape":
        if escape_task is None or escape_task.done():
            escape_task = asyncio.create_task(release_host_pointer_and_escape(
                channel, input_state, msg.get("key", "Escape")))
        return
    if kind == "ping":
        video = video_settings(quality, pipeline.rate.cap if pipeline else None, stream_fps(selected))
        if channel.readyState == "open":
            # ht: this PC's clock, so the receiver can line its clock up with it.
            channel.send(json.dumps({"type": "pong", "id": msg.get("id"), "ht": round(time.time() * 1000, 1)}))
            stamps = track.take_stamps() if track else []
            if stamps:
                channel.send(json.dumps({"type": "frames", "f": stamps}, separators=(",", ":")))
            channel.send(json.dumps({"type": "host_info", "captureMode": CAPTURE_LABEL,
                                     "hostPlatform": "macOS" if IS_MAC else "Windows",
                                     "hostChip": MAC_CHIP_LABEL,
                                     "hostNote": selected.get("intelNote", "") if selected else "",
                                     "hostBuild": BUILD_VERSION,
                                     "fps": stream_fps(selected), "targetWidth": selected.get("width", WIDTH) if selected else WIDTH,
                                     "targetHeight": selected.get("height", HEIGHT) if selected else HEIGHT,
                                     "resolutionNote": selected.get("resolutionNote", "") if selected else "",
                                     "phoneNote": selected.get("phoneNote", "") if selected else "",
                                     "colorNote": selected.get("colorNote", "") if selected else "",
                                     "liveResize": True,
                                     "videoPipe": "complete frames" if LOW_DELAY_DEMUX else "legacy parser",
                                     "bitrate": video["bitrate"], "quality": quality,
                                     "audio": audio.status() if audio else ("unavailable" if AUDIO_ENABLED else "off on host"),
                                     "audioDevice": audio.device if audio else None,
                                     "audioLevel": audio.level if audio else None,
                                     "audioFrames": audio.captured if audio else 0,
                                     "queueFrames": track.queued() if track else None,
                                     "peakQueueFrames": track.peak_queue if track else None,
                                     "queueRecoveryFrames": HOST_QUEUE_FRAMES,
                                     "skippedPackets": track.skipped if track else None,
                                     "hostPacketRate": track.sent_rate() if track else None,
                                     "gop": GOP, "vbvBuffer": video["buffer"],
                                     "encoder": selected.get("encoder") if selected else None,
                                     "multipass": nvenc_multipass(bool(pipeline and pipeline.fast)) if selected and selected.get("encoder") == "nvenc" else None,
                                     "playback": "fast",
                                     "turn": turn_configured(),
                                     "rateMode": EFFECTIVE_RATE_MODE, "maxrate": video["maxrate"],
                                     "streamMode": "adaptive" if pipeline and pipeline.task is not None else "stable",
                                     "rateNote": pipeline.rate.reason if pipeline else "Fixed bitrate",
                                     "rateChanges": pipeline.restarts if pipeline else 0,
                                     "keyframeSwaps": getattr(pipeline, "keyframe_swaps", 0) if pipeline else 0,
                                     "browserPliIgnored": pipeline.keyframe_state["ignored"] if pipeline and getattr(pipeline, "keyframe_state", None) else 0,
                                     "intraRefresh": bool(selected and selected.get("encoder") == "nvenc" and NVENC_INTRA_REFRESH),
                                     "inputAdmin": is_admin(), "mouseState": host_mouse_state(selected),
                                     "playoutMaxMs": playout.max_ms if playout and playout.extension_id else None,
                                     "videoProfile": "baseline",
                                     "displayName": selected["name"] if selected else None,
                                     "displayOutputIndex": selected["output"] if selected else None}))
        return
    if kind == "mouse":
        action = msg.get("action")
        if action == "move":
            x = max(0.0, min(1.0, float(msg.get("x", 0))))
            y = max(0.0, min(1.0, float(msg.get("y", 0))))
            bounds = selected["bounds"] if selected else None
            if bounds:
                left, top, right, bottom = bounds
                position = (left + round(x * max(0, right-left-1)),
                            top + round(y * max(0, bottom-top-1)))
            else:
                sw, sh = screen_size()
                position = (round(x * max(0, sw - 1)), round(y * max(0, sh - 1)))
            move_mouse_to(position)
        elif action == "relative":
            move_mouse_relative(msg.get("dx", 0), msg.get("dy", 0))
        elif action in ("down", "up"):
            button = {0: Button.left, 1: Button.middle, 2: Button.right}.get(msg.get("button", 0))
            if button is not None:
                inject_button(button, action == "down")
                if input_state:
                    if action == "down":
                        input_state.buttons.add(button)
                    else:
                        input_state.buttons.discard(button)
        elif action == "scroll" and input_state:
            if selected and "x" in msg and "y" in msg:
                left, top, right, bottom = selected["bounds"]
                x, y = max(0.0, min(1.0, float(msg["x"]))), max(0.0, min(1.0, float(msg["y"])))
                position = (left + round(x * max(0, right-left-1)), top + round(y * max(0, bottom-top-1)))
                move_mouse_to(position)
            input_state.scroll_pixels(msg.get("dx", 0), msg.get("dy", 0), msg.get("linePixels", 16))
        elif action == "wheel" and input_state:
            # Older pages send signed notches. Keep them usable during upgrade.
            input_state.scroll_pixels(float(msg.get("dx", 0)) * 48,
                                      float(msg.get("dy", 0)) * 48)
        return
    if kind == "key":
        if msg.get("action") not in ("down", "up"):
            return
        if input_state:
            input_state.key(msg.get("key"), msg.get("code"), msg["action"] == "down")
        else:
            key = resolve_key(msg.get("key"))
            if key is not None:
                (keyboard.press if msg["action"] == "down" else keyboard.release)(key)


@web.middleware
async def cors_middleware(request, handler):
    if request.method == "OPTIONS":
        response = web.Response(status=204)
    else:
        response = await handler(request)
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type, X-Remote-Secret, X-Remote-Host"
    response.headers["Access-Control-Allow-Methods"] = "POST, GET, OPTIONS"
    response.headers["Cache-Control"] = "no-store"
    return response


async def health(_request):
    width, height = WIDTH, HEIGHT
    try:
        selected = await asyncio.to_thread(select_capture_display)
        width, height = selected["width"], selected["height"]
        display = {"name": selected["name"], "adapter": selected["adapter"],
                   "output": selected["output"], "bounds": selected["bounds"]}
    except Exception as exc:
        display = ({"managed": "The MTT virtual display turns on when a receiver connects."}
                   if CAPTURE_DISPLAY == MANAGED_DISPLAY else {"error": str(exc)})
    return web.json_response({"ok": True, "name": "DK Remote WebRTC Low Latency",
                              "hostBuild": BUILD_VERSION,
                              "fps": FPS, "width": width, "height": height,
                              "bitrate": BITRATE, "display": display,
                              "capture": ("AVFoundation + hardware H.264" if IS_MAC else
                                          "DXGI/ddagrab + hardware H.264"),
                              "captureMode": CAPTURE_LABEL})


async def client_page(_request):
    path = select_client_page(BASE)
    if path is None:
        return web.Response(text="Put remote_client_low_latency.html next to the Python host.", status=404)
    print(f"[client] Serving {path.name} (host build {BUILD_VERSION})")
    return web.FileResponse(path, headers={"Cache-Control": "no-store"})


def select_client_page(base):
    # Downloaded copies can have (2)/(3) suffixes. Prefer the matching build
    # over a stale canonical filename, then the most recent dated build.
    candidates = []
    for path in base.glob("remote_client_low_latency*.html"):
        if not path.is_file():
            continue
        try:
            with path.open("r", encoding="utf-8") as stream:
                header = stream.read(4096)
            match = re.search(r'<meta\s+name="dk-remote-build"\s+content="([\d.]+)"', header)
            build = match.group(1) if match else "0"
            version = tuple(int(part) for part in build.split("."))
            candidates.append(((build == BUILD_VERSION, version, path.stat().st_mtime), path))
        except (OSError, UnicodeError, ValueError):
            continue
    return max(candidates, key=lambda item: item[0])[1] if candidates else None


def request_authorized(request):
    supplied_secret = request.headers.get("X-Remote-Secret", "")
    authorized = secrets.compare_digest(supplied_secret, SECRET)
    if not authorized and supplied_secret.startswith("dk1."):
        try:
            authorized = secrets.compare_digest(
                supplied_secret, connection_code(request.headers.get("X-Remote-Host", "")))
        except ValueError:
            pass
    return authorized


STUN_SERVERS = [{"urls": ["stun:stun.cloudflare.com:3478"]}]
TURN_CACHE = {"servers": None, "expires": 0.0}
TURN_TTL = 86400


def load_turn_config():
    """remote_turn.json: relays for the receiver and/or for this host.

    For the receiver (it connects to them over the internet):
      {"cloudflareKeyId": "...", "cloudflareApiToken": "..."}  short-lived logins
      {"iceServers": [{"urls": ["turn:host:3478"], "username": "...", "credential": "..."}]}
    For this host (setup_pi_relay.ps1 writes it): a relay on a Pi at home that
    this PC reaches over the home network, so video can go PC -> Pi -> receiver.
      {"piTurn": {"urls": ["turn:192.168.1.30:3490?transport=udp"], "secret": "..."}}
    [2026.12.15.1] With piTurn and no relay of its own for receivers, the receiver's
    relay logins come from the D&K party server's Cloudflare relay ("party"), signed
    with the Pi relay's secret. "partyTurn": false turns that off; a URL changes it.
    """
    try:
        saved = json.loads(TURN_FILE.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise ValueError(f"{TURN_FILE.name} is not valid JSON: {exc}")
    if not isinstance(saved, dict):
        raise ValueError(f"{TURN_FILE.name} must contain a JSON object")
    config = {}
    key_id = str(saved.get("cloudflareKeyId", "")).strip()
    token = str(saved.get("cloudflareApiToken", "")).strip()
    if key_id or token:
        if not re.fullmatch(r"[A-Za-z0-9]{16,64}", key_id) or not token:
            raise ValueError(f"{TURN_FILE.name} needs both cloudflareKeyId and cloudflareApiToken")
        config["cloudflare"] = (key_id, token)
    elif isinstance(saved.get("iceServers"), list) and saved["iceServers"]:
        config["static"] = clean_ice_servers(saved["iceServers"])
    pi = saved.get("piTurn")
    if pi is not None:
        urls = pi.get("urls") if isinstance(pi, dict) else None
        secret = pi.get("secret") if isinstance(pi, dict) else None
        urls = [url for url in urls if isinstance(url, str) and re.match(r"^turn:[\w.-]+:\d+(\?transport=udp)?$", url)] \
            if isinstance(urls, list) else []
        if not urls or not isinstance(secret, str) or not re.fullmatch(r"[0-9a-f]{32,128}", secret):
            raise ValueError(f"{TURN_FILE.name}: piTurn needs a turn: address and its secret")
        config["pi"] = {"urls": urls[:1], "secret": secret}
        party = saved.get("partyTurn", True)
        if party is not False and "cloudflare" not in config and "static" not in config:
            url = party if isinstance(party, str) and re.match(r"^https://[\w.-]+(:\d+)?/", party) else PARTY_TURN_URL
            config["party"] = {"url": url, "secret": secret}
    if not config:
        raise ValueError(f"{TURN_FILE.name} has no cloudflareKeyId, iceServers or piTurn")
    return config


def clean_ice_servers(servers):
    """Keep well-formed entries; drop port 53, which browsers block (it only delays gathering)."""
    cleaned = []
    for server in servers if isinstance(servers, list) else []:
        if not isinstance(server, dict):
            continue
        urls = server.get("urls")
        urls = [urls] if isinstance(urls, str) else urls if isinstance(urls, list) else []
        urls = [url for url in urls if isinstance(url, str) and re.match(r"^(stun|turns?):", url)
                and not re.search(r":53(\?|$)", url)]
        if not urls:
            continue
        entry = {"urls": urls}
        for field in ("username", "credential"):
            if isinstance(server.get(field), str):
                entry[field] = server[field]
        cleaned.append(entry)
    return cleaned


def turn_configured():
    try:
        config = load_turn_config()
    except ValueError:
        return False
    return bool(config and ("cloudflare" in config or "static" in config or "party" in config))


def pi_turn_login(pi, now=None, ttl=TURN_TTL):
    """A coturn shared-secret (use-auth-secret) login for the relay on the Pi."""
    username = f"{int((now or time.time()) + ttl)}:dkremote"
    credential = base64.b64encode(hmac.new(pi["secret"].encode(), username.encode(), hashlib.sha1).digest()).decode()
    return username, credential


PI_TURN_CHECK = {"at": 0.0, "ok": False, "url": None}


def pi_turn_answers(url, timeout=0.6):
    """A STUN binding request to the Pi's relay: is it up? (cached for a minute)

    An unreachable relay would otherwise stall the host's candidate gathering.
    """
    now = time.monotonic()
    if PI_TURN_CHECK["url"] == url and now - PI_TURN_CHECK["at"] < 60:
        return PI_TURN_CHECK["ok"]
    match = re.match(r"^turn:([\w.-]+):(\d+)", url)
    ok = False
    if match:
        transaction = secrets.token_bytes(12)
        request = b"\x00\x01\x00\x00\x21\x12\xa4\x42" + transaction
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.settimeout(timeout)
                probe.sendto(request, (match.group(1), int(match.group(2))))
                reply, _address = probe.recvfrom(2048)
                ok = len(reply) >= 20 and reply[:2] == b"\x01\x01" and reply[8:20] == transaction
        except OSError:
            ok = False
    PI_TURN_CHECK.update(at=now, ok=ok, url=url)
    return ok


def pc_internet_down(path=None, now=None):
    """[2026.12.03] The internet backup watcher (pi_internet.py) says this PC can't
    open new internet connections right now."""
    path = path or os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
                                "DKRemote", "internet.json")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data.get("direct") == "down" and (now or time.time()) - float(data.get("at", 0)) < 30
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def host_ice_servers():
    """STUN, plus the Pi's relay for this host's side when it is set up and up."""
    servers = [RTCIceServer(urls="stun:stun.cloudflare.com:3478")]
    if pc_internet_down():
        # Its address lookup can't work and would only hold up the connection: the
        # video goes through the Pi's relay (over the home network) instead.
        print("[turn] This PC's internet is down (internet backup): skipping STUN, using the Pi relay.")
        servers = []
    try:
        config = load_turn_config()
    except ValueError as exc:
        print("[turn]", exc)
        return servers, False
    pi = (config or {}).get("pi")
    if not pi:
        return servers, False
    if not pi_turn_answers(pi["urls"][0]):
        print("[turn] The relay on the Pi isn't answering; connecting without it.")
        return servers, False
    username, credential = pi_turn_login(pi)
    servers.append(RTCIceServer(urls=pi["urls"][0], username=username, credential=credential))
    return servers, True


def turn_summary():
    try:
        config = load_turn_config()
    except ValueError as exc:
        return "error: " + str(exc)
    if config is None:
        return "off (peer-to-peer only; see remote_turn.json in the README)"
    parts = []
    if "cloudflare" in config:
        parts.append("Cloudflare TURN for receivers")
    elif "static" in config:
        parts.append("custom TURN server for receivers")
    elif "party" in config:
        parts.append("Cloudflare TURN for receivers (from the D&K party server)")
    if "pi" in config:
        parts.append("Pi relay " + config["pi"]["urls"][0].split(":")[1] + " for this PC")
    return " + ".join(parts) + (" | " + PARTY_STATE["note"] if PARTY_STATE.get("note") else "")


def fetch_cloudflare_ice(key_id, token, ttl=TURN_TTL, opener=None):
    import urllib.request
    request = urllib.request.Request(
        f"https://rtc.live.cloudflare.com/v1/turn/keys/{key_id}/credentials/generate-ice-servers",
        data=json.dumps({"ttl": ttl}).encode(), method="POST",
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    with (opener or urllib.request.urlopen)(request, timeout=8) as response:
        data = json.loads(response.read().decode("utf-8"))
    servers = clean_ice_servers(data.get("iceServers") if isinstance(data, dict) else None)
    if not any(url.startswith("turn") for server in servers for url in server["urls"]):
        raise RuntimeError("Cloudflare returned no TURN servers")
    return servers


# [2026.12.15.1] The receiver's relay from the D&K party server (its Cloudflare relay):
# only this PC can get logins there, because each request is signed with the Pi relay's
# secret. It has its own share (20 GB a day, 200 GB in 30 days); past that the answer
# has no servers and says why. The answer also gives the Pi's home address (the host
# follows the Pi when it moves) and whether the Pi can reach this PC's port 8765 (the
# Pi's backup connector needs that when this PC's internet is down).
PARTY_TURN_URL = "https://party.digitsandkineto.com/api/dkremote/turn"
PARTY_STATE = {"note": "", "until": 0.0, "servers": None, "failed": 0.0}


def lan_address_towards(host):
    """This PC's home-network address on the way to host (no packet is sent)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect((host, 9))
            return probe.getsockname()[0]
    except OSError:
        return ""


def fetch_party_ice(party, pi_host="", opener=None, now=None):
    import urllib.request
    t = int(now or time.time())
    sig = hmac.new(party["secret"].encode(), f"dk-remote-turn:{t}".encode(), hashlib.sha256).hexdigest()
    body = {"t": t, "sig": sig}
    lan = lan_address_towards(pi_host) if pi_host else ""
    if lan:
        body["lan"] = lan
    request = urllib.request.Request(party["url"], data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": "DK-Remote"})
    with (opener or urllib.request.urlopen)(request, timeout=10) as response:
        data = json.loads(response.read().decode("utf-8"))
    if not isinstance(data, dict):
        raise RuntimeError("the party server's answer wasn't understood")
    servers = clean_ice_servers(data.get("iceServers"))
    return servers, data, lan


def follow_pi(new_host, config, probe=None, turn_file=None, internet_file=None):
    """The party server runs on the Pi: if it says the Pi's address changed and the relay
    answers there, point remote_turn.json (and the internet backup) at it, as pi_moved.ps1
    does. (The firewall rule follows in the display manager, which runs as administrator.)"""
    pi = (config or {}).get("pi")
    match = re.match(r"^turn:([\w.-]+):(\d+)(.*)$", pi["urls"][0]) if pi else None
    if not match or not re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", str(new_host or "")) or match.group(1) == new_host:
        return False
    new_url = f"turn:{new_host}:{match.group(2)}{match.group(3)}"
    if not (probe or pi_turn_answers)(new_url):
        print(f"[turn] The party server says the Pi is at {new_host} now, but its relay doesn't answer there.")
        return False
    turn_file = turn_file or TURN_FILE
    saved = json.loads(Path(turn_file).read_text(encoding="utf-8-sig"))
    saved["piTurn"]["urls"] = [new_url]
    Path(turn_file).write_text(json.dumps(saved, separators=(",", ":")), encoding="ascii")
    internet_file = Path(internet_file or BASE / "pi_internet.json")
    try:
        net = json.loads(internet_file.read_text(encoding="utf-8-sig"))
        port = (re.search(r":(\d+)$", str(net.get("proxy", ""))) or [None, "3128"])[1]
        net["proxy"] = f"{new_host}:{port}"
        internet_file.write_text(json.dumps(net, separators=(",", ":")), encoding="ascii")
    except (OSError, ValueError, AttributeError):
        pass
    PI_TURN_CHECK.update(at=0.0, ok=False, url=None)
    print(f"[turn] The Pi moved: {match.group(1)} -> {new_host} (video relay and internet backup updated).")
    return True


def party_ice_servers(config):
    """The party server's relay logins, kept until an hour before they end."""
    now = time.time()
    if PARTY_STATE["servers"] is not None and now < PARTY_STATE["until"]:
        return PARTY_STATE["servers"]
    if now - PARTY_STATE["failed"] < 120:
        return PARTY_STATE["servers"] or []
    pi = config.get("pi") or {}
    pi_host = (re.match(r"^turn:([\w.-]+):", pi["urls"][0]) or [None, ""])[1] if pi.get("urls") else ""
    try:
        servers, data, lan = fetch_party_ice(config["party"], pi_host)
    except Exception as exc:
        PARTY_STATE["failed"] = now
        print("[turn] The D&K party server's relay isn't available:", str(exc)[:200])
        return PARTY_STATE["servers"] or []
    if data.get("pi") and follow_pi(data["pi"], config):
        pi_host = data["pi"]
        lan = lan_address_towards(pi_host)
    note = ""
    if data.get("reach") is False:
        note = (f"the Pi ({pi_host}) can't reach this PC ({lan}) on port 8765, so remote.* can't use the Pi "
                f"when this PC's internet is down: run .\\pi_moved.ps1 -Address {pi_host} in an administrator PowerShell")
        print("[backup]", note)
    PARTY_STATE["note"] = note
    if not servers and data.get("why"):
        print("[turn] No relay from the party server:", data["why"])
    ttl = float(data.get("ttl") or 0)
    PARTY_STATE["servers"] = servers
    PARTY_STATE["until"] = now + (max(600.0, ttl - 3600) if servers else 600.0)
    return servers


async def current_ice_servers():
    config = load_turn_config()
    if config is None or not ("static" in config or "cloudflare" in config or "party" in config):
        return STUN_SERVERS, False
    if "static" in config:
        return config["static"], True
    if "party" in config:
        servers = await asyncio.to_thread(party_ice_servers, config)
        return (STUN_SERVERS + servers, True) if servers else (STUN_SERVERS, False)
    now = time.time()
    if TURN_CACHE["servers"] is None or TURN_CACHE["expires"] - now < 3 * 3600:
        TURN_CACHE["servers"] = await asyncio.to_thread(fetch_cloudflare_ice, *config["cloudflare"])
        TURN_CACHE["expires"] = now + TURN_TTL
    return TURN_CACHE["servers"], True


DIAG_PROBLEM_WORDS = re.compile(r"error|exception|traceback|failed|crash|timed out|not answering|unavailable", re.I)
DIAG_NOTE_WORDS = re.compile(r"isn't|can't|cannot|couldn't|restart|retry|reconnect|stall|slow", re.I)


async def diag(request):
    """[2026.12.16.1] The receiver's "Check for problems": what this PC can see about
    itself (needs the access code, like /offer). Each check is ok true, false (a
    problem) or None (worth knowing, not a problem)."""
    if request.method == "OPTIONS":
        return web.Response(status=204)
    if not request_authorized(request):
        return web.json_response({"error": "Invalid connection code"}, status=403)
    started = time.monotonic()
    checks = []

    def add(name, ok, detail):
        checks.append({"name": name, "ok": ok, "detail": str(detail)[:1500]})

    add("Host program", True, "build " + BUILD_VERSION + " on " + platform.platform() + ", Python "
        + platform.python_version() + (", " + str(MAC_CHIP_LABEL) if IS_MAC else ""))
    try:
        exe = FFMPEG_EXE or ffmpeg_path()
        add("FFmpeg", True, exe)
    except Exception as exc:
        add("FFmpeg", False, exc)
    add("Video encoder", bool(ENCODER_CANDIDATES),
        (", ".join(ENCODER_CANDIDATES) or "no hardware H.264 encoder found")
        + " (choice: " + ENCODER_PREFERENCE + ", rate " + EFFECTIVE_RATE_MODE + ", " + BITRATE + ")")
    try:
        selected = await asyncio.wait_for(asyncio.to_thread(select_capture_display), 8)
        add("Capture display", True, "%s: %s x %s (%s)" % (CAPTURE_DISPLAY, selected["width"], selected["height"],
                                                         selected.get("name", "")))
    except Exception as exc:
        if CAPTURE_DISPLAY == MANAGED_DISPLAY:
            add("Capture display", None, "virtual-auto: the virtual display turns on when a receiver connects ("
                + (str(exc) or type(exc).__name__) + ")")
        else:
            add("Capture display", False, "%s: %s" % (CAPTURE_DISPLAY, str(exc) or type(exc).__name__))
    if not IS_MAC:
        add("Administrator rights", True if is_admin() else None,
            "yes" if is_admin() else "no (games running as administrator ignore the mouse and keyboard; "
            "the tablet posture can't change)")
    if not sessions:
        add("Streams", None, "no receiver is streaming right now")
    for number, (sid, s) in enumerate(list(sessions.items()), 1):
        pc = s.get("pc")
        pipeline, track = s.get("pipeline"), s.get("track")
        state = getattr(pc, "connectionState", "?")
        ice_state = getattr(pc, "iceConnectionState", "?")
        idle = time.monotonic() - s.get("last_activity", time.monotonic())
        parts = ["WebRTC " + str(state), "ICE " + str(ice_state), "last input %.0f s ago" % idle]
        if pipeline is not None:
            parts.append("capture restarts %d" % getattr(pipeline, "restarts", 0))
            fps = getattr(getattr(pipeline, "rate", None), "fps", None)
            if fps:
                parts.append("%s FPS" % fps)
        if track is not None:
            parts.append("queue %d (peak %d), skipped %d" % (len(getattr(track, "pending", ()) or ()),
                                                          getattr(track, "peak_queue", 0), getattr(track, "skipped", 0)))
        sel = s.get("selected") or {}
        if sel:
            parts.append("%s x %s" % (sel.get("width"), sel.get("height")))
        add("Stream %d" % number, state == "connected" and getattr(pipeline, "restarts", 0) < 5, ", ".join(parts))
    try:
        config = load_turn_config()
    except ValueError as exc:
        config = None
        add("Relay settings (remote_turn.json)", False, exc)
    pi = (config or {}).get("pi")
    if pi:
        PI_TURN_CHECK["at"] = 0.0
        answers = await asyncio.to_thread(pi_turn_answers, pi["urls"][0], 1.5)
        add("Pi relay (for this PC)", answers, pi["urls"][0] + (" answers" if answers else
            " is not answering (Pi off, moved to a new address, or its dk-remote-turn service is down)"))
    else:
        add("Pi relay (for this PC)", None, "not set up")
    try:
        _servers, relay = await asyncio.wait_for(current_ice_servers(), 12)
        add("Relay for receivers", True if relay else None, turn_summary() if relay else
            "none: receivers connect peer-to-peer only (" + turn_summary() + ")")
    except Exception as exc:
        add("Relay for receivers", False, "%s: %s" % (type(exc).__name__, exc))
    down = pc_internet_down()
    add("This PC's internet", not down, "down: the internet backup is sending it through the Pi" if down else "up")
    watcher = internet_watcher_running()
    add("Internet backup watcher", True if watcher else None, internet_route_text() if watcher else "not running")
    try:
        with socket.create_connection(("1.1.1.1", 443), timeout=3):
            add("Reach the internet from this PC", True, "1.1.1.1:443 answers")
    except OSError as exc:
        add("Reach the internet from this PC", False, exc)
    lines = list(HOST_LOG.lines)[-500:]
    bad = [line for line in lines if DIAG_PROBLEM_WORDS.search(line)][-30:]
    notes = [line for line in lines if DIAG_NOTE_WORDS.search(line) and not DIAG_PROBLEM_WORDS.search(line)][-15:]
    add("Recent problems in the host log", False if bad else (None if notes else True),
        "\n".join(bad + (["(and to note:)"] + notes if bad and notes else notes)) if bad or notes
        else "none in the last 500 lines")
    return web.json_response({"hostBuild": BUILD_VERSION, "checks": checks,
                              "ms": round((time.monotonic() - started) * 1000)},
                             headers={"Cache-Control": "no-store"})


async def ice(request):
    """Relay logins for the receiver. Needs the access code, like /offer."""
    if request.method == "OPTIONS":
        return web.Response(status=204)
    if not request_authorized(request):
        return web.json_response({"error": "Invalid connection code"}, status=403)
    try:
        host_relay = "pi" in (load_turn_config() or {})
    except ValueError:
        host_relay = False
    try:
        servers, relay = await current_ice_servers()
    except Exception as exc:
        print("[turn] Relay unavailable:", exc)
        return web.json_response({"iceServers": STUN_SERVERS, "relay": False, "hostRelay": host_relay,
                                  "error": str(exc)[:200]})
    return web.json_response({"iceServers": servers, "relay": relay, "hostRelay": host_relay},
                             headers={"Cache-Control": "no-store"})


async def offer(request):
    if not request_authorized(request):
        return web.json_response({"error": "Invalid connection code"}, status=403)
    try:
        params = await request.json()
        remote_offer = RTCSessionDescription(sdp=params["sdp"], type=params["type"])
        requested_resolution = controller_resolution(params.get("screen"))
        quality = QUALITY_MODE
        network_mode = params.get("networkMode", "auto")
        if network_mode not in ("auto", "lan"):
            raise ValueError("Network mode must be auto or lan")
        network_mode = "auto"  # Ignore a persisted LAN preference from older clients.
        stream_mode = params.get("streamMode", "stable")
        if stream_mode not in ("stable", "adaptive"):
            raise ValueError("Streaming mode must be stable or adaptive")
        # Standard playback was removed; older receivers may still send it.
        if params.get("playback", "fast") not in ("fast", "standard"):
            raise ValueError("Playback must be fast")
        playback = "fast"
        client_id = params.get("clientId")
        if client_id is not None and (not isinstance(client_id, str) or
                                      not re.fullmatch(r"[A-Za-z0-9_-]{8,80}", client_id)):
            raise ValueError("Invalid controller session ID")
    except Exception as exc:
        return web.json_response({"error": "Invalid offer: " + str(exc)}, status=400)

    async with request.app["offer_lock"]:
        return await create_session(request, params, remote_offer, requested_resolution,
                                    quality, network_mode, client_id, stream_mode, playback)


async def create_session(request, params, remote_offer, requested_resolution,
                         quality, network_mode, client_id, stream_mode="stable", playback="standard"):
    fast = playback == "fast"
    # [2026.12.03.2] how long each part of the setup took (log and Diagnostics)
    setup_started = time.monotonic()
    setup_times = {}
    managed = request.app["managed_display"] if CAPTURE_DISPLAY == MANAGED_DISPLAY and not IS_MAC else None

    def release_if_idle():
        if managed and not sessions:
            managed.release_soon()
        if not sessions and tablet_state["on"]:
            asyncio.create_task(tablet_posture_off_soon())

    try:
        # A resumed tab gets a fresh peer, while its old ICE transport may
        # still claim to be connected. Retire that tab's previous capture now.
        for session in list(sessions.values()):
            if client_id and session.get("client_id") == client_id and session.get("cleanup"):
                await session["cleanup"]()
        async with request.app["display_config_lock"]:
            selected = await capture_for_controller(requested_resolution, managed,
                                                    receiver_modes(params.get("screen")))
            await apply_receiver_scale(selected, params.get("screen"), managed)
        await check_display_colors(selected)
        fps = receiver_fps(params.get("fps"))
        if fps is not None and fps != FPS:
            selected["fps"] = fps
            print(f"[video] The receiver asked for {fps} FPS")
        screen = params.get("screen")
        if (not IS_MAC and isinstance(screen, dict) and screen.get("touch") is True and
                CAPTURE_DISPLAY not in ("virtual", MANAGED_DISPLAY)):
            selected["phoneNote"] = ("This PC streams its main monitor, so Windows can't match the "
                                     "phone's size, rotation or text size. In the host window, set "
                                     "Capture display to virtual-auto (needs the virtual display driver).")
            print("[display] Phone connected, but Capture display is", CAPTURE_DISPLAY,
                  "- set it to virtual-auto to match the phone's screen.")
        elif (not IS_MAC and TABLET_POSTURE and isinstance(screen, dict) and screen.get("touch") is True
              and not tablet_state["on"]):
            await asyncio.to_thread(set_tablet_posture, True)
        if params.get("screen") is None:
            selected["resolutionNote"] = "This HTML client did not report its screen size. Close the old client/about:blank tab and open the updated HTML."
            print("[client] Older HTML connected without screen resolution; using the compatibility resolution.")
    except Exception as exc:
        print("[capture]", exc)
        release_if_idle()
        return web.json_response({"error": str(exc)}, status=503)
    print(f'[capture] {selected["name"]} ({selected["identity"]}) '
          f'=> {"AVFoundation screen" if IS_MAC else "DXGI adapter/output"} {selected["output"]}')
    setup_times["display"] = time.monotonic() - setup_started

    # [2026.12.03.2] FFmpeg starts while the relay servers are chosen (they don't depend on each other)
    capture_started = time.monotonic()
    opening = asyncio.create_task(CapturePipeline.open(selected, quality, stream_mode, fast))
    try:
        ice_servers, via_pi = await asyncio.to_thread(host_ice_servers)
    except Exception as exc:
        print("[turn] Could not choose the relay servers:", exc)
        ice_servers, via_pi = [RTCIceServer(urls="stun:stun.cloudflare.com:3478")], False
    if via_pi:
        print("[turn] The Pi relay is ready for this stream if a direct link fails.")
    shorten_ice_gathering()
    pc = RTCPeerConnection(configuration=RTCConfiguration(iceServers=ice_servers))
    pcs.add(pc)
    session_id = secrets.token_hex(8)
    try:
        pipeline = await opening
        setup_times["capture"] = time.monotonic() - capture_started
        live_track = pipeline.track
        sender = pc.addTrack(live_track)
        live_track.sender = sender  # (end-to-end latency: its RTP timestamps)
        force_h264(pc, sender)
        playout = install_low_delay_sender(sender, 0)
        print("[latency] Playout hint 0 ms (relayed paths may ask for 0-%d ms)" % PLAYOUT_MAX_MS)
        install_bandwidth_feedback(sender, pipeline.rate)
        install_keyframe_requests(sender, pipeline)
        retain_retransmissions()
        if stream_mode == "adaptive":
            pipeline.rate.reason = "Adaptive bandwidth enabled"
            pipeline.task = asyncio.create_task(pipeline.adapt())
    except Exception as exc:
        if "pipeline" in locals():
            await pipeline.close()
        await pc.close()
        pcs.discard(pc)
        release_if_idle()
        print("[capture] Could not open FFmpeg video stream:", repr(exc))
        return web.json_response({
            "error": "Capture startup failed: " + str(exc)[:500] +
                     ". Check the [ffmpeg] lines in the host console."
        }, status=502)

    audio_track = None
    if AUDIO_ENABLED:
        try:
            import soundcard  # noqa: F401; validates the audio dependency.
            audio_track = SpeakerLoopbackTrack(asyncio.get_running_loop())
            audio_sender = pc.addTrack(audio_track)
            # Independent streams prevent speaker buffering from forcing the
            # screen into an audio/video synchronization delay.
            if hasattr(audio_sender, "_stream_id"):
                audio_sender._stream_id = str(uuid.uuid4())
        except Exception as exc:
            print("[audio] Unavailable:", exc, "- install with: python3 -m pip install soundcard numpy")

    input_state = HostInputState(page_height=selected["height"])
    input_state.touch = TouchInput(selected)
    sessions[session_id] = {"pc": pc, "pipeline": pipeline,
                            "track": live_track, "audio_track": audio_track,
                            "selected": selected, "input_state": input_state,
                            "last_activity": time.monotonic(), "client_id": client_id}
    control_channels = []

    @pc.on("datachannel")
    def on_datachannel(channel):
        print("Control data channel:", channel.label)
        if channel.label == "control":
            control_channels.append(channel)
        @channel.on("open")
        def on_open():
            if channel.label == "control":
                video = video_settings(quality, pipeline.rate.cap, stream_fps(selected))
                channel.send(json.dumps({"type": "host_info", "captureMode": CAPTURE_LABEL,
                                         "hostPlatform": "macOS" if IS_MAC else "Windows",
                                         "hostChip": MAC_CHIP_LABEL,
                                         "hostNote": selected.get("intelNote", "") if selected else "",
                                         "hostBuild": BUILD_VERSION,
                                         "fps": stream_fps(selected), "targetWidth": selected["width"], "targetHeight": selected["height"],
                                         "resolutionNote": selected.get("resolutionNote", ""),
                                         "phoneNote": selected.get("phoneNote", ""),
                                         "colorNote": selected.get("colorNote", ""),
                                         "liveResize": True,
                                         "videoPipe": "complete frames" if LOW_DELAY_DEMUX else "legacy parser",
                                         "bitrate": video["bitrate"], "quality": quality,
                                         "audio": "starting" if audio_track else ("unavailable" if AUDIO_ENABLED else "off on host"),
                                         "displayOutputIndex": selected["output"],
                                         "displayName": selected["name"],
                                         "queueFrames": live_track.queued(), "skippedPackets": live_track.skipped,
                                         "peakQueueFrames": live_track.peak_queue,
                                         "queueRecoveryFrames": HOST_QUEUE_FRAMES,
                                         "hostPacketRate": live_track.sent_rate(),
                                         "gop": GOP, "vbvBuffer": video["buffer"],
                                         "encoder": selected.get("encoder"),
                                         "multipass": nvenc_multipass(pipeline.fast) if selected.get("encoder") == "nvenc" else None,
                                         "playback": "fast",
                                         "turn": turn_configured(),
                                         "inputAdmin": is_admin(), "mouseState": host_mouse_state(selected),
                                         "playoutMaxMs": playout.max_ms if playout and playout.extension_id else None,
                                         "videoProfile": "baseline",
                                         "rateMode": EFFECTIVE_RATE_MODE, "maxrate": video["maxrate"],
                                         "streamMode": "adaptive" if pipeline.task is not None else "stable",
                                         "rateNote": pipeline.rate.reason, "rateChanges": pipeline.restarts,
                                         "keyframeSwaps": pipeline.keyframe_swaps,
                                         "intraRefresh": selected.get("encoder") == "nvenc" and NVENC_INTRA_REFRESH}))
        @channel.on("message")
        def on_message(message):
            if isinstance(message, str):
                if session_id in sessions:
                    sessions[session_id]["last_activity"] = time.monotonic()
                handle_control_message(channel, message, live_track, selected, audio_track,
                                       quality, input_state, playout, pipeline, request_resize)
        @channel.on("close")
        def on_close():
            if channel.label == "control":
                input_state.release_all()

    async def cleanup():
        session = sessions.pop(session_id, None)
        if session is None:
            return
        input_state.release_all()
        mouse_watcher = session.get("mouse_watcher")
        if mouse_watcher:
            mouse_watcher.cancel()
        watcher = session.get("watcher")
        if watcher and watcher is not asyncio.current_task():
            watcher.cancel()
        if session["audio_track"]:
            session["audio_track"].stop()
        try:
            await session["pipeline"].close()
        except Exception as exc:
            print("[capture] Cleanup error:", exc)
        try: await pc.close()
        except Exception: pass
        pcs.discard(pc)
        release_if_idle()

    sessions[session_id]["cleanup"] = cleanup
    resize_state = {"latest": None, "task": None}

    def request_resize(screen):
        resize_state["latest"] = screen
        if resize_state["task"] is None or resize_state["task"].done():
            resize_state["task"] = asyncio.create_task(resize_worker())

    async def resize_worker():
        # Only the newest size matters when the phone turns twice quickly.
        while resize_state["latest"] is not None and session_id in sessions:
            screen, resize_state["latest"] = resize_state["latest"], None
            try:
                await resize_stream(screen)
            except Exception as exc:
                print("[display] Could not follow the receiver's new size; reconnecting:", exc)
                for channel in control_channels:
                    if channel.readyState == "open":
                        channel.send(json.dumps({"type": "capture_restart"}))
                return

    async def resize_stream(screen):
        """Match a turned phone without reconnecting: change the virtual display's
        mode, then swap in a capture of the new size at its first keyframe."""
        try:
            requested = controller_resolution(screen)
        except ValueError:
            return
        session = sessions.get(session_id)
        if session is None:
            return
        virtual = not IS_MAC and CAPTURE_DISPLAY in ("virtual", MANAGED_DISPLAY)
        if not virtual:
            return  # The picture is fitted to the receiver instead.
        async with request.app["display_config_lock"]:
            await apply_receiver_scale(selected, screen, managed)
            if (requested == (selected["width"], selected["height"]) or len(sessions) != 1 or
                    (managed is not None and not managed.first) or any(size % 2 for size in requested)):
                return
            session["resizing"] = True
            live_track.holding = True
            try:
                try:
                    target = await asyncio.to_thread(set_virtual_resolution, selected, requested)
                except RuntimeError as exc:
                    if managed is None or not hasattr(display_manager, "add_modes"):
                        print("[display] Keeping the current mode:", exc)
                        selected["resolutionNote"] = str(exc)
                        return
                    # The first turn to a new size: MTT learns it (and restarts),
                    # so the receiver reconnects once. Later turns are live.
                    print(f"[display] Adding {requested[0]}x{requested[1]} to the virtual display "
                          "(one reconnect; next time it turns without one)")
                    await asyncio.to_thread(display_manager.add_modes, ManagedDisplay.NAME,
                                            requested[0], requested[1], FPS, receiver_modes(screen))
                    raise RuntimeError("the virtual display restarted with the new size")
                current = None
                for _ in range(30):
                    current = await asyncio.to_thread(select_capture_display)
                    if (current["width"], current["height"]) == target:
                        break
                    await asyncio.sleep(0.1)
                kept = {key: selected[key] for key in ("encoder", "scale", "colorNote", "fps") if key in selected}
                selected.clear()
                selected.update(current, **kept)
                selected["requestedWidth"], selected["requestedHeight"] = requested
                selected["resolutionNote"] = ("Host and receiver pixel dimensions match" if target == requested
                                              else f"Host {target[0]}x{target[1]} differs from receiver "
                                                   f"{requested[0]}x{requested[1]}; fitting the picture.")
                input_state.page_height = selected["height"]
                async with pipeline.swap:
                    await pipeline.replace(pipeline.rate.cap)
                print(f"[display] Receiver turned: stream now {target[0]}x{target[1]} (no reconnect)")
            finally:
                live_track.holding = False
                live_track.changed.set()
                session["resizing"] = False

    async def watch_display():
        while session_id in sessions:
            await asyncio.sleep(1.5)
            if session_id not in sessions:
                return
            if sessions[session_id].get("resizing"):
                continue
            # Chrome may throttle or freeze a background tab's control pings.
            # Keep the encoder alive across tab switches and brief lid sleeps,
            # then release stale sessions if the controller never returns.
            if time.monotonic() - sessions[session_id]["last_activity"] > 120:
                print(f"[{session_id}] Controller stopped responding; releasing capture.")
                await cleanup()
                return
            try:
                # Driver enumeration may block during hotplug or mode changes.
                # It must not stall the loop that sends video and handles input.
                current = await asyncio.to_thread(select_capture_display)
                if session_id not in sessions or sessions[session_id].get("resizing"):
                    continue
                moved = any(current[field] != selected[field]
                            for field in ("adapter", "output", "name", "bounds"))
            except Exception as exc:
                print(f"[{session_id}] Selected display unavailable: {exc}")
                moved = True
            if moved or pipeline.capture.proc.poll() is not None:
                print(f"[{session_id}] Capture layout changed; asking client to reconnect.")
                for channel in control_channels:
                    if channel.readyState == "open":
                        channel.send(json.dumps({"type": "capture_restart"}))
                await asyncio.sleep(0.15)
                await cleanup()
                return

    sessions[session_id]["watcher"] = asyncio.create_task(watch_display())

    async def watch_mouse():
        last = None
        while session_id in sessions:
            state = host_mouse_state(selected)
            if state != last:
                for channel in control_channels:
                    if channel.readyState == "open":
                        channel.send(json.dumps({"type": "mouse_state", **state}))
                last = state
            await asyncio.sleep(0.05)  # (pointer shape changes show within a frame or three)

    sessions[session_id]["mouse_watcher"] = asyncio.create_task(watch_mouse())

    @pc.on("connectionstatechange")
    async def on_connectionstatechange():
        print(f"[{session_id}] WebRTC connection: {pc.connectionState}")
        if pc.connectionState in ("failed", "closed", "disconnected"):
            await cleanup()

    await pc.setRemoteDescription(remote_offer)
    answer = await pc.createAnswer()
    gather_started = time.monotonic()
    await pc.setLocalDescription(answer)  # (gathers this PC's network candidates)
    setup_times["network"] = time.monotonic() - gather_started
    setup_times["total"] = time.monotonic() - setup_started
    setup_ms = {key: round(value * 1000) for key, value in setup_times.items()}
    print(f"[setup] Answered in {setup_times['total']:.1f} s: display {setup_times['display']:.1f} s, "
          f"capture {setup_times.get('capture', 0):.1f} s, network candidates {setup_times['network']:.1f} s")
    return web.json_response({"sdp": pc.localDescription.sdp,
                              "type": pc.localDescription.type,
                              "hostBuild": BUILD_VERSION,
                              "sessionId": session_id,
                              "setupMs": setup_ms})


async def on_shutdown(_app):
    global escape_task
    await asyncio.to_thread(set_tablet_posture, False)
    if escape_task and not escape_task.done():
        escape_task.cancel()
        await asyncio.gather(escape_task, return_exceptions=True)
    escape_task = None
    for session in list(sessions.values()):
        session["input_state"].release_all()
        try: session.get("mouse_watcher") and session["mouse_watcher"].cancel()
        except Exception: pass
        try: session.get("watcher") and session["watcher"].cancel()
        except Exception: pass
        if session["audio_track"]:
            session["audio_track"].stop()
        try: await session["pipeline"].close()
        except Exception: pass
    await asyncio.gather(*(pc.close() for pc in list(pcs)), return_exceptions=True)
    pcs.clear()
    sessions.clear()
    managed = _app.get("managed_display")
    if managed:
        if managed.release_task and not managed.release_task.done():
            managed.release_task.cancel()
        await managed.release()


def make_app():
    app = web.Application(middlewares=[cors_middleware], client_max_size=4 * 1024 * 1024)
    app["display_config_lock"] = asyncio.Lock()
    app["offer_lock"] = asyncio.Lock()
    app["managed_display"] = ManagedDisplay()
    app.router.add_get("/", client_page)
    app.router.add_get("/health", health)
    app.router.add_post("/offer", offer)
    app.router.add_options("/offer", offer)
    app.router.add_post("/ice", ice)
    app.router.add_options("/ice", ice)
    app.router.add_post("/diag", diag)
    app.router.add_options("/diag", diag)
    app.on_shutdown.append(on_shutdown)
    return app


def load_tunnel_config():
    """A named Cloudflare tunnel keeps one address across restarts.

    Set DK_TUNNEL_TOKEN and DK_TUNNEL_HOSTNAME, or put {"token": ...,
    "hostname": ...} in remote_tunnel.json. Without them a quick tunnel is used,
    whose address (and connection blob) changes each time it restarts.
    "relay": true means a Raspberry Pi runs a backup connector that reaches this
    host over the home network (setup_pi_relay.ps1), so the host listens there too.
    """
    token = os.environ.get("DK_TUNNEL_TOKEN", "").strip()
    hostname = os.environ.get("DK_TUNNEL_HOSTNAME", "").strip().lower()
    relay = os.environ.get("DK_TUNNEL_RELAY") == "1"
    try:
        saved = json.loads(TUNNEL_FILE.read_text(encoding="utf-8-sig"))
        if isinstance(saved, dict):
            token = token or str(saved.get("token", "")).strip()
            hostname = hostname or str(saved.get("hostname", "")).strip().lower()
            relay = relay or saved.get("relay") is True
    except (OSError, ValueError):
        pass
    if not token:
        return None
    if not hostname:
        raise ValueError("A named tunnel token needs its public hostname (DK_TUNNEL_HOSTNAME).")
    connection_link("https://" + hostname)  # Validates the hostname.
    return {"token": token, "hostname": hostname, "relay": relay}


def cloudflared_path():
    exe = shutil.which("cloudflared")
    if not exe and os.name == "nt":
        for variable in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
            folder = os.environ.get(variable)
            if folder:
                candidate = Path(folder) / "cloudflared" / "cloudflared.exe"
                if candidate.is_file():
                    return str(candidate)
    return exe


def tunnel_command(exe, named, protocol):
    # --no-autoupdate: cloudflared's updater replaces itself and exits,
    # expecting a service manager to restart it, which ended the tunnel.
    # --url also routes a named tunnel that was created without a config file.
    command = [exe, "tunnel", "--no-autoupdate", "--protocol", protocol, "--url", f"http://{HOST}:{PORT}"]
    return command + ["run"] if named else command


def tunnel_retry_delay(restarts):
    return min(30, 2 ** max(1, min(restarts, 5)))


class HostLog:
    """[2026.12.03.3] Everything the host prints: shown in the host window's log panel
    (one app instead of a console and a window), kept in host.log, and still written
    to a console when there is one."""

    MAX_LINES = 3000

    def __init__(self):
        self.lock = threading.Lock()
        self.lines = deque(maxlen=self.MAX_LINES)
        self.count = 0
        self.partial = ""
        self.file = None
        self.path = None

    def install(self):
        folder = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ("Library/Logs" if IS_MAC else ".")) / "DKRemote"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            self.path = folder / "host.log"
            if self.path.exists() and self.path.stat().st_size > 2_000_000:
                self.path.replace(folder / "host.old.log")
            self.file = open(self.path, "a", encoding="utf-8", buffering=1)
        except OSError:
            self.file = None
        sys.stdout = _LogStream(self, sys.stdout)
        sys.stderr = _LogStream(self, sys.stderr)

    def add(self, text):
        with self.lock:
            self.partial += text
            while "\n" in self.partial:
                line, self.partial = self.partial.split("\n", 1)
                line = line.rstrip("\r")
                stamped = time.strftime("%H:%M:%S ") + line if line.strip() else ""
                self.lines.append(stamped)
                self.count += 1
                if self.file:
                    try:
                        self.file.write(stamped + "\n")
                    except (OSError, ValueError):
                        self.file = None

    def since(self, seen):
        """The lines after the first `seen` ones, and the new count."""
        with self.lock:
            new = min(self.count - seen, len(self.lines))
            return (list(self.lines)[-new:] if new > 0 else []), self.count

    def text(self):
        with self.lock:
            return "\n".join(self.lines)


class _LogStream:
    def __init__(self, log, original):
        self.log, self.original = log, original

    def write(self, text):
        if self.original is not None:
            try:
                self.original.write(text)
            except Exception:
                pass
        self.log.add(str(text))
        return len(text)

    def flush(self):
        if self.original is not None:
            try:
                self.original.flush()
            except Exception:
                pass

    def isatty(self):
        return False

    @property
    def encoding(self):
        return "utf-8"


HOST_LOG = HostLog()


def internet_state_dir():
    return Path(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")) / "DKRemote"


def internet_force(on=None, folder=None):
    """[2026.12.14] The "Force through the Pi now" button: on=True sends new connections through
    the Pi even while this PC's own internet works, until pressed again (the watcher,
    pi_internet.py, does it); False stops; None says whether it's on. (It replaces 2026.12.09's
    15-minute "Test the Pi backup".)"""
    force = Path(folder or internet_state_dir()) / "force-pi.json"
    if on is None:
        try:
            data = json.loads(force.read_text(encoding="utf-8"))
            return data.get("on") is True or time.time() < float(data.get("until", 0))
        except (OSError, ValueError, TypeError, AttributeError):
            return False
    if on:
        force.parent.mkdir(parents=True, exist_ok=True)
        force.write_text(json.dumps({"on": True, "since": time.time()}), encoding="utf-8")
    else:
        try:
            force.unlink()
        except OSError:
            pass
    return on


def internet_watcher_running(folder=None, now=None):
    """The watcher writes internet.json every 5 seconds."""
    try:
        data = json.loads((Path(folder or internet_state_dir()) / "internet.json").read_text(encoding="utf-8"))
        return (now or time.time()) - float(data.get("at", 0)) < 30
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def internet_backup(on, folder=None, start=None):
    """[2026.12.14] "Turn the Pi backup on/off" (in place of running pi_internet.py by hand).
    On: starts the watcher (it also starts at sign-in). Off: the watcher puts Windows' proxy
    setting back and stops within 5 seconds, and doesn't start at sign-in until turned on again."""
    folder = Path(folder or internet_state_dir())
    off_file = folder / "backup-off.json"
    if not on:
        internet_force(False, folder)
        folder.mkdir(parents=True, exist_ok=True)
        off_file.write_text(json.dumps({"since": time.time()}), encoding="utf-8")
        return
    try:
        off_file.unlink()
    except OSError:
        pass
    if internet_watcher_running(folder):
        return
    (start or start_internet_watcher)()


def start_internet_watcher():
    executable = sys.executable
    if os.name == "nt" and executable.lower().endswith("python.exe"):
        windowed = executable[:-len("python.exe")] + "pythonw.exe"
        if os.path.exists(windowed):
            executable = windowed
    flags = 0x00000008 | subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0  # DETACHED_PROCESS
    subprocess.Popen([executable, str(BASE / "pi_internet.py"), "watch"], cwd=BASE, creationflags=flags,
                     close_fds=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def internet_route_text(now=None, state_path=None, config_path=None):
    """[2026.12.03.3] For the host window: is this PC's internet going through the Pi?"""
    if IS_MAC:
        return ""
    config_path = config_path or (BASE / "pi_internet.json")
    if not Path(config_path).exists():
        return "Internet: direct (no backup through the Pi; setup_pi_relay.ps1 sets one up)"
    state_path = state_path or internet_state_dir() / "internet.json"
    if (Path(state_path).parent / "backup-off.json").exists():
        return "Internet: direct. The Pi backup is turned off."
    try:
        data = json.loads(Path(state_path).read_text(encoding="utf-8"))
        fresh = (now or time.time()) - float(data.get("at", 0)) < 30
    except (OSError, ValueError, TypeError, AttributeError):
        data, fresh = {}, False
    if not fresh:
        return "Internet: direct. The Pi backup isn't running: Turn the Pi backup on starts it."
    why_pi = f": {data['piWhy']}" if data.get("piWhy") else ""
    if data.get("forced"):
        return ("Internet: THROUGH THE PI (forced). Stop forcing goes back to direct."
                if data.get("viaPi") else "Internet: forced through the Pi, but the Pi's proxy isn't answering" + why_pi)
    if data.get("viaPi"):
        return f"Internet: THROUGH THE PI (backup). This PC's own connection: {data.get('why') or 'down'}."
    if data.get("direct") == "up":
        return "Internet: direct  \u2022  backup through the Pi on standby"
    return (f"Internet: this PC's connection is down ({data.get('why') or 'no connections'}), "
            "and the Pi isn't answering either" + why_pi)


def git_exe():
    exe = shutil.which("git")
    if not exe and os.name == "nt":
        for folder in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"), os.environ.get("LOCALAPPDATA")):
            if folder:
                for candidate in (Path(folder) / "Git" / "cmd" / "git.exe", Path(folder) / "Programs" / "Git" / "cmd" / "git.exe"):
                    if candidate.is_file():
                        return str(candidate)
    return exe


def run_git(*args, timeout=60):
    exe = git_exe()
    if not exe:
        raise RuntimeError("git was not found (install Git, or update with git pull in this folder)")
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    result = subprocess.run([exe, *args], cwd=BASE, capture_output=True, text=True, timeout=timeout, creationflags=flags)
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout or f"git {args[0]} failed").strip().splitlines()[-1][:300])
    return result.stdout.strip()


def updates_waiting():
    """New commits on GitHub that this copy doesn't have (after a fetch)."""
    run_git("fetch", "--quiet")
    return int(run_git("rev-list", "--count", "HEAD..@{u}") or 0)


def pull_update():
    """git pull; the files it changed (empty: already up to date)."""
    before = run_git("rev-parse", "HEAD")
    run_git("pull", "--ff-only", timeout=180)
    after = run_git("rev-parse", "HEAD")
    if before == after:
        return []
    return [name for name in run_git("diff", "--name-only", before, after).splitlines() if name]


def restart_command(argv=None, executable=None):
    """The command that starts this host again (it waits for this one's port)."""
    executable = executable or sys.executable
    if os.name == "nt" and executable.lower().endswith("python.exe"):
        windowed = executable[:-len("python.exe")] + "pythonw.exe"
        if os.path.exists(windowed):
            executable = windowed  # (the log is in the window now)
    args = [a for a in (sys.argv[1:] if argv is None else argv) if a != "--wait-for-host"]
    return [executable, str(Path(__file__).resolve()), *args, "--wait-for-host"]


def desktop_gui():
    import tkinter as tk
    from tkinter import ttk

    global QUALITY_MODE, AUDIO_ENABLED
    app = tk.Tk()
    app.title("DK Remote — " + ("macOS" if IS_MAC else "Windows") + " host")
    # [2026.12.03.3] one window: the controls on the left, the host's log on the right
    app.geometry("1080x720")
    app.minsize(900, 640)
    app.configure(padx=18, pady=14)
    # [2026.12.08] the controls scroll (with a scrollbar and the mouse wheel) when the window
    # is shorter than they are: the buttons at the bottom were cut off
    side = ttk.Frame(app)
    side.pack(side="left", fill="y")
    side_bar = ttk.Scrollbar(side, orient="vertical")
    side_canvas = tk.Canvas(side, highlightthickness=0, borderwidth=0, yscrollcommand=side_bar.set,
                            background=ttk.Style().lookup("TFrame", "background") or app.cget("background"))
    side_bar.configure(command=side_canvas.yview)
    side_bar.pack(side="right", fill="y", padx=(4, 0))
    side_canvas.pack(side="left", fill="y", expand=True)
    root = ttk.Frame(side_canvas, width=520)  # (the controls)
    side_canvas.create_window((0, 0), window=root, anchor="nw")

    def side_resized(_event=None):
        side_canvas.configure(scrollregion=side_canvas.bbox("all"), width=root.winfo_reqwidth())

    root.bind("<Configure>", side_resized)

    def side_wheel(event):
        # (only while the pointer is over the controls: the log scrolls by itself)
        under = app.winfo_containing(event.x_root, event.y_root)
        inside = under is not None and (str(under) == str(side) or str(under).startswith(str(side) + "."))
        if not inside or side_canvas.yview() == (0.0, 1.0):
            return
        if getattr(event, "num", 0) in (4, 5):  # (Linux)
            step = -1 if event.num == 4 else 1
        elif IS_MAC:
            step = -event.delta
        else:
            step = -round(event.delta / 120) or (-1 if event.delta > 0 else 1)
        side_canvas.yview_scroll(step, "units")

    for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
        app.bind_all(sequence, side_wheel, add="+")
    log_side = ttk.Frame(app)
    log_side.pack(side="left", fill="both", expand=True, padx=(18, 0))
    events = queue.Queue()
    worker = None
    server_loop = None
    server_stop = None
    tunnel = None
    running = False
    closing = False
    quality = tk.StringVar(value=QUALITY_MODE)
    audio = tk.BooleanVar(value=AUDIO_ENABLED)
    status = tk.StringVar(value="Choose a Mac screen, then press Start host." if IS_MAC else
                          "Starting host and tunnel…")
    display = tk.StringVar(value="Checking display…")
    url = tk.StringVar(value="Waiting for tunnel…")
    internet = tk.StringVar(value=internet_route_text())

    ttk.Label(root, text="DK Remote", font=("Segoe UI", 22, "bold")).pack(anchor="w")
    ttk.Label(root, text=("Matching the receiver's pixels gives the sharpest picture; other Mac display sizes work."
                          if IS_MAC else "The saved display starts automatically. Stop host to change it; Virtual is optional.")).pack(anchor="w", pady=(0, 14))
    ttk.Label(root, textvariable=status, wraplength=490).pack(anchor="w", pady=(0, 10))
    ttk.Label(root, textvariable=display, wraplength=490).pack(anchor="w", pady=(0, 6))
    if not IS_MAC:
        internet_label = ttk.Label(root, textvariable=internet, wraplength=490)
        internet_label.pack(anchor="w", pady=(0, 4))
        # [2026.12.14] turn the backup on/off, and force through the Pi even while this PC's
        # internet works (until pressed again)
        internet_buttons = ttk.Frame(root)
        internet_starting = [0.0]

        def internet_on():
            return (not (internet_state_dir() / "backup-off.json").exists()
                    and (internet_watcher_running() or time.time() < internet_starting[0]))

        def press_backup():
            turn_on = not internet_on()
            try:
                internet_backup(turn_on)
                internet_starting[0] = time.time() + 15 if turn_on else 0.0
            except Exception as exc:
                status.set("Could not start the Pi backup: " + str(exc))
            internet_test_label()
            internet.set(internet_route_text())

        def press_force():
            on = not internet_force()
            if on and not internet_on():
                press_backup()
            internet_force(on)
            internet_test_label()
            internet.set(internet_route_text())

        internet_backup_button = ttk.Button(internet_buttons, command=press_backup)
        internet_force_button = ttk.Button(internet_buttons, command=press_force)

        def internet_test_label():
            internet_backup_button.configure(text="Turn the Pi backup off" if internet_on() else "Turn the Pi backup on")
            internet_force_button.configure(text="Stop forcing (back to direct)" if internet_force()
                                            else "Force through the Pi now")

        internet_test_label()
        if (BASE / "pi_internet.json").exists():
            internet_buttons.pack(fill="x", pady=(0, 12))
            internet_buttons.columnconfigure((0, 1), weight=1)
            internet_backup_button.grid(row=0, column=0, sticky="ew", padx=(0, 4))
            internet_force_button.grid(row=0, column=1, sticky="ew", padx=(4, 0))
    elevated = is_admin()
    permission_text = ("Input: grant Terminal/Python Accessibility in macOS Privacy & Security" if IS_MAC else
                       "Input: administrator — Task Manager and elevated games supported" if elevated else
                       "Input: standard user — Task Manager may block control")
    ttk.Label(root, text=permission_text, wraplength=490).pack(anchor="w", pady=(0, 8))

    def restart_admin():
        try:
            if request_admin_restart():
                close()
            else:
                status.set("Administrator restart was cancelled. The current host is still running.")
        except Exception as exc:
            status.set("Could not restart as administrator: " + str(exc))

    if not IS_MAC and not elevated:
        ttk.Button(root, text="Restart as administrator", command=restart_admin).pack(fill="x", pady=(0, 12))
    options = ttk.Frame(root)
    options.pack(fill="x")
    ttk.Label(options, text="Picture quality").grid(row=0, column=0, sticky="w", padx=(0, 14))
    preset = ttk.Combobox(options, textvariable=quality, values=("sharp", "balanced"), state="readonly", width=15)
    preset.grid(row=0, column=1, sticky="w")
    audio_box = ttk.Checkbutton(options, text="Send host speaker audio", variable=audio)
    audio_box.grid(row=1, column=0, columnspan=2, sticky="w", pady=10)
    mac_audio_ready = False
    if IS_MAC:
        try:
            import soundcard as sc
            mac_audio_ready = sc.get_microphone(MAC_AUDIO_DEVICE) is not None
        except Exception:
            pass
        if mac_audio_ready:
            audio_message = f"Mac audio ready: {MAC_AUDIO_DEVICE} input. Route system sound to it."
        else:
            audio.set(False)
            audio_box.configure(state="disabled")
            audio_message = f"For Mac speaker audio, install BlackHole 2ch and route sound to it ({MAC_AUDIO_DEVICE})."
    else:
        try:
            import soundcard  # noqa: F401
            audio_message = "Audio capture ready (Windows default speaker)"
        except Exception:
            audio_message = "For audio: python3 -m pip install soundcard numpy"
    ttk.Label(root, text=audio_message, wraplength=490).pack(anchor="w")

    if IS_MAC:
        screen_choice = tk.IntVar(value=MAC_SCREEN_INDEX)
        ttk.Label(options, text="Mac screen index").grid(row=2, column=0, sticky="w")
        screen_picker = ttk.Spinbox(options, from_=0, to=31, textvariable=screen_choice, width=5)
        screen_picker.grid(row=2, column=1, sticky="w")
        ttk.Label(root, text="Use a virtual screen for a different receiver size; Refresh display status after choosing it.",
                  wraplength=490).pack(anchor="w")
    else:
        display_choice = tk.StringVar(value=CAPTURE_DISPLAY)
        ttk.Label(options, text="Capture display").grid(row=2, column=0, sticky="w")
        display_picker = ttk.Combobox(options, textvariable=display_choice,
                                      values=DISPLAY_CHOICES, state="readonly", width=15)
        display_picker.grid(row=2, column=1, sticky="w")
        # Away mode: the same as Ctrl+Alt+Shift+F11 (monitors stay off between streams).
        away_text = tk.StringVar(value="Away mode: checking…")

        def toggle_away_mode():
            away_text.set("Away mode: switching…")

            def work():
                try:
                    events.put(("away", bool(display_manager.away(None).get("away"))))
                except Exception as exc:
                    events.put(("away_error", str(exc)))
            threading.Thread(target=work, name="away mode", daemon=True).start()

        def check_manager():
            # After a git pull the display manager may still run the old code
            # (new hotkeys did nothing): restart it with the new file first.
            try:
                result = display_manager.ensure_current()
                if result == "restarted":
                    print("[display] Restarted the display manager with the updated display_manager.py.")
                elif result == "busy":
                    print("[display] The display manager is out of date; it updates when the current streams end.")
                elif result == "failed":
                    print("[display] Could not restart the display manager with the updated file. "
                          "Run install_display_manager.ps1 as administrator, or restart the PC.")
                events.put(("away", bool(display_manager.request("status", timeout=10, start=True).get("away"))))
            except Exception as exc:
                events.put(("away_error", str(exc)))
            while not closing:  # (keeps the button right after the hotkey is used)
                time.sleep(10)
                try:
                    holders = display_manager.request("ping", timeout=3, start=False).get("holders") or []
                    events.put(("away", display_manager.AWAY in holders))
                except Exception:
                    pass

        if display_manager is not None:
            ttk.Button(options, textvariable=away_text, command=toggle_away_mode).grid(
                row=3, column=0, columnspan=2, sticky="w", pady=(10, 0))
            threading.Thread(target=check_manager, name="display manager check", daemon=True).start()

    ttk.Label(root, text="Connection blob — copy this one value", font=("Segoe UI", 10, "bold")).pack(anchor="w", pady=(9, 2))
    address = ttk.Entry(root, textvariable=url, state="readonly")
    address.pack(fill="x")

    def copy(value):
        root.clipboard_clear()
        root.clipboard_append(value)
        root.update_idletasks()

    def copy_link():
        if url.get().startswith("dk2."):
            copy(url.get())

    buttons = ttk.Frame(root)
    buttons.pack(fill="x", pady=12)
    ttk.Button(buttons, text="Copy connection blob", command=copy_link).pack(side="left", padx=(0, 8))
    ttk.Label(root, text="Open the HTML receiver and paste this blob into its terminal.\nFor a latency estimate, enter: es <blob>\nHold Alt for half a second during streaming for the menu.", wraplength=490).pack(anchor="w", pady=(2, 14))

    def check_managed_display():
        """virtual-auto: MTT is normally off, so report the display manager instead."""
        try:
            chosen = select_capture_display()
            display.set(f'Virtual (automatic): {chosen["name"]}  •  {chosen["width"]}×{chosen["height"]}  •  streaming layout on')
            return True
        except Exception:
            pass
        if display_manager is None:
            display.set("Virtual (automatic): display_manager.py is missing next to remote_host.py.")
            return False
        try:
            info = display_manager.request("ping", timeout=2, start=False)
            holders = ", ".join(info.get("holders") or []) or "nobody"
            display.set("Virtual (automatic): MTT turns on when a receiver connects and the physical "
                        f"monitors return when the last stream ends. Streaming now: {holders}.")
        except Exception:
            display_manager.start_manager()
            display.set("Virtual (automatic): starting the display manager… If this stays, run "
                        "install_display_manager.ps1 as administrator.")
        return True

    def check_display():
        try:
            if IS_MAC:
                globals()["MAC_SCREEN_INDEX"] = screen_choice.get()
            else:
                globals()["CAPTURE_DISPLAY"] = display_choice.get()
            if not IS_MAC and CAPTURE_DISPLAY == MANAGED_DISPLAY:
                return check_managed_display()
            chosen = select_capture_display()
            if IS_MAC:
                display.set(f'Mac display: {chosen["name"]}  •  {chosen["width"]}×{chosen["height"]} native pixels')
            else:
                label = {"primary": "Primary display", "virtual": "Virtual display", "manual": "Manual display"}[CAPTURE_DISPLAY]
                suffix = "  •  matches receiver when possible" if CAPTURE_DISPLAY == "virtual" else "  •  native capture"
                display.set(f'{label}: {chosen["name"]}  •  {chosen["width"]}×{chosen["height"]}{suffix}')
            return True
        except Exception as exc:
            display.set("Display: " + str(exc))
            return False

    if not IS_MAC:
        display_picker.bind("<<ComboboxSelected>>", lambda _event: check_display())

    def server_worker():
        nonlocal server_loop, server_stop
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        server_loop = loop
        server_stop = asyncio.Event()

        async def serve():
            runner = web.AppRunner(make_app(), access_log=None)
            await runner.setup()
            try:
                await web.TCPSite(runner, BIND_HOST, PORT).start()
                events.put(("ready", None))
                # ([2026.12.15.1] the party server's relay asked now: the Pi's address and
                # whether it can reach this PC are known before anyone connects)
                loop.create_task(current_ice_servers()).add_done_callback(lambda task: task.exception())
                await server_stop.wait()
            finally:
                await runner.cleanup()

        try:
            loop.run_until_complete(serve())
        except Exception as exc:
            events.put(("error", str(exc)))
        finally:
            loop.close()
            server_loop = None
            events.put(("stopped", None))

    try:
        named_tunnel = load_tunnel_config()
    except ValueError as exc:
        named_tunnel = None
        print("[tunnel]", exc, "Using a quick tunnel.")
    if named_tunnel and named_tunnel["relay"] and "DK_BIND_HOST" not in os.environ:
        # The Pi's backup connector reaches the host over the home network.
        # setup_pi_relay.ps1 lets only the Pi through Windows Firewall.
        globals()["BIND_HOST"] = "0.0.0.0"
        print("[tunnel] Pi backup connector enabled: listening on the home network for the Pi.")
    tunnel_state = {"restarts": 0, "since": 0.0, "url": None, "failures": 0,
                    "protocol": os.environ.get("DK_TUNNEL_PROTOCOL", "auto").lower()}
    if tunnel_state["protocol"] not in ("auto", "quic", "http2"):
        tunnel_state["protocol"] = "auto"

    def tunnel_reader(process):
        last_error = ""
        try:
            for line in iter(process.stdout.readline, b""):
                message = line.decode(errors="replace").rstrip()
                print("[cloudflared]", message)
                address = quick_tunnel_url(message)
                if named_tunnel and "Registered tunnel connection" in message:
                    address = "https://" + named_tunnel["hostname"]
                if address:
                    events.put(("url", (process, address)))
                if " ERR " in message or "failed to " in message.lower():
                    last_error = message[:300]
            code = process.wait()
            detail = f"Cloudflare tunnel exited ({code})."
            if last_error:
                detail += " " + last_error
            events.put(("tunnel_error", (process, detail)))
        except Exception as exc:
            events.put(("tunnel_error", (process, str(exc))))

    def start_tunnel():
        nonlocal tunnel
        exe = cloudflared_path()
        if not exe:
            status.set("Host ready, but cloudflared was not found. Run the setup script, then restart DK Remote.")
            return
        try:
            flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            environment = dict(os.environ)
            if named_tunnel:
                environment["TUNNEL_TOKEN"] = named_tunnel["token"]  # Not on the command line.
            tunnel = subprocess.Popen(tunnel_command(exe, bool(named_tunnel), tunnel_state["protocol"]),
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                      creationflags=flags, env=environment)
            tunnel_state.update(since=time.monotonic(), url=None, failures=0)
            threading.Thread(target=tunnel_reader, args=(tunnel,), daemon=True).start()
            status.set("Host ready; waiting for Cloudflare tunnel address…")
        except Exception as exc:
            status.set("Host ready, but cloudflared could not start: " + str(exc))

    def restart_tunnel(detail):
        """cloudflared exits on edge or network trouble. Start it again with backoff."""
        if time.monotonic() - tunnel_state["since"] > 120:
            tunnel_state["restarts"] = 0  # It had been working; retry promptly.
        tunnel_state["restarts"] += 1
        if tunnel_state["restarts"] >= 2 and tunnel_state["protocol"] == "auto":
            # QUIC (UDP 7844) is the usual casualty of flaky networks.
            tunnel_state["protocol"] = "http2"
        delay = tunnel_retry_delay(tunnel_state["restarts"])
        if not named_tunnel:
            url.set("Tunnel restarting; a new connection blob will appear")
        status.set(f"{detail} Restarting the tunnel in {delay} s ({tunnel_state['protocol']}).")

        def again():
            if running and (tunnel is None or tunnel.poll() is not None):
                start_tunnel()
        root.after(delay * 1000, again)

    def watch_tunnel():
        # A tunnel can stay running while Cloudflare no longer routes to it.
        import urllib.request
        while not closing:
            time.sleep(30)
            process, address = tunnel, tunnel_state["url"]
            if (not running or process is None or process.poll() is not None or not address
                    or time.monotonic() - tunnel_state["since"] < 45):
                continue
            try:
                probe = urllib.request.Request(address + "/health", headers={"User-Agent": "DK-Remote-health"})
                with urllib.request.urlopen(probe, timeout=10) as response:
                    healthy = response.status == 200
            except Exception:
                healthy = False
            tunnel_state["failures"] = 0 if healthy else tunnel_state["failures"] + 1
            if tunnel_state["failures"] >= 3:
                tunnel_state["failures"] = 0
                events.put(("tunnel_stale", process))

    threading.Thread(target=watch_tunnel, name="DK tunnel watchdog", daemon=True).start()

    def start():
        nonlocal worker, running, closing
        if running:
            return
        closing = False
        globals()["QUALITY_MODE"] = quality.get()
        globals()["AUDIO_ENABLED"] = audio.get()
        try:
            try:
                settings = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
                settings = settings if isinstance(settings, dict) else {}
            except (OSError, ValueError):
                settings = {}
            settings.update({"quality": quality.get(), "audio": audio.get(), "version": 2})
            if not IS_MAC:
                settings["display"] = display_choice.get()
            SETTINGS_FILE.write_text(json.dumps(settings), encoding="utf-8")
        except OSError as exc:
            print("[settings] Could not save UI choices:", exc)
        if not check_display():
            status.set("Selected display is unavailable. See the display status above.")
            return
        running = True
        keep_system_awake(True)
        preset.configure(state="disabled")
        audio_box.configure(state="disabled")
        if IS_MAC:
            screen_picker.configure(state="disabled")
        else:
            display_picker.configure(state="disabled")
        start_button.configure(text="Stop host")
        status.set("Starting signaling server…")
        url.set("Waiting for tunnel…")
        worker = threading.Thread(target=server_worker, name="DK WebRTC server", daemon=True)
        worker.start()

    def stop():
        nonlocal running, tunnel
        if tunnel and tunnel.poll() is None:
            tunnel.terminate()
        tunnel = None
        if server_loop and server_stop and server_loop.is_running():
            server_loop.call_soon_threadsafe(server_stop.set)
        running = False
        keep_system_awake(False)
        start_button.configure(state="disabled", text="Stopping…")
        status.set("Stopping…")
        url.set("Host stopped")

    def toggle():
        if running:
            stop()
        else:
            start()

    start_button = ttk.Button(root, text="Start host", command=toggle)
    start_button.pack(fill="x", pady=(0, 10))
    ttk.Button(root, text="Refresh display status", command=check_display).pack(fill="x")

    # [2026.12.03.3] Update: git pull, then the host starts again by itself (receivers
    # on a named tunnel reconnect on their own; a quick tunnel gets a new blob).
    update_state = {"busy": False, "waiting": 0}

    def update_worker():
        try:
            changed = pull_update()
            if changed and "requirements.txt" in changed:
                print("[update] requirements.txt changed: installing the Python packages…")
                flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
                pip = subprocess.run([sys.executable.replace("pythonw.exe", "python.exe"), "-m", "pip", "install", "-r",
                                      str(BASE / "requirements.txt")], cwd=BASE, capture_output=True, text=True,
                                     timeout=900, creationflags=flags)
                if pip.returncode != 0:
                    raise RuntimeError("pip install failed: " + (pip.stderr or pip.stdout).strip()[-300:])
            events.put(("update", ("done", changed)))
        except Exception as exc:
            events.put(("update", ("error", str(exc))))

    def update_now():
        if update_state["busy"]:
            return
        update_state["busy"] = True
        update_button.configure(state="disabled", text="Updating…")
        print("[update] Getting the newest version (git pull)…")
        threading.Thread(target=update_worker, name="DK update", daemon=True).start()

    def check_updates():
        def work():
            try:
                events.put(("update", ("waiting", updates_waiting())))
            except Exception as exc:
                print("[update] Couldn't check for updates:", exc)
        if not update_state["busy"] and not closing:
            threading.Thread(target=work, name="DK update check", daemon=True).start()
            root.after(30 * 60 * 1000, check_updates)

    def restart_host():
        try:
            command = restart_command()
            flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" and command[0].lower().endswith("python.exe") else 0
            subprocess.Popen(command, cwd=BASE, creationflags=flags, close_fds=True)
        except Exception as exc:
            status.set("Updated, but the host couldn't start again by itself: " + str(exc) + " Restart DK Remote.")
            update_button.configure(state="normal", text="Update")
            update_state["busy"] = False
            return
        close()

    update_button = ttk.Button(root, text="Update", command=update_now)
    update_button.pack(fill="x", pady=(10, 0))
    root.after(15000, check_updates)

    ttk.Label(log_side, text="Host log", font=("Segoe UI", 10, "bold")).pack(anchor="w")
    log_frame = ttk.Frame(log_side)
    log_frame.pack(fill="both", expand=True, pady=(4, 8))
    log_box = tk.Text(log_frame, wrap="word", font=("Menlo" if IS_MAC else "Consolas", 9), bg="#0d1017", fg="#d6dbe6",
                      insertbackground="#d6dbe6", relief="flat", padx=8, pady=6, state="disabled", width=60)
    log_scroll = ttk.Scrollbar(log_frame, command=log_box.yview)
    log_box.configure(yscrollcommand=log_scroll.set)
    log_scroll.pack(side="right", fill="y")
    log_box.pack(side="left", fill="both", expand=True)
    log_box.tag_configure("warn", foreground="#ff9b8f")
    log_box.tag_configure("good", foreground="#8fe3a8")
    log_box.tag_configure("dim", foreground="#7d8597")
    log_state = {"seen": 0}
    warn_words = re.compile(r"(?i)\b(error|failed|fails|could not|couldn't|cannot|warning|unavailable|not answering|down)\b")
    good_words = re.compile(r"(?i)(\bready\b|answered in|registered tunnel connection|connected\b)")

    def pump_log():
        lines, log_state["seen"] = HOST_LOG.since(log_state["seen"])
        if not lines:
            return
        at_end = log_box.yview()[1] > 0.98
        log_box.configure(state="normal")
        for line in lines[-500:]:
            tag = "warn" if warn_words.search(line) else "good" if good_words.search(line) else ("dim" if line.startswith(tuple("0123456789")) and "[ffmpeg]" in line else "")
            log_box.insert("end", line + "\n", tag or ())
        extra = int(log_box.index("end-1c").split(".")[0]) - HostLog.MAX_LINES
        if extra > 0:
            log_box.delete("1.0", f"{extra + 1}.0")
        log_box.configure(state="disabled")
        if at_end:
            log_box.see("end")

    log_buttons = ttk.Frame(log_side)
    log_buttons.pack(fill="x")
    ttk.Button(log_buttons, text="Copy log", command=lambda: copy(HOST_LOG.text())).pack(side="left", padx=(0, 8))

    def open_log_file():
        if HOST_LOG.path:
            try:
                if os.name == "nt":
                    os.startfile(str(HOST_LOG.path))
                else:
                    subprocess.Popen(["open", str(HOST_LOG.path)])
            except Exception as exc:
                print("[log] Couldn't open", HOST_LOG.path, exc)
    ttk.Button(log_buttons, text="Open log file", command=open_log_file).pack(side="left")

    def poll():
        nonlocal running
        while True:
            try:
                kind, value = events.get_nowait()
            except queue.Empty:
                break
            if kind == "ready":
                if running:
                    start_tunnel()
                elif server_loop and server_stop:
                    server_loop.call_soon_threadsafe(server_stop.set)
            elif kind == "url" and running and value[0] is tunnel:
                changed = tunnel_state["url"] is None
                tunnel_state["url"] = value[1].rstrip("/")
                url.set(connection_blob(value[1]))
                if changed:
                    status.set("Ready. Copy the connection blob to the receiving device." +
                               (" This address stays the same across restarts." if named_tunnel else "") +
                               (" If this PC's internet drops, new connections go through the Pi."
                                if named_tunnel and named_tunnel["relay"] else ""))
            elif kind == "tunnel_error" and running and value[0] is tunnel:
                restart_tunnel(value[1])
            elif kind == "tunnel_stale" and running and value is tunnel and tunnel.poll() is None:
                print("[tunnel] Tunnel stopped answering /health; restarting cloudflared.")
                tunnel.terminate()
            elif kind == "error" and running:
                status.set(value)
            elif kind == "away" and not IS_MAC:
                away_text.set("Away mode is ON: monitors stay off. Click to turn off" if value else
                              "Away mode is off. Click to keep the monitors off")
            elif kind == "update":
                what, detail = value
                if what == "waiting":
                    update_state["waiting"] = detail
                    if detail and not update_state["busy"]:
                        update_button.configure(text=f"Update available ({detail} new change{'s' if detail != 1 else ''}) — install")
                        print(f"[update] {detail} new change{'s' if detail != 1 else ''} on GitHub. Press Update to install.")
                elif what == "error":
                    update_state["busy"] = False
                    update_button.configure(state="normal", text="Update")
                    print("[update] Update failed:", detail)
                    status.set("Update failed: " + detail)
                elif not detail:
                    update_state["busy"] = False
                    update_button.configure(state="normal", text="Update")
                    print("[update] Already up to date.")
                    status.set("DK Remote is up to date.")
                else:
                    print("[update] Updated:", ", ".join(detail))
                    host_files = [f for f in detail if f.endswith((".py", ".html", "requirements.txt"))
                                  and f not in ("pi_internet.py",) and not f.startswith("tests/")]
                    if host_files:
                        status.set("Updated. The host starts again in a moment; receivers reconnect by themselves.")
                        print("[update] Starting the updated host…")
                        root.after(1500, restart_host)
                    else:
                        update_state["busy"] = False
                        update_button.configure(state="normal", text="Update")
                        status.set("Updated (" + ", ".join(detail)[:120] + "). The host didn't need to restart.")
            elif kind == "away_error" and not IS_MAC:
                away_text.set("Away mode: unavailable (" + value[:60] + ")")
                print("[display] Away mode:", value)
            elif kind == "stopped":
                running = False
                start_button.configure(state="normal", text="Start host")
                preset.configure(state="readonly")
                if IS_MAC:
                    screen_picker.configure(state="normal")
                    if mac_audio_ready:
                        audio_box.configure(state="normal")
                else:
                    display_picker.configure(state="readonly")
                    audio_box.configure(state="normal")
                if not closing and status.get() == "Stopping…":
                    status.set("Host stopped.")
        pump_log()
        if not closing:
            root.after(150, poll)

    def close():
        nonlocal closing
        closing = True
        stop()
        def finish():
            if worker and worker.is_alive():
                root.after(100, finish)
            else:
                app.destroy()
        root.after(100, finish)

    app.protocol("WM_DELETE_WINDOW", close)
    def refresh_display():
        if not closing:
            check_display()
            internet.set(internet_route_text())
            if not IS_MAC:
                internet_test_label()
            root.after(2500, refresh_display)
    refresh_display()
    poll()
    if not IS_MAC:
        root.after(100, start)
    app.mainloop()


def main():
    global FFMPEG_EXE
    HOST_LOG.install()  # [2026.12.03.3] (before anything is printed)
    set_tablet_posture(False)  # Left on if the host stopped mid-stream.

    if os.name != "nt" and not IS_MAC:
        raise RuntimeError("The host supports Windows and macOS. The receiver works in any compatible browser.")
    if os.name == "nt" and not is_admin() and os.environ.get("DK_ALLOW_STANDARD_INPUT") != "1":
        # Ask before there is an active stream. A remote-only UAC prompt would
        # otherwise strand the user when Task Manager takes the foreground.
        launched = False
        if "--wait-for-host" not in sys.argv:
            try:
                launched = request_admin_restart()
            except Exception as exc:
                print("[input] Administrator launch failed:", exc)
        if not launched:
            message = ("DK Remote needs administrator access to control Task Manager and elevated games.\n\n"
                       "Start the host again and approve the Windows prompt on this PC. "
                       "Streaming has not started.")
            print("[input]", message)
            if os.environ.get("DK_NO_GUI") != "1":
                from tkinter import messagebox
                messagebox.showerror("Administrator access required", message)
        return
    if "--wait-for-host" in sys.argv:
        # The elevated replacement waits for the old GUI to release its port.
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            with socket.socket() as probe:
                try:
                    probe.bind((HOST, PORT))
                    break
                except OSError:
                    time.sleep(0.1)
    try:
        exe = ffmpeg_path()
        check_ffmpeg(exe)
    except Exception as exc:
        if os.name == "nt" and os.environ.get("DK_NO_GUI") != "1":
            from tkinter import messagebox
            messagebox.showerror("DK Remote cannot start", str(exc))
            return
        raise
    FFMPEG_EXE = exe
    tune_host_runtime()
    print("\n============================================================")
    print(" DK REMOTE - WEBRTC + HARDWARE H.264")
    print(f" Build            : {BUILD_VERSION}")
    print("============================================================")
    print(f" Signaling server : http://{BIND_HOST}:{PORT}")
    print(f" Capture          : {'AVFoundation' if IS_MAC else 'DXGI Desktop Duplication'} / {FPS} FPS")
    if IS_INTEL_MAC:
        print(f" Intel Mac        : NV12 capture{', VideoToolbox speed priority' if VT_PRIO_SPEED else ''}"
              f"{'' if FPS_CHOSEN else f', {INTEL_MAC_BIG_FPS} FPS above {INTEL_MAC_60FPS_PIXELS} pixels (DK_FPS=60 to override)'}")
    elif MAC_CHIP == "rosetta":
        print(" Warning          : this Python is Intel (Rosetta) on an Apple silicon Mac. Rerun setup_mac.sh")
        print("                    with the Apple silicon Homebrew (/opt/homebrew) for the full speed.")
    print(f" Display          : {f'Mac screen {MAC_SCREEN_INDEX}' if IS_MAC else 'Windows primary display' if CAPTURE_DISPLAY == 'primary' else 'auto MttVDD virtual monitor' if CAPTURE_DISPLAY == 'virtual' else 'MTT on while streaming, physical monitors restored after (display manager)' if CAPTURE_DISPLAY == MANAGED_DISPLAY else f'manual DXGI adapter={DISPLAY_ADAPTER_INDEX} output={DISPLAY_OUTPUT_INDEX}'}")
    print(f" Target           : native host pixels @ {FPS} FPS; receiver fits mismatches")
    print(f" Frame path       : {'native pixels to VideoToolbox' if IS_MAC else 'D3D11 direct (no scaler)' if CAPTURE_MODE == 'direct' else 'CPU pixel-format conversion (no scaler)'}")
    if not IS_MAC and CAPTURE_DISPLAY in ("virtual", MANAGED_DISPLAY):
        print(" Virtual mode     : Windows resolution is chosen automatically when a controller connects.")
    if IS_MAC:
        print(" Mac display      : matching the receiver pixels is optional but sharper.")
    video = video_settings(QUALITY_MODE)
    print(f" Encoder options  : {', '.join(ENCODER_CANDIDATES)} / {EFFECTIVE_RATE_MODE} / "
          f"{video['bitrate']} target / {video['maxrate'] if EFFECTIVE_RATE_MODE == 'vbr' else video['bitrate']} ceiling / "
          f"{video['buffer']} VBV / {GOP}-frame GOP")
    print(f" Playout hint     : 0 ms direct / 0-{PLAYOUT_MAX_MS} ms over a TURN relay (browser best effort)")
    print(f" TURN relay       : {turn_summary()}")
    print(f" Video pipe       : {'complete frames / no parser lookahead' if LOW_DELAY_DEMUX else 'legacy H.264 parser'}")
    print(f" Input permission : {'Accessibility in macOS System Settings' if IS_MAC else 'administrator' if is_admin() else 'standard user; use Restart as administrator for Task Manager'}")
    print(" Connection blob : appears in the host window when the tunnel is ready")
    print("\n In another terminal:")
    print(f" cloudflared tunnel --url http://{HOST}:{PORT}")
    print(" Open remote_client_low_latency.html and paste the blob into its terminal.")
    if IS_MAC:
        print(f" Audio            : optional {MAC_AUDIO_DEVICE} input (BlackHole/Multi-Output Device)")
    else:
        try:
            import soundcard  # noqa: F401
            print(" Audio            : Windows default speaker (WASAPI loopback)")
        except Exception:
            print(" Audio            : install with python3 -m pip install soundcard numpy")
    print("============================================================\n")
    if (os.name == "nt" or IS_MAC) and os.environ.get("DK_NO_GUI") != "1":
        desktop_gui()
    else:
        web.run_app(make_app(), host=BIND_HOST, port=PORT, access_log=None, print=None)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # [2026.12.03.3] started without a console (pythonw): say what went wrong
        import traceback
        traceback.print_exc()
        if (os.name == "nt" or IS_MAC) and os.environ.get("DK_NO_GUI") != "1":
            try:
                from tkinter import messagebox
                messagebox.showerror("DK Remote stopped", f"{exc}\n\nThe full log: {HOST_LOG.path or 'host.log'}")
            except Exception:
                pass
        raise
