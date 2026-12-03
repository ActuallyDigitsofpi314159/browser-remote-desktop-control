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
