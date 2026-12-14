"""DK Remote: internet backup through the Raspberry Pi (Windows).

When this PC can't open new internet connections (while old ones carry on: a
router that stops taking new connections from this PC, or DNS that stops
answering), Windows is pointed at the proxy on the Pi (setup_pi_internet.sh).
New connections are then made by the Pi and handed to this PC: gmail.com in the
browser, Windows Update, and other apps that follow Windows' proxy setting.
Connections that are already open aren't touched, so nothing that still works
is cut off. When the PC's own connection has worked for 30 seconds again, the
old setting comes back.

Not covered: apps that ignore Windows' proxy setting (many games, and UDP such
as video calls). DK Remote itself uses the Pi's tunnel connector and video relay.

    pythonw pi_internet.py watch     run (the "DK Remote Internet Backup" task, at sign-in)
    python  pi_internet.py status    what it sees now (and why the Pi isn't answering)
    python  pi_internet.py off       put Windows' proxy setting back now

The host window's buttons (2026.12.14): "Turn the Pi backup on/off" starts the
watcher / stops it (off stays off at the next sign-in, until turned on again), and
"Force through the Pi now" sends new connections through the Pi even while this
PC's own internet works, until it is pressed again.

The setup (setup_pi_relay.ps1) writes pi_internet.json next to this file:
{"proxy": "192.168.1.30:3128"}
"""
import json
import os
import socket
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(HERE, "pi_internet.json")
STATE_DIR = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "DKRemote")
STATE_FILE = os.path.join(STATE_DIR, "internet.json")  # (DK Remote's host reads it too)
SAVED_FILE = os.path.join(STATE_DIR, "proxy-before.json")
LOG_FILE = os.path.join(STATE_DIR, "internet.log")
# [2026.12.14] the host window's "Force through the Pi now" button: {"on": true}, until it is
# pressed again. (2026.12.09's "Test the Pi backup" wrote {"until": time}: 15 minutes at most.)
FORCE_FILE = os.path.join(STATE_DIR, "force-pi.json")
# [2026.12.14] "Turn the Pi backup off": the watcher stops (and doesn't start at sign-in) while it's there
OFF_FILE = os.path.join(STATE_DIR, "backup-off.json")

CHECK_EVERY = 5.0        # seconds between checks
RECHECK_AFTER = 2.0      # a failed check is repeated this soon
FAILS_TO_SWITCH = 2      # failed checks in a row before using the Pi (~5 s)
OKS_TO_RETURN = 6        # good checks in a row before going back (~30 s)
DIRECT_TARGETS = (("1.1.1.1", 443), ("8.8.8.8", 443), ("9.9.9.9", 443))
NAMES = ("www.google.com", "www.cloudflare.com", "www.microsoft.com")
BYPASS = ";".join(["<local>", "localhost", "127.*", "10.*", "192.168.*", "169.254.*"] +
                  [f"172.{n}.*" for n in range(16, 32)])
INTERNET_KEY = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"


def log(text):
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + text
    print(line, flush=True) if sys.stdout else None
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > 512 * 1024:
            os.replace(LOG_FILE, LOG_FILE + ".old")
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    # [2026.12.09] Windows refuses to replace a file another program has open (the host window
    # reads internet.json every few seconds): try again a moment later
    for attempt in range(10):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.05)


def forced(now=None):
    """True while the host window's "Force through the Pi now" is on."""
    data = read_json(FORCE_FILE)
    if not isinstance(data, dict):
        return False
    if data.get("on") is True:
        return True
    try:  # (an old 15-minute test)
        if (now or time.time()) < float(data.get("until", 0)):
            return True
    except (TypeError, ValueError):
        pass
    remove_file(FORCE_FILE)
    return False


def set_forced(on, now=None):
    """The host window's button: force through the Pi (until pressed again), or stop."""
    if on:
        write_json(FORCE_FILE, {"on": True, "since": now or time.time()})
    else:
        remove_file(FORCE_FILE)


def turned_off():
    """True when the host window turned the backup off."""
    return os.path.exists(OFF_FILE)


def set_turned_off(off, now=None):
    if off:
        write_json(OFF_FILE, {"since": now or time.time()})
    else:
        remove_file(OFF_FILE)


def remove_file(path):
    try:
        os.remove(path)
    except OSError:
        pass


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def load_proxy(path=CONFIG_FILE):
    """host:port of the Pi's proxy, or None."""
    data = read_json(path, {})
    value = data.get("proxy") if isinstance(data, dict) else None
    if not isinstance(value, str) or value.count(":") != 1:
        return None
    host, port = value.split(":")
    parts = host.split(".")
    if len(parts) != 4 or not all(p.isdigit() and 0 <= int(p) <= 255 for p in parts):
        return None
    if not port.isdigit() or not 0 < int(port) < 65536:
        return None
    return value


