"""DK Remote display manager.

Switches Windows to the MTT virtual display while any streaming app holds a
lease, and restores the physical monitors when the last lease ends.

    Nobody streaming   physical monitors on, MTT virtual display disabled
    First lease        MTT on (at the requested mode), physical monitors off
    Last lease ends    physical monitors on, MTT disabled again

DK Remote takes a lease for its own process. Sunshine takes one through its
"Command preparations" (do: acquire sunshine, undo: release sunshine). A lease
ends when its holder releases it, when its process exits, or after a restart.

Safety: the streaming layout is never saved to Windows' display database, so a
restart always comes back with the normal layout. A startup task disables the
MTT device before anyone signs in, the manager restores the monitors when a
lease holder dies, and Ctrl+Alt+Shift+F12 restores them at any time.

Away mode (Ctrl+Alt+Shift+F11, or `display_manager.py away on|off`): the
physical monitors stay off and MTT stays on between streams, so they don't
flash on and off while you are away. Press it again when you are back.

Commands:
    display_manager.py serve                 run the manager (logon task)
    display_manager.py acquire NAME [--pid PID | --process EXE]
                       [--width W --height H --fps F] [--strict]
    display_manager.py release NAME
    display_manager.py status
    display_manager.py restore               physical monitors back on now
    display_manager.py away [on|off]         keep the virtual display between streams
    display_manager.py boot                  startup recovery (SYSTEM task)
    display_manager.py test [SECONDS]        switch to MTT, wait, switch back

Only the Python standard library is used, so any Python 3.8+ can run it.
"""

import argparse
import base64
import ctypes
import hashlib
import json
import os
import secrets
import socket
import socketserver
import subprocess
import sys
import threading
import time
from pathlib import Path

IS_WINDOWS = os.name == "nt"
PORT = int(os.environ.get("DK_DISPLAY_PORT", "8766"))
HOST = "127.0.0.1"
PROTOCOL = 1
TASK_NAME = "DK Remote Display Manager"  # (install_display_manager.ps1)


def _code_fingerprint():
    try:
        return hashlib.sha1(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest()[:12]
    except OSError:
        return ""


# Which version of this file is running. After a `git pull` the file on disk
# differs, and DK Remote asks the running manager to restart with it (the
# manager kept running the old code until a restart, so new hotkeys did nothing).
CODE = _code_fingerprint()
TICK_SECONDS = 2.0
SUSPEND_AFTER_HOTKEY = 300
MAX_REQUEST = 8192

if IS_WINDOWS:
    _default_dir = Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "DKRemote" / "display"
else:
    _default_dir = Path.home() / ".dk-remote-display"
STATE_DIR = Path(os.environ.get("DK_DISPLAY_STATE_DIR", str(_default_dir)))
DEFAULT_CONFIG = {
    # Disable the MTT device (not just its desktop path) when nobody streams.
    # Needs administrator rights; without them the display is only detached.
    "disable_device_when_idle": True,
    # Turn MTT off again if it becomes active while nobody streams.
    "enforce_idle": True,
    # Ctrl+Alt+Shift+F12 restores the physical monitors; Ctrl+Alt+Shift+F11
    # turns away mode on and off.
    "hotkey": True,
    # Extra lowercase text that identifies a virtual monitor (for other drivers).
    "virtual_match": [],
}
# Lowercase text in the monitor path, monitor name, or adapter path of the
# MTT (VirtualDrivers) virtual monitor. Its EDID manufacturer is "MTT".
VIRTUAL_MARKERS = ("mtt1337", "mttvdd", "vdd by mtt", "virtual display driver")
AWAY = "away"  # The lease that away mode holds. It never sets the mode.
DK_REMOTE = "dk-remote"  # (remote_host.py ManagedDisplay.NAME)


def log(*parts):
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + " ".join(str(part) for part in parts)
    print("[display]", line, flush=True)
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        path = STATE_DIR / "manager.log"
        if path.exists() and path.stat().st_size > 1_000_000:
            path.replace(path.with_suffix(".old.log"))
        with path.open("a", encoding="utf-8") as stream:
            stream.write(line + "\n")
    except OSError:
        pass


def load_config():
    config = dict(DEFAULT_CONFIG)
    try:
        saved = json.loads((STATE_DIR / "config.json").read_text(encoding="utf-8"))
        if isinstance(saved, dict):
            config.update({key: saved[key] for key in DEFAULT_CONFIG if key in saved})
    except (OSError, ValueError):
        pass
    return config


# --------------------------------------------------------------------------
# Leases and the switching rules. Platform independent, so it can be tested.
# --------------------------------------------------------------------------

class DisplayManager:
    """Tracks leases and decides when to switch displays.

    The backend does the Windows work: activate(mode) -> display name,
    restore(snapshot, disable_device), snapshot(), status(), set_mode(name, mode),
    layout_ok(streaming) -> bool, process_identity(pid) -> start time or None,
    process_ids(exe) -> [pid], boot_time().
    """

    def __init__(self, backend, state_path=None, clock=time.time, config=None):
        self.backend = backend
        self.state_path = Path(state_path) if state_path else STATE_DIR / "state.json"
        self.clock = clock
        self.config = config or load_config()
        self.lock = threading.RLock()
        self.leases = {}
        self.active = False
        self.display = None
        self.snapshot = None
        self.suspended_until = 0
        self.enforcement = []
        self.last_idle_check = 0
        self.load()

    # -- persistence --------------------------------------------------------
    def load(self):
        try:
            saved = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(saved, dict):
            return
        self.leases = {name: lease for name, lease in (saved.get("leases") or {}).items()
                       if isinstance(lease, dict)}
        self.active = bool(saved.get("active"))
        self.snapshot = saved.get("snapshot")
        self.display = saved.get("display")

    def save(self):
        data = {"version": PROTOCOL, "active": self.active, "display": self.display,
                "snapshot": self.snapshot, "leases": self.leases, "saved": self.clock()}
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.state_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(data, indent=1), encoding="utf-8")
            temporary.replace(self.state_path)
        except OSError as exc:
            log("Could not save state:", exc)

    # -- lease liveness -----------------------------------------------------
    def lease_alive(self, lease):
        boot = self.backend.boot_time()
        if boot and abs(float(lease.get("boot", boot)) - boot) > 120:
            return False  # Held before the last restart.
        watch = lease.get("watch")
        if watch:
            # The exact processes seen at acquire time. A restarted app (or a
            # Fast Startup "shutdown") has new start times, so its lease ends.
            return any(self.backend.process_identity(int(pid)) == identity for pid, identity in watch)
        return True

    def prune(self):
        removed = [name for name, lease in self.leases.items() if not self.lease_alive(lease)]
        for name in removed:
            log(f"Lease {name!r} ended: its process is gone.")
            del self.leases[name]
        return removed

    # -- requests -------------------------------------------------------------
    def acquire(self, name, pid=None, process=None, mode=None):
        with self.lock:
            if self.clock() < self.suspended_until:
                remaining = round(self.suspended_until - self.clock())
                raise RuntimeError(f"Display switching is paused for {remaining} s after the "
                                   "emergency restore hotkey.")
            self.prune()
            # Away mode only keeps the layout: the first real stream still
            # sets the size.
            first = not any(holder != name and holder != AWAY for holder in self.leases)
            lease = {"pid": pid, "process": process, "mode": mode,
                     "since": self.clock(), "boot": self.backend.boot_time()}
            pids = [int(pid)] if pid else self.backend.process_ids(process) if process else []
            watch = [[value, self.backend.process_identity(value)] for value in pids]
            watch = [pair for pair in watch if pair[1] is not None]
            if pid and not watch:
                raise RuntimeError(f"Process {pid} is not running.")
            if process and not watch:
                log(f"{process} is not running; {name!r} holds its lease until it releases it.")
            lease["watch"] = watch
            self.leases[name] = lease
            try:
                if not self.active:
                    self.snapshot = self.backend.snapshot()
                    self.save()  # Remember how to restore before changing anything.
                    self.display = self.backend.activate(mode)
                    self.active = True
                    self.enforcement = []
                    log(f"Streaming layout on for {name!r}: {self.display}.")
                elif first and mode:
                    self.backend.set_mode(self.display, mode)
                elif mode:
                    log(f"{name!r} joined; keeping the current mode for the other streams.")
            except Exception as exc:
                log(f"Could not switch to the virtual display for {name!r}: {exc}")
                del self.leases[name]
                if not self.leases:
                    # A half-finished switch may have changed the layout already.
                    self._restore("activation failed", force=True)
                self.save()
                raise
            self.save()
            return {"ok": True, "first": first, "display": self.display,
                    "holders": sorted(self.leases)}

    def set_away(self, on):
        """Away mode: keep the virtual-only layout between streams."""
        if on is None:
            on = AWAY not in self.leases
        if on:
            if AWAY not in self.leases:
                self.acquire(AWAY)
                log("Away mode on: the physical monitors stay off until it is turned off.")
        elif AWAY in self.leases:
            self.release(AWAY)
            log("Away mode off.")
        return {"ok": True, "away": AWAY in self.leases, "active": self.active}

    def add_modes(self, name, mode):
        """A receiver turned to a size MTT doesn't list yet: add it to MTT's
        settings and switch to it. MTT restarts if the file changed, so the
        stream reconnects once; after that the size is always there."""
        with self.lock:
            if name not in self.leases or not self.active:
                raise RuntimeError("Only an app that is streaming the virtual display can add sizes.")
            self.leases[name]["mode"] = mode
            self.display = self.backend.activate(mode)
            self.save()
            return {"ok": True, "display": self.display}

    def release(self, name):
        with self.lock:
            existed = self.leases.pop(name, None) is not None
            self.prune()
            if not self.leases and self.active:
                self._restore(f"{name!r} released the last lease")
            self.save()
            return {"ok": True, "released": existed, "holders": sorted(self.leases),
                    "active": self.active}

    def restore(self, reason="requested", suspend=0):
        with self.lock:
            self.leases.clear()
            if suspend:
                self.suspended_until = self.clock() + suspend
            self._restore(reason, force=True)
            self.save()
            return {"ok": True, "active": self.active}

    def status(self):
        with self.lock:
            self.prune()
            try:
                displays = self.backend.status()
            except Exception as exc:
                displays = {"error": str(exc)}
            return {"ok": True, "active": self.active, "display": self.display,
                    "holders": sorted(self.leases), "leases": self.leases,
                    "suspended": max(0, round(self.suspended_until - self.clock())),
                    "away": AWAY in self.leases,
                    "displays": displays, "protocol": PROTOCOL}

    def _restore(self, reason, force=False):
        if not self.active and not force:
            return
        log(f"Restoring physical monitors ({reason}).")
        try:
            self.backend.restore(self.snapshot,
                                 disable_device=self.config.get("disable_device_when_idle", True))
        except Exception as exc:
            log("Restore reported a problem:", exc)
        self.active = False
        self.display = None
        self.snapshot = None

    # -- background checks ---------------------------------------------------
    def tick(self):
        with self.lock:
            removed = self.prune()
            if removed and not self.leases and self.active:
                self._restore("the last streaming app stopped")
                self.save()
                return
            now = self.clock()
            if self.active and self.leases:
                # Windows re-applies its saved layout after some hot-plug events.
                if not self.backend.layout_ok(True):
                    self.enforcement = [t for t in self.enforcement if now - t < 120]
                    if len(self.enforcement) < 3:
                        self.enforcement.append(now)
                        log("Streaming layout changed outside the manager; switching back.")
                        try:
                            self.display = self.backend.activate(self._current_mode())
                        except Exception as exc:
                            log("Could not re-apply the streaming layout:", exc)
                    elif len(self.enforcement) == 3:
                        self.enforcement.append(now)
                        log("Layout keeps changing; leaving it alone until the next stream.")
            elif (not self.leases and self.config.get("enforce_idle", True)
                  and now - self.last_idle_check >= 15):
                self.last_idle_check = now
                if self.active or not self.backend.layout_ok(False):
                    self._restore("nobody is streaming", force=True)
                    self.save()

    def _current_mode(self):
        # [2026.12.08] DK Remote's size first (it always wins: a Sunshine lease can outlive
        # its Moonlight stream), then the oldest other stream's.
        order = sorted(self.leases.items(), key=lambda item: (item[0] != DK_REMOTE, item[1].get("since", 0)))
        for _name, lease in order:
            if lease.get("mode"):
                return lease["mode"]
        return None

    def recover(self):
        """Called when the manager starts: drop stale leases, fix the layout."""
        with self.lock:
            self.prune()
            if not self.leases:
                self._restore("manager start-up", force=True)
            self.save()


