import ctypes
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import display_manager as dm  # noqa: E402


class FakeBackend:
    """Records what the manager asks Windows to do."""

    def __init__(self):
        self.calls = []
        self.processes = {100: 1111, 200: 2222}
        self.names = {"sunshine.exe": [200]}
        self.boot = 1_000_000
        self.streaming_layout = True
        self.idle_layout = True
        self.fail_activate = False

    def boot_time(self):
        return self.boot

    def process_identity(self, pid):
        return self.processes.get(pid)

    def process_ids(self, exe):
        return [pid for pid in self.names.get(exe.lower(), []) if pid in self.processes]

    def snapshot(self):
        self.calls.append(("snapshot",))
        return {"paths": 2, "modes": 4, "data": "normal-layout"}

    def activate(self, mode):
        self.calls.append(("activate", mode))
        if self.fail_activate:
            raise RuntimeError("MTT did not appear")
        return r"\\.\DISPLAY9"

    def set_mode(self, name, mode):
        self.calls.append(("set_mode", name, mode))

    def restore(self, snapshot, disable_device=True):
        self.calls.append(("restore", snapshot, disable_device))

    def layout_ok(self, streaming):
        return self.streaming_layout if streaming else self.idle_layout

    def status(self):
        return {"monitors": []}

    def kinds(self):
        return [call[0] for call in self.calls]


class Clock:
    def __init__(self):
        self.now = 5000.0

    def __call__(self):
        return self.now


def manager(backend=None, state=None, clock=None):
    folder = tempfile.mkdtemp()
    state = state or os.path.join(folder, "state.json")
    return dm.DisplayManager(backend or FakeBackend(), state_path=state, clock=clock or Clock(),
                             config=dict(dm.DEFAULT_CONFIG))


