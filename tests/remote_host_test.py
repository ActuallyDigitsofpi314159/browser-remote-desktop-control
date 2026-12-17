"""Unit tests for remote_host.py helpers that do not need a stream.

The media packages are replaced by stubs, and a copy of the host is imported
from a temporary folder so its secret file is not written into the checkout.
"""
import asyncio
import ctypes
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import time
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


class Pulsing(unittest.TestCase):
    def options(self, encoder, intra_refresh):
        saved = rh.IS_MAC, rh.FFMPEG_EXE, rh.NVENC_INTRA_REFRESH
        rh.IS_MAC, rh.FFMPEG_EXE, rh.NVENC_INTRA_REFRESH = False, "ffmpeg", intra_refresh
        try:
            selected = {"adapter": 0, "output": 0, "encoder": encoder, "width": 1920, "height": 1080}
            return rh.build_ffmpeg(selected, "sharp", None, True)
        finally:
            rh.IS_MAC, rh.FFMPEG_EXE, rh.NVENC_INTRA_REFRESH = saved

    def test_nvenc_refreshes_gradually_instead_of_keyframes(self):
        command = self.options("nvenc", True)
        self.assertEqual(command[command.index("-intra-refresh") + 1], "1")
        self.assertEqual(command[command.index("-g") + 1], str(rh.FPS))
        self.assertEqual(command.count("-g"), 1)

    def test_other_encoders_send_rare_keyframes(self):
        for command in (self.options("nvenc", False), self.options("amf", True)):
            self.assertNotIn("-intra-refresh", command)
            self.assertEqual(command[command.index("-g") + 1], str(rh.GOP))
        self.assertGreaterEqual(rh.GOP, rh.FPS * 10)

    def test_adaptive_bitrate_ignores_the_burst_after_a_change_and_waits_longer(self):
        rate = rh.VideoRateController("sharp")
        rate.quiet_until = 100
        rate.observe({"lossFraction": .5, "rttMs": 900}, now=99)
        self.assertIsNone(rate.congested_since, "the keyframe burst after a swap isn't congestion")
        rate.observe({"lossFraction": .015, "rttMs": 20}, now=101)
        self.assertIsNone(rate.congested_since, "1.5% loss is left to NACK")
        rate.last_change = 0
        rate.observe({"lossFraction": .05, "rttMs": 20}, now=102)
        self.assertEqual(rate.suggested(now=105), rate.cap, "brief congestion keeps the bitrate")
        rate.observe({"lossFraction": .05, "rttMs": 20}, now=107)
        self.assertLess(rate.suggested(now=107.5), rate.cap)

    def test_adaptive_starts_full_and_climbs_back_after_congestion(self):
        """[2026.12.03.3] It used to start at 8 Mbps and hardly ever came back up."""
        rate = rh.VideoRateController("sharp")
        self.assertEqual(rate.cap, rate.maximum)
        rate.cap = rate.maximum * .5  # (after congestion)
        rate.last_change = 0
        rate.observe({"lossFraction": 0, "rttMs": 20}, now=10)
        self.assertEqual(rate.suggested(now=30), rate.cap, "not before 30 clear seconds")
        self.assertAlmostEqual(rate.suggested(now=41), round(rate.maximum * .5 * 1.25), delta=1)
        # congestion right after a raise: the next try waits twice as long
        rate.cap, rate.last_raise, rate.last_change = rate.maximum * .6, 100, 100
        rate.observe({"lossFraction": .05, "rttMs": 20}, now=110)
        self.assertEqual(rate.raise_wait, 60)
        rate.observe({"lossFraction": 0, "rttMs": 20}, now=120)
        self.assertEqual(rate.suggested(now=165), rate.cap)
        self.assertGreater(rate.suggested(now=181), rate.cap)

    def test_keyframe_requests_swap_in_a_fresh_capture_at_most_once_a_second(self):
        class Psfb:
            def __init__(self, fmt):
                self.fmt = fmt
        sys.modules["aiortc.rtp"].RtcpPsfbPacket = Psfb

        class Pipeline:
            closed = False
            rate = types.SimpleNamespace(cap=1)

            def __init__(self):
                self.swap = asyncio.Lock()
                self.replaced = 0

            async def replace(self, cap):
                self.replaced += 1

        async def run():
            seen = []

            async def original(packet):
                seen.append(packet.fmt)
            sender = types.SimpleNamespace(_handle_rtcp_packet=original)
            pipeline = Pipeline()
            rh.install_keyframe_requests(sender, pipeline)
            await sender._handle_rtcp_packet(Psfb(1))
            await asyncio.sleep(0)
            self.assertEqual(pipeline.replaced, 0, "not in the first seconds of a stream")
            saved = rh.time.monotonic
            rh.time.monotonic = lambda: saved() + 3
            try:
                for _ in range(3):
                    await sender._handle_rtcp_packet(Psfb(1))
                    await asyncio.sleep(0.01)
                await sender._handle_rtcp_packet(Psfb(15))
            finally:
                rh.time.monotonic = saved
            self.assertEqual(pipeline.replaced, 1)
            self.assertEqual(seen, [1, 1, 1, 1, 15], "aiortc still sees every packet")
        asyncio.run(run())

    def test_gpu_receivers_browser_plis_start_no_new_capture(self):
        # Its browser asks for keyframes about twice a second (its own decoder gets no
        # frames); each answer was a new capture. It asks over the control channel instead.
        class Psfb:
            def __init__(self, fmt):
                self.fmt = fmt
        sys.modules["aiortc.rtp"].RtcpPsfbPacket = Psfb

        class Pipeline:
            closed = False
            rate = types.SimpleNamespace(cap=1)

            def __init__(self):
                self.swap = asyncio.Lock()
                self.replaced = 0

            async def replace(self, cap):
                self.replaced += 1

        async def run():
            async def original(packet):
                pass
            sender = types.SimpleNamespace(_handle_rtcp_packet=original)
            pipeline = Pipeline()
            rh.install_keyframe_requests(sender, pipeline)
            rh.handle_control_message(Channel(), json.dumps({"type": "decoder", "hardware": True}), pipeline=pipeline)
            saved = rh.time.monotonic
            rh.time.monotonic = lambda: saved() + 3
            try:
                for _ in range(4):
                    await sender._handle_rtcp_packet(Psfb(1))
                    await asyncio.sleep(0.01)
                self.assertEqual(pipeline.replaced, 0, "the browser's PLIs are ignored")
                self.assertEqual(pipeline.keyframe_state["ignored"], 4)
                rh.handle_control_message(Channel(), json.dumps({"type": "keyframe"}), pipeline=pipeline)
                await asyncio.sleep(0.01)
                self.assertEqual(pipeline.replaced, 1, "its own request still gets a keyframe")
                self.assertEqual(pipeline.keyframe_swaps, 1)
                rh.handle_control_message(Channel(), json.dumps({"type": "decoder", "hardware": False}), pipeline=pipeline)
                rh.time.monotonic = lambda: saved() + 6
                await sender._handle_rtcp_packet(Psfb(4))
                await asyncio.sleep(0.01)
                self.assertEqual(pipeline.replaced, 2, "the browser's decoder: its PLIs count again")
            finally:
                rh.time.monotonic = saved
        asyncio.run(run())

    def test_candidate_gathering_waits_at_most_a_moment_for_stun(self):
        calls = []

        class Connection:
            async def get_component_candidates(self, component, addresses, timeout=5):
                calls.append(timeout)
                return []
        saved = sys.modules.get("aioice"), sys.modules.get("aioice.ice")
        ice = types.ModuleType("aioice.ice")
        ice.Connection = Connection
        package = types.ModuleType("aioice")
        package.ice = ice
        sys.modules["aioice"], sys.modules["aioice.ice"] = package, ice
        try:
            rh.shorten_ice_gathering(1.5)
            rh.shorten_ice_gathering(1.5)  # (only once)
            asyncio.run(Connection().get_component_candidates(component=1, addresses=[]))
            self.assertEqual(calls, [1.5])
        finally:
            for name, module in zip(("aioice", "aioice.ice"), saved):
                if module is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = module