# --------------------------------------------------------------------------
# Windows display configuration (CCD API) and device control.
# --------------------------------------------------------------------------

UINT32 = ctypes.c_uint32
LONG = ctypes.c_int32


class LUID(ctypes.Structure):
    _fields_ = [("LowPart", UINT32), ("HighPart", LONG)]


class PathSourceInfo(ctypes.Structure):
    _fields_ = [("adapterId", LUID), ("id", UINT32), ("modeInfoIdx", UINT32),
                ("statusFlags", UINT32)]


class Rational(ctypes.Structure):
    _fields_ = [("Numerator", UINT32), ("Denominator", UINT32)]


class PathTargetInfo(ctypes.Structure):
    _fields_ = [("adapterId", LUID), ("id", UINT32), ("modeInfoIdx", UINT32),
                ("outputTechnology", UINT32), ("rotation", UINT32), ("scaling", UINT32),
                ("refreshRate", Rational), ("scanLineOrdering", UINT32),
                ("targetAvailable", ctypes.c_int32), ("statusFlags", UINT32)]


class PathInfo(ctypes.Structure):
    _fields_ = [("sourceInfo", PathSourceInfo), ("targetInfo", PathTargetInfo),
                ("flags", UINT32)]


class PointL(ctypes.Structure):
    _fields_ = [("x", LONG), ("y", LONG)]


class SourceMode(ctypes.Structure):
    _fields_ = [("width", UINT32), ("height", UINT32), ("pixelFormat", UINT32),
                ("position", PointL)]


class ModeUnion(ctypes.Union):
    _fields_ = [("sourceMode", SourceMode), ("raw", ctypes.c_uint64 * 6)]


class ModeInfo(ctypes.Structure):
    _fields_ = [("infoType", UINT32), ("id", UINT32), ("adapterId", LUID), ("info", ModeUnion)]


class DeviceInfoHeader(ctypes.Structure):
    _fields_ = [("type", UINT32), ("size", UINT32), ("adapterId", LUID), ("id", UINT32)]


class TargetDeviceName(ctypes.Structure):
    _fields_ = [("header", DeviceInfoHeader), ("flags", UINT32), ("outputTechnology", UINT32),
                ("edidManufactureId", ctypes.c_uint16), ("edidProductCodeId", ctypes.c_uint16),
                ("connectorInstance", UINT32), ("monitorFriendlyDeviceName", ctypes.c_wchar * 64),
                ("monitorDevicePath", ctypes.c_wchar * 128)]


class SourceDeviceName(ctypes.Structure):
    _fields_ = [("header", DeviceInfoHeader), ("viewGdiDeviceName", ctypes.c_wchar * 32)]


class AdapterName(ctypes.Structure):
    _fields_ = [("header", DeviceInfoHeader), ("adapterDevicePath", ctypes.c_wchar * 128)]


class DisplayMode(ctypes.Structure):
    """DEVMODEW."""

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


class FileTime(ctypes.Structure):
    _fields_ = [("low", UINT32), ("high", UINT32)]


