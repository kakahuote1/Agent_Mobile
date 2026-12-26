"""All transports are fakes. No commands are sent to ADB."""

import json
import time
import unittest
from unittest.mock import Mock
from zipfile import ZipFile

from Agent_Mobile.common import Halt
from Agent_Mobile.device import Adb, Bridge, inventory, JAR
from Agent_Mobile.demo import Demo
from Agent_Mobile.engine import Engine, Step

LIST = """List of devices attached
FAKE_USB device usb:2-1 model:offline_fake transport_id:3
127.0.0.1:16416 device model:virtual transport_id:7
emulator-5554 device product:fake transport_id:11
emulator-5556 offline transport_id:13
127.0.0.1:16448 unauthorized transport_id:15
192.0.2.1:5555 device transport_id:17
emulator-5558 device
"""


class Isolation(unittest.TestCase):
    def test_mode_selection(self):
        self.assertEqual(
            inventory(LIST), {"127.0.0.1:16416": "7", "emulator-5554": "11"}
        )
        self.assertEqual(inventory(LIST, "FAKE_USB"), {"FAKE_USB": "3"})
        self.assertEqual(inventory(LIST, "other"), {})
        self.assertNotIn(
            "emulator-5554", inventory(LIST + "emulator-5554 device transport_id:19\n")
        )

    def test_mode_is_not_a_tool_argument(self):
        for phone, other in (
            (None, "FAKE_USB"),
            ("FAKE_USB", "emulator-5554"),
            (None, "192.0.2.1:5555"),
            ("FAKE_USB", "another"),
        ):
            adb = Adb(phone, adb="fake")
            adb.run = Mock(side_effect=AssertionError("must reject before ADB"))
            with self.assertRaises(Halt):
                adb.connect(other, "demo.notes")
            adb.run.assert_not_called()

    def test_expired_usb_and_package(self):
        a = Adb("FAKE_USB", adb="fake")
        a.run = Mock(side_effect=AssertionError("unexpected command"))
        a.expires = 0
        with self.assertRaises(Halt):
            a.connect("FAKE_USB", "demo.notes")
        with self.assertRaises(Halt):
            a.connect("FAKE_USB", "a; whoami")
        with self.assertRaises(Halt):
            Adb("127.0.0.1:5555")
        with self.assertRaises(Halt):
            Adb("emulator-5554")

    def test_changed_transport_no_fallback(self):
        b = Bridge.__new__(Bridge)
        b.adb = Adb(adb="fake")
        b.adb.run = Mock(return_value=LIST.encode())
        b.serial = "emulator-5554"
        b.tid = "11"
        b.closed = False
        b.command("exec-out", "screencap", "-p")
        b.adb.run.assert_called_with(
            "-t", "11", "exec-out", "screencap", "-p", timeout=5
        )
        b.adb.run.reset_mock()
        b.adb.run.return_value = LIST.replace(
            "transport_id:11", "transport_id:44"
        ).encode()
        with self.assertRaises(Halt):
            b.command("exec-out", "screencap", "-p")
        b.adb.run.assert_called_once_with("devices", "-l")

    def test_dex_if_built(self):
        if not JAR.exists():
            self.skipTest("local SDK build not present")
        with ZipFile(JAR) as jar:
            payload = jar.read("classes.dex")
            self.assertEqual(payload[:4], b"dex\n")
            self.assertIn(b"LAgentMobileBridge;", payload)