class LeaseRules(unittest.TestCase):
    def test_first_lease_switches_and_last_release_restores(self):
        m = manager()
        reply = m.acquire("dk-remote", pid=100, mode={"width": 1920, "height": 1080, "fps": 60})
        self.assertTrue(reply["first"])
        self.assertEqual(m.backend.kinds(), ["snapshot", "activate"])
        self.assertEqual(m.backend.calls[1][1]["width"], 1920)
        reply = m.acquire("sunshine", process="sunshine.exe", mode={"width": 2560, "height": 1440})
        self.assertFalse(reply["first"])
        self.assertEqual(m.backend.kinds(), ["snapshot", "activate"], "second stream keeps the mode")
        m.release("dk-remote")
        self.assertTrue(m.active)
        self.assertNotIn("restore", m.backend.kinds())
        m.release("sunshine")
        self.assertFalse(m.active)
        self.assertEqual(m.backend.calls[-1], ("restore", {"paths": 2, "modes": 4, "data": "normal-layout"}, True))

    def test_a_layout_fix_uses_dk_remotes_size_over_a_leftover_sunshine_lease(self):
        # (Sunshine's lease outlives a Moonlight stream that wasn't quit)
        b = FakeBackend()
        m = manager(b)
        m.acquire("sunshine", process="sunshine.exe", mode={"width": 2560, "height": 1440})
        m.clock.now += 600
        phone = {"width": 1206, "height": 2334, "fps": 60}
        m.acquire("dk-remote", pid=100, mode=phone)
        b.streaming_layout = False
        m.tick()
        self.assertEqual(b.calls[-1], ("activate", phone))

    def test_away_mode_keeps_the_virtual_display_between_streams(self):
        b = FakeBackend()
        m = manager(b)
        self.assertTrue(m.set_away(True)["away"])
        self.assertEqual(b.kinds(), ["snapshot", "activate"])
        self.assertIsNone(b.calls[-1][1])  # Away mode doesn't pick a size.
        phone = {"width": 1206, "height": 2334, "fps": 60}
        reply = m.acquire("dk-remote", pid=100, mode=phone)
        self.assertTrue(reply["first"])  # The stream still sets its size.
        self.assertEqual(b.calls[-1], ("set_mode", r"\\.\DISPLAY9", phone))
        m.release("dk-remote")
        self.assertTrue(m.active)
        self.assertNotIn("restore", b.kinds())
        m.tick()
        self.assertNotIn("restore", b.kinds())
        self.assertFalse(m.set_away(None)["away"])  # The hotkey switches it off.
        self.assertFalse(m.active)
        self.assertEqual(b.kinds()[-1], "restore")

    def test_the_emergency_hotkey_also_ends_away_mode(self):
        m = manager()
        m.set_away(True)
        m.restore("emergency hotkey", 300)
        self.assertFalse(m.status()["away"])

    def test_a_turned_receiver_adds_its_new_size_while_streaming(self):
        m = manager()
        with self.assertRaises(RuntimeError):
            m.add_modes("dk-remote", {"width": 2250, "height": 1142})
        m.acquire("dk-remote", pid=100, mode={"width": 1206, "height": 2334, "fps": 60})
        reply = m.add_modes("dk-remote", {"width": 2250, "height": 1142, "fps": 60})
        self.assertTrue(reply["ok"])
        self.assertEqual(m.backend.calls[-1], ("activate", {"width": 2250, "height": 1142, "fps": 60}))
        self.assertEqual(m.leases["dk-remote"]["mode"]["width"], 2250, "re-applied after hot-plug")

    def test_reacquiring_the_same_name_is_still_the_first_stream(self):
        m = manager()
        m.acquire("sunshine", process="sunshine.exe")
        reply = m.acquire("sunshine", process="sunshine.exe", mode={"width": 1280, "height": 720})
        self.assertTrue(reply["first"])
        self.assertEqual(m.backend.calls[-1][0], "set_mode")

    def test_a_crashed_holder_releases_its_lease(self):
        m = manager()
        m.acquire("dk-remote", pid=100)
        del m.backend.processes[100]
        m.tick()
        self.assertFalse(m.active)
        self.assertEqual(m.backend.kinds()[-1], "restore")
        self.assertEqual(m.leases, {})

    def test_a_reused_pid_does_not_keep_a_lease(self):
        m = manager()
        m.acquire("dk-remote", pid=100)
        m.backend.processes[100] = 9999  # Same PID, different process start time.
        m.tick()
        self.assertFalse(m.active)

    def test_a_restarted_sunshine_does_not_keep_the_old_lease(self):
        m = manager()
        m.acquire("sunshine", process="sunshine.exe")
        self.assertEqual(m.leases["sunshine"]["watch"], [[200, 2222]])
        m.backend.processes[200] = 3333
        m.tick()
        self.assertFalse(m.active)

    def test_dead_pids_are_rejected(self):
        m = manager()
        with self.assertRaises(RuntimeError):
            m.acquire("dk-remote", pid=4242)
        self.assertEqual(m.backend.calls, [])

    def test_failed_activation_restores_and_reports(self):
        backend = FakeBackend()
        backend.fail_activate = True
        m = manager(backend)
        with self.assertRaisesRegex(RuntimeError, "MTT did not appear"):
            m.acquire("dk-remote", pid=100)
        self.assertEqual(backend.kinds(), ["snapshot", "activate", "restore"])
        self.assertEqual(m.leases, {})
        self.assertFalse(m.active)

    def test_state_survives_a_manager_restart(self):
        backend = FakeBackend()
        first = manager(backend)
        first.acquire("dk-remote", pid=100)
        second = dm.DisplayManager(backend, state_path=first.state_path, clock=Clock(),
                                   config=dict(dm.DEFAULT_CONFIG))
        self.assertTrue(second.active)
        second.recover()
        self.assertTrue(second.active, "a live holder keeps streaming after a manager restart")
        del backend.processes[100]
        second.recover()
        self.assertFalse(second.active)
        self.assertEqual(backend.calls[-1][1]["data"], "normal-layout")

    def test_leases_from_before_a_restart_are_dropped(self):
        backend = FakeBackend()
        first = manager(backend)
        first.acquire("sunshine", process="sunshine.exe")
        backend.boot += 3600
        second = dm.DisplayManager(backend, state_path=first.state_path, clock=Clock(),
                                   config=dict(dm.DEFAULT_CONFIG))
        second.recover()
        self.assertEqual(second.leases, {})
        self.assertEqual(backend.kinds()[-1], "restore")

    def test_emergency_restore_pauses_switching(self):
        clock = Clock()
        m = manager(clock=clock)
        m.acquire("dk-remote", pid=100)
        m.restore("emergency hotkey", suspend=300)
        self.assertFalse(m.active)
        with self.assertRaisesRegex(RuntimeError, "paused"):
            m.acquire("dk-remote", pid=100)
        clock.now += 301
        self.assertTrue(m.acquire("dk-remote", pid=100)["ok"])

    def test_layout_changes_during_a_stream_are_reverted_a_few_times(self):
        clock = Clock()
        m = manager(clock=clock)
        m.acquire("dk-remote", pid=100, mode={"width": 1920, "height": 1080})
        m.backend.streaming_layout = False
        for _ in range(6):
            clock.now += 5
            m.tick()
        self.assertEqual(m.backend.kinds().count("activate"), 4, "initial switch plus three repairs")

    def test_idle_check_turns_a_stray_virtual_display_off(self):
        clock = Clock()
        m = manager(clock=clock)
        m.backend.idle_layout = False
        m.tick()
        self.assertEqual(m.backend.kinds(), ["restore"])
        m.tick()
        self.assertEqual(m.backend.kinds(), ["restore"], "checked at most every 15 seconds")