class ProcessEntry(ctypes.Structure):
    _fields_ = [("dwSize", UINT32), ("cntUsage", UINT32), ("th32ProcessID", UINT32),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", UINT32),
                ("cntThreads", UINT32), ("th32ParentProcessID", UINT32),
                ("pcPriClassBase", LONG), ("dwFlags", UINT32), ("szExeFile", ctypes.c_wchar * 260)]


QDC_ALL_PATHS = 0x1
QDC_ONLY_ACTIVE_PATHS = 0x2
SDC_TOPOLOGY_EXTEND = 0x4
SDC_TOPOLOGY_SUPPLIED = 0x10
SDC_USE_DATABASE_CURRENT = 0xF
SDC_USE_SUPPLIED_DISPLAY_CONFIG = 0x20
SDC_APPLY = 0x80
SDC_SAVE_TO_DATABASE = 0x200
SDC_ALLOW_CHANGES = 0x400
SDC_ALLOW_PATH_ORDER_CHANGES = 0x2000
PATH_ACTIVE = 0x1
MODE_IDX_INVALID = 0xFFFFFFFF
MODE_SOURCE = 1
ERROR_INSUFFICIENT_BUFFER = 122
ERROR_INVALID_PARAMETER = 87


class DpiScaleGet(ctypes.Structure):
    _fields_ = [("header", DeviceInfoHeader), ("minScaleRel", LONG), ("curScaleRel", LONG),
                ("maxScaleRel", LONG)]


class DpiScaleSet(ctypes.Structure):
    _fields_ = [("header", DeviceInfoHeader), ("scaleRel", LONG)]


class AdvancedColorInfo(ctypes.Structure):
    _fields_ = [("header", DeviceInfoHeader), ("value", UINT32), ("colorEncoding", UINT32),
                ("bitsPerColorChannel", UINT32)]


ADVANCED_COLOR_GET = 9  # DISPLAYCONFIG_DEVICE_INFO_GET_ADVANCED_COLOR_INFO
ADVANCED_COLOR_ENABLED = 0x2


# Windows' scale steps; the display-config DPI calls count steps from the
# display's recommended scale (undocumented, but what Settings itself uses).
DPI_STEPS = (100, 125, 150, 175, 200, 225, 250, 300, 350, 400, 450, 500)
DPI_GET, DPI_SET = 0xFFFFFFFD, 0xFFFFFFFC  # -3, -4


def receiver_scale(screen):
    """Windows scale (percent) for a receiver, or None to leave it alone.

    Phones and tablets get a scale close to their own, so Windows text is about
    as big as text in the phone's apps: a 3x iPhone gets 250%. Laptops and
    Chromebooks get their own screen's scale (100% on a 1x screen), so Windows
    looks the size their own apps do. Windows remembers the virtual display's
    last scale, so leaving it alone would keep a phone's 250% on a Chromebook.
    The receiver can ask for a scale itself (Settings > Windows text size).
    """
    if not isinstance(screen, dict):
        return None
    wanted = screen.get("scale")
    if type(wanted) in (int, float) and 100 <= wanted <= 500:
        return min(DPI_STEPS, key=lambda step: abs(step - wanted))
    ratio = screen.get("dpr")
    if type(ratio) not in (int, float) or not 0.5 <= ratio <= 6:
        return None
    if screen.get("touch") is True and ratio >= 1.5:
        return min(DPI_STEPS, key=lambda step: abs(step - ratio * 80))
    return min(DPI_STEPS, key=lambda step: abs(step - max(100, ratio * 100)))


# MTT reads its resolutions from vdd_settings.xml when the device starts.
def vdd_settings_path():
    configured = os.environ.get("DK_VDD_SETTINGS")
    if configured:
        return Path(configured)
    if IS_WINDOWS:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\MikeTheTech\VirtualDisplayDriver") as key:
                folder = winreg.QueryValueEx(key, "VDDPATH")[0]
                if folder:
                    return Path(folder) / "vdd_settings.xml"
        except OSError:
            pass
    return Path(r"C:\VirtualDisplayDriver\vdd_settings.xml")


def add_vdd_resolutions(text, sizes, fps):
    """Return the settings text with any missing WxH resolutions added, or None."""
    import re
    existing = set()
    for block in re.findall(r"<resolution>(.*?)</resolution>", text, re.S):
        width = re.search(r"<width>\s*(\d+)\s*</width>", block)
        height = re.search(r"<height>\s*(\d+)\s*</height>", block)
        if width and height:
            existing.add((int(width.group(1)), int(height.group(1))))
    missing = [size for size in dict.fromkeys(sizes) if size not in existing]
    if not missing:
        return None
    end = re.search(r"([ \t]*)</resolutions>", text)
    if not end:
        raise ValueError("vdd_settings.xml has no <resolutions> list")
    indent = end.group(1)
    sample = re.search(r"\n([ \t]*)<resolution>", text)
    item = sample.group(1) if sample else indent + "    "
    inner = item + (item[len(indent):] or "    ")
    newline = "\r\n" if "\r\n" in text else "\n"
    added = "".join(
        f"{item}<resolution>{newline}{inner}<width>{w}</width>{newline}{inner}<height>{h}</height>"
        f"{newline}{inner}<refresh_rate>{fps}</refresh_rate>{newline}{item}</resolution>{newline}"
        for w, h in missing)
    return text[:end.start()] + added + text[end.start():]


def edid_manufacturer(value):
    # Three 5-bit letters, stored big-endian in the EDID.
    value = ((value & 0xFF) << 8) | (value >> 8)
    return "".join(chr(((value >> shift) & 31) + 64) for shift in (10, 5, 0))