class DisplayDefaults(unittest.TestCase):
    def test_virtual_auto_is_the_default_when_the_mtt_driver_is_installed(self):
        saved = rh.os.name, rh.display_manager
        present, missing = Path(__file__), Path("/nonexistent/vdd.xml")  # Before os.name changes.
        try:
            rh.os.name = "nt"
            rh.display_manager = types.SimpleNamespace(vdd_settings_path=lambda: present)
            self.assertEqual(rh.default_capture_display(), rh.MANAGED_DISPLAY)
            rh.display_manager = types.SimpleNamespace(vdd_settings_path=lambda: missing)
            self.assertEqual(rh.default_capture_display(), "primary")
        finally:
            rh.os.name, rh.display_manager = saved


class Touch(unittest.TestCase):
    def setUp(self):
        self.frames = []
        self.touch = rh.TouchInput({"bounds": (100, 0, 1306, 2622)},
                                   inject=lambda contacts: self.frames.append(list(contacts)))

    def test_fingers_map_to_the_streamed_display(self):
        self.touch.frame([{"id": 0, "x": 0, "y": 0, "state": "down"}])
        self.touch.frame([{"id": 0, "x": 1, "y": 1, "state": "move"}])
        self.assertEqual(self.frames, [[(0, (100, 0), "down")], [(0, (1305, 2621), "move")]])

    def test_every_touching_finger_is_in_each_frame(self):
        self.touch.frame([{"id": 0, "x": .5, "y": .5, "state": "down"}])
        self.touch.frame([{"id": 1, "x": .1, "y": .1, "state": "down"}])
        self.touch.frame([{"id": 0, "x": .5, "y": .5, "state": "up"}])
        self.assertEqual([[(i, state) for i, _p, state in f] for f in self.frames],
                         [[(0, "down")], [(1, "down"), (0, "move")], [(0, "up"), (1, "move")]])
        self.assertEqual(list(self.touch.active), [1])

    def test_bad_points_are_ignored_and_release_cancels(self):
        self.touch.frame([{"id": 12, "x": 0, "y": 0, "state": "down"}, {"id": 1, "state": "wave"}, "x"])
        self.assertEqual(self.frames, [])
        self.touch.frame([{"id": 3, "x": .2, "y": .2, "state": "move"}])  # A missed down.
        self.assertEqual(self.frames[-1][0][2], "down")
        self.touch.release_all()
        self.assertEqual(self.frames[-1][0][2], "cancel")
        self.assertEqual(self.touch.active, {})

    def test_held_fingers_are_repeated(self):
        self.touch.HOLD_REPEAT = 0.02

        async def scenario():
            self.touch.frame([{"id": 0, "x": .5, "y": .5, "state": "down"}])
            await asyncio.sleep(0.1)
            self.touch.frame([{"id": 0, "x": .5, "y": .5, "state": "up"}])
            count = len(self.frames)
            await asyncio.sleep(0.06)
            return count

        count = asyncio.run(scenario())
        self.assertGreaterEqual(count, 4, "a long press keeps the contact alive")
        self.assertEqual(len(self.frames), count, "nothing is repeated after the finger lifts")

    def test_windows_structure_size(self):
        if ctypes.sizeof(ctypes.c_void_p) == 8:
            self.assertEqual(ctypes.sizeof(rh.PointerTouchInfo), 144)