class Protocol(unittest.TestCase):
    def test_away_and_tablet_requests(self):
        m = manager()
        token = "secret"
        reply = dm.handle_request(m, {"token": token, "cmd": "away", "on": True}, token)
        self.assertTrue(reply["away"])
        reply = dm.handle_request(m, {"token": token, "cmd": "away"}, token)
        self.assertFalse(reply["away"])
        reply = dm.handle_request(m, {"token": token, "cmd": "tablet", "on": "yes"}, token)
        self.assertFalse(reply["ok"])
        reply = dm.handle_request(m, {"token": token, "cmd": "tablet", "on": True}, token)
        self.assertEqual(reply, {"ok": True, "changed": False})  # Not Windows here.

    def test_ping_reports_the_code_version_and_upgrade_only_restarts_when_changed(self):
        m = manager()
        token = "secret"
        ping = dm.handle_request(m, {"token": token, "cmd": "ping"}, token)
        self.assertEqual(ping["code"], dm.CODE)
        self.assertEqual(len(dm.CODE), 12)
        # The file on disk is the running one: nothing to do.
        reply = dm.handle_request(m, {"token": token, "cmd": "upgrade"}, token)
        self.assertEqual(reply, {"ok": True, "restarting": False, "code": dm.CODE})
        # The file changed (a git pull): it hands over to a new copy.
        started = []
        old_fp, old_restart = dm._code_fingerprint, dm._restart_self
        dm._code_fingerprint = lambda: "0123456789ab"
        dm._restart_self = lambda manager: started.append(manager)
        try:
            reply = dm.handle_request(m, {"token": token, "cmd": "upgrade"}, token)
            for _ in range(50):
                if started:
                    break
                time.sleep(0.01)
        finally:
            dm._code_fingerprint, dm._restart_self = old_fp, old_restart
        self.assertTrue(reply["restarting"])
        self.assertEqual(started, [m])

    def test_requests_need_the_token_and_a_valid_name(self):
        m = manager()
        self.assertFalse(dm.handle_request(m, {"cmd": "status", "token": "wrong"}, "secret")["ok"])
        self.assertFalse(dm.handle_request(m, "not a dict", "secret")["ok"])
        self.assertIn("lease name", dm.handle_request(m, {"cmd": "acquire", "token": "secret"}, "secret")["error"])
        reply = dm.handle_request(m, {"cmd": "acquire", "name": "dk-remote", "pid": 100, "token": "secret"}, "secret")
        self.assertTrue(reply["ok"])
        self.assertEqual(dm.handle_request(m, {"cmd": "nope", "token": "secret"}, "secret")["ok"], False)

    def test_client_and_server_round_trip(self):
        folder = tempfile.mkdtemp()
        old_dir, old_port = dm.STATE_DIR, dm.PORT
        dm.STATE_DIR = Path(folder)
        try:
            server = dm.Server(("127.0.0.1", 0), dm.RequestHandler)
            server.manager, server.token = manager(), dm.read_token(create=True)
            dm.PORT = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                reply = dm.request("acquire", name="dk-remote", pid=100, start=False)
                self.assertTrue(reply["first"])
                self.assertEqual(dm.status()["holders"], ["dk-remote"])
                self.assertFalse(dm.release("dk-remote")["active"])
            finally:
                server.shutdown()
                server.server_close()
        finally:
            dm.STATE_DIR, dm.PORT = old_dir, old_port


class WindowsStructures(unittest.TestCase):
    def test_ccd_structure_sizes_match_the_windows_headers(self):
        self.assertEqual(ctypes.sizeof(dm.PathSourceInfo), 20)
        self.assertEqual(ctypes.sizeof(dm.PathTargetInfo), 48)
        self.assertEqual(ctypes.sizeof(dm.PathInfo), 72)
        self.assertEqual(ctypes.sizeof(dm.ModeInfo), 64)
        self.assertEqual(ctypes.sizeof(dm.DeviceInfoHeader), 20)
        if ctypes.sizeof(ctypes.c_wchar) == 2:
            self.assertEqual(ctypes.sizeof(dm.TargetDeviceName), 420)
            self.assertEqual(ctypes.sizeof(dm.SourceDeviceName), 84)
            self.assertEqual(ctypes.sizeof(dm.AdapterName), 276)

    def test_edid_manufacturer_decodes_mtt(self):
        # EDID stores "MTT" big-endian as 0x3694; Windows reports it byte-swapped.
        self.assertEqual(dm.edid_manufacturer(0x9436), "MTT")