class WindowsBackend:
    def __init__(self, config=None):
        self.config = config or load_config()
        self.user32 = ctypes.windll.user32
        self.kernel32 = ctypes.windll.kernel32
        self.user32.SetDisplayConfig.argtypes = [UINT32, ctypes.c_void_p, UINT32, ctypes.c_void_p, UINT32]
        self.user32.SetDisplayConfig.restype = LONG
        self.user32.QueryDisplayConfig.argtypes = [UINT32, ctypes.POINTER(UINT32), ctypes.c_void_p,
                                                   ctypes.POINTER(UINT32), ctypes.c_void_p, ctypes.c_void_p]
        self.user32.QueryDisplayConfig.restype = LONG
        self.user32.GetDisplayConfigBufferSizes.argtypes = [UINT32, ctypes.POINTER(UINT32), ctypes.POINTER(UINT32)]
        self.user32.GetDisplayConfigBufferSizes.restype = LONG
        self.user32.DisplayConfigGetDeviceInfo.argtypes = [ctypes.c_void_p]
        self.user32.DisplayConfigGetDeviceInfo.restype = LONG
        self.kernel32.OpenProcess.restype = ctypes.c_void_p
        self.kernel32.OpenProcess.argtypes = [UINT32, ctypes.c_int, UINT32]
        self.kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        self.kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(UINT32)]
        self.kernel32.GetProcessTimes.argtypes = [ctypes.c_void_p] + [ctypes.POINTER(FileTime)] * 4
        self.kernel32.GetTickCount64.restype = ctypes.c_uint64
        self.kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
        self.kernel32.CreateToolhelp32Snapshot.argtypes = [UINT32, UINT32]
        self.kernel32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ProcessEntry)]
        self.kernel32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ProcessEntry)]
        self.device_cache = (0, None)

    # -- process checks -----------------------------------------------------
    def boot_time(self):
        return round(time.time() - self.kernel32.GetTickCount64() / 1000)

    def process_identity(self, pid):
        handle = self.kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            code = UINT32()
            if not self.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:
                return None
            times = [FileTime() for _ in range(4)]
            if not self.kernel32.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
                return None
            return (times[0].high << 32) | times[0].low
        finally:
            self.kernel32.CloseHandle(handle)

    def process_ids(self, exe):
        snapshot = self.kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
        if not snapshot or snapshot == ctypes.c_void_p(-1).value:
            return []
        try:
            entry, found_ids = ProcessEntry(), []
            entry.dwSize = ctypes.sizeof(entry)
            found = self.kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
            while found:
                if entry.szExeFile.lower() == exe.lower():
                    found_ids.append(entry.th32ProcessID)
                found = self.kernel32.Process32NextW(snapshot, ctypes.byref(entry))
            return found_ids
        finally:
            self.kernel32.CloseHandle(snapshot)

    # -- CCD helpers ----------------------------------------------------------
    def query(self, flags):
        for _ in range(5):
            paths_count, modes_count = UINT32(), UINT32()
            code = self.user32.GetDisplayConfigBufferSizes(flags, ctypes.byref(paths_count),
                                                           ctypes.byref(modes_count))
            if code:
                raise OSError(f"GetDisplayConfigBufferSizes failed ({code})")
            if not paths_count.value:
                # No display at all (monitors unplugged, MTT off). Windows
                # answers ERROR_INVALID_PARAMETER for empty buffers.
                return [], []
            paths = (PathInfo * max(1, paths_count.value))()
            modes = (ModeInfo * max(1, modes_count.value))()
            code = self.user32.QueryDisplayConfig(flags, ctypes.byref(paths_count), paths,
                                                  ctypes.byref(modes_count), modes, None)
            if code == ERROR_INSUFFICIENT_BUFFER:
                continue
            if code == ERROR_INVALID_PARAMETER and flags & QDC_ONLY_ACTIVE_PATHS:
                # Seen with no active display; an empty layout is the answer.
                return [], []
            if code:
                raise OSError(f"QueryDisplayConfig failed ({code})")
            return ([PathInfo.from_buffer_copy(paths[i]) for i in range(paths_count.value)],
                    [ModeInfo.from_buffer_copy(modes[i]) for i in range(modes_count.value)])
        raise OSError("The display configuration kept changing while it was read")

    def apply(self, paths, modes, flags):
        path_array = (PathInfo * len(paths))(*paths) if paths else None
        mode_array = (ModeInfo * len(modes))(*modes) if modes else None
        return self.user32.SetDisplayConfig(len(paths), path_array, len(modes), mode_array, flags)

    def _device_info(self, info, kind, adapter, identifier):
        info.header.type = kind
        info.header.size = ctypes.sizeof(info)
        info.header.adapterId = adapter
        info.header.id = identifier
        return self.user32.DisplayConfigGetDeviceInfo(ctypes.byref(info)) == 0

    def describe(self, path):
        target = TargetDeviceName()
        has_target = self._device_info(target, 2, path.targetInfo.adapterId, path.targetInfo.id)
        source = SourceDeviceName()
        has_source = self._device_info(source, 1, path.sourceInfo.adapterId, path.sourceInfo.id)
        adapter = AdapterName()
        has_adapter = self._device_info(adapter, 4, path.targetInfo.adapterId, 0)
        monitor = target.monitorDevicePath if has_target else ""
        name = target.monitorFriendlyDeviceName if has_target else ""
        identity = " ".join((monitor, name, adapter.adapterDevicePath if has_adapter else "")).lower()
        markers = VIRTUAL_MARKERS + tuple(str(item).lower() for item in self.config.get("virtual_match", []))
        virtual = (any(marker in identity for marker in markers) or
                   (has_target and edid_manufacturer(target.edidManufactureId) == "MTT"))
        return {"name": name or "Unknown monitor", "gdi": source.viewGdiDeviceName if has_source else "",
                "monitor": monitor, "virtual": virtual,
                "active": bool(path.flags & PATH_ACTIVE),
                "available": bool(path.targetInfo.targetAvailable),
                "target": (path.targetInfo.adapterId.LowPart, path.targetInfo.adapterId.HighPart,
                           path.targetInfo.id)}

    def targets(self, flags=QDC_ALL_PATHS):
        paths, modes = self.query(flags)
        return [(path, self.describe(path)) for path in paths], modes

    def status(self):
        seen, result = set(), []
        for path, info in self.targets()[0]:
            if info["target"] in seen and not info["active"]:
                continue
            seen.add(info["target"])
            result.append({key: info[key] for key in ("name", "gdi", "virtual", "active", "available")})
        # PowerShell takes a second or two; refresh the device at most every 30 s.
        checked, device = self.device_cache
        if time.monotonic() - checked > 30:
            device = self.find_device()
        return {"monitors": [item for item in result if item["available"] or item["active"]],
                "device": device}

    def layout_ok(self, streaming):
        active = [info for _path, info in self.targets(QDC_ONLY_ACTIVE_PATHS)[0]]
        virtual = [info for info in active if info["virtual"]]
        physical = [info for info in active if not info["virtual"]]
        if streaming:
            return bool(virtual) and not physical
        if not physical and not any(not info["virtual"] and info["available"]
                                    for _path, info in self.targets()[0]):
            return not virtual  # No monitor plugged in: nothing to turn back on.
        return bool(physical) and not virtual

    def snapshot(self):
        paths, modes = self.query(QDC_ONLY_ACTIVE_PATHS)
        blob = b"".join(bytes(path) for path in paths) + b"".join(bytes(mode) for mode in modes)
        return {"paths": len(paths), "modes": len(modes),
                "data": base64.b64encode(blob).decode("ascii")}

    # -- device control -----------------------------------------------------
    def powershell(self, script, timeout=30):
        flags = 0x08000000  # CREATE_NO_WINDOW
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                                capture_output=True, text=True, timeout=timeout, creationflags=flags)
        return result.returncode, (result.stdout or "").strip(), (result.stderr or "").strip()

    def find_device(self):
        code, out, _err = self.powershell(
            "Get-PnpDevice -Class Display -PresentOnly -ErrorAction SilentlyContinue | Where-Object { "
            "($_.HardwareID -match 'MttVDD') -or ($_.FriendlyName -match 'Virtual Display Driver') } | "
            "Select-Object InstanceId,Status,FriendlyName | ConvertTo-Json -Compress")
        device = None
        if code == 0 and out:
            found = json.loads(out)
            found = found if isinstance(found, list) else [found]
            found.sort(key=lambda item: item.get("Status") == "Unknown")
            if found:
                device = {"id": found[0].get("InstanceId"), "status": found[0].get("Status"),
                          "name": found[0].get("FriendlyName")}
        self.device_cache = (time.monotonic(), device)
        return device

    def set_device(self, enabled):
        # The PowerShell lookup takes a second or two, which every connection
        # waited for. The device's ID doesn't change, so a recent answer is
        # reused; pnputil on a device already in that state is harmless.
        checked, device = self.device_cache
        cached = bool(device and device.get("id") and time.monotonic() - checked < 3600)
        if not cached:
            device = self.find_device()
        if not device or not device["id"]:
            raise RuntimeError("The MTT Virtual Display Driver device was not found in Device Manager.")
        if not cached and (device["status"] == "OK") == enabled:
            return False
        verb = "/enable-device" if enabled else "/disable-device"
        flags = 0x08000000
        result = subprocess.run(["pnputil.exe", verb, device["id"]], capture_output=True, text=True,
                                timeout=60, creationflags=flags)
        if result.returncode not in (0, 3010) and cached:
            return self._set_device_fresh(enabled)
        if result.returncode in (0, 3010):
            device = dict(device, status="OK" if enabled else "Error")
            self.device_cache = (self.device_cache[0] if cached else time.monotonic(), device)
        if result.returncode not in (0, 3010):
            command = "Enable-PnpDevice" if enabled else "Disable-PnpDevice"
            code, _out, err = self.powershell(
                f"{command} -InstanceId '{device['id']}' -Confirm:$false -ErrorAction Stop", timeout=60)
            if code != 0:
                raise RuntimeError(f"Could not {'enable' if enabled else 'disable'} the MTT device "
                                   f"(administrator rights are needed): {err or result.stdout}".strip())
        log(("Enabled" if enabled else "Disabled"), "the MTT virtual display device.")
        return True

    def _set_device_fresh(self, enabled):
        self.device_cache = (0, None)
        return self.set_device(enabled)

    # -- switching ------------------------------------------------------------
    def virtual_paths(self):
        found = [(path, info) for path, info in self.targets()[0]
                 if info["virtual"] and info["available"]]
        return found

    def ensure_modes(self, mode):
        """Add the receiver's size, both ways round, to MTT's settings file.

        Returns True if the file changed (MTT reads it when it starts).
        """
        try:
            width, height = int(mode.get("width", 0)), int(mode.get("height", 0))
            fps = int(mode.get("fps") or 60)
        except (TypeError, ValueError):
            return False
        if width < 320 or height < 200 or width % 2 or height % 2:
            return False
        path = vdd_settings_path()
        try:
            raw = path.read_bytes()
            text = raw.decode("utf-8-sig")
            sizes = [(width, height), (height, width)]
            for item in (mode.get("extra") or [])[:4]:
                try:
                    w, h = int(item[0]), int(item[1])
                except (TypeError, ValueError, IndexError):
                    continue
                if 320 <= w <= 8192 and 200 <= h <= 8192 and not w % 2 and not h % 2:
                    sizes += [(w, h), (h, w)]
            updated = add_vdd_resolutions(text, sizes, fps)
            if updated is None:
                return False
            path.write_bytes((b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b"") +
                             updated.encode("utf-8"))
        except (OSError, ValueError, UnicodeError) as exc:
            log(f"Could not add {width}x{height} to {path}: {exc}")
            return False
        log(f"Added {width}x{height} (both ways round) and the receiver's other sizes to {path}.")
        return True

    def set_scale(self, gdi_name, percent):
        """Set Windows' scale for one display. Returns the scale now in use, or None."""
        self.user32.DisplayConfigSetDeviceInfo.argtypes = [ctypes.c_void_p]
        self.user32.DisplayConfigSetDeviceInfo.restype = LONG
        for path, info in self.targets(QDC_ONLY_ACTIVE_PATHS)[0]:
            if info["gdi"].lower() != str(gdi_name).lower():
                continue
            source = path.sourceInfo
            current = DpiScaleGet()
            if not self._device_info(current, DPI_GET, source.adapterId, source.id):
                return None
            recommended = abs(current.minScaleRel)
            if recommended >= len(DPI_STEPS):
                return None
            highest = min(len(DPI_STEPS) - 1, recommended + current.maxScaleRel)
            target = max(0, min(highest, DPI_STEPS.index(min(DPI_STEPS, key=lambda s: abs(s - percent)))))
            now = max(0, min(highest, recommended + current.curScaleRel))
            if target == now:
                return DPI_STEPS[now]
            change = DpiScaleSet()
            change.header.type = DPI_SET
            change.header.size = ctypes.sizeof(change)
            change.header.adapterId = source.adapterId
            change.header.id = source.id
            change.scaleRel = target - recommended
            if self.user32.DisplayConfigSetDeviceInfo(ctypes.byref(change)) != 0:
                return None
            log(f"Windows scale on {gdi_name}: {DPI_STEPS[target]}%.")
            return DPI_STEPS[target]
        return None

    def hdr_enabled(self, gdi_name):
        """True if Windows HDR is on for this display, None if Windows doesn't say."""
        for path, info in self.targets(QDC_ONLY_ACTIVE_PATHS)[0]:
            if info["gdi"].lower() != str(gdi_name).lower():
                continue
            state = AdvancedColorInfo()
            if not self._device_info(state, ADVANCED_COLOR_GET, path.targetInfo.adapterId, path.targetInfo.id):
                return None
            return bool(state.value & ADVANCED_COLOR_ENABLED)
        return None

    def activate(self, mode):
        found = self.virtual_paths()
        if mode and self.ensure_modes(mode) and found:
            # MTT only reads new resolutions when it starts: restart it.
            try:
                self.set_device(False)
                found = []
            except RuntimeError as exc:
                log("New resolutions apply after MTT restarts:", exc)
        if not found:
            try:
                self.set_device(True)
            except RuntimeError as exc:
                raise RuntimeError(str(exc) + " Install the driver or turn it on in Virtual Display Control.")
            deadline = time.monotonic() + 15
            while not found and time.monotonic() < deadline:
                time.sleep(0.5)
                found = self.virtual_paths()
        if not found:
            raise RuntimeError("The MTT virtual monitor did not appear. Check Virtual Display Control.")
        path = PathInfo.from_buffer_copy(found[0][0])
        path.flags = PATH_ACTIVE
        path.sourceInfo.modeInfoIdx = MODE_IDX_INVALID
        path.targetInfo.modeInfoIdx = MODE_IDX_INVALID
        # Not saved to the display database: a restart returns to the normal layout.
        code = self.apply([path], [], SDC_APPLY | SDC_TOPOLOGY_SUPPLIED | SDC_ALLOW_PATH_ORDER_CHANGES)
        if code:
            code = self.apply([path], [], SDC_APPLY | SDC_USE_SUPPLIED_DISPLAY_CONFIG | SDC_ALLOW_CHANGES)
        if code:
            raise RuntimeError(f"Windows refused the virtual-only layout (SetDisplayConfig {code}).")
        name = None
        for _ in range(20):
            active = [info for _path, info in self.targets(QDC_ONLY_ACTIVE_PATHS)[0]]
            if any(info["virtual"] for info in active) and not any(not info["virtual"] for info in active):
                name = next(info["gdi"] for info in active if info["virtual"])
                break
            time.sleep(0.25)
        if not name:
            try:
                self.restore(None, disable_device=False)
            except RuntimeError as exc:
                log(exc)
            raise RuntimeError("Windows did not switch to the virtual display.")
        if mode:
            self.set_mode(name, mode)
        return name

    def set_mode(self, name, mode):
        width, height = int(mode.get("width", 0)), int(mode.get("height", 0))
        fps = int(mode.get("fps") or 60)
        if not name or width < 320 or height < 200:
            return False
        enum = self.user32.EnumDisplaySettingsW
        enum.argtypes = [ctypes.c_wchar_p, UINT32, ctypes.POINTER(DisplayMode)]
        change = self.user32.ChangeDisplaySettingsExW
        change.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(DisplayMode), ctypes.c_void_p, UINT32, ctypes.c_void_p]
        change.restype = LONG
        current = DisplayMode()
        current.dmSize = ctypes.sizeof(current)
        if not enum(name, 0xFFFFFFFF, ctypes.byref(current)):
            return False
        candidates, index = [], 0
        while True:
            candidate = DisplayMode()
            candidate.dmSize = ctypes.sizeof(candidate)
            if not enum(name, index, ctypes.byref(candidate)):
                break
            if (candidate.dmPelsWidth, candidate.dmPelsHeight) == (width, height) and candidate.dmBitsPerPel == 32:
                candidates.append(candidate)
            index += 1
        if not candidates:
            log(f"MTT has no {width}x{height} mode; add it in Virtual Display Control. Keeping "
                f"{current.dmPelsWidth}x{current.dmPelsHeight}.")
            return False
        candidates.sort(key=lambda item: (item.dmDisplayFrequency < fps, abs(item.dmDisplayFrequency - fps)))
        for candidate in candidates:
            target = DisplayMode.from_buffer_copy(current)
            target.dmPelsWidth, target.dmPelsHeight = candidate.dmPelsWidth, candidate.dmPelsHeight
            target.dmDisplayFrequency = candidate.dmDisplayFrequency
            target.dmBitsPerPel = 32
            target.dmFields |= 0x00040000 | 0x00080000 | 0x00100000 | 0x00400000
            if change(name, ctypes.byref(target), None, 0x2, None) == 0 and \
                    change(name, ctypes.byref(target), None, 0, None) == 0:  # CDS_TEST, then dynamic
                log(f"MTT mode {width}x{height} @ {candidate.dmDisplayFrequency} Hz.")
                return True
        return False

    def _physical_only(self, paths, modes):
        kept, remap, new_modes = [], {}, []
        for path in paths:
            if self.describe(path)["virtual"]:
                continue
            path = PathInfo.from_buffer_copy(path)
            for info in (path.sourceInfo, path.targetInfo):
                if info.modeInfoIdx != MODE_IDX_INVALID and info.modeInfoIdx < len(modes):
                    if info.modeInfoIdx not in remap:
                        remap[info.modeInfoIdx] = len(new_modes)
                        new_modes.append(ModeInfo.from_buffer_copy(modes[info.modeInfoIdx]))
                    info.modeInfoIdx = remap[info.modeInfoIdx]
            kept.append(path)
        return kept, new_modes

    def _restore_layout(self, snapshot):
        attempts = []
        if snapshot and snapshot.get("data"):
            blob = base64.b64decode(snapshot["data"])
            size = ctypes.sizeof(PathInfo)
            paths = [PathInfo.from_buffer_copy(blob, i * size) for i in range(snapshot["paths"])]
            offset = snapshot["paths"] * size
            modes = [ModeInfo.from_buffer_copy(blob, offset + i * ctypes.sizeof(ModeInfo))
                     for i in range(snapshot["modes"])]
            paths, modes = self._physical_only(paths, modes)
            if paths:
                attempts.append(("previous layout", lambda: self.apply(
                    paths, modes, SDC_APPLY | SDC_USE_SUPPLIED_DISPLAY_CONFIG |
                    SDC_ALLOW_CHANGES | SDC_SAVE_TO_DATABASE)))
        attempts.append(("saved layout", lambda: self.apply([], [], SDC_APPLY | SDC_USE_DATABASE_CURRENT)))
        attempts.append(("all physical monitors", self._apply_all_physical))
        attempts.append(("extend", lambda: self.apply([], [], SDC_APPLY | SDC_TOPOLOGY_EXTEND)))
        for label, attempt in attempts:
            try:
                code = attempt()
            except Exception as exc:
                code = str(exc)
            time.sleep(0.4)
            if self._physical_on():
                log(f"Physical monitors restored ({label}).")
                return True
            log(f"Restore attempt '{label}' did not light the physical monitors ({code}).")
        return False

    def _apply_all_physical(self):
        chosen, used_sources, used_targets = [], set(), set()
        for path, info in self.targets()[0]:
            source = (path.sourceInfo.adapterId.LowPart, path.sourceInfo.adapterId.HighPart, path.sourceInfo.id)
            if info["virtual"] or not info["available"] or info["target"] in used_targets or source in used_sources:
                continue
            path = PathInfo.from_buffer_copy(path)
            path.flags = PATH_ACTIVE
            path.sourceInfo.modeInfoIdx = MODE_IDX_INVALID
            path.targetInfo.modeInfoIdx = MODE_IDX_INVALID
            chosen.append(path)
            used_sources.add(source)
            used_targets.add(info["target"])
        if not chosen:
            return "no physical monitors are connected"
        flags = SDC_APPLY | SDC_TOPOLOGY_SUPPLIED | SDC_ALLOW_PATH_ORDER_CHANGES
        # 0 is success. Try saving the layout; if Windows refuses, apply it unsaved.
        return self.apply(chosen, [], flags | SDC_SAVE_TO_DATABASE) and self.apply(chosen, [], flags)

    def _physical_on(self):
        try:
            active = [info for _path, info in self.targets(QDC_ONLY_ACTIVE_PATHS)[0]]
        except OSError:
            return False
        return any(not info["virtual"] for info in active) and not any(info["virtual"] for info in active)

    def restore(self, snapshot, disable_device=True):
        restored = self._restore_layout(snapshot)
        if disable_device:
            try:
                self.set_device(False)
            except Exception as exc:
                log("MTT stays enabled but detached from the desktop:", exc)
            time.sleep(0.5)
            if not self._physical_on():
                restored = self._restore_layout(None)
        if not restored:
            raise RuntimeError("Physical monitors could not be confirmed. Press Win+P and choose Extend.")


