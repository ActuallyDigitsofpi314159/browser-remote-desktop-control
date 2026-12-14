import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pi_internet as pi  # noqa: E402


class FakeSettings:
    def __init__(self):
        self.values = {"ProxyEnable": 0, "ProxyServer": "old.example:8080", "ProxyOverride": None}
        self.writes = []

    def read(self):
        return dict(self.values)

    def write(self, values):
        self.values.update(values)
        self.writes.append(dict(values))


class Decisions(unittest.TestCase):
    def test_switches_only_after_repeated_failures_when_the_pi_can_help(self):
        w = pi.Watcher()
        self.assertIsNone(w.step(False, True), "one failed check isn't an outage")
        self.assertEqual(w.step(False, True), "pi")
        self.assertIsNone(w.step(False, True))

    def test_stays_direct_when_the_pi_cant_help(self):
        w = pi.Watcher()
        for _ in range(10):
            self.assertIsNone(w.step(False, False))
        self.assertFalse(w.on_pi)

    def test_comes_back_after_30_seconds_of_working_internet(self):
        w = pi.Watcher(on_pi=True)
        for _ in range(pi.OKS_TO_RETURN - 1):
            self.assertIsNone(w.step(True, True))
        self.assertIsNone(w.step(False, True), "a failure in between starts the count again")
        for _ in range(pi.OKS_TO_RETURN - 1):
            self.assertIsNone(w.step(True, True))
        self.assertEqual(w.step(True, True), "direct")

    def test_back_at_once_if_the_pi_stops_but_the_pc_works(self):
        w = pi.Watcher(on_pi=True)
        self.assertEqual(w.step(True, False), "direct")


    def test_outage_after_outage(self):
        # [2026.12.09] the backup works for a second outage too
        w = pi.Watcher()
        for _ in range(2):
            w.step(False, True)
            w.step(False, True)
            self.assertTrue(w.on_pi)
            for _ in range(pi.OKS_TO_RETURN):
                w.step(True, True)
            self.assertFalse(w.on_pi)

    def test_the_test_button(self):
        w = pi.Watcher()
        self.assertEqual(w.step(True, True, True), "pi", "on at once, with the PC's internet working")
        self.assertIsNone(w.step(True, True, True))
        self.assertEqual(w.step(True, True, False), "direct", "off at once when the test ends")
        self.assertTrue(w.test_ended)
        self.assertIsNone(w.step(True, True, False))

    def test_the_test_with_the_pi_not_answering(self):
        w = pi.Watcher()
        self.assertIsNone(w.step(True, False, True))
        self.assertFalse(w.on_pi)

    def test_forced_but_the_pi_stops_answering(self):
        # [2026.12.14] forcing lasts until pressed again: the Pi going away mustn't cut the internet
        w = pi.Watcher()
        self.assertEqual(w.step(True, True, True), "pi")
        self.assertEqual(w.step(True, False, True), "direct")
        self.assertIsNone(w.step(True, False, True))
        self.assertEqual(w.step(True, True, True), "pi", "and back when it answers again")
        self.assertIsNone(w.step(False, False, True), "the PC's own internet is down too: stays")

    def test_test_ends_during_a_real_outage(self):
        w = pi.Watcher()
        w.step(True, True, True)
        self.assertIsNone(w.step(False, True, False), "the PC's own internet is down: stays on the Pi")
        self.assertTrue(w.on_pi)