class Flows(unittest.TestCase):
    def setUp(self):
        self.e = Engine(Demo())
        self.first = self.e.connect("emulator-5554", "demo.notes")
        self.sid = self.first["session"]
        self.fid = self.first["frame"]
        self.screen = self.e.link

    def batch(self, *steps):
        return self.e.run(self.sid, self.fid, [Step(settle_ms=0, **x) for x in steps])

    def test_unicode_persist_and_minimal_return(self):
        value = "甲乙丙中😀\n" * 540
        result = self.batch(
            dict(op="tap", text="新建笔记", until="编辑笔记"),
            dict(
                op="fill",
                resource="demo.notes:id/body",
                value=value,
                until=f"已输入{len(value)}字",
            ),
            dict(op="tap", text="保存草稿", when="编辑笔记", until="打开草稿"),
            dict(op="tap", text="打开草稿", until="编辑笔记"),
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.screen.value, value)
        self.assertNotIn(value, json.dumps(result, ensure_ascii=False))
        self.assertEqual(result["screen"]["nodes"][1]["text_length"], len(value))
        self.assertEqual(len(result["completed"]), 4)

    def test_reject_duplicates_and_reuse(self):
        self.screen.duplicate = True
        self.assertFalse(self.batch(dict(op="tap", text="新建笔记"))["ok"])
        self.assertEqual(self.screen.inputs, [])
        with self.assertRaises(Halt):
            self.batch(dict(op="tap", ref=2))

    def test_stale_ref(self):
        self.screen.revision += 1
        self.assertFalse(self.batch(dict(op="tap", ref=2))["ok"])
        self.assertEqual(self.screen.inputs, [])

    def test_stop_when_wrong_page(self):
        result = self.batch(
            dict(op="tap", text="新建笔记"),
            dict(op="tap", text="保存草稿", when="错误页面"),
        )
        self.assertEqual((result["stopped_at"], result["last_input"]), (2, "no"))
        self.assertEqual(self.screen.inputs, ["tap"])

    def test_never_continue_after_mismatch(self):
        self.screen.can_verify = False
        r = self.batch(
            dict(op="tap", text="新建笔记"),
            dict(op="fill", value="文本", resource="demo.notes:id/body"),
            dict(op="tap", text="保存草稿"),
        )
        self.assertFalse(r["ok"])
        self.assertEqual((r["stopped_at"], r["last_input"]), (2, "yes"))
        self.assertEqual(self.screen.inputs, ["tap", "fill"])

    def test_nonempty(self):
        self.screen.state = "editor"
        self.screen.focus = True
        self.screen.value = "已有内容"
        r = self.batch(dict(op="fill", value="新文本", resource="demo.notes:id/body"))
        self.assertFalse(r["ok"])
        self.assertEqual(self.screen.value, "已有内容")

    def test_lost_after_input(self):
        self.screen.disappear = True
        result = self.batch(dict(op="tap", text="新建笔记"))
        self.assertFalse(result["session_active"])
        self.assertEqual(result["last_input"], "unknown")
        self.assertTrue(self.screen.closed)
        self.assertIsNone(self.e.link)

    def test_expired(self):
        self.e.backend.expires = 0
        with self.assertRaises(Halt):
            self.batch(dict(op="tap", text="新建笔记"))
        self.assertTrue(self.screen.closed)

    def test_changes_app(self):
        self.screen.foreground = "other.app"
        self.assertFalse(self.batch(dict(op="tap", ref=2))["session_active"])
        self.assertTrue(self.screen.closed)

    def test_password(self):
        self.screen.sensitive = True
        with self.assertRaises(Halt):
            self.e.observe(self.sid, screenshot=True)
        self.assertTrue(self.screen.closed)

    def test_timeout_does_not_retry(self):
        result = self.batch(
            dict(op="tap", ref=2, until="不存在", timeout_ms=110),
            dict(op="tap", text="保存草稿"),
        )
        self.assertFalse(result["ok"])
        self.assertEqual(self.screen.inputs, ["tap"])
        self.assertEqual(result["last_input"], "yes")

    def test_expired_frame_and_bad_session(self):
        self.e.captured = time.monotonic() - 100
        with self.assertRaises(Halt):
            self.batch(dict(op="tap", ref=2))
        with self.assertRaises(Halt):
            self.e.observe("stale")
        with self.assertRaises(Halt):
            self.e.connect("emulator-5554", "demo.notes")
        self.assertEqual(self.screen.inputs, [])

    def test_no_arbitrary_input(self):
        for step in (
            dict(op="shell", value="whoami"),
            dict(op="fill", value="x"),
            dict(op="tap", text="X", ref=3),
            dict(op="fill", text="T", value="x" * 4097),
            dict(op="point", xy=[10, -1]),
        ):
            with self.assertRaises(ValueError):
                Step(**step)
        self.assertFalse(self.batch(dict(op="point", xy=[10, 10]))["ok"])

    def test_point_guard_and_rotation(self):
        self.screen.rotation = 1
        self.assertFalse(
            self.batch(dict(op="point", when="笔记列表", xy=[300, 300]))["ok"]
        )
        self.assertEqual(self.screen.inputs, [])

    def test_batch_validation_before_actions(self):
        with self.assertRaises(Halt):
            self.batch(dict(op="tap", ref=2), dict(op="tap", ref=2))
        self.assertEqual(self.screen.inputs, [])
        with self.assertRaises(Halt):
            self.batch(*[dict(op="tap", text="X")] * 13)


if __name__ == "__main__":
    unittest.main()