# --------------------------------------------------------------------------
# Local service: newline-delimited JSON on 127.0.0.1, with a shared token.
# --------------------------------------------------------------------------

def token_path():
    return STATE_DIR / "token"


def read_token(create=False):
    path = token_path()
    try:
        value = path.read_text(encoding="utf-8").strip()
        if value:
            return value
    except OSError:
        if not create:
            raise
    value = secrets.token_urlsafe(24)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding="utf-8")
    return value


def handle_request(manager, request, token):
    if not isinstance(request, dict) or not secrets.compare_digest(str(request.get("token", "")), token):
        return {"ok": False, "error": "Invalid display manager token."}
    command = request.get("cmd")
    name = request.get("name")
    if command in ("acquire", "release", "modes") and (not isinstance(name, str) or not 1 <= len(name) <= 40):
        return {"ok": False, "error": "A lease name of 1 to 40 characters is required."}
    try:
        if command == "acquire":
            mode = request.get("mode") if isinstance(request.get("mode"), dict) else None
            pid = request.get("pid") if isinstance(request.get("pid"), int) else None
            process = request.get("process") if isinstance(request.get("process"), str) else None
            return manager.acquire(name, pid=pid, process=process, mode=mode)
        if command == "release":
            return manager.release(name)
        if command == "modes":
            mode = request.get("mode")
            if not isinstance(mode, dict):
                return {"ok": False, "error": "A mode is required."}
            return manager.add_modes(name, mode)
        if command == "status":
            return manager.status()
        if command == "restore":
            return manager.restore("requested from the command line")
        if command == "away":
            on = request.get("on")
            return manager.set_away(on if isinstance(on, bool) else None)
        if command == "tablet":
            if not isinstance(request.get("on"), bool):
                return {"ok": False, "error": "on must be true or false."}
            return {"ok": True, "changed": set_tablet_posture(request["on"])}
        if command == "ping":
            # No lock: answers at once even while a display switch is running.
            try:
                holders = sorted(list(manager.leases))
            except RuntimeError:
                holders = []
            return {"ok": True, "protocol": PROTOCOL, "code": CODE, "active": manager.active,
                    "holders": holders}
        if command == "upgrade":
            # Restart with the display_manager.py on disk if it changed.
            if _code_fingerprint() in ("", CODE):
                return {"ok": True, "restarting": False, "code": CODE}
            threading.Thread(target=_restart_self, args=(manager,), daemon=True).start()
            return {"ok": True, "restarting": True, "code": CODE}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": False, "error": f"Unknown command {command!r}."}