class Channel:
    readyState = "open"

    def __init__(self):
        self.sent = []

    def send(self, data):
        self.sent.append(json.loads(data))


class Smoothing(unittest.TestCase):
    def test_relayed_paths_get_jitter_smoothing(self):
        playout = rh.LowDelayExtensions(None, 0)
        rh.handle_control_message(Channel(), json.dumps({"type": "smoothing", "relay": True}), playout=playout)
        self.assertEqual(playout.max_ms, rh.PLAYOUT_MAX_MS)
        rh.handle_control_message(Channel(), json.dumps({"type": "smoothing", "relay": False}), playout=playout)
        self.assertEqual(playout.max_ms, 0)

    def test_touch_messages_reach_the_session(self):
        state = rh.HostInputState()
        frames = []
        state.touch = rh.TouchInput({"bounds": (0, 0, 100, 100)}, inject=frames.append)
        rh.handle_control_message(Channel(), json.dumps(
            {"type": "touch", "points": [{"id": 0, "x": .5, "y": .5, "state": "down"}]}), input_state=state)
        self.assertEqual(frames, [[(0, (50, 50), "down")]])


class FrameRate(unittest.TestCase):
    """[2026.12.02] A slow receiver asks for fewer frames."""

    def options(self, fps=None):
        saved = rh.IS_MAC, rh.FFMPEG_EXE, rh.NVENC_INTRA_REFRESH
        rh.IS_MAC, rh.FFMPEG_EXE, rh.NVENC_INTRA_REFRESH = False, "ffmpeg", False
        try:
            selected = {"adapter": 0, "output": 0, "encoder": "nvenc", "width": 1366, "height": 768}
            if fps is not None:
                selected["fps"] = fps
            return rh.build_ffmpeg(selected, "sharp", None, True)
        finally:
            rh.IS_MAC, rh.FFMPEG_EXE, rh.NVENC_INTRA_REFRESH = saved

    def test_only_known_rates_and_never_above_the_host(self):
        self.assertEqual(rh.receiver_fps(30), 30)
        self.assertEqual(rh.receiver_fps(30.0), 30)
        for bad in (None, True, "30", 29, 0, -30, 1000):
            self.assertIsNone(rh.receiver_fps(bad), bad)
        self.assertEqual(rh.stream_fps({}), rh.FPS)
        self.assertEqual(rh.stream_fps({"fps": 30}), min(30, rh.FPS))
        self.assertEqual(rh.stream_fps(None), rh.FPS)

    def test_capture_runs_at_the_receivers_rate(self):
        command = self.options(30)
        grab = next(part for part in command if part.startswith("ddagrab="))
        self.assertIn(":framerate=30:", grab)
        # the same keyframe spacing in seconds
        self.assertEqual(command[command.index("-g") + 1], str(round(rh.GOP * 30 / rh.FPS)))
        default = self.options()
        self.assertIn(f":framerate={rh.FPS}:", next(part for part in default if part.startswith("ddagrab=")))
        self.assertEqual(default[default.index("-g") + 1], str(rh.GOP))

    def test_fps_message_swaps_the_capture_and_answers(self):
        class Pipeline:
            def __init__(self):
                self.asked = []

            async def set_fps(self, fps):
                self.asked.append(fps)
                selected["fps"] = fps
                return True

        async def run():
            channel, pipeline = Channel(), Pipeline()
            rh.handle_control_message(channel, json.dumps({"type": "fps", "fps": 30, "auto": True}),
                                      selected=selected, pipeline=pipeline)
            rh.handle_control_message(channel, json.dumps({"type": "fps", "fps": 31}),
                                      selected=selected, pipeline=pipeline)
            await asyncio.sleep(0.01)
            return channel, pipeline

        selected = {}
        channel, pipeline = asyncio.run(run())
        self.assertEqual(pipeline.asked, [30], "odd rates are ignored")
        self.assertEqual(channel.sent, [{"type": "fps", "fps": 30}])

    def test_receiver_can_ask_for_a_keyframe(self):
        asked = []
        pipeline = type("P", (), {"request_keyframe": lambda self: asked.append(1)})()
        rh.handle_control_message(Channel(), json.dumps({"type": "keyframe"}), pipeline=pipeline)
        self.assertEqual(asked, [1])
        rh.handle_control_message(Channel(), json.dumps({"type": "keyframe"}), pipeline=None)  # no session: ignored

    def test_pipeline_keeps_the_old_rate_if_the_new_capture_fails(self):
        pipeline = rh.CapturePipeline.__new__(rh.CapturePipeline)
        pipeline.selected, pipeline.restarts, pipeline.swap = {"width": 1366}, 0, None
        pipeline.rate = type("Rate", (), {"cap": None})()

        async def run():
            pipeline.swap = asyncio.Lock()

            async def broken(cap):
                raise RuntimeError("no capture")
            pipeline.replace = broken
            with self.assertRaises(RuntimeError):
                await pipeline.set_fps(30)
            self.assertNotIn("fps", pipeline.selected)

            async def works(cap):
                pass
            pipeline.replace = works
            self.assertTrue(await pipeline.set_fps(30))
            self.assertFalse(await pipeline.set_fps(30), "already at 30")

        asyncio.run(run())
        self.assertEqual(pipeline.selected["fps"], 30)
        self.assertEqual(pipeline.restarts, 1)