class PhoneModes(unittest.TestCase):
    SETTINGS = ("<vdd_settings>\r\n  <resolutions>\r\n    <resolution>\r\n      <width>1920</width>\r\n"
                "      <height>1080</height>\r\n      <refresh_rate>60</refresh_rate>\r\n    </resolution>\r\n"
                "  </resolutions>\r\n</vdd_settings>\r\n")

    def test_missing_sizes_are_added_in_the_file_style(self):
        text = dm.add_vdd_resolutions(self.SETTINGS, [(1206, 2622), (2622, 1206), (1920, 1080)], 60)
        self.assertIn("    <resolution>\r\n      <width>1206</width>\r\n      <height>2622</height>\r\n"
                      "      <refresh_rate>60</refresh_rate>\r\n    </resolution>\r\n", text)
        self.assertEqual(text.count("<resolution>"), 3)
        self.assertTrue(text.endswith("  </resolutions>\r\n</vdd_settings>\r\n"))
        self.assertIsNone(dm.add_vdd_resolutions(text, [(2622, 1206)], 60))
        with self.assertRaises(ValueError):
            dm.add_vdd_resolutions("<vdd_settings/>", [(800, 600)], 60)

    def test_phones_get_a_readable_windows_scale(self):
        self.assertEqual(dm.receiver_scale({"touch": True, "dpr": 3}), 250)
        self.assertEqual(dm.receiver_scale({"touch": True, "dpr": 2}), 150)
        self.assertEqual(dm.receiver_scale({"touch": True, "dpr": 3, "scale": 210}), 200)
        self.assertEqual(dm.receiver_scale({"dpr": 1}), 100, "a Chromebook gets its own 100%")
        self.assertEqual(dm.receiver_scale({"dpr": 1.25}), 125)
        self.assertEqual(dm.receiver_scale({"dpr": 2}), 200, "laptops get their own scale")
        self.assertEqual(dm.receiver_scale({"dpr": 1, "scale": 150}), 150, "the receiver's setting wins")
        self.assertEqual(dm.receiver_scale({"touch": True, "dpr": 1}), 100)
        self.assertIsNone(dm.receiver_scale({"width": 1366}), "an old receiver says nothing")
        self.assertIsNone(dm.receiver_scale(None))

    def test_dpi_structures(self):
        self.assertEqual(ctypes.sizeof(dm.DpiScaleGet), 32)
        self.assertEqual(ctypes.sizeof(dm.DpiScaleSet), 24)
        self.assertEqual(ctypes.sizeof(dm.AdvancedColorInfo), 32)

    def test_the_phones_other_sizes_are_added_up_front(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "vdd_settings.xml")
            with open(path, "w", newline="") as stream:
                stream.write(self.SETTINGS)
            old = os.environ.get("DK_VDD_SETTINGS")
            os.environ["DK_VDD_SETTINGS"] = path
            try:
                mode = {"width": 1206, "height": 2436, "fps": 60,
                        "extra": [[1206, 2622], [2622, 1206], [99, 7], "bad"]}
                self.assertTrue(dm.WindowsBackend.ensure_modes(None, mode))
                self.assertFalse(dm.WindowsBackend.ensure_modes(None, mode), "nothing new the second time")
            finally:
                if old is None:
                    os.environ.pop("DK_VDD_SETTINGS")
                else:
                    os.environ["DK_VDD_SETTINGS"] = old
            with open(path, newline="") as stream:
                text = stream.read()
        for size in ((1206, 2436), (2436, 1206), (1206, 2622), (2622, 1206)):
            self.assertIn(f"<width>{size[0]}</width>\r\n      <height>{size[1]}</height>", text)
        self.assertEqual(text.count("<resolution>"), 5)



class PiFirewall(unittest.TestCase):
    """[2026.12.15.1] The Pi's firewall rule follows its address in remote_turn.json."""

    def test_the_rule_follows_the_pi(self):
        path = Path(tempfile.mkdtemp()) / "remote_turn.json"
        self.assertEqual(dm.pi_address(path), "")
        path.write_text(json.dumps({"piTurn": {"urls": ["turn:192.168.4.44:3490?transport=udp"], "secret": "x"}}))
        self.assertEqual(dm.pi_address(path), "192.168.4.44")
        ran = []
        self.assertTrue(dm.sync_pi_firewall(run=lambda cmd: ran.append(cmd) or "changed 192.168.5.161\n", path=path))
        script = ran[0][-1]
        self.assertIn("-DisplayName 'DK Remote (Pi relay)'", script)
        self.assertIn("Set-NetFirewallRule -RemoteAddress '192.168.4.44'", script)
        self.assertFalse(dm.sync_pi_firewall(run=lambda cmd: "", path=path), "already right")
        path.write_text(json.dumps({"piTurn": {"urls": ["turn:pi.local:3490"], "secret": "x"}}))
        self.assertFalse(dm.sync_pi_firewall(run=lambda cmd: self.fail("not an address"), path=path))


if __name__ == "__main__":
    unittest.main()
