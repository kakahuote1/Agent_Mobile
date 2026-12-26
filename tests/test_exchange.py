import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from Agent_Mobile.agent import Agent
from Agent_Mobile.demo import Demo
from Agent_Mobile.exchange import Access, local_name
from Agent_Mobile.common import Halt
from Agent_Mobile.fleet import Fleet, LD


class ExchangeTests(unittest.TestCase):
    def test_discovery_matches_startup_scope(self):
        from Agent_Mobile.interface import step_schema

        fleet = Fleet({"left": Agent(Demo())})
        self.addCleanup(fleet.close)

        def advertised():
            return step_schema(fleet)["items"]["properties"]["op"]["enum"]

        self.assertNotIn("copy", advertised())
        self.assertNotIn("start_emulator", advertised())
        self.assertFalse(fleet.find(query="复制")["items"][0]["enabled"])
        fleet.agents["left"].access = Access(clip_apps=frozenset(["demo.notes"]))
        self.assertTrue(fleet.find(query="粘贴")["items"][0]["enabled"])
        self.assertIn("paste", advertised())
        self.assertNotIn("push_file", advertised())
        fleet.managed["left"] = Mock()
        self.assertIn("stop_emulator", advertised())
        self.assertEqual(
            fleet.find(query="关闭模拟器")["items"][0]["devices"], ["left"]
        )

    def test_clip_expiry_and_replacement(self):
        a = Agent(Demo())
        self.addCleanup(a.close)
        import time

        first = time.monotonic() + 5
        a.clip = (first, "first")
        a.clip = (first + 1, "second")
        a._clear_clip(first)
        self.assertEqual(a.clip[1], "second")
        a._clear_clip(first + 1)
        self.assertIsNone(a.clip)
        self.assertIsNone(a._expiry)

    def test_transfer_read_detects_truncation(self):
        import hashlib
        from Agent_Mobile.exchange import device_read

        link = Mock()
        digest = hashlib.sha256(b"abc").hexdigest().encode() + b"  -\n"
        link.command.side_effect = [digest, b"ab"]
        with self.assertRaises(Halt):
            device_read(link, "/sdcard/Download/Agent_Mobile/demo.bin")

    def test_extension_discovery(self):
        a = Agent(Demo())
        self.addCleanup(a.close)
        self.assertIn(
            "name", a.find("上传文件", schema=True)["items"][0]["schema"]["properties"]
        )

    def test_managed_pid_change(self):
        ld = LD(Path("unused"), 9, "ours", "emulator-5572")
        ld.owned = ["5", "6"]
        ld.command = Mock(return_value="9,ours,0,0,1,5,7,540,960,240")
        self.assertEqual(ld.stop(Demo())["code"], "INSTANCE_CHANGED")
        ld.command.assert_called_once_with("list2")

    def test_scoped_file_directory(self):
        from Agent_Mobile.fleet import configured
        from types import SimpleNamespace

        opts = SimpleNamespace(
            target=["a=emulator-5554", "b=emulator-5556"],
            demo=False,
            phone=None,
            emulator=None,
            allow_app=["demo.notes"],
            clipboard_app=[],
            exchange_app=["demo.notes"],
            dom_app=[],
            route=[],
            ld_instance=[],
        )
        with tempfile.TemporaryDirectory() as td:
            opts.exchange_dir = td
            with self.assertRaises(Halt):
                configured(None, opts, {})
            for key in ("a", "b"):
                (Path(td) / key).mkdir()
            fleet = configured(None, opts, {})
            self.addCleanup(fleet.close)
            self.assertNotEqual(
                fleet.agents["a"].access.directory, fleet.agents["b"].access.directory
            )

    def test_names(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for bad in (
                "../a",
                "..",
                "CON.txt",
                "foo.",
                "C:hello",
                "a/b",
                "x;id",
                "D:\\foo",
                "a|b",
                "-oops",
                "a:b",
            ):
                with self.subTest(bad=bad), self.assertRaises(Halt):
                    local_name(root, bad)
            self.assertEqual(local_name(root, "示范-1.txt").parent, root)

    def test_denied_transfer_and_handoff(self):
        a = Agent(Demo())
        self.addCleanup(a.close)
        v = a.run(app="笔记")["view"]
        for item in (
            {"op": "push_file", "name": "a.txt"},
            {"op": "handoff", "to": "other.app"},
            {"op": "copy", "ref": 1},
        ):
            self.assertEqual(a.run(view=v, steps=[item])["code"], "NOT_AUTHORIZED")
            self.assertTrue(a.e.link)
            self.assertFalse(a.e.link.inputs)

    def test_isolated_clip(self):
        a = Agent(Demo(), access=Access(clip_apps=frozenset(["demo.notes"])))
        self.addCleanup(a.close)
        r = a.run(app="笔记")
        r = a.run(view=r["view"], steps=[dict(op="copy", ref=1)])
        self.assertNotIn("笔记列表", str(r))
        r = a.run(view=r["view"], steps=[dict(op="tap", text="新建笔记")])
        r = a.run(
            view=r["view"], steps=[dict(op="paste", resource="demo.notes:id/body")]
        )
        self.assertEqual(a.e.link.value, "笔记列表")
        self.assertTrue(r["verified"])
        self.assertIsNone(a.clip)

    def test_routing(self):
        fleet = Fleet({"left": Agent(Demo()), "right": Agent(Demo())})
        self.addCleanup(fleet.close)
        self.assertEqual(fleet.run(app="笔记")["code"], "SELECT_DEVICE")
        left = fleet.run(device="left", app="笔记")["view"]
        right = fleet.run(device="right", app="笔记")["view"]
        self.assertNotEqual(left, right)
        self.assertEqual(
            fleet.run(view=left, device="right", steps=[dict(op="tap", ref=2)])["code"],
            "DEVICE_MISMATCH",
        )
        result = fleet.run(view=left, steps=[dict(op="tap", ref=2)])
        self.assertEqual(result["status"], "done")
        self.assertEqual(fleet.agents["right"].e.link.inputs, [])
        self.assertEqual(fleet.inspect(view=right)["view"], right)

    def test_no_stop_unowned(self):
        ld = LD(Path("unused"), 9, "ours", "emulator-5572")
        ld.command = Mock()
        self.assertEqual(ld.stop(Demo())["code"], "NOT_OWNED")
        ld.command.assert_not_called()

    def test_not_our_instance(self):
        ld = LD(Path("unused"), 9, "ours", "emulator-5572")
        ld.command = Mock(return_value="9,other,0,0,0,-1,-1,540,960,240")
        with self.assertRaises(Halt):
            ld.state()
        self.assertEqual(ld.command.call_count, 1)
