"""Boundaries of the private bridge wire format and the agent tool catalog."""

import unittest
from unittest.mock import Mock
from Agent_Mobile.common import Lost
from Agent_Mobile.device import Bridge
from Agent_Mobile.engine import Engine
from Agent_Mobile.steps import Step
from Agent_Mobile.demo import Demo


class WireTests(unittest.TestCase):
    def test_tools_preserve_constraints_without_display_titles(self):
        from Agent_Mobile.interface import create_agent
        from Agent_Mobile.fleet import Fleet
        from Agent_Mobile.agent import Agent
        import asyncio
        import json

        fleet = Fleet({"default": Agent(Demo())})
        self.addCleanup(fleet.close)
        mcp = create_agent(fleet)
        tools = {t.name: t.inputSchema for t in asyncio.run(mcp.list_tools())}
        self.assertEqual(
            set(tools),
            {"Agent_Mobile_run", "Agent_Mobile_inspect", "Agent_Mobile_find"},
        )
        self.assertNotIn('"title":', json.dumps(tools))
        steps = tools["Agent_Mobile_run"]["properties"]["steps"]
        plan = next(s for s in steps["anyOf"] if s.get("type") == "array")
        self.assertEqual(plan["maxItems"], 12)
        self.assertEqual(plan["items"]["properties"]["value"]["maxLength"], 4096)
        self.assertEqual(plan["items"]["required"], ["op"])
        self.assertIn("tap", plan["items"]["properties"]["op"]["enum"])
        self.assertEqual(
            tools["Agent_Mobile_inspect"]["properties"]["limit"]["default"], 20
        )

    def setUp(self):
        self.bridge = Bridge.__new__(Bridge)
        self.bridge.lines = Mock()

    def deliver(self, **fields):
        self.bridge.lines.get.return_value = fields
        return self.bridge._response(1)

    def test_reuse_needs_a_full_observation(self):
        with self.assertRaises(Lost):
            self.deliver(unchanged=True, stamp=1)
        with self.assertRaises(Lost):
            self.deliver(packed=[["broken"]], stamp=1)

    def test_default_values_and_unicode(self):
        raw = [
            "r.2-ff",
            "Button",
            "提交🙂",
            "确认",
            "app:id/save",
            3,
            0,
            [0, 1, 100, 200],
        ]
        data = self.deliver(packed=[raw], stamp=18)
        item = data["nodes"][0]
        self.assertEqual(
            (item["path"], item["length"], item["text"]), ("r.2", 3, "提交🙂")
        )
        self.assertTrue(item["enabled"])
        for key in (
            "click",
            "edit",
            "long",
            "selected",
            "focus",
            "scroll",
            "cut_text",
            "cut_desc",
        ):
            self.assertIs(item[key], False)
        new = self.deliver(unchanged=True, stamp=18, window=2)
        self.assertIs(new["nodes"], data["nodes"])
        self.assertEqual(new["window"], 2)
        with self.assertRaises(Lost):
            self.deliver(unchanged=True, stamp=19)

    def test_all_flags_and_cache_replacement(self):
        raw = ["r.1-1", "EditText", "字" * 240, "a" * 160, "", 312, 511, [1, 1, 9, 10]]
        item = self.deliver(packed=[raw], stamp=19)["nodes"][0]
        self.assertFalse(item["enabled"])
        for key in (
            "click",
            "edit",
            "long",
            "selected",
            "focus",
            "scroll",
            "cut_text",
            "cut_desc",
        ):
            self.assertTrue(item[key])
        self.assertEqual(self.deliver(packed=[], stamp=19)["nodes"], [])
        self.assertEqual(self.deliver(unchanged=True, stamp=19)["nodes"], [])

    def test_reserved_flags_and_missing_geometry_rejected(self):
        for row in (
            ["r.1-ab", "EditText", "", "", "", 0, 512, [1, 1, 10, 10]],
            ["r.1-ab", "Button", "", "", "", 0, 4, []],
        ):
            with self.assertRaises(Lost):
                self.deliver(packed=[row], stamp=1)

    def test_delay_policy_preserves_explicit_waits_and_fallback_reader(self):
        active = {"reader": "active", "nodes": [{"text": "edit"}]}
        self.assertEqual(
            Engine.delay(
                Step(op="tap", text="edit", until="save", settle_ms=350), active
            ),
            350,
        )
        self.assertEqual(Engine.delay(Step(op="tap", text="edit"), active), 100)
        self.assertEqual(
            Engine.delay(Step(op="tap", text="edit", until="edit"), active), 100
        )
        self.assertEqual(
            Engine.delay(
                Step(op="tap", text="edit", until="save"),
                {**active, "reader": "selector"},
            ),
            100,
        )
        self.assertLess(
            Engine.delay(Step(op="tap", text="edit", until="save"), active), 32
        )
        self.assertEqual(
            Engine.delay(Step(op="scroll", when="edit", until="save"), active), 100
        )

    def test_label_match_requires_current_tree(self):
        e = Engine(Demo())
        self.addCleanup(e.shutdown)
        p = e.connect("emulator-5554", "demo.notes")
        e.link.duplicate = True
        r = e.run(
            p["session"], p["frame"], [Step(op="tap", text="新建笔记")], assist=True
        )
        self.assertFalse(r["ok"])
        self.assertEqual(e.link.inputs, [])
