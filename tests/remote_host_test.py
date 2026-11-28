"""Unit tests for remote_host.py helpers that do not need a stream.

The media packages are replaced by stubs, and a copy of the host is imported
from a temporary folder so its secret file is not written into the checkout.
"""
import asyncio
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class AnyName:
    def __getattr__(self, name):
        return name


def install_stubs():
    def module(name, **attributes):
        value = types.ModuleType(name)
        value.__dict__.update(attributes)
        sys.modules.setdefault(name, value)
        return value

    class Track:
        def __init__(self):
            pass

        def stop(self):
            pass

    web = types.SimpleNamespace(middleware=lambda function: function, json_response=None, Response=None,
                                FileResponse=None, Application=None, AppRunner=None, TCPSite=None, run_app=None)
    module("aiohttp", web=web)
    module("av", AudioFrame=object)
    module("aiortc", MediaStreamTrack=Track, RTCConfiguration=object, RTCIceServer=object,
           RTCPeerConnection=object, RTCRtpSender=object, RTCSessionDescription=object)
    module("aiortc.mediastreams", MediaStreamError=Exception)
    module("aiortc.contrib")
    module("aiortc.contrib.media", MediaPlayer=object)
    module("aiortc.rtp", pack_header_extensions=lambda extensions: ("packed", extensions),
           unpack_header_extensions=lambda profile, data: list(data))
    module("pynput")
    module("pynput.keyboard", Controller=lambda: None, Key=AnyName(), KeyCode=object)
    module("pynput.mouse", Controller=lambda: None, Button=AnyName())


def load_host():
    install_stubs()
    folder = Path(tempfile.mkdtemp())
    for name in ("remote_host.py", "display_manager.py"):
        shutil.copy(ROOT / name, folder / name)
    sys.path.insert(0, str(folder))
    spec = importlib.util.spec_from_file_location("remote_host_under_test", folder / "remote_host.py")
    host = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(host)
    return host


rh = load_host()


class Packet(bytearray):
    is_keyframe = False


class KeyframeDetection(unittest.TestCase):
    def test_idr_frames_are_marked(self):
        packet = Packet(b"\x00\x00\x00\x01\x09\xf0\x00\x00\x01\x67\x42\x00\x00\x01\x68\xce\x00\x00\x01\x65\x88")
        self.assertTrue(rh.mark_h264_keyframe(packet).is_keyframe)

    def test_p_frames_stop_at_the_first_slice(self):
        packet = Packet(b"\x00\x00\x00\x01\x09\xf0\x00\x00\x01\x41\x9a" + b"\x00\x00\x01\x65" + b"\x11" * 64)
        self.assertFalse(rh.mark_h264_keyframe(packet).is_keyframe,
                         "bytes after the first slice are payload, not a new NAL header")


class FastPlayback(unittest.TestCase):
    def test_zero_playout_delay_for_fast_and_40_ms_for_standard(self):
        class Original:
            def set(self, values):
                return "profile", [(1, b"abc")]

        for max_ms, expected in ((0, b"\x00\x00\x00"), (40, b"\x00\x00\x04")):
            adapter = rh.LowDelayExtensions(Original(), max_ms)
            adapter.extension_id = 7
            _profile, extensions = adapter.set(None)
            self.assertEqual(extensions, [(1, b"abc"), (7, expected)])

    def test_fast_encodes_with_single_pass_nvenc_and_faster_presets(self):
        saved = rh.IS_MAC, rh.FFMPEG_EXE
        rh.IS_MAC, rh.FFMPEG_EXE = False, "ffmpeg"
        try:
            def options(encoder, fast):
                selected = {"adapter": 0, "output": 0, "encoder": encoder, "width": 1920, "height": 1080}
                return rh.build_ffmpeg(selected, "sharp", None, fast)

            nvenc = options("nvenc", True)
            self.assertEqual(nvenc[nvenc.index("-multipass") + 1], "disabled")
            nvenc = options("nvenc", False)
            self.assertEqual(nvenc[nvenc.index("-multipass") + 1], rh.NVENC_MULTIPASS)
            self.assertEqual(options("amf", True)[options("amf", True).index("-quality") + 1], "speed")
            self.assertEqual(options("amf", False)[options("amf", False).index("-quality") + 1], "quality")
            self.assertEqual(options("qsv", True)[options("qsv", True).index("-preset") + 1], "veryfast")
            for command in (options("nvenc", True), options("mf", True)):
                self.assertIn("-bf", command)
                self.assertEqual(command[command.index("-bf") + 1], "0")
        finally:
            rh.IS_MAC, rh.FFMPEG_EXE = saved