class IntelMac(unittest.TestCase):
    """[2026.12.03.2] Intel Mac hosts: lighter capture and encode, 30 FPS on a big screen."""

    def setUp(self):
        self.saved = (rh.IS_MAC, rh.IS_INTEL_MAC, rh.FPS_CHOSEN, rh.FFMPEG_EXE, rh.VT_PRIO_SPEED, rh.FPS)
        rh.IS_MAC, rh.IS_INTEL_MAC, rh.FPS_CHOSEN, rh.FFMPEG_EXE, rh.VT_PRIO_SPEED, rh.FPS = True, True, False, "ffmpeg", True, 60

    def tearDown(self):
        rh.IS_MAC, rh.IS_INTEL_MAC, rh.FPS_CHOSEN, rh.FFMPEG_EXE, rh.VT_PRIO_SPEED, rh.FPS = self.saved

    def command(self, selected):
        selected = dict({"adapter": 0, "output": 0, "encoder": "videotoolbox", "width": 1440, "height": 900}, **selected)
        return rh.build_ffmpeg(selected, "sharp", None, False)

    def test_a_big_retina_screen_streams_at_30(self):
        self.assertEqual(rh.intel_mac_fps_cap((2880, 1800)), 30)
        self.assertIsNone(rh.intel_mac_fps_cap((1920, 1200)))
        self.assertIsNone(rh.intel_mac_fps_cap((1366, 768)))
        self.assertEqual(rh.stream_fps({"fpsCap": 30}), 30)
        self.assertEqual(rh.stream_fps({"fpsCap": 30, "fps": 20}), 20)
        self.assertEqual(rh.stream_fps({"fpsCap": 30, "fps": 60}), 30)
        command = self.command({"fpsCap": 30})
        self.assertEqual(command[command.index("-framerate") + 1], "30")
        self.assertEqual(command[command.index("-g") + 1], str(round(rh.GOP * 30 / rh.FPS)))

    def test_dk_fps_and_apple_silicon_have_no_limit(self):
        rh.FPS_CHOSEN = True
        self.assertIsNone(rh.intel_mac_fps_cap((2880, 1800)))
        rh.FPS_CHOSEN, rh.IS_INTEL_MAC = False, False
        self.assertIsNone(rh.intel_mac_fps_cap((2880, 1800)))

    def test_nv12_capture_and_speed_priority(self):
        command = self.command({})
        self.assertEqual(command[command.index("-pixel_format") + 1], "nv12")
        self.assertLess(command.index("-pixel_format"), command.index("-i"))
        self.assertEqual(command[command.index("-prio_speed") + 1], "1")
        rh.VT_PRIO_SPEED = False  # (an FFmpeg without the option)
        self.assertNotIn("-prio_speed", self.command({}))
        rh.IS_INTEL_MAC = False  # Apple silicon: unchanged
        command = self.command({})
        self.assertNotIn("-pixel_format", command)
        self.assertNotIn("-prio_speed", command)


class SilentSpeakers(unittest.TestCase):
    """[2026.12.03.2] Nothing playing: silent frames keep the audio stream steady."""

    def test_silence_follows_the_clock_two_frames_behind(self):
        track = rh.SpeakerLoopbackTrack.__new__(rh.SpeakerLoopbackTrack)
        sent = []
        track.publish = sent.append
        track.filled, track.last_fill = 0, None
        n = track.SAMPLES
        silence = bytes(n * 4)
        # 80 ms on the clock since the last frame: frames up to 2 behind it go out
        pts = track.fill_silence(0, 4 * n, silence)
        self.assertEqual(pts, 2 * n)
        self.assertEqual([frame[0] for frame in sent], [0, n])
        self.assertTrue(all(frame[1] == silence for frame in sent))
        # 20 ms later: one more frame, never closer to the clock than 2 frames
        sent.clear()
        self.assertEqual(track.fill_silence(pts, 5 * n, silence), 3 * n)
        self.assertEqual(len(sent), 1)
        self.assertEqual(track.fill_silence(3 * n, 5 * n, silence), 3 * n)
        # a stall (a device reopened): no burst of old frames, it carries on from now
        sent.clear()
        self.assertEqual(track.fill_silence(3 * n, 500 * n, silence), 498 * n)
        self.assertEqual(sent, [])
        self.assertEqual(track.filled, 3)


