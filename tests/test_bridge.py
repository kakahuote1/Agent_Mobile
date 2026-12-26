"""Run the unmodified Java bridge and Python transport over real pipes with a fake UI."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from Agent_Mobile.common import Halt
from Agent_Mobile.device import Adb
from Agent_Mobile.engine import Engine, Step

ROOT = Path(__file__).resolve().parents[1]
JSON = Path(
    os.environ.get(
        "ANDROID_TEST_JSON_JAR",
        Path.home() / ".m2/repository/org/json/json/20260522/json-20260522.jar",
    )
)
JAVAC = shutil.which("javac")
BODY = "fixture.notes:id/body"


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
            return popen(command, **kwargs)

        # No real device, jar deployment, or ADB process.
        with (
            patch("Agent_Mobile.device.JAR", ROOT / "android/AgentMobileBridge.java"),
            patch("Agent_Mobile.device.subprocess.Popen", side_effect=spawn),
        ):
            self.page = self.engine.connect("emulator-5588", "fixture.notes")
        self.link = self.engine.link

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