class Tunnel(unittest.TestCase):
    def test_links_accept_quick_and_named_tunnels(self):
        self.assertTrue(rh.connection_link("https://abc-def.trycloudflare.com").startswith(
            "https://abc-def.trycloudflare.com/#dk1."))
        self.assertTrue(rh.connection_link("https://remote.example.com/").startswith("https://remote.example.com/#dk1."))
        for bad in ("http://remote.example.com", "https://localhost", "https://-bad.example.com", "https://a.b/c"):
            with self.assertRaises(ValueError, msg=bad):
                rh.connection_link(bad)

    def test_commands_disable_the_self_updater_and_keep_the_token_off_the_command_line(self):
        quick = rh.tunnel_command("cloudflared", False, "auto")
        self.assertEqual(quick[:5], ["cloudflared", "tunnel", "--no-autoupdate", "--protocol", "auto"])
        self.assertEqual(quick[-2:], ["--url", f"http://{rh.HOST}:{rh.PORT}"])
        named = rh.tunnel_command("cloudflared", True, "http2")
        self.assertEqual(named[-3:], ["--url", f"http://{rh.HOST}:{rh.PORT}", "run"])
        self.assertFalse(any("token" in part.lower() for part in named))

    def test_restart_backoff_is_capped(self):
        self.assertEqual([rh.tunnel_retry_delay(n) for n in range(1, 8)], [2, 4, 8, 16, 30, 30, 30])

    def test_named_tunnel_settings(self):
        folder = Path(tempfile.mkdtemp())
        saved = rh.TUNNEL_FILE, dict(os.environ)
        rh.TUNNEL_FILE = folder / "remote_tunnel.json"
        os.environ.pop("DK_TUNNEL_TOKEN", None)
        os.environ.pop("DK_TUNNEL_HOSTNAME", None)
        try:
            self.assertIsNone(rh.load_tunnel_config())
            rh.TUNNEL_FILE.write_text(json.dumps({"token": "abc", "hostname": "Remote.Example.com"}))
            self.assertEqual(rh.load_tunnel_config(), {"token": "abc", "hostname": "remote.example.com", "relay": False})
            # PowerShell 5 may add a byte-order mark; the relay flag needs a real true.
            rh.TUNNEL_FILE.write_bytes(b"\xef\xbb\xbf" + json.dumps(
                {"token": "abc", "hostname": "remote.example.com", "relay": True}).encode())
            self.assertTrue(rh.load_tunnel_config()["relay"])
            rh.TUNNEL_FILE.write_text(json.dumps({"token": "abc"}))
            with self.assertRaises(ValueError):
                rh.load_tunnel_config()
        finally:
            rh.TUNNEL_FILE = saved[0]
            os.environ.clear()
            os.environ.update(saved[1])


class ManagedDisplayLease(unittest.TestCase):
    def test_one_lease_per_host_released_after_the_last_receiver(self):
        calls = []
        stub = types.SimpleNamespace(
            acquire=lambda name, **fields: calls.append(("acquire", name, fields["width"])) or
            {"ok": True, "first": True, "display": "DISPLAY9", "holders": [name]},
            release=lambda name: calls.append(("release", name)) or {"ok": True})
        saved = rh.display_manager
        rh.display_manager = stub

        async def scenario():
            managed = rh.ManagedDisplay()
            managed.RELEASE_DELAY = 0.05
            await managed.acquire((1920, 1080))
            await managed.acquire((1920, 1080))
            self.assertEqual(calls, [("acquire", "dk-remote", 1920)])
            managed.release_soon()
            await asyncio.sleep(0.01)
            await managed.acquire((1920, 1080))  # A reconnect cancels the pending release.
            await asyncio.sleep(0.1)
            self.assertEqual(len(calls), 1)
            managed.release_soon()
            await asyncio.sleep(0.1)
            self.assertEqual(calls[-1], ("release", "dk-remote"))
            self.assertFalse(managed.held)

        try:
            asyncio.run(scenario())
        finally:
            rh.display_manager = saved

    def test_manager_errors_are_reported_to_the_receiver(self):
        def refuse(name, **fields):
            raise RuntimeError("The MTT virtual monitor did not appear.")

        saved = rh.display_manager
        rh.display_manager = types.SimpleNamespace(acquire=refuse)
        try:
            with self.assertRaisesRegex(RuntimeError, "Automatic virtual display: The MTT"):
                asyncio.run(rh.ManagedDisplay().acquire((1280, 720)))
        finally:
            rh.display_manager = saved


if __name__ == "__main__":
    unittest.main()