# ---------------- checks ----------------

def tcp_ok(host, port, timeout=3.0):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def any_true(jobs, timeout):
    """Run the checks at once; True as soon as one passes, False when all fail
    (or the time is up)."""
    done = threading.Event()
    lock = threading.Lock()
    state = {"ok": False, "left": len(jobs)}

    def run(job):
        try:
            ok = bool(job())
        except Exception:
            ok = False
        with lock:
            state["left"] -= 1
            state["ok"] = state["ok"] or ok
            if ok or state["left"] == 0:
                done.set()

    for job in jobs:
        threading.Thread(target=run, args=(job,), daemon=True).start()
    if not jobs:
        return False
    done.wait(timeout)
    with lock:
        return state["ok"]


def resolves(name):
    try:
        return bool(socket.getaddrinfo(name, 443, proto=socket.IPPROTO_TCP))
    except OSError:
        return False


def direct_check():
    """(new connections work, names resolve) for this PC on its own."""
    # [2026.12.14] by name too: a network that blocks the public DNS servers' addresses
    # (1.1.1.1 ...) isn't an outage. (In a real one, connections by name fail as well.)
    connect = any_true([lambda t=t: tcp_ok(*t) for t in DIRECT_TARGETS] +
                       [lambda n=n: tcp_ok(n, 443) for n in NAMES], 3.5)
    names = any_true([lambda n=n: resolves(n) for n in NAMES], 3.5)
    return connect, names


def proxy_check(proxy, timeout=5.0):
    """Can the Pi's proxy open a connection to the internet for us?"""
    return proxy_diagnose(proxy, timeout)[0]


def proxy_diagnose(proxy, timeout=5.0):
    """[2026.12.14] (works, why not): status and the host window say what's wrong."""
    host, port = proxy.split(":")
    try:
        sock = socket.create_connection((host, int(port)), timeout=timeout)
    except socket.timeout:
        return False, (f"no answer from {host}: the Pi is off, or on a different network (Wi-Fi) than this PC, "
                       "or on another address now (pi_moved.ps1 gives this PC its new address)")
    except ConnectionRefusedError:
        return False, f"the Pi ({host}) answers, but its proxy isn't running (on the Pi: sudo systemctl restart tinyproxy)"
    except (OSError, ValueError) as exc:
        return False, f"can't reach {host} from this PC ({exc.strerror or exc})"
    try:
        with sock:
            sock.settimeout(timeout)
            sock.sendall(b"CONNECT 1.1.1.1:443 HTTP/1.1\r\nHost: 1.1.1.1:443\r\n\r\n")
            reply = sock.recv(64)
    except socket.timeout:
        return False, "the Pi's proxy took the connection but didn't answer in time"
    except OSError as exc:
        reply = b""
        if not isinstance(exc, ConnectionResetError):
            return False, f"the Pi's proxy cut the connection ({exc.strerror or exc})"
    code = reply[9:12] if reply.startswith(b"HTTP/1.") else b""
    if code == b"200":
        return True, ""
    me = local_address(host) or "unknown"
    if code == b"403":
        return False, (f"the Pi's proxy refused this PC: its address ({me}) isn't on the proxy's list. "
                       "Run setup_pi_relay.ps1 again to add it")
    if not reply:
        return False, (f"the Pi's proxy hung up without answering (often: this PC's address, {me}, "
                       "isn't on its list; setup_pi_relay.ps1 adds it)")
    if code:
        return False, f"the Pi can't reach the internet either (its proxy answered {code.decode('ascii', 'replace')})"
    return False, "the Pi's proxy gave an answer that isn't a proxy's"