class OneWindow(unittest.TestCase):
    """[2026.12.03.3] The log in the host window, the internet line and Update."""

    def test_log_keeps_whole_lines_with_a_time(self):
        log = rh.HostLog()
        log.add("[video] one\n[video] tw")
        lines, seen = log.since(0)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].endswith("[video] one"))
        log.add("o\n\n")
        lines, seen2 = log.since(seen)
        self.assertEqual([line[9:] for line in lines], ["[video] two", ""])
        self.assertEqual(log.since(seen2), ([], seen2))

    def test_internet_line(self):
        saved, rh.IS_MAC = rh.IS_MAC, False  # (a Windows host's line)
        self.addCleanup(setattr, rh, "IS_MAC", saved)
        folder = Path(tempfile.mkdtemp())
        config, state = folder / "pi_internet.json", folder / "internet.json"
        line = lambda: rh.internet_route_text(now=1000, state_path=state, config_path=config)
        self.assertIn("no backup", line())
        config.write_text("{}")
        self.assertIn("isn't running", line())
        state.write_text(json.dumps({"direct": "up", "viaPi": False, "at": 995}))
        self.assertIn("direct", line())
        self.assertIn("standby", line())
        state.write_text(json.dumps({"direct": "down", "why": "new connections fail", "viaPi": True, "at": 995}))
        self.assertIn("THROUGH THE PI", line())
        state.write_text(json.dumps({"direct": "down", "viaPi": True, "at": 900}))
        self.assertIn("isn't running", line(), "an old state file isn't trusted")
        self.assertIn("Turn the Pi backup on", line())
        # [2026.12.14] forced, and why the Pi isn't answering
        state.write_text(json.dumps({"direct": "up", "viaPi": True, "forced": True, "at": 995}))
        self.assertIn("THROUGH THE PI (forced)", line())
        state.write_text(json.dumps({"direct": "up", "viaPi": False, "forced": True, "pi": False,
                                     "piWhy": "no answer from 192.168.1.40", "at": 995}))
        self.assertIn("isn't answering: no answer from 192.168.1.40", line())
        (folder / "backup-off.json").write_text("{}")
        self.assertIn("turned off", line())

    def test_internet_backup_buttons(self):
        # [2026.12.14] Turn the Pi backup on/off, Force through the Pi now
        folder = Path(tempfile.mkdtemp())
        started = []
        rh.internet_backup(True, folder, start=lambda: started.append(1))
        self.assertEqual(started, [1], "on starts the watcher")
        (folder / "internet.json").write_text(json.dumps({"at": time.time()}))
        rh.internet_backup(True, folder, start=lambda: started.append(1))
        self.assertEqual(started, [1], "not a second one while it runs")
        rh.internet_force(True, folder)
        self.assertTrue(rh.internet_force(None, folder))
        rh.internet_backup(False, folder)
        self.assertTrue((folder / "backup-off.json").exists())
        self.assertFalse(rh.internet_force(None, folder), "off stops forcing too")
        rh.internet_backup(True, folder, start=lambda: started.append(1))
        self.assertFalse((folder / "backup-off.json").exists())

    def test_restart_command_waits_for_the_port(self):
        command = rh.restart_command(["--x", "--wait-for-host"], executable="python3")
        self.assertEqual(command[1:], [str(Path(rh.__file__).resolve()), "--x", "--wait-for-host"])


class HostSkipsStun(unittest.TestCase):
    """[2026.12.03] The internet backup watcher says the PC's internet is down."""
    def test_host_reads_the_watchers_state(self):
        path = os.path.join(tempfile.mkdtemp(), "internet.json")
        self.assertFalse(rh.pc_internet_down(path))
        with open(path, "w") as f:
            json.dump({"direct": "down", "at": 1000}, f)
        self.assertTrue(rh.pc_internet_down(path, now=1010))
        self.assertFalse(rh.pc_internet_down(path, now=1100), "an old note (watcher stopped) doesn't count")
        with open(path, "w") as f:
            json.dump({"direct": "up", "at": 1000}, f)
        self.assertFalse(rh.pc_internet_down(path, now=1010))


class Turning(unittest.TestCase):
    def test_screen_messages_reach_the_session(self):
        seen = []
        rh.handle_control_message(Channel(), json.dumps({"type": "screen", "screen": {"width": 2622, "height": 1206}}),
                                  resize=seen.append)
        rh.handle_control_message(Channel(), json.dumps({"type": "screen", "screen": "bad"}), resize=seen.append)
        self.assertEqual(seen, [{"width": 2622, "height": 1206}])

    def test_the_receivers_other_sizes_are_checked(self):
        self.assertEqual(rh.receiver_modes({"modes": [[1206, 2622], [2622, 1206], [99, 7], "x", [1.5, 2]]}),
                         [[1206, 2622], [2622, 1206]])
        self.assertEqual(rh.receiver_modes(None), [])

    def test_the_track_waits_for_the_new_capture_while_the_display_changes(self):
        class Source:
            def __init__(self, packets=None):
                self._queue = asyncio.Queue()
                self.packets = list(packets or [])

            async def recv(self):
                if not self.packets:
                    raise rh.MediaStreamError()
                return self.packets.pop(0)

        async def run():
            track = rh.LatestH264Track(Source())
            track.holding = True
            first = Packet(b"\x00\x00\x00\x01\x65\x88")
            waiting = asyncio.create_task(track.recv())
            await asyncio.sleep(0.05)
            self.assertFalse(waiting.done(), "the old capture ending does not end the stream")
            track.replace_source(Source([Packet(b"\x00\x00\x00\x01\x41\x9a")]), first)
            self.assertIs(await asyncio.wait_for(waiting, 1), first)
            track.holding = False
            await track.recv()
            with self.assertRaises(rh.MediaStreamError):
                await track.recv()
        asyncio.run(run())