class Forced(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.old = pi.FORCE_FILE
        pi.FORCE_FILE = os.path.join(self.dir, "force-pi.json")

    def tearDown(self):
        pi.FORCE_FILE = self.old

    def test_on_until_pressed_again(self):
        # [2026.12.14] "Force through the Pi now" has no time limit
        self.assertFalse(pi.forced())
        pi.set_forced(True, now=1000)
        self.assertTrue(pi.forced(now=1000 + 24 * 3600))
        pi.set_forced(False)
        self.assertFalse(pi.forced())

    def test_an_old_15_minute_test(self):
        pi.write_json(pi.FORCE_FILE, {"until": 1000 + 15 * 60})
        self.assertTrue(pi.forced(now=1000 + 14 * 60))
        self.assertFalse(pi.forced(now=1000 + 16 * 60))
        self.assertFalse(os.path.exists(pi.FORCE_FILE), "an old test is tidied away")


class TurnedOff(unittest.TestCase):
    """[2026.12.14] "Turn the Pi backup off" in the host window."""
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.old = pi.OFF_FILE, pi.STATE_FILE, pi.log, pi.single_instance
        pi.OFF_FILE = os.path.join(self.dir, "backup-off.json")
        pi.STATE_FILE = os.path.join(self.dir, "internet.json")
        self.logged = []
        pi.log = self.logged.append

    def tearDown(self):
        pi.OFF_FILE, pi.STATE_FILE, pi.log, pi.single_instance = self.old

    def test_off_doesnt_start(self):
        pi.set_turned_off(True)
        pi.single_instance = lambda: self.fail("it shouldn't get this far")
        self.assertEqual(pi.watch(), 0)
        self.assertIn("turned off", self.logged[-1])
        pi.set_turned_off(False)
        self.assertFalse(pi.turned_off())

    def test_off_while_watching_goes_direct_and_stops(self):
        rounds = []
        settings = FakeSettings()
        old = pi.watch_round, pi.time.sleep, pi.load_proxy, pi.WindowsProxy, pi.use_direct
        directs = []
        try:
            pi.single_instance = lambda: True
            pi.load_proxy, pi.WindowsProxy = (lambda: "192.168.1.40:3128"), (lambda: settings)
            pi.watch_round = lambda s, w, p: rounds.append(1) or p
            pi.time.sleep = lambda s: pi.set_turned_off(True)
            pi.use_direct = directs.append
            self.assertEqual(pi.watch(), 0)
        finally:
            pi.watch_round, pi.time.sleep, pi.load_proxy, pi.WindowsProxy, pi.use_direct = old
        self.assertEqual(len(rounds), 1)
        self.assertEqual(directs, [settings], "Windows' proxy setting goes back")
        self.assertIn("Turned off", self.logged[-1])


class Rounds(unittest.TestCase):
    def test_an_error_in_a_round_doesnt_end_the_watcher(self):
        calls = []
        def boom(*a):
            calls.append(1)
            if len(calls) == 1:
                raise PermissionError("in use")
            raise SystemExit
        old_round, old_sleep, old_single, old_load = pi.watch_round, pi.time.sleep, pi.single_instance, pi.load_proxy
        old_settings, old_log = pi.WindowsProxy, pi.log
        logged = []
        try:
            pi.watch_round, pi.time.sleep, pi.single_instance = boom, lambda s: None, lambda: True
            pi.load_proxy, pi.WindowsProxy, pi.log = (lambda: "192.168.1.40:3128"), FakeSettings, logged.append
            with self.assertRaises(SystemExit):
                pi.watch()
        finally:
            pi.watch_round, pi.time.sleep, pi.single_instance, pi.load_proxy = old_round, old_sleep, old_single, old_load
            pi.WindowsProxy, pi.log = old_settings, old_log
        self.assertEqual(len(calls), 2, "the round after the error still ran")
        self.assertTrue(any("carries on" in line for line in logged))


class Settings(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.saved = pi.SAVED_FILE
        pi.SAVED_FILE = os.path.join(self.dir, "proxy-before.json")

    def tearDown(self):
        pi.SAVED_FILE = self.saved

    def test_the_old_setting_comes_back_exactly(self):
        s = FakeSettings()
        pi.use_pi(s, "192.168.1.30:3128")
        self.assertEqual(s.values["ProxyEnable"], 1)
        self.assertEqual(s.values["ProxyServer"], "192.168.1.30:3128")
        self.assertIn("192.168.*", s.values["ProxyOverride"], "the home network stays direct")
        pi.use_pi(s, "192.168.1.30:3128")  # (again: the saved copy isn't overwritten with ours)
        self.assertTrue(pi.use_direct(s))
        self.assertEqual(s.values, {"ProxyEnable": 0, "ProxyServer": "old.example:8080", "ProxyOverride": None})
        self.assertFalse(pi.use_direct(s), "nothing to put back")

    def test_proxy_address_from_the_setup(self):
        path = os.path.join(self.dir, "pi_internet.json")
        for value, expected in (("192.168.1.30:3128", "192.168.1.30:3128"), ("pi.local:3128", None),
                                ("192.168.1.300:3128", None), ("192.168.1.30", None), (5, None)):
            with open(path, "w") as f:
                json.dump({"proxy": value}, f)
            self.assertEqual(pi.load_proxy(path), expected, value)
        self.assertIsNone(pi.load_proxy(os.path.join(self.dir, "missing.json")))


class ProxyCheck(unittest.TestCase):
    def serve(self, reply):
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)

        def run():
            conn, _ = server.accept()
            with conn:
                conn.recv(1024)
                conn.sendall(reply)
        threading.Thread(target=run, daemon=True).start()
        return "127.0.0.1:%d" % server.getsockname()[1]

    def test_a_working_proxy_answers_connect_with_200(self):
        self.assertTrue(pi.proxy_check(self.serve(b"HTTP/1.0 200 Connection established\r\n\r\n")))
        self.assertFalse(pi.proxy_check(self.serve(b"HTTP/1.0 403 Access denied\r\n\r\n")))

    def test_the_reason_is_given(self):
        # [2026.12.14] status says why the Pi isn't answering
        ok, why = pi.proxy_diagnose(self.serve(b"HTTP/1.0 403 Access denied\r\n\r\n"))
        self.assertFalse(ok)
        self.assertIn("isn't on the proxy's list", why)
        self.assertIn("127.0.0.1", why, "this PC's address")
        self.assertIn("internet either", pi.proxy_diagnose(self.serve(b"HTTP/1.0 503 Service unavailable\r\n\r\n"))[1])
        self.assertIn("hung up", pi.proxy_diagnose(self.serve(b""))[1])
        self.assertEqual(pi.proxy_diagnose(self.serve(b"HTTP/1.0 200 Connection established\r\n\r\n")), (True, ""))
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        port = server.getsockname()[1]
        server.close()
        self.assertIn("isn't running", pi.proxy_diagnose("127.0.0.1:%d" % port, timeout=1)[1])

    def test_nothing_listening(self):
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        port = server.getsockname()[1]
        server.close()
        self.assertFalse(pi.proxy_check("127.0.0.1:%d" % port, timeout=1))

    def test_any_true_returns_early(self):
        started = time.monotonic()
        self.assertTrue(pi.any_true([lambda: time.sleep(3) or False, lambda: True], 5))
        self.assertLess(time.monotonic() - started, 1)


if __name__ == "__main__":
    unittest.main()