def local_address(toward):
    """This PC's address on the home network (the one the Pi sees)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect((toward, 9))
            return sock.getsockname()[0]
    except OSError:
        return None


# ---------------- Windows' proxy setting ----------------

class WindowsProxy:
    """The signed-in user's proxy setting (what Chrome, Edge and most apps follow)."""

    def __init__(self):
        import winreg
        self.winreg = winreg

    def read(self):
        values = {}
        with self.winreg.OpenKey(self.winreg.HKEY_CURRENT_USER, INTERNET_KEY) as key:
            for name in ("ProxyEnable", "ProxyServer", "ProxyOverride"):
                try:
                    values[name] = self.winreg.QueryValueEx(key, name)[0]
                except FileNotFoundError:
                    values[name] = None
        return values

    def write(self, values):
        with self.winreg.OpenKey(self.winreg.HKEY_CURRENT_USER, INTERNET_KEY, 0, self.winreg.KEY_SET_VALUE) as key:
            for name, value in values.items():
                if value is None:
                    try:
                        self.winreg.DeleteValue(key, name)
                    except FileNotFoundError:
                        pass
                elif name == "ProxyEnable":
                    self.winreg.SetValueEx(key, name, 0, self.winreg.REG_DWORD, int(value))
                else:
                    self.winreg.SetValueEx(key, name, 0, self.winreg.REG_SZ, str(value))
        self.announce()

    @staticmethod
    def announce():
        # Tell running apps (browsers watch for this) that the setting changed.
        import ctypes
        wininet = ctypes.windll.wininet
        wininet.InternetSetOptionW(None, 39, None, 0)  # INTERNET_OPTION_SETTINGS_CHANGED
        wininet.InternetSetOptionW(None, 37, None, 0)  # INTERNET_OPTION_REFRESH


def use_pi(settings, proxy):
    """Point Windows at the Pi, keeping what was there to put back later."""
    if not os.path.exists(SAVED_FILE):
        write_json(SAVED_FILE, settings.read())
    settings.write({"ProxyEnable": 1, "ProxyServer": proxy, "ProxyOverride": BYPASS})


def use_direct(settings):
    saved = read_json(SAVED_FILE)
    if isinstance(saved, dict):
        settings.write({k: saved.get(k) for k in ("ProxyEnable", "ProxyServer", "ProxyOverride")})
        try:
            os.remove(SAVED_FILE)
        except OSError:
            pass
        return True
    return False


# ---------------- the decision ----------------

class Watcher:
    """Direct until new connections fail a couple of times in a row and the Pi can
    help; back to direct after 30 s of the PC's own connection working again."""

    def __init__(self, on_pi=False):
        self.on_pi = on_pi
        self.fails = 0
        self.oks = 0
        self.was_forced = False
        self.test_ended = False

    def step(self, direct_ok, pi_ok, force=False):
        """Returns "pi", "direct" or None (no change). force: the host window's "Force through the Pi now"."""
        self.test_ended = False
        if force:
            self.was_forced = True
            if not self.on_pi and pi_ok:
                self.on_pi = True
                self.fails = self.oks = 0
                return "pi"
            if self.on_pi and not pi_ok and direct_ok:
                # [2026.12.14] forced, but the Pi stopped answering: direct until it's back
                self.on_pi = False
                return "direct"
            return None
        if self.was_forced:
            # (the test is over: straight back, unless this PC's own connection is down)
            self.was_forced = False
            if self.on_pi and direct_ok:
                self.on_pi = False
                self.oks = 1
                self.test_ended = True
                return "direct"
        if direct_ok:
            self.fails = 0
            self.oks += 1
            if self.on_pi and (self.oks >= OKS_TO_RETURN or not pi_ok):
                self.on_pi = False
                return "direct"
            return None
        self.oks = 0
        self.fails += 1
        if not self.on_pi and pi_ok and self.fails >= FAILS_TO_SWITCH:
            self.on_pi = True
            return "pi"
        return None


_instance = None


def single_instance(wait=10.0):
    """Only one watcher at a time (the sign-in task, or a copy handing over after an update)."""
    global _instance
    if os.name != "nt":
        return True
    import ctypes
    kernel32 = ctypes.windll.kernel32
    _instance = kernel32.CreateMutexW(None, False, "Local\\DKRemoteInternetBackup")
    return kernel32.WaitForSingleObject(_instance, int(wait * 1000)) in (0, 0x80)


def restart_updated(me):
    """Start the updated copy (it waits for this one to exit) and stop."""
    import subprocess
    flags = 0x00000008 | 0x08000000 if os.name == "nt" else 0  # DETACHED_PROCESS | CREATE_NO_WINDOW
    subprocess.Popen([sys.executable, me, "watch"], cwd=HERE, creationflags=flags, close_fds=True)
    sys.exit(0)