class EndToEndLatency(unittest.TestCase):
    def test_frames_are_listed_with_the_rtp_timestamps_aiortc_sends(self):
        class Source:
            def __init__(self, packets):
                self._queue = asyncio.Queue()
                self.packets = packets

            async def recv(self):
                return self.packets.pop(0)

        class Sender:  # aiortc keeps the last RTP timestamp it sent here
            _RTCRtpSender__rtp_timestamp = 0

        origin = 0xFFFFFF00  # (wraps past 2**32)
        packets = []
        for i in range(4):
            packet = Packet(b"\x00\x00\x00\x01\x41\x9a")
            packet.pts, packet.time_base = 1500 * i, rh.fractions.Fraction(1, 90000)
            packets.append(packet)

        async def run():
            track = rh.LatestH264Track(Source(packets))
            track.sender = Sender()
            for _ in range(4):
                packet = await track.recv()
                # aiortc sends the frame: origin + pts
                Sender._RTCRtpSender__rtp_timestamp = (origin + packet.pts) & 0xFFFFFFFF
            return track

        track = asyncio.run(run())
        stamps = track.take_stamps()
        # The origin is known from the second frame on.
        self.assertEqual([s[0] for s in stamps], [(origin + 1500 * i) & 0xFFFFFFFF for i in (1, 2, 3)])
        self.assertTrue(all(s[2] >= rh.HOST_PIPELINE_BASE_MS for s in stamps))
        self.assertEqual(track.take_stamps(), [], "each frame is sent once")

    def test_pongs_carry_the_host_clock_and_new_frames(self):
        channel = Channel()

        class Track:
            def take_stamps(self):
                return [[123, 1000.0, 6.0]]

            def queued(self):
                return 0

            peak_queue = skipped = 0

            def sent_rate(self):
                return 60.0

        rh.handle_control_message(channel, json.dumps({"type": "ping", "id": 7}), track=Track())
        pong = next(m for m in channel.sent if m["type"] == "pong")
        self.assertEqual(pong["id"], 7)
        self.assertAlmostEqual(pong["ht"] / 1000, rh.time.time(), delta=5)
        self.assertIn({"type": "frames", "f": [[123, 1000.0, 6.0]]}, channel.sent)


class Relay(unittest.TestCase):
    def setUp(self):
        self.saved = rh.TURN_FILE
        rh.TURN_FILE = Path(tempfile.mkdtemp()) / "remote_turn.json"

    def tearDown(self):
        rh.TURN_FILE = self.saved

    def test_settings(self):
        self.assertIsNone(rh.load_turn_config())
        self.assertFalse(rh.turn_configured())
        rh.TURN_FILE.write_bytes(b"\xef\xbb\xbf" + json.dumps(
            {"cloudflareKeyId": "a" * 32, "cloudflareApiToken": "secret"}).encode())
        self.assertEqual(rh.load_turn_config(), {"cloudflare": ("a" * 32, "secret")})
        self.assertEqual(rh.turn_summary(), "Cloudflare TURN for receivers")
        rh.TURN_FILE.write_text(json.dumps({"cloudflareKeyId": "a" * 32}))
        with self.assertRaises(ValueError):
            rh.load_turn_config()
        self.assertFalse(rh.turn_configured())
        rh.TURN_FILE.write_text(json.dumps({"iceServers": [
            {"urls": "turn:pi.example.com:3478", "username": "u", "credential": "c"}]}))
        self.assertEqual(rh.load_turn_config(), {"static": [
            {"urls": ["turn:pi.example.com:3478"], "username": "u", "credential": "c"}]})

    def test_cloudflare_logins_skip_port_53(self):
        seen = {}

        class Reply:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return json.dumps({"iceServers": [
                    {"urls": ["stun:stun.cloudflare.com:3478", "stun:stun.cloudflare.com:53"]},
                    {"urls": ["turn:turn.cloudflare.com:3478?transport=udp",
                              "turn:turn.cloudflare.com:53?transport=udp",
                              "turns:turn.cloudflare.com:443?transport=tcp"],
                     "username": "u", "credential": "c"}]}).encode()

        def opener(request, timeout):
            seen["url"], seen["auth"] = request.full_url, request.headers["Authorization"]
            seen["body"] = json.loads(request.data)
            return Reply()

        servers = rh.fetch_cloudflare_ice("k" * 32, "token", opener=opener)
        self.assertEqual(seen["url"], "https://rtc.live.cloudflare.com/v1/turn/keys/" + "k" * 32 +
                         "/credentials/generate-ice-servers")
        self.assertEqual(seen["auth"], "Bearer token")
        self.assertEqual(seen["body"], {"ttl": rh.TURN_TTL})
        self.assertEqual(servers, [{"urls": ["stun:stun.cloudflare.com:3478"]},
                                   {"urls": ["turn:turn.cloudflare.com:3478?transport=udp",
                                             "turns:turn.cloudflare.com:443?transport=tcp"],
                                    "username": "u", "credential": "c"}])