class RequestHandler(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(10)
        try:
            line = self.rfile.readline(MAX_REQUEST)
            request = json.loads(line.decode("utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            request = None
        reply = handle_request(self.server.manager, request, self.server.token)
        try:
            self.wfile.write((json.dumps(reply) + "\n").encode("utf-8"))
        except OSError:
            pass


class Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = False


_server = None


def _restart_self(manager):
    """Hand over to a fresh copy of the updated file, with the same rights."""
    time.sleep(0.3)  # (the reply goes out first)
    log("display_manager.py changed: restarting with the new version.")
    with manager.lock:
        manager.save()  # leases (and away mode) carry over
        if _server is not None:
            _server.server_close()  # frees the port for the new copy
        executable = Path(sys.executable)
        windowless = executable.with_name("pythonw.exe")
        command = [str(windowless if windowless.exists() else executable), str(Path(__file__).resolve()), "serve"]
        flags = (0x00000008 | 0x00000200 | 0x08000000) if IS_WINDOWS else 0
        subprocess.Popen(command, cwd=str(Path(__file__).resolve().parent), creationflags=flags,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         close_fds=True, start_new_session=not IS_WINDOWS)
        os._exit(0)


def _beep(on):
    """Away mode feedback while the screens are dark: falling tones = on, rising = off."""
    try:
        import winsound
        for frequency in ((880, 587) if on else (587, 880)):
            winsound.Beep(frequency, 140)
    except Exception:
        pass


def watch_hotkey(manager):
    """Ctrl+Alt+Shift+F12 restores the physical monitors and pauses switching.
    Ctrl+Alt+Shift+F11 turns away mode on or off."""
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    keys = 0x0001 | 0x0002 | 0x0004 | 0x4000  # Alt, Ctrl, Shift, no repeat
    if user32.RegisterHotKey(None, 1, keys, 0x7B):
        log("Emergency restore hotkey: Ctrl+Alt+Shift+F12.")
    else:
        log("Emergency hotkey Ctrl+Alt+Shift+F12 is in use by another app.")
    if user32.RegisterHotKey(None, 2, keys, 0x7A):
        log("Away mode hotkey: Ctrl+Alt+Shift+F11.")
    else:
        log("Away mode hotkey Ctrl+Alt+Shift+F11 is in use by another app.")

    def toggle_away():
        log("Away mode hotkey pressed.")
        try:
            reply = manager.set_away(None)
            _beep(reply.get("away"))
        except Exception as exc:
            log("Could not change away mode:", exc)
            _beep(False)
            _beep(False)

    message = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
        if message.message == 0x0312 and message.wParam == 1:  # WM_HOTKEY
            log("Emergency hotkey pressed.")
            threading.Thread(target=manager.restore, args=("emergency hotkey", SUSPEND_AFTER_HOTKEY),
                             daemon=True).start()
        elif message.message == 0x0312 and message.wParam == 2:
            threading.Thread(target=toggle_away, daemon=True).start()


# [2026.12.15.1] The Pi's backup tunnel connector reaches DK Remote on port 8765, and a
# firewall rule ("DK Remote (Pi relay)", made by setup_pi_relay.ps1) lets only the Pi in.
# When the Pi moves (DK Remote learns its new address from the party server and writes it
# to remote_turn.json), the rule must follow, or remote.* answers "Bad gateway" while this
# PC's internet is down. Changing a firewall rule needs an administrator: this manager is
# one (the sign-in task runs it with the highest privileges), so it keeps the rule in step.
PI_RULE = "DK Remote (Pi relay)"
FIREWALL_EVERY = 300


def pi_address(path=None):
    """The Pi's home address, from remote_turn.json's piTurn ("" if none)."""
    path = Path(path) if path else Path(__file__).resolve().parent / "remote_turn.json"
    try:
        url = json.loads(path.read_text(encoding="utf-8-sig"))["piTurn"]["urls"][0]
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return ""
    parts = url.split(":")
    host = parts[1] if len(parts) > 2 else ""
    octets = host.split(".")
    return host if len(octets) == 4 and all(o.isdigit() and int(o) < 256 for o in octets) else ""


def firewall_script(host):
    return ("$r = Get-NetFirewallRule -DisplayName '" + PI_RULE + "' -ErrorAction SilentlyContinue; "
            "if ($r) { $a = @(($r | Get-NetFirewallAddressFilter).RemoteAddress); "
            "if (-not ($a.Count -eq 1 -and $a[0] -eq '" + host + "')) { "
            "$r | Set-NetFirewallRule -RemoteAddress '" + host + "'; 'changed ' + ($a -join ',') } }")


def sync_pi_firewall(run=None, path=None):
    """Point the rule at the Pi's address in remote_turn.json (only if the rule exists)."""
    host = pi_address(path)
    if not host or os.name != "nt" and run is None:
        return False
    command = ["powershell", "-NoProfile", "-NonInteractive", "-Command", firewall_script(host)]
    try:
        if run:
            out = run(command)
        else:
            out = subprocess.run(command, capture_output=True, text=True, timeout=60,
                                 creationflags=0x08000000).stdout  # (CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as exc:
        log("Couldn't check the Pi's firewall rule:", exc)
        return False
    if "changed" in (out or ""):
        log(f"Firewall: '{PI_RULE}' now lets in the Pi at {host} (was {out.strip()[8:] or 'none'}).")
        return True
    return False


def serve():
    config = load_config()
    manager = DisplayManager(WindowsBackend(config), config=config)
    token = read_token(create=True)
    global _server
    for attempt in range(20):  # (an older copy handing over may still hold the port briefly)
        try:
            server = Server((HOST, PORT), RequestHandler)
            break
        except OSError as exc:
            if attempt == 19:
                log(f"Port {PORT} is busy; another display manager is probably running ({exc}).")
                return 1
            time.sleep(0.5)
    server.manager, server.token = manager, token
    _server = server
    log(f"Display manager listening on {HOST}:{PORT} (pid {os.getpid()}, version {CODE}).")
    manager.recover()

    def ticker():
        last_firewall = 0.0
        while True:
            time.sleep(TICK_SECONDS)
            try:
                manager.tick()
            except Exception as exc:
                log("Background check failed:", exc)
            if time.monotonic() - last_firewall >= FIREWALL_EVERY:
                last_firewall = time.monotonic()
                try:
                    sync_pi_firewall()
                except Exception as exc:
                    log("Firewall check failed:", exc)

    threading.Thread(target=ticker, name="display ticker", daemon=True).start()
    if config.get("hotkey", True):
        threading.Thread(target=watch_hotkey, args=(manager,), name="display hotkey", daemon=True).start()
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0


# --------------------------------------------------------------------------
# Client side, used by DK Remote and the command line.
# --------------------------------------------------------------------------

_last_spawn = 0


def _send(request, timeout):
    request = dict(request, token=read_token())
    with socket.create_connection((HOST, PORT), timeout=timeout) as connection:
        connection.settimeout(timeout)
        connection.sendall((json.dumps(request) + "\n").encode("utf-8"))
        data = b""
        while not data.endswith(b"\n"):
            chunk = connection.recv(65536)
            if not chunk:
                break
            data += chunk
    return json.loads(data.decode("utf-8"))


def start_manager():
    """Start the manager in the background with this process's rights."""
    global _last_spawn
    if time.monotonic() - _last_spawn < 20:
        return False
    _last_spawn = time.monotonic()
    executable = Path(sys.executable)
    windowless = executable.with_name("pythonw.exe")
    command = [str(windowless if windowless.exists() else executable), str(Path(__file__).resolve()), "serve"]
    flags = (0x00000008 | 0x00000200 | 0x08000000) if IS_WINDOWS else 0  # detached, new group, no window
    subprocess.Popen(command, cwd=str(Path(__file__).resolve().parent), creationflags=flags,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     close_fds=True, start_new_session=not IS_WINDOWS)
    log("Started the display manager in the background.")
    return True


def _listener_pid():
    """The process listening on the manager's port (Windows), from netstat."""
    try:
        output = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True,
                                timeout=10, creationflags=0x08000000).stdout
    except Exception:
        return None
    for line in output.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[1] == f"{HOST}:{PORT}" and parts[3].upper() == "LISTENING":
            try:
                return int(parts[4])
            except ValueError:
                return None
    return None


def ensure_current(wait=12):
    """Make sure the running manager is this version of display_manager.py.

    Returns "current", "restarted", "busy" (streaming: it updates after the
    streams end), "not running" or "failed"."""
    try:
        info = _send({"cmd": "ping"}, 3)
    except (OSError, ValueError):
        return "not running"
    if info.get("code") == CODE:
        return "current"
    if any(holder != AWAY for holder in info.get("holders") or []):
        return "busy"
    try:
        reply = _send({"cmd": "upgrade"}, 5)
    except (OSError, ValueError):
        reply = {}
    if not reply.get("ok"):
        # Too old to restart itself (from before this update): stop it, then
        # start it again through its task (administrator rights, no prompt).
        if not IS_WINDOWS:
            return "failed"
        pid = _listener_pid()
        if not pid or pid == os.getpid():
            return "failed"
        log(f"Stopping the old display manager (pid {pid}) to start the updated one.")
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=15,
                       creationflags=0x08000000)
        time.sleep(1)
        started = subprocess.run(["schtasks", "/Run", "/TN", TASK_NAME], capture_output=True,
                                 timeout=15, creationflags=0x08000000).returncode == 0
        if not started:
            global _last_spawn
            _last_spawn = 0
            start_manager()
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        time.sleep(0.5)
        try:
            if _send({"cmd": "ping"}, 2).get("code") == CODE:
                log("The display manager is now running the updated version.")
                return "restarted"
        except (OSError, ValueError):
            pass
    return "failed"


def request(command, timeout=45, start=True, **fields):
    payload = dict(fields, cmd=command)
    try:
        reply = _send(payload, timeout)
    except (OSError, ValueError):
        if not start or not IS_WINDOWS:
            raise RuntimeError("The DK Remote display manager is not running.")
        start_manager()
        deadline = time.monotonic() + 10
        while True:
            time.sleep(0.4)
            try:
                reply = _send(payload, timeout)
                break
            except (OSError, ValueError):
                if time.monotonic() > deadline:
                    raise RuntimeError("The DK Remote display manager did not start. Run "
                                       "install_display_manager.ps1 as administrator.")
    if not reply.get("ok"):
        raise RuntimeError(reply.get("error") or "Display manager request failed.")
    return reply


def acquire(name, pid=None, process=None, width=None, height=None, fps=None, modes=None):
    mode = {"width": width, "height": height, "fps": fps} if width and height else None
    if mode and modes:
        mode["extra"] = modes  # Other sizes the receiver may turn to.
    return request("acquire", name=name, pid=pid, process=process, mode=mode)


def release(name):
    return request("release", name=name, timeout=30, start=False)


def add_modes(name, width, height, fps=None, modes=None):
    """Add a size (and the receiver's other likely sizes) to MTT while streaming."""
    mode = {"width": width, "height": height, "fps": fps, "extra": modes or []}
    return request("modes", name=name, mode=mode, timeout=60, start=False)


def away(on=None):
    """Away mode on (True), off (False) or switched (None)."""
    return request("away", on=on, timeout=60)


TABLET_KEY = r"SYSTEM\CurrentControlSet\Control\PriorityControl"


def set_tablet_posture(on, restore_file=None):
    """Windows' tablet posture, as when a 2-in-1's keyboard folds away (bigger,
    touch-friendly taskbar and spacing). Phones get it while they stream.

    Windows reads it from ConvertibleSlateMode (0 = tablet) in HKLM, so this
    needs administrator rights: the manager does it for DK Remote. The old
    value is kept in a file so a crash still restores it later. Returns True
    if anything changed."""
    if not IS_WINDOWS:
        return False
    import winreg
    restore_file = Path(restore_file) if restore_file else STATE_DIR / "tablet_restore.json"
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, TABLET_KEY, 0,
                        winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as key:
        if on:
            if not restore_file.exists():
                try:
                    old = winreg.QueryValueEx(key, "ConvertibleSlateMode")[0]
                except FileNotFoundError:
                    old = None
                restore_file.parent.mkdir(parents=True, exist_ok=True)
                restore_file.write_text(json.dumps({"old": old}), encoding="utf-8")
            winreg.SetValueEx(key, "ConvertibleSlateMode", 0, winreg.REG_DWORD, 0)
        else:
            if not restore_file.exists():
                return False
            old = json.loads(restore_file.read_text(encoding="utf-8")).get("old")
            if old is None:
                try:
                    winreg.DeleteValue(key, "ConvertibleSlateMode")
                except FileNotFoundError:
                    pass
            else:
                winreg.SetValueEx(key, "ConvertibleSlateMode", 0, winreg.REG_DWORD, int(old))
            restore_file.unlink()
    result = ctypes.c_size_t()
    ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "ConvertibleSlateModeChanged",
                                             0x0002, 1000, ctypes.byref(result))
    log("Windows tablet posture", "on for a touch receiver" if on else "off")
    return True


