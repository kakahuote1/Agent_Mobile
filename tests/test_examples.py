"""The shipped examples double as executable contracts. Never execute a config file."""

import json
from pathlib import Path
import tomllib
import unittest

from check_device import check
from Agent_Mobile.demo import Demo
from Agent_Mobile.server import Operations

ROOT = Path(__file__).resolve().parents[1]


class Examples(unittest.TestCase):
    def test_config_is_demo_only(self):
        cfg = tomllib.loads((ROOT / "examples/codex.toml").read_text(encoding="utf-8"))
        entry = cfg["mcp_servers"]["Agent_Mobile"]
        self.assertEqual(entry["args"][0], "-B")
        self.assertTrue(entry["args"][1].endswith("run.py"))
        self.assertEqual(entry["args"][2:], ["--demo"])

    def test_unmodified_workflow(self):
        steps = json.loads((ROOT / "examples/notes.json").read_text(encoding="utf-8"))
        api = Operations(Demo())
        self.addCleanup(api.engine.shutdown)
        page = api.action(
            "connect", {"serial": "emulator-5554", "package": "demo.notes"}
        )
        result = api.flow(page["session"], page["frame"], steps, detail="diff")
        self.assertTrue(result["ok"])
        self.assertEqual(result["completed"][-1]["read"]["text"], "你好，安卓")
        self.assertTrue(api.action("disconnect", session=page["session"])["closed"])

    def test_connection_check_is_quiet(self):
        demo = Demo()
        screen = demo.connect("emulator-5554", "demo.notes")
        demo.connect = lambda *args, **kwargs: screen
        report = check(demo, "emulator-5554", "demo.notes")
        self.assertTrue(report["ok"])
        self.assertEqual(report["reads"], 3)
        self.assertTrue(screen.closed)
        self.assertFalse(screen.inputs)
        self.assertNotIn("笔记", json.dumps(report, ensure_ascii=False))

    def test_connection_check_reports_failure(self):
        report = check(Demo(), "missing", "demo.notes")
        self.assertFalse(report["ok"])
        self.assertIn("reason", report)