class PiRelay(unittest.TestCase):
    SECRET = "ab" * 32

    def setUp(self):
        self.saved = rh.TURN_FILE, rh.RTCIceServer, rh.pi_turn_answers
        rh.TURN_FILE = Path(tempfile.mkdtemp()) / "remote_turn.json"
        rh.RTCIceServer = lambda **fields: fields

    def tearDown(self):
        rh.TURN_FILE, rh.RTCIceServer, rh.pi_turn_answers = self.saved

    def write(self, data):
        rh.TURN_FILE.write_text(json.dumps(data))

    def test_settings_keep_both_relays(self):
        self.write({"cloudflareKeyId": "a" * 32, "cloudflareApiToken": "t",
                    "piTurn": {"urls": ["turn:192.168.1.30:3490?transport=udp"], "secret": self.SECRET}})
        config = rh.load_turn_config()
        self.assertEqual(config["pi"], {"urls": ["turn:192.168.1.30:3490?transport=udp"], "secret": self.SECRET})
        self.assertIn("cloudflare", config)
        self.assertEqual(rh.turn_summary(), "Cloudflare TURN for receivers + Pi relay 192.168.1.30 for this PC")
        self.write({"piTurn": {"urls": ["turn:192.168.1.30:3490"], "secret": "short"}})
        with self.assertRaises(ValueError):
            rh.load_turn_config()

    def test_a_pi_relay_alone_is_for_the_host_only(self):
        self.write({"piTurn": {"urls": ["turn:192.168.1.30:3490?transport=udp"], "secret": self.SECRET},
                    "partyTurn": False})
        self.assertFalse(rh.turn_configured(), "receivers can't reach a home-only relay")
        servers, relay = asyncio.run(rh.current_ice_servers())
        self.assertEqual((servers, relay), (rh.STUN_SERVERS, False))

    # [2026.12.15.1] the receiver's relay from the D&K party server
    def test_with_a_pi_relay_receivers_get_the_party_servers_relay(self):
        self.write({"piTurn": {"urls": ["turn:192.168.1.30:3490?transport=udp"], "secret": self.SECRET}})
        config = rh.load_turn_config()
        self.assertEqual(config["party"], {"url": rh.PARTY_TURN_URL, "secret": self.SECRET})
        self.assertTrue(rh.turn_configured())
        self.assertIn("from the D&K party server", rh.turn_summary())
        self.write({"piTurn": {"urls": ["turn:192.168.1.30:3490?transport=udp"], "secret": self.SECRET},
                    "cloudflareKeyId": "a" * 32, "cloudflareApiToken": "t"})
        self.assertNotIn("party", rh.load_turn_config(), "its own Cloudflare key wins")

    def test_party_requests_are_signed_with_the_pi_relays_secret(self):
        import hashlib, hmac
        seen = {}

        class Reply:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return json.dumps({"iceServers": [{"urls": ["turn:turn.cloudflare.com:3478?transport=udp",
                                                            "turn:turn.cloudflare.com:53"],
                                                   "username": "u", "credential": "c"}],
                                   "pi": "192.168.4.44", "reach": True, "ttl": 43200}).encode()

        def opener(request, timeout):
            seen["url"], seen["body"] = request.full_url, json.loads(request.data)
            return Reply()

        party = {"url": rh.PARTY_TURN_URL, "secret": self.SECRET}
        servers, data, lan = rh.fetch_party_ice(party, "", opener=opener, now=1000)
        self.assertEqual(seen["url"], rh.PARTY_TURN_URL)
        self.assertEqual(seen["body"], {"t": 1000, "sig": hmac.new(self.SECRET.encode(), b"dk-remote-turn:1000",
                                                                  hashlib.sha256).hexdigest()})
        self.assertEqual(servers, [{"urls": ["turn:turn.cloudflare.com:3478?transport=udp"],
                                    "username": "u", "credential": "c"}])
        self.assertEqual((data["pi"], data["reach"]), ("192.168.4.44", True))

    def test_party_logins_are_kept_and_the_pi_is_followed(self):
        self.write({"piTurn": {"urls": ["turn:192.168.5.161:3490?transport=udp"], "secret": self.SECRET}})
        internet = rh.TURN_FILE.parent / "pi_internet.json"
        internet.write_text(json.dumps({"proxy": "192.168.5.161:3128"}))
        asked = []
        saved_fetch = rh.fetch_party_ice

        def fetch(party, pi_host, **kw):
            asked.append(pi_host)
            return ([{"urls": ["turn:t:3478"], "username": "u", "credential": "c"}],
                    {"pi": "192.168.4.44", "reach": False, "ttl": 43200}, "192.168.4.67")

        rh.fetch_party_ice = fetch
        rh.pi_turn_answers = lambda url: url == "turn:192.168.4.44:3490?transport=udp"
        saved_follow = rh.follow_pi
        rh.follow_pi = lambda host, config: saved_follow(host, config, internet_file=internet)
        rh.PARTY_STATE.update(note="", until=0.0, servers=None, failed=0.0)
        try:
            servers, relay = asyncio.run(rh.current_ice_servers())
            self.assertTrue(relay)
            self.assertEqual(servers[-1]["username"], "u")
            self.assertEqual(servers[0], rh.STUN_SERVERS[0])
            self.assertEqual(asked, ["192.168.5.161"])
            self.assertEqual(json.loads(rh.TURN_FILE.read_text())["piTurn"]["urls"],
                             ["turn:192.168.4.44:3490?transport=udp"], "the Pi moved")
            self.assertEqual(json.loads(internet.read_text())["proxy"], "192.168.4.44:3128")
            self.assertIn("pi_moved.ps1 -Address 192.168.4.44", rh.PARTY_STATE["note"], "it can't reach this PC")
            asyncio.run(rh.current_ice_servers())
            self.assertEqual(len(asked), 1, "kept until an hour before it ends")
            # a Pi that doesn't answer at the new address: nothing changes
            self.assertFalse(saved_follow("192.168.9.9", rh.load_turn_config(), internet_file=internet))
            self.assertEqual(json.loads(internet.read_text())["proxy"], "192.168.4.44:3128")
        finally:
            rh.fetch_party_ice, rh.follow_pi = saved_fetch, saved_follow
            rh.PARTY_STATE.update(note="", until=0.0, servers=None, failed=0.0)

    def test_logins_match_coturn_shared_secret_auth(self):
        import base64, hashlib, hmac
        username, credential = rh.pi_turn_login({"secret": self.SECRET}, now=1000, ttl=60)
        self.assertEqual(username, "1060:dkremote")
        expected = base64.b64encode(hmac.new(self.SECRET.encode(), b"1060:dkremote", hashlib.sha1).digest()).decode()
        self.assertEqual(credential, expected)

    def test_host_uses_the_pi_only_when_it_answers(self):
        self.write({"piTurn": {"urls": ["turn:192.168.1.30:3490?transport=udp"], "secret": self.SECRET}})
        rh.pi_turn_answers = lambda url: False
        servers, via_pi = rh.host_ice_servers()
        self.assertEqual((len(servers), via_pi), (1, False))
        rh.pi_turn_answers = lambda url: True
        servers, via_pi = rh.host_ice_servers()
        self.assertTrue(via_pi)
        self.assertEqual(servers[1]["urls"], "turn:192.168.1.30:3490?transport=udp")
        self.assertTrue(servers[1]["username"].endswith(":dkremote"))

    def test_stun_probe(self):
        import socket, threading
        server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        server.bind(("127.0.0.1", 0))
        port = server.getsockname()[1]

        def answer():
            data, address = server.recvfrom(2048)
            server.sendto(b"\x01\x01\x00\x00" + data[4:20], address)

        thread = threading.Thread(target=answer)
        thread.start()
        rh.PI_TURN_CHECK.update(at=0.0, ok=False, url=None)

        self.assertTrue(self.saved[2](f"turn:127.0.0.1:{port}"))
        thread.join()
        server.close()
        rh.PI_TURN_CHECK.update(at=0.0, ok=False, url=None)
        self.assertFalse(self.saved[2](f"turn:127.0.0.1:{port}", timeout=0.2))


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


