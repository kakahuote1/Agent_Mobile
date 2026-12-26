"""Test the line protocol and cleanup against a local child process, never adb."""

import subprocess
import sys
import time
import unittest
from unittest.mock import patch, Mock
import threading

from Agent_Mobile.device import Adb, Bridge
from Agent_Mobile.engine import Engine, Step
from Agent_Mobile.demo import Demo
from Agent_Mobile.common import Halt


STUB = r"""
import sys,json
print('Legacy runner output',flush=True)
print('AM1 {"ready":true,"region":2}',flush=True)
for line in sys.stdin:
    msg=json.loads(line)
    if msg['op']=='close':
        break
    if msg['op']=='disappear':
        sys.exit(0)
    print('AM1 '+json.dumps(msg),flush=True)
"""


class Lines(unittest.TestCase):
    def setUp(self):
        self.backend = Adb(adb="never-run-adb")

        def fake(*args, **kwargs):
            if args == ("devices", "-l"):
                return b"emulator-5554 device transport_id:13\nOFFLINE_PHONE device transport_id:22\n"
            self.assertEqual(args[:2], ("-t", "13"))
            return b""

        self.backend.run = Mock(side_effect=fake)
        popen = subprocess.Popen

        def launch(cmd, **kwargs):
            self.assertEqual(cmd[:5], ["never-run-adb", "-t", "13", "shell", "-T"])
            self.assertEqual(cmd[-3:], ["-e", "target", "demo.notes"])
            return popen([sys.executable, "-I", "-u", "-c", STUB], **kwargs)

        with patch("Agent_Mobile.device.subprocess.Popen", side_effect=launch):
            self.link = Bridge(self.backend, "emulator-5554", "13", "demo.notes", False)
        self.addCleanup(self.link.close)

    def test_one_channel_and_unicode(self):
        pid = self.link.proc.pid
        msg = {"op": "fill", "value": "跨行测试\n🙂" * 650}
        self.assertEqual(self.link.request(msg), msg)
        self.assertEqual(self.link.request({"op": "observe"}), {"op": "observe"})
        self.assertEqual(self.link.proc.pid, pid)
        self.assertIsNone(self.link.close())
        self.assertEqual(self.link.proc.returncode, 0)
        self.backend.run.assert_called_with(
            "-t", "13", "shell", "rm", "-f", self.link.remote, timeout=3
        )

    def test_unprobed_legacy_bridge_uses_png(self):
        self.link.screenshot = Mock(return_value=b"legacy")
        page = dict(width=240, height=320, rotation=0, window=1)
        self.assertFalse(self.link.fast_pixels)
        self.assertEqual(self.link.capture(page, None), b"legacy")
        self.link.screenshot.assert_called_once()
        self.assertEqual(self.link.request({"op": "observe"}), {"op": "observe"})

    def test_no_cleanup_on_different_device(self):
        self.backend.run = Mock(return_value=b"emulator-5554 device transport_id:89\n")
        self.assertEqual(self.link.close(), self.link.remote)
        self.backend.run.assert_called_once_with("devices", "-l")

    def test_dead_process_no_retry(self):
        with self.assertRaises(Halt):
            self.link.request({"op": "disappear"})
        with self.assertRaises(Halt):
            self.link.request({"op": "observe"})


class Extra(unittest.TestCase):
    def test_do_not_relaunch_a_foreground_app(self):
        b = Bridge.__new__(Bridge)
        b.package = "demo.notes"
        b.command = Mock(
            return_value=b"mCurrentFocus=Window{123 u0 demo.notes/.Editor}"
        )
        b._launch()
        b.command.assert_called_once_with("shell", "dumpsys", "window")

    def test_launcher_is_explicit_and_verified(self):
        b = Bridge.__new__(Bridge)
        b.package = "demo.notes"
        b.command = Mock(
            side_effect=[
                b"mCurrentFocus=Window{123 u0 another.app/.Editor}",
                b"priority=0 isDefault=false\r\r\ndemo.notes/.MainActivity\r\r\n",
                b"Status: ok\r\n",
            ]
        )
        b._launch()
        self.assertEqual(
            b.command.call_args.args[-2:], ("-n", "demo.notes/.MainActivity")
        )
        self.assertIn("-W", b.command.call_args.args)
        self.assertIn("0x30200000", b.command.call_args.args)

    def test_launcher_fails_closed(self):
        b = Bridge.__new__(Bridge)
        b.package = "demo.notes"
        for bad in (
            b"unrelated.app/.Main",
            b"demo.notes/.A\ndemo.notes/.B",
            b"demo.notes/.A & echo test",
            b"No activity found",
        ):
            b.command = Mock(return_value=bad)
            with self.assertRaises(Halt):
                b._launch()
            self.assertEqual(b.command.call_count, 2)
        b.command = Mock(
            side_effect=[b"", b"demo.notes/.A", b"Error: Activity not started"]
        )
        with self.assertRaises(Halt):
            b._launch()
        self.assertEqual(b.command.call_count, 3)

    def test_expiry_without_new_call(self):
        backend = Demo()
        backend.mode = "phone"
        backend.expires = time.monotonic() + 0.12
        e = Engine(backend)
        e.connect("emulator-5554", "demo.notes")
        event = threading.Event()
        e.link.close = lambda: event.set()
        self.assertTrue(event.wait(2))
        e.shutdown()
        self.assertIsNone(e.link)

    def test_guarded_edit_needs_postcondition(self):
        with self.assertRaises(ValueError):
            Step(op="fill", ref=2, value="中文", notify_edit=True)
        e = Engine(Demo())
        p = e.connect("emulator-5554", "demo.notes")
        s = [
            Step(op="tap", text="新建笔记", settle_ms=0),
            Step(
                op="fill",
                resource="demo.notes:id/body",
                notify_edit=True,
                value="中文",
                until="已输入2字",
                settle_ms=0,
            ),
        ]
        with patch.object(e.link, "request", wraps=e.link.request) as capture:
            r = e.run(p["session"], p["frame"], s)
            self.assertTrue(r["ok"])
            self.assertTrue(
                any(c.args[0].get("notify") for c in capture.call_args_list)
            )
        e.shutdown()

    def test_latest_observation_only(self):
        e = Engine(Demo())
        p = e.connect("emulator-5554", "demo.notes")
        fresh, _ = e.observe(p["session"], start=1, limit=1)
        self.assertEqual(fresh["nodes"][0]["ref"], 2)
        with self.assertRaises(Halt):
            e.run(p["session"], p["frame"], [Step(op="tap", ref=2)])
        self.assertEqual(e.link.inputs, [])
        e.shutdown()