def tablet(on):
    """Ask the (administrator) manager to change the tablet posture."""
    return request("tablet", on=bool(on), timeout=10, start=False).get("changed", False)


def set_scale(gdi_name, percent):
    """Windows scale for one display (needs the signed-in user's session)."""
    if not IS_WINDOWS:
        return None
    return WindowsBackend().set_scale(gdi_name, percent)


def hdr_enabled(gdi_name):
    """Whether Windows HDR is on for one display (None when unknown)."""
    if not IS_WINDOWS:
        return None
    return WindowsBackend().hdr_enabled(gdi_name)


def status(start=False):
    return request("status", timeout=5, start=start)


def boot_recover():
    """Startup task (SYSTEM, before sign-in): disable MTT and forget old leases."""
    config = load_config()
    state = STATE_DIR / "state.json"
    try:
        data = json.loads(state.read_text(encoding="utf-8"))
        data.update({"active": False, "leases": {}, "snapshot": None, "display": None})
        state.write_text(json.dumps(data, indent=1), encoding="utf-8")
    except (OSError, ValueError):
        pass
    if config.get("disable_device_when_idle", True):
        try:
            WindowsBackend(config).set_device(False)
        except Exception as exc:
            log("Startup recovery could not disable the MTT device:", exc)
    log("Startup recovery finished.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="DK Remote display manager")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve")
    commands.add_parser("status")
    commands.add_parser("restore")
    commands.add_parser("boot")
    away_cmd = commands.add_parser("away")
    away_cmd.add_argument("state", nargs="?", choices=("on", "off"))
    test = commands.add_parser("test")
    test.add_argument("seconds", nargs="?", type=float, default=10)
    take = commands.add_parser("acquire")
    take.add_argument("name")
    take.add_argument("--pid", type=int)
    take.add_argument("--process")
    take.add_argument("--width", type=int)
    take.add_argument("--height", type=int)
    take.add_argument("--fps", type=int)
    take.add_argument("--strict", action="store_true",
                      help="exit with an error if the switch fails (Sunshine then cancels the stream)")
    give = commands.add_parser("release")
    give.add_argument("name")
    args = parser.parse_args(argv)
    if not IS_WINDOWS and args.command not in ("status",):
        print("The display manager controls Windows displays only.", file=sys.stderr)
        return 2
    if args.command == "serve":
        return serve()
    if args.command == "boot":
        return boot_recover()
    if IS_WINDOWS and args.command in ("status", "away", "test", "acquire", "restore"):
        # (after a git pull: switch the running manager to the new file first)
        if ensure_current() == "restarted":
            print("Restarted the display manager with the updated display_manager.py.")
    try:
        if args.command == "acquire":
            width = args.width or int(os.environ.get("SUNSHINE_CLIENT_WIDTH", "0") or 0) or None
            height = args.height or int(os.environ.get("SUNSHINE_CLIENT_HEIGHT", "0") or 0) or None
            fps = args.fps or int(os.environ.get("SUNSHINE_CLIENT_FPS", "0") or 0) or None
            process = args.process or (None if args.pid else
                                       "sunshine.exe" if args.name.lower() == "sunshine" else None)
            try:
                reply = acquire(args.name, pid=args.pid, process=process, width=width, height=height, fps=fps)
            except RuntimeError as exc:
                log(f"acquire {args.name}: {exc}")
                print(exc, file=sys.stderr)
                return 1 if args.strict else 0  # Without --strict the stream continues on the monitor.
        elif args.command == "release":
            reply = release(args.name)
        elif args.command == "restore":
            reply = request("restore", start=True)
        elif args.command == "away":
            reply = away(None if args.state is None else args.state == "on")
            print("Away mode is " + ("on: the monitors stay off between streams." if reply["away"]
                                     else "off."))
        elif args.command == "test":
            reply = acquire("test", pid=os.getpid())
            print(f"Virtual display on ({reply['display']}). Switching back in {args.seconds:g} s...")
            try:
                time.sleep(args.seconds)
            finally:
                reply = release("test")
        else:
            reply = status(start=True)
    except RuntimeError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(json.dumps(reply, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
