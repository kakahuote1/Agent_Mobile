"""Run the unmodified Java bridge and Python transport over real pipes with a fake UI."""

import io
import os
import time
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from Agent_Mobile.common import CaptureChanged, Halt, Lost
from Agent_Mobile.device import Adb
from Agent_Mobile.engine import Engine, Step
from Agent_Mobile.metrics import measured

ROOT = Path(__file__).resolve().parents[1]
JSON = Path(
    os.environ.get(
        "ANDROID_TEST_JSON_JAR",
        Path.home() / ".m2/repository/org/json/json/20260522/json-20260522.jar",
    )
)
JAVAC = shutil.which("javac")
BODY = "fixture.notes:id/body"


class ShellOutput(io.RawIOBase):
    """Emulate an ADB path that inserts CRs into every LF, including pixels."""

    def __init__(self, pipe, ending):
        self.pipe, self.ending = pipe, ending

    def readable(self):
        return True

    def readinto(self, buf):
        data = self.pipe.read1(len(buf) // len(self.ending))
        data = data.replace(b"\n", self.ending)
        buf[: len(data)] = data
        return len(data)

    def close(self):
        self.pipe.close()
        super().close()


@unittest.skipUnless(
    JAVAC and JSON.is_file(),
    "Optional JVM test requires javac and an org.json jar (ANDROID_TEST_JSON_JAR)",
)
class BridgeProtocol(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        (ROOT / "tmp").mkdir(exist_ok=True)
        scratch = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        cls.addClassCleanup(scratch.cleanup)
        compiler = Path(JAVAC).resolve()
        java = compiler.with_name("java" + compiler.suffix)
        subprocess.run(
            [
                compiler,
                "-J-Xmx96m",
                "--release",
                "8",
                "-proc:none",
                "-encoding",
                "UTF-8",
                "-cp",
                JSON,
                "-d",
                scratch.name,
                ROOT / "android/AgentMobileBridge.java",
                *sorted((ROOT / "tests/jvm").glob("*.java")),
            ],
            check=True,
            timeout=30,
        )
        cls.cmd = [
            java,
            "-Xmx64m",
            "-cp",
            os.pathsep.join([scratch.name, str(JSON)]),
            "Main",
        ]

    def setUp(self):
        adb = Adb(adb="unused-adb")
        adb.run = Mock(return_value=b"emulator-5588 device transport_id:121\n")
        self.engine = Engine(adb)
        self.addCleanup(self.engine.shutdown)
        popen = subprocess.Popen

        def spawn(cmd, **kwargs):
            self.assertEqual(cmd[-1], "fixture.notes")
            command = list(self.cmd)
            if self._testMethodName.startswith("test_active_"):
                command.insert(1, "-Dtest.active=true")
            if self._testMethodName.startswith("test_active_native"):
                command.insert(1, "-Dtest.scroll=true")
            if self._testMethodName.startswith("test_active_unsupported_capture"):
                command.insert(1, "-Dtest.bad_format=true")
            if "texture" in self._testMethodName:
                command.insert(1, "-Dtest.texture=true")
            proc = popen(command, **kwargs)
            if self._testMethodName.startswith("test_active_crlf"):
                ending = (
                    b"\r\r\n" if self._testMethodName.endswith("twice") else b"\r\n"
                )
                if self._testMethodName.endswith("unknown"):
                    ending = b"\r\r\r\n"
                proc.stdout = io.BufferedReader(ShellOutput(proc.stdout, ending))
            return proc

        # No real device, jar deployment, or ADB process.
        with (
            patch("Agent_Mobile.device.JAR", ROOT / "android/AgentMobileBridge.java"),
            patch("Agent_Mobile.device.subprocess.Popen", side_effect=spawn),
        ):
            self.page = self.engine.connect("emulator-5588", "fixture.notes")
        self.link = self.engine.link

    def test_active_region_binary_pipe(self):
        from Agent_Mobile.pixels import Frame
        from Agent_Mobile.vision import window
        from PIL import Image

        def capture():
            page, frame = self.engine.observe(
                self.engine.sid, screenshot=True, capture_region=[50, 75, 165, 180]
            )
            self.assertIsInstance(frame, Frame)
            self.assertEqual(frame.image.size, (115, 105))
            self.assertEqual(frame.image.getpixel((1, 1)), (51, 76, 127, 255))
            pic, meta = window(frame, page["size"], [50, 75, 165, 180], 92)
            self.assertEqual(meta["origin"], [50, 75])
            self.assertEqual(Image.open(io.BytesIO(pic)).size, (92, 84))
            self.assertEqual(frame.image.size, (115, 105))
            return page

        for _ in range(2):
            info = measured(capture, {}, time.perf_counter())["timing"]
            self.assertEqual(info["region_frames"], 1)
            self.assertNotIn("escaped_frames", info)
            self.assertLess(info["capture_bytes"], 115 * 105 * 4)
            self.assertIn("encode_us", info)
            self.assertEqual(info["bridge_calls"], 3)
        self.assertEqual(
            self.link.request({"op": "observe"})["package"], "fixture.notes"
        )

    def test_active_crlf_region(self):
        sid = self.engine.sid
        for box in ([49, 1753, 259, 1972], [0, 1744, 1080, 2184]):
            page, frame = measured(
                lambda: self.engine.observe(sid, screenshot=True, capture_region=box),
                {},
                time.perf_counter(),
            )
            left, top, right, bottom = box
            expected = bytes(
                channel & 255
                for y in range(top, bottom)
                for x in range(left, right)
                for channel in (x, y, x + y, 255)
            )
            self.assertEqual(frame.image.tobytes(), expected)
            self.assertEqual(page["timing"]["bridge_calls"], 3)
            self.assertEqual(page["timing"]["escaped_frames"], 1)
            self.assertEqual(page["timing"]["region_frames"], 1)
            self.assertEqual(self.engine.sid, sid)
            self.assertEqual(
                self.link.request({"op": "observe"})["package"], "fixture.notes"
            )

    def test_active_crlf_region_twice(self):
        self.test_active_crlf_region()

    def test_active_crlf_unknown(self):
        self.link.screenshot = Mock(return_value=b"legacy")
        sid = self.engine.sid
        self.assertFalse(self.link.fast_pixels)
        self.assertEqual(self.engine.observe(sid, screenshot=True)[1], b"legacy")
        self.assertEqual(self.engine.observe(sid)[0]["session"], sid)

    def _check_texture(self, escaped):
        sid = self.engine.sid
        box = [0, 410, 1080, 850]
        page, frame = measured(
            lambda: self.engine.observe(sid, screenshot=True, capture_region=box),
            {},
            time.perf_counter(),
        )
        stats = page["timing"]
        self.assertGreater(stats["capture_bytes"], 4 * 65536)
        if escaped:
            self.assertGreater(stats["escape_bytes"], 0)
            self.assertLess(stats["escape_bytes"], stats["capture_bytes"] * 0.02)
        else:
            self.assertNotIn("escaped_frames", stats)
        # Both sides of texture boundaries and rows spanning output chunks.
        for y in range(0, 440, 7):
            for x in (0, 19, 20, 63, 64, 1025, 1079):
                row = y + box[1]
                if x % 64 < 20:
                    word = ((x + row * 1080) * 0x6D2B79F5) & 0xFFFFFFFF
                    rgb = (word ^ (word >> 15)) * 0x45D9F3B
                    expected = (rgb & 255, (rgb >> 8) & 255, (rgb >> 16) & 255)
                else:
                    expected = (x & 255, row & 255, (x + row) & 255)
                self.assertEqual(frame.image.getpixel((x, y)), (*expected, 255))
        self.assertEqual(self.engine.observe(sid)[0]["session"], sid)

    def test_active_texture(self):
        self._check_texture(False)

    def test_active_crlf_texture(self):
        self._check_texture(True)

    def test_active_crlf_bad_body_falls_back_and_keeps_session(self):
        from Agent_Mobile import pixels

        sid = self.engine.sid
        read = pixels.read_frame

        def damage(*args):
            body, size = read(*args)
            return b"bad" + body[3:], size

        self.link.screenshot = Mock(return_value=b"legacy")
        with patch.object(pixels, "read_frame", side_effect=damage) as wire:
            page, result = measured(
                lambda: self.engine.observe(
                    sid, screenshot=True, capture_region=[30, 20, 300, 315]
                ),
                {},
                time.perf_counter(),
            )
            self.assertEqual(result, b"legacy")
            self.assertEqual(page["timing"]["fallback_corrupt"], 1)
            self.assertGreater(page["timing"]["fallback_bytes"], 0)
            self.assertFalse(self.link.fast_pixels)
            self.assertEqual(self.engine.observe(sid, screenshot=True)[1], b"legacy")
            wire.assert_called_once()
            self.assertEqual(self.link.screenshot.call_count, 2)
        self.assertIs(self.engine.link, self.link)
        self.assertEqual(self.engine.observe(sid)[0]["session"], sid)

    def test_active_unsupported_capture_png_failure_is_local(self):
        sid = self.engine.sid
        orig = self.link.adb.run

        def fail_png(*args, **kwargs):
            if "exec-out" in args:
                raise Lost("exec-out failed")
            return orig(*args, **kwargs)

        with patch.object(self.link.adb, "run", side_effect=fail_png):
            with self.assertRaisesRegex(Halt, "PNG capture failed"):
                self.engine.observe(sid, screenshot=True)
        self.assertIsNone(self.engine.frame)
        self.assertIs(self.engine.link, self.link)
        self.assertEqual(self.engine.observe(sid)[0]["session"], sid)

    def test_active_unsupported_capture_rechecks_page_before_png(self):
        self.link.screenshot = Mock()
        request = self.link.request

        def changed(cmd):
            result = request(cmd)
            if cmd["op"] == "observe":
                result["window"] += 1
            return result

        with patch.object(self.link, "request", side_effect=changed):
            with self.assertRaises(CaptureChanged):
                self.link.capture(self.engine.raw, [10, 10, 300, 190])
        self.link.screenshot.assert_not_called()

    def test_active_bad_terminator_never_replays_or_falls_back(self):
        from Agent_Mobile import pixels

        self.link.screenshot = Mock()
        with patch.object(pixels, "read_frame", side_effect=ValueError("bad trailer")):
            with self.assertRaises(Lost):
                self.engine.observe(self.engine.sid, screenshot=True)
        self.link.screenshot.assert_not_called()
        self.assertIsNone(self.engine.link)

    def test_active_damage_during_visual_verification_sends_one_tap(self):
        from PIL import Image
        from Agent_Mobile import pixels

        png = io.BytesIO()
        Image.new("RGB", (1080, 2200), "black").save(png, format="PNG")
        self.link.screenshot = Mock(return_value=png.getvalue())
        original = pixels.read_frame
        frames = 0

        def break_after_tap(*args):
            nonlocal frames
            body, size = original(*args)
            frames += 1
            return (body if frames == 1 else b"bad"), size

        with (
            patch.object(pixels, "read_frame", side_effect=break_after_tap),
            patch.object(self.link, "request", wraps=self.link.request) as request,
        ):
            result = self.flow(
                dict(
                    op="tap",
                    text="保存",
                    until="已保存",
                    verify="visual",
                    verify_region=[50, 75, 165, 180],
                    settle_ms=0,
                )
            )
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["completed"][0]["effect"], "visual_change")
        self.assertEqual(frames, 2)
        self.assertEqual(self.link.screenshot.call_count, 2)
        calls = [c.args[0]["op"] for c in request.call_args_list]
        self.assertEqual(calls.count("tap"), 1)
        self.assertEqual(result["metrics"]["inputs_confirmed"], 1)

    def test_active_unsupported_capture_falls_back_once(self):
        self.link.screenshot = Mock(return_value=b"legacy")
        for _ in range(2):
            page, frame = self.engine.observe(
                self.engine.sid, screenshot=True, capture_region=[1, 1, 11, 11]
            )
            self.assertEqual(frame, b"legacy")
            self.assertFalse(self.link.fast_pixels)
        self.assertEqual(self.link.screenshot.call_count, 2)

    def flow(self, *steps):
        return self.engine.run(
            self.page["session"], self.page["frame"], [Step(**s) for s in steps]
        )

    def test_streamed_unicode_and_edit_notification(self):
        self.assertEqual(self.engine.raw["reader"], "selector")
        value = '中文"\\🙂\n' * 600
        result = self.flow(
            dict(
                op="fill", resource=BODY, value=value, notify_edit=True, until="已编辑"
            ),
            dict(op="read", resource=BODY, limit=4096),
            dict(op="read", resource=BODY, offset=236, limit=37),
            dict(op="tap", text="已编辑", until="已保存"),
            dict(op="assert", until="已保存"),
        )
        self.assertTrue(result["ok"], result.get("reason"))
        self.assertEqual(result["completed"][1]["read"]["text"], value)
        self.assertEqual(result["completed"][2]["read"]["text"], value[236:273])
        self.assertEqual(result["screen"]["nodes"][0]["text_length"], len(value))
        self.assertEqual(self.engine.raw["window"], 2)
        self.engine.shutdown()
        self.assertEqual(self.link.proc.returncode, 0)

    def test_compact_frame_does_not_skip_validation(self):
        before = self.engine.raw
        again = self.engine._read()
        self.assertIs(before["nodes"], again["nodes"])
        self.assertTrue(self.link.inline)
        with patch.object(self.link, "request", wraps=self.link.request) as request:
            result = self.flow(dict(op="tap", text="保存", until="已保存"))
            self.assertTrue(result["ok"], result)
            self.assertEqual(
                [c.args[0]["op"] for c in request.call_args_list], ["observe", "tap"]
            )
        self.assertNotEqual(before["nodes"], self.engine.raw["nodes"])
        self.assertEqual(result["metrics"]["inputs_confirmed"], 1)
        self.assertEqual(result["metrics"]["observations"], 2)

    def test_two_request_reader_fallback(self):
        self.link.inline = False
        with patch.object(self.link, "request", wraps=self.link.request) as request:
            result = self.flow(dict(op="tap", text="保存", until="已保存"))
            self.assertTrue(result["ok"], result)
            self.assertEqual(
                [c.args[0]["op"] for c in request.call_args_list],
                ["observe", "tap", "observe"],
            )

    def test_guarded_tap_is_one_request(self):
        with patch.object(self.link, "request", wraps=self.link.request) as request:
            result = self.engine.run(
                self.page["session"],
                self.page["frame"],
                [Step(op="tap", text="保存", until="已保存")],
                assist=True,
            )
            self.assertTrue(result["ok"], result)
            self.assertEqual([c.args[0]["op"] for c in request.call_args_list], ["tap"])
            self.assertEqual(self.engine.raw["window"], 2)

    def test_guarded_tap_changed_reference_stops(self):
        cmd = self.engine._command(
            Step(op="fill", resource=BODY, value="变更"), self.engine.raw
        )
        self.assertTrue(self.link.request(cmd)["verified"])
        r = self.engine.run(
            self.page["session"],
            self.page["frame"],
            [Step(op="tap", ref=2)],
            assist=True,
        )
        self.assertFalse(r["ok"])
        self.assertEqual(r["last_input"], "no")
        self.assertEqual(self.engine._read()["window"], 1)

    def test_changed_page_resolves_label_before_dispatch(self):
        cmd = self.engine._command(
            Step(op="fill", resource=BODY, value="变更"), self.engine.raw
        )
        self.assertTrue(self.link.request(cmd)["verified"])
        r = self.engine.run(
            self.page["session"],
            self.page["frame"],
            [Step(op="tap", text="保存", until="已保存")],
            assist=True,
        )
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["metrics"]["inputs_confirmed"], 1)
        self.assertEqual(self.engine.raw["window"], 2)

    def test_active_guarded_swipe_combines_precheck(self):
        # Same gesture and page. Count real commands over the Java pipes.
        for assist, expected in [(False, 3), (True, 2)]:
            with patch.object(self.link, "request", wraps=self.link.request) as calls:
                result = self.engine.run(
                    self.engine.sid,
                    self.engine.frame,
                    [Step(op="swipe", xy=[500, 1450, 500, 640], when="保存")],
                    assist=assist,
                )
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["metrics"]["inputs_confirmed"], 1)
            actions = [c.args[0] for c in calls.call_args_list]
            self.assertEqual(len(actions), expected)
            self.assertEqual(sum(a["op"] == "swipe" for a in actions), 1)
            if assist:
                self.assertIn("requireRevision", actions[0])
                self.assertIn("stamp", actions[0])

    def test_active_native_ref_scroll_command(self):
        result = self.flow(
            dict(op="scroll", container_ref=2, when="保存", native=True, until="下一屏")
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["metrics"]["inputs_confirmed"], 1)
        self.assertEqual(self.engine.raw["nodes"][1]["text"], "下一屏")

    def test_active_touch_once_does_not_send_semantic_click(self):
        result = self.flow(
            dict(
                op="tap",
                text="保存",
                when="保存",
                touch=True,
                verify="change",
                timeout_ms=200,
                settle_ms=0,
            )
        )
        self.assertFalse(result["ok"], result)
        self.assertIn("Effect unverified", result["reason"])
        self.assertEqual(result["metrics"]["inputs_confirmed"], 1)
        self.assertEqual(
            self.link.request({"op": "observe"})["nodes"][1]["text"], "保存"
        )

    def test_active_native_scroll_and_trace(self):
        result = measured(self.flow_native, {}, time.perf_counter())
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["metrics"]["inputs_confirmed"], 1)
        trace = result["timing"]
        self.assertNotIn("gesture_steps", trace)
        self.assertIn("input_us", trace)
        self.assertIn("settle_ms", trace)
        self.assertEqual(self.engine.raw["nodes"][1]["text"], "下一屏")

    def flow_native(self):
        return self.flow(dict(op="scroll", when="保存", native=True, until="下一屏"))

    def test_active_swipe_sampling(self):
        for n in (16, 32, 55, 100):
            result = measured(
                lambda: self.engine.run(
                    self.engine.sid,
                    self.engine.frame,
                    [Step(op="swipe", when="保存", direction="up", gesture_steps=n)],
                    assist=True,
                ),
                {},
                time.perf_counter(),
            )
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["timing"]["gesture_steps"], n)
            self.assertEqual(result["timing"]["bridge_calls"], 2)

    def test_new_duplicate_never_dispatches(self):
        cmd = self.engine._command(
            Step(op="fill", resource=BODY, value="保存"), self.engine.raw
        )
        self.assertTrue(self.link.request(cmd)["verified"])
        r = self.engine.run(
            self.page["session"],
            self.page["frame"],
            [Step(op="tap", text="保存")],
            assist=True,
        )
        self.assertFalse(r["ok"])
        self.assertEqual(r["last_input"], "no")
        self.assertIn("Ambiguous", r["reason"])
        self.assertEqual(self.engine._read()["window"], 1)

    def test_window_and_page_guards(self):
        page = self.engine.raw
        cmd = self.engine._command(Step(op="point", xy=[125, 30], when="保存"), page)
        for field, message in [
            ("stamp", "view_changed"),
            ("window", "window_changed"),
            ("width", "layout_changed"),
            ("anchor", "guard_changed"),
        ]:
            with self.subTest(field=field), self.assertRaisesRegex(Halt, message):
                self.link.request(
                    {**cmd, field: 0 if field == "anchor" else cmd[field] + 1}
                )
        self.assertTrue(self.link.request(cmd)["sent"])

    def test_password_closes_connection(self):
        result = self.flow(
            dict(op="long_press", text="保存"), dict(op="tap", text="保存")
        )
        self.assertFalse(result["session_active"])
        self.assertIn("Password", result["reason"])
        self.assertEqual(result["stopped_at"], 1)
        self.assertEqual(result["last_input"], "yes")
        self.assertIsNone(self.engine.raw)

    def test_leave_target_closes_connection(self):
        result = self.flow(dict(op="back", when="保存"))
        self.assertFalse(result["session_active"])
        self.assertEqual(result["last_input"], "yes")
        self.assertIsNone(self.engine.link)

    def test_active_rechecks_foreground(self):
        self.assertEqual(self.engine.raw["reader"], "active")
        result = self.flow(dict(op="back", when="保存"))
        self.assertFalse(result["session_active"])
        self.assertEqual(result["last_input"], "yes")

    def test_active_rechecks_password(self):
        self.assertEqual(self.engine.raw["reader"], "active")
        result = self.flow(dict(op="long_press", text="保存"))
        self.assertIn("Password", result["reason"])
        self.assertIsNone(self.engine.link)

    def test_guarded_fill_read_and_verified_clear(self):
        for op, extra in [
            ("fill", {"value": "中文🙂"}),
            ("read", {}),
            ("clear", {}),
            ("read", {}),
        ]:
            with patch.object(self.link, "request", wraps=self.link.request) as request:
                r = self.engine.run(
                    self.engine.sid,
                    self.engine.frame,
                    [Step(op=op, resource=BODY, **extra)],
                    assist=True,
                )
                self.assertTrue(r["ok"], r)
                calls = [c.args[0]["op"] for c in request.call_args_list]
                self.assertEqual(calls, [op] if op != "clear" else ["observe", "clear"])
                if op == "read":
                    self.assertEqual(r["completed"][0]["read"]["text"], self.expected)
                else:
                    self.expected = extra.get("value", "")

    def test_read_revision_change_fails_old_ref(self):
        cmd = self.engine._command(
            Step(op="fill", resource=BODY, value="changed"), self.engine.raw
        )
        self.assertTrue(self.link.request(cmd)["verified"])
        r = self.engine.run(
            self.engine.sid, self.engine.frame, [Step(op="read", ref=1)], assist=True
        )
        self.assertFalse(r["ok"])
        self.assertEqual(r["last_input"], "no")
        self.assertEqual(r["metrics"]["inputs_confirmed"], 0)
