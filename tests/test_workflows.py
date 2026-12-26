"""Agent usability, exact branching and guarded input tests."""

from unittest import TestCase
from unittest.mock import patch, Mock
from pydantic import ValidationError
from Agent_Mobile.agent import Agent
from Agent_Mobile.demo import Demo
from Agent_Mobile.device import Adb
from Agent_Mobile.steps import Step
from Agent_Mobile.fleet import Fleet
from Agent_Mobile.assist import brief
from Agent_Mobile.views import ready
from Agent_Mobile.catalog import schema_for

BODY = "demo.notes:id/body"


class Shortcuts(TestCase):
    def setUp(self):
        self.a = Agent(Demo())
        self.addCleanup(self.a.close)

    def start(self):
        return self.a.run(app="demo.notes")["view"]

    def test_foreground_without_launch(self):
        with patch.object(
            self.a.backend, "connect", wraps=self.a.backend.connect
        ) as cmd:
            r = self.a.run(app="@foreground")
        self.assertEqual(r["page"]["app"], "demo.notes")
        self.assertFalse(cmd.call_args.args[2])

    def test_foreground_cannot_leave_allowlist(self):
        d = Adb(adb="fake", pin="emulator-5554", packages=["demo.notes"])

        def fake(*cmd, **kw):
            if cmd[:2] == ("devices", "-l"):
                return b"emulator-5554 device transport_id:2"
            self.assertEqual(cmd, ("-t", "2", "shell", "dumpsys", "window"))
            return b"mCurrentFocus=Window{abc u0 other.app/.Activity}"

        d.run = Mock(side_effect=fake)
        a = Agent(d)
        self.addCleanup(a.close)
        with patch("Agent_Mobile.device.Bridge") as bridge:
            self.assertEqual(a.run(app="@foreground")["status"], "stopped")
            self.assertEqual(d.run.call_args.args[-2:], ("dumpsys", "window"))
            bridge.assert_not_called()

    def test_foreground_transport_change(self):
        d = Adb(adb="fake", pin="emulator-5554", packages=["demo.notes"])
        rows = b"emulator-5554 device transport_id:"
        d.run = Mock(
            side_effect=[
                rows + b"2",
                rows + b"2",
                b"mCurrentFocus=Window{a u0 demo.notes/.Home}",
                rows + b"7",
            ]
        )
        a = Agent(d)
        self.addCleanup(a.close)
        with patch("Agent_Mobile.device.Bridge") as bridge:
            self.assertNotIn("view", a.run(app="@foreground"))
            bridge.assert_not_called()

    def test_current_app_requires_when(self):
        r = self.a.run(app="@foreground", steps=[dict(op="tap", text="新建笔记")])
        self.assertEqual(r["code"], "WHEN_REQUIRED")
        self.assertEqual(self.a.e.link.inputs, [])

    def test_controls_cached_and_filtered(self):
        v = self.start()
        before = self.a.e.reads
        r = self.a.inspect(view=v, mode="controls")
        self.assertEqual([n["ref"] for n in r["page"]["nodes"]], [2])
        self.assertTrue(r["cached"])
        self.assertEqual(
            self.a.inspect(view=v, mode="controls", query="LIST")["page"]["nodes"], []
        )
        self.assertEqual(self.a.e.reads, before)
        self.assertEqual(
            self.a.run(view=v, steps=[dict(op="tap", ref=2)])["confirmed"], 1
        )

    def test_changes_and_removed_refs(self):
        v = self.start()
        self.a.e.link.duplicate = True
        r = self.a.inspect(view=v, mode="changes")
        self.assertEqual([n["ref"] for n in r["page"]["nodes"]], [3])
        self.assertTrue(r["page"]["diff"])
        self.assertNotEqual(r["view"], v)
        self.assertEqual(self.a.inspect(view=v, mode="changes")["code"], "STALE_VIEW")
        self.a.e.link.duplicate = False
        r = self.a.inspect(view=r["view"], mode="changes")
        self.assertEqual(r["page"]["removed"], [3])
        self.assertEqual(r["page"]["nodes"], [])
        self.a.e.link.rotation = 1
        r = self.a.inspect(view=r["view"], mode="changes")
        self.assertFalse(r["page"].get("diff", False))
        self.assertEqual(len(r["page"]["nodes"]), 2)

    def test_changes_requires_baseline_and_rejects_ambiguous_paging(self):
        v = self.start()
        before = self.a.e.reads
        for options in [dict(start=1), dict(query="笔记"), dict(full=True)]:
            self.assertEqual(
                self.a.inspect(mode="changes", view=v, **options)["code"],
                "BAD_ARGUMENTS",
            )
        self.assertEqual(self.a.e.reads, before)

    def test_until_any_uses_exact_labels_and_reports_all_hits(self):
        v = self.start()
        r = self.a.run(
            view=v,
            steps=[
                dict(
                    op="tap",
                    text="新建笔记",
                    until_any=["失败", "编辑笔记", "保存草稿", "编辑"],
                    settle_ms=0,
                )
            ],
        )
        self.assertEqual(
            r["matched"], [{"step": 1, "labels": ["编辑笔记", "保存草稿"]}]
        )
        self.assertEqual(r["confirmed"], 1)
        self.assertEqual(self.a.e.link.inputs, ["tap"])

    def test_no_inference_from_partial_text(self):
        s = Step(op="wait", until_any=["正文", "成功"])
        self.assertFalse(
            ready({"nodes": [dict(text="正文", cut_text=True), dict(desc="未成功")]}, s)
        )
        self.assertTrue(ready({"nodes": [dict(desc="成功")]}, s))

    def test_bad_alternatives_rejected_before_input(self):
        for value in [[], ["a"] * 2, ["x", ""], [" "], ["x"] * 9, "ok", None]:
            with self.assertRaises(ValidationError):
                Step(op="wait", until_any=value)
        for extras in [dict(until="成功"), dict(gone="成功")]:
            with self.assertRaises(ValidationError):
                Step(op="wait", until_any=["成功", "失败"], **extras)
        r = self.a.run(
            app="demo.notes",
            steps=[
                dict(op="tap", text="新建笔记", when="笔记列表"),
                dict(op="assert", until_any=[]),
            ],
        )
        self.assertEqual(r["code"], "INVALID_PLAN")
        self.assertFalse(self.a.e.link)

    def test_verified_clear(self):
        v = self.start()
        r = self.a.run(
            view=v,
            steps=[
                dict(op="tap", text="新建笔记", settle_ms=0),
                dict(op="fill", resource=BODY, value="中文🙂", settle_ms=0),
                dict(op="clear", resource=BODY, until="已输入0字", settle_ms=0),
                dict(op="read", resource=BODY),
            ],
        )
        self.assertEqual(r["confirmed"], 3)
        self.assertEqual(r["read"][0]["text"], "")
        self.assertEqual(self.a.e.link.inputs, ["tap", "fill", "clear"])

    def test_clear_empty_editor_skips_write(self):
        r = self.a.run(
            view=self.start(),
            steps=[
                dict(op="tap", text="新建笔记", settle_ms=0),
                dict(op="clear", resource=BODY, settle_ms=0),
            ],
        )
        self.assertEqual(r["confirmed"], 1)
        self.assertEqual(r["skipped"], [2])

    def test_clear_needs_focused_editor(self):
        v = self.start()
        r = self.a.run(view=v, steps=[dict(op="clear", ref=2)])
        self.assertEqual(r["input"], "not_sent")
        self.assertEqual(self.a.e.link.inputs, [])
        with self.assertRaises(ValidationError):
            Step(op="clear", ref=2, value="hello")

    def test_failed_clear_blocks_following_input(self):
        r = self.a.run(
            view=self.start(),
            steps=[
                dict(op="tap", text="新建笔记", settle_ms=0),
                dict(op="fill", resource=BODY, value="xx", settle_ms=0),
            ],
        )
        self.a.e.link.can_verify = False
        r = self.a.run(
            view=r["view"],
            steps=[dict(op="clear", resource=BODY), dict(op="tap", text="保存草稿")],
        )
        self.assertEqual(r["input"], "sent")
        self.assertEqual(self.a.e.link.inputs, ["tap", "fill", "clear"])

    def test_discovery(self):
        for word, op in [
            ("清空输入框", "clear"),
            ("当前应用", "foreground"),
            ("可操作控件", "controls"),
            ("查看变化", "changes"),
            ("等待多个结果", "wait"),
        ]:
            self.assertEqual(self.a.find(query=word)["items"][0]["op"], op)
        schema = schema_for("wait")
        self.assertIn("until_any", schema["properties"])
        schema["properties"].clear()
        self.assertIn("until_any", schema_for("wait")["properties"])

    def test_overview_no_io(self):
        f = Fleet(dict(a=self.a, b=Agent(Demo())))
        self.addCleanup(f.close)
        v = f.run(app="demo.notes", device="a")["view"]
        with patch.object(Demo, "devices", side_effect=AssertionError):
            result = f.inspect(mode="overview")
        self.assertEqual(result["items"][0]["view"], v)
        self.assertFalse(result["items"][1]["connected"])
        self.assertEqual(f.inspect(view=v, mode="overview")["code"], "BAD_ARGUMENTS")

    def test_exact_candidates_skip_fuzzy_cost(self):
        v = self.start()
        self.a.e.link.duplicate = True
        v = self.a.inspect(mode="refresh", view=v)["view"]
        with patch("Agent_Mobile.assist.SequenceMatcher", side_effect=AssertionError):
            result = self.a.run(view=v, steps=[dict(op="tap", text="新建笔记")])
        self.assertEqual(len(result["candidates"]), 2)

    def test_ambiguous_counts_all_candidates(self):
        view = self.start()
        original = self.a.e.raw["nodes"][1]
        for i in range(9):
            self.a.e.raw["nodes"].append(dict(original, key=f"r.1.{i}-other"))
        with patch.object(self.a.e.link, "_screen", return_value=self.a.e.raw):
            r = self.a.run(view=view, steps=[dict(op="tap", text="新建笔记")])
        self.assertEqual([x["ref"] for x in r["candidates"]], [2, 3, 4])
        self.assertEqual(r["remaining"], 7)

    def test_digest_never_keeps_stale_hidden_nodes(self):
        self.start()
        original = self.a.e.raw
        hidden = dict(
            original,
            nodes=[
                original["nodes"][0],
                {"role": "View", "key": "r.2-x", "id": "hidden"},
            ],
        )
        r = brief(hidden, previous=original)
        self.assertTrue(not r.get("diff") or 2 in r.get("removed", []))

    def test_scoped_scroll_clips_to_viewport(self):
        from Agent_Mobile.views import scroll_xy

        scroll = dict(
            id="demo.notes:id/list", scroll=True, bounds=[500, 200, 1200, 900]
        )
        page = dict(width=1080, height=2160, nodes=[scroll], rotation=0, stamp=18)
        for direction in ("up", "down", "left", "right"):
            xy = scroll_xy(page, direction, scroll["id"])
            self.assertTrue(500 <= xy[0] < 1080 and 500 <= xy[2] < 1080)
            self.assertTrue(200 <= xy[1] < 900 and 200 <= xy[3] < 900)
        cmd = self.a.e._command(Step(op="scroll", container=scroll["id"]), page)
        self.assertEqual(cmd["stamp"], 18)
        self.assertEqual(cmd["op"], "swipe")
        self.assertEqual(cmd["x"], 790)

    def test_scoped_scroll_never_falls_back_to_full_screen(self):
        from Agent_Mobile.common import Halt
        from Agent_Mobile.views import scroll_xy

        target = dict(id="demo.notes:id/list", scroll=True, bounds=[100, 20, 300, 600])
        page = dict(width=1080, height=2160, nodes=[target])
        for invalid in [
            dict(truncated=True),
            dict(nodes=[target, target]),
            dict(nodes=[]),
            dict(nodes=[dict(target, scroll=False)]),
            dict(nodes=[dict(target, enabled=False)]),
            dict(nodes=[dict(target, bounds=[1, 1, 3, 3])]),
        ]:
            with self.assertRaises(Halt):
                scroll_xy({**page, **invalid}, "down", target["id"])
        with self.assertRaises(ValidationError):
            Step(op="tap", ref=1, container=target["id"])

    def test_branch_guard_prevents_unintended_input(self):
        from Agent_Mobile.common import Halt
        from Agent_Mobile.steps import validate_plan

        with self.assertRaises(Halt):
            validate_plan(
                [
                    Step(op="wait", until_any=["成功", "失败"]),
                    Step(op="tap", text="继续"),
                ]
            )
        r = self.a.run(
            view=self.start(),
            steps=[
                dict(op="wait", until_any=["笔记列表", "失败"]),
                dict(op="tap", when="笔记列表", text="新建笔记", settle_ms=0),
            ],
        )
        self.assertEqual(r["confirmed"], 1)

    def test_foreground_reconnect_before_probe(self):
        d = Adb(adb="fake", pin="emulator-5554", packages=["demo.notes"])
        rows = b"emulator-5554 device transport_id:"
        d.run = Mock(side_effect=[rows + b"2", rows + b"9"])
        a = Agent(d)
        self.addCleanup(a.close)
        self.assertEqual(a.run(app="@foreground")["code"], "LOST")
        self.assertEqual(d.run.call_count, 2)
        self.assertTrue(all(c.args == ("devices", "-l") for c in d.run.call_args_list))