def watch():
    if turned_off():
        log("The backup is turned off (host window): not watching.")
        return 0
    if not single_instance():
        log("Another copy is already watching; this one stops.")
        return 0
    proxy = load_proxy()
    if not proxy:
        log("No pi_internet.json: run setup_pi_relay.ps1 first. Stopping.")
        return 1
    settings = WindowsProxy()
    # Started again while the Pi was in use (sign-in, update): carry on from there.
    watcher = Watcher(on_pi=os.path.exists(SAVED_FILE))
    me = os.path.abspath(__file__)
    started_mtime = os.path.getmtime(me)
    log(f"Watching this PC's internet; backup: the Pi's proxy {proxy}" + (" (in use)" if watcher.on_pi else ""))
    while True:
        # [2026.12.09] an error no longer ends the watcher (it did: after that, no backup until
        # the next sign-in). It's logged, and the next round goes on.
        if turned_off():
            # [2026.12.14] "Turn the Pi backup off" in the host window
            use_direct(settings)
            remove_file(STATE_FILE)
            log("Turned off in the host window: direct, and not watching (Turn the Pi backup on starts it again).")
            return 0
        try:
            proxy = watch_round(settings, watcher, proxy)
        except Exception as exc:
            log(f"Error (the watcher carries on): {exc!r}")
        time.sleep(CHECK_EVERY)
        # Updated by git pull: run the new copy (it carries on from the saved state).
        try:
            if os.path.getmtime(me) != started_mtime:
                log("pi_internet.py was updated: restarting it.")
                restart_updated(me)
        except OSError:
            pass


_last_report = [None]


def watch_round(settings, watcher, proxy):
    """One check: returns the Pi's proxy address (read again each time, so pi_moved.ps1's
    new address is used at once)."""
    new_proxy = load_proxy() or proxy
    if new_proxy != proxy:
        log(f"The Pi's proxy is now {new_proxy} (was {proxy}).")
        proxy = new_proxy
        if watcher.on_pi:
            use_pi(settings, proxy)
    force = forced()
    connect, names = direct_check()
    direct = connect and names
    if not direct and not watcher.on_pi and not force:
        time.sleep(RECHECK_AFTER)  # (one slow answer isn't an outage)
        connect, names = direct_check()
        direct = connect and names
    pi, pi_why = proxy_diagnose(proxy) if (not direct or watcher.on_pi or force) else (True, "")
    change = watcher.step(direct, pi, force)
    why = "ok" if direct else ("names don't resolve (DNS)" if connect else "new connections fail")
    if change == "pi":
        use_pi(settings, proxy)
        log(f"Forced from the host window: new connections now go through the Pi ({proxy})." if force else
            f"This PC's internet: {why}. New connections now go through the Pi ({proxy}).")
    elif change == "direct":
        use_direct(settings)
        log("No longer forced: back to direct." if watcher.test_ended else
            "This PC's internet works again: back to direct." if direct else
            "The Pi's proxy stopped answering: back to direct.")
    report = {"direct": "up" if direct else "down", "why": why, "viaPi": watcher.on_pi, "pi": pi,
              "proxy": proxy, "forced": force, "piWhy": pi_why}
    if report != _last_report[0]:
        if force and not pi:
            log(f"Forced from the host window, but the Pi's proxy ({proxy}) isn't answering: {pi_why}.")
        if not direct and not pi and not watcher.on_pi:
            log(f"This PC's internet: {why}, and the Pi's proxy isn't answering either: {pi_why}.")
        _last_report[0] = report
    write_json(STATE_FILE, dict(report, at=time.time()))
    return proxy


def main(argv):
    command = argv[1] if len(argv) > 1 else "status"
    if command == "watch":
        return watch() or 0
    if command == "off":
        if use_direct(WindowsProxy()):
            print("Windows' proxy setting is back to what it was.")
        else:
            print("The Pi wasn't in use; nothing to change.")
        return 0
    if command == "status":
        proxy = load_proxy()
        connect, names = direct_check()
        print("Backup proxy on the Pi:", proxy or "not set up (run setup_pi_relay.ps1)")
        print("New connections from this PC:", "work" if connect else "FAIL")
        print("Name lookups (DNS):", "work" if names else "FAIL")
        if proxy:
            ok, why = proxy_diagnose(proxy)
            print("The Pi's proxy:", "works" if ok else "NOT answering: " + why)
            print("This PC's address (the Pi's proxy allows it by address):",
                  local_address(proxy.split(":")[0]) or "unknown")
        state = read_json(STATE_FILE, {})
        try:
            running = time.time() - float(state.get("at", 0)) < 30
        except (AttributeError, TypeError, ValueError):
            running = False
        print("Watcher:", "turned off in the host window" if turned_off() else "running" if running else
              "NOT running (Turn the Pi backup on in the host window starts it)")
        print("Forced through the Pi (host window):", "yes" if forced() else "no")
        print("Using the Pi right now:", "yes" if os.path.exists(SAVED_FILE) else "no")
        print("Log:", LOG_FILE)
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