class HostChecks(unittest.TestCase):
    """[2026.12.16.1] /diag: the PC's own checks for the receiver's Check for problems."""

    def run_diag(self, secret, sessions=None, turn=None, pi_up=True, internet=True):
        saved = {name: getattr(rh, name) for name in ("select_capture_display", "load_turn_config",
                 "current_ice_servers", "pi_turn_answers", "internet_watcher_running", "pc_internet_down", "sessions")}
        saved_web, saved_connect = rh.web.json_response, rh.socket.create_connection

        class Reach:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def connect(*args, **kwargs):
            if not internet:
                raise OSError("unreachable")
            return Reach()

        async def ice_servers():
            return [], bool(turn)
        try:
            rh.web.json_response = lambda data, status=200, headers=None: (status, data)
            rh.socket.create_connection = connect
            rh.select_capture_display = lambda: {"width": 1920, "height": 1080, "name": "test"}
            rh.load_turn_config = lambda: turn
            rh.current_ice_servers = ice_servers
            rh.pi_turn_answers = lambda url, timeout=0.6: pi_up
            rh.internet_watcher_running = lambda: False
            rh.pc_internet_down = lambda: False
            rh.sessions = sessions or {}
            request = types.SimpleNamespace(method="POST", headers={"X-Remote-Secret": secret})
            return asyncio.run(rh.diag(request))
        finally:
            rh.web.json_response, rh.socket.create_connection = saved_web, saved_connect
            for name, value in saved.items():
                setattr(rh, name, value)

    def test_needs_the_access_code(self):
        status, data = self.run_diag("wrong")
        self.assertEqual(status, 403)

    def test_reports_each_check(self):
        status, data = self.run_diag(rh.SECRET)
        self.assertEqual(status, 200)
        names = {c["name"]: c for c in data["checks"]}
        self.assertEqual(data["hostBuild"], rh.BUILD_VERSION)
        self.assertTrue(names["Capture display"]["ok"])
        self.assertIn("1920 x 1080", names["Capture display"]["detail"])
        self.assertIsNone(names["Streams"]["ok"])
        self.assertIsNone(names["Pi relay (for this PC)"]["ok"])
        self.assertTrue(names["Reach the internet from this PC"]["ok"])

    def test_a_silent_pi_relay_and_no_internet_are_problems(self):
        turn = {"pi": {"urls": ["turn:192.168.4.44:3490"]}}
        status, data = self.run_diag(rh.SECRET, turn=turn, pi_up=False, internet=False)
        names = {c["name"]: c for c in data["checks"]}
        self.assertFalse(names["Pi relay (for this PC)"]["ok"])
        self.assertIn("not answering", names["Pi relay (for this PC)"]["detail"])
        self.assertFalse(names["Reach the internet from this PC"]["ok"])

    def test_a_stream_that_is_not_connected_is_a_problem(self):
        pc = types.SimpleNamespace(connectionState="failed", iceConnectionState="failed")
        pipeline = types.SimpleNamespace(restarts=0, rate=None)
        sessions = {"a": {"pc": pc, "pipeline": pipeline, "track": None, "selected": {"width": 800, "height": 600},
                          "last_activity": time.monotonic()}}
        status, data = self.run_diag(rh.SECRET, sessions=sessions)
        stream = [c for c in data["checks"] if c["name"] == "Stream 1"][0]
        self.assertFalse(stream["ok"])
        self.assertIn("WebRTC failed", stream["detail"])


if __name__ == "__main__":
    unittest.main()
