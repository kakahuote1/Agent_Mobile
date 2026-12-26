"""Safety, discovery and end-to-end behaviour of the three-tool interface."""

from io import BytesIO
import json
import tempfile
import unittest
from unittest.mock import patch, Mock
from PIL import Image
from pydantic import ValidationError

from Agent_Mobile.common import Halt, Refused
from Agent_Mobile.steps import Step, INPUT
from Agent_Mobile.catalog import catalog, CATALOG, schema_for
from Agent_Mobile.demo import Demo
from Agent_Mobile.device import Adb
from Agent_Mobile.lease import Lease
from Agent_Mobile.server import Operations, protect
from Agent_Mobile.vision import window, ocr
from Agent_Mobile.views import resolve, ready


class CatalogTests(unittest.TestCase):
    def test_validate_every_example(self):
        for name, spec in CATALOG.items():
            with self.subTest(name=name):
                info = catalog(operation=name, includeSchemas=True, examples=True)[
                    "operations"
                ][0]
                self.assertEqual(info["arguments_schema"], schema_for(name))
                args = info["example"]["arguments"]
                if spec.model == Step:
                    Step.model_validate({"op": name, **args})
                    self.assertTrue(info["workflow"])
                else:
                    spec.model.model_validate(args)
                self.assertFalse(info["arguments_schema"]["additionalProperties"])
                self.assertTrue(
                    set(args).issubset(info["arguments_schema"]["properties"])
                )

    def test_chinese_find_and_paging(self):
        self.assertIn(
            "fill", [r["operation"] for r in catalog(query="中文")["operations"]]
        )
        self.assertEqual(
            {r["operation"] for r in catalog(group="input")["operations"]}, INPUT
        )
        rows = catalog(limit=3)
        self.assertEqual(rows["next_offset"], 3)
        self.assertNotEqual(
            rows["operations"], catalog(offset=3, limit=3)["operations"]
        )
        self.assertEqual(catalog(operation="missing")["total"], 0)

    def test_strict_arguments_without_echo(self):
        for raw in (
            {"op": "tap", "ref": 2, "value": "unrelated"},
            {"op": "fill", "ref": 1, "value": "x" * 4097},
            {"op": "point", "xy": [3, True]},
            {"op": "wait"},
            {"op": "scroll", "max_scrolls": 4},
        ):
            with self.assertRaises(ValidationError):
                Step.model_validate(raw)
        err = protect(
            lambda: Step.model_validate({"op": "wait", "value": "PRIVATE_STRING"})
        )
        self.assertNotIn("PRIVATE_STRING", json.dumps(err))

    def test_pinned_target_and_package(self):
        a = Adb(pin="emulator-5554", packages=["demo.notes"], adb="fake")
        a.run = Mock(
            return_value=b"emulator-5554 device transport_id:6\nemulator-5556 device transport_id:5\n"
        )
        self.assertEqual(list(a.devices()), ["emulator-5554"])
        with self.assertRaises(Halt):
            a.connect("emulator-5556", "demo.notes")
        with self.assertRaises(Halt):
            a.connect("emulator-5554", "another.app")
        with self.assertRaises(Halt):
            Adb(phone="FAKE", pin="emulator-5554")

    def test_query_only_releases_permitted_packages(self):
        a = Adb(pin="emulator-5554", packages=["demo.notes"], adb="fake")
        a.run = Mock(
            side_effect=[
                b"emulator-5554 device transport_id:6\n",
                b"package:demo.notes\npackage:demo.notes.secondary\n",
            ]
        )
        self.assertEqual(a.apps("emulator-5554", "notes"), ["demo.notes"])
        a.run.assert_called_with("-t", "6", "shell", "pm", "list", "packages", "notes")
        a.run = Mock(
            side_effect=[
                b"emulator-5554 device transport_id:6\n",
                b"mCurrentFocus=Window{ab u0 demo.notes/.MainActivity}",
            ]
        )
        self.assertEqual(a.foreground("emulator-5554"), "demo.notes")

    def test_host_lease_released(self):
        with tempfile.TemporaryDirectory() as temp:
            lock = Lease("same", temp)
            try:
                with self.assertRaises(Halt):
                    Lease("same", temp)
                Lease("other", temp).close()
            finally:
                lock.close()
            Lease("same", temp).close()


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.api = Operations(Demo())
        self.e = self.api.engine
        self.addCleanup(self.e.shutdown)
        self.page = self.api.action(
            "connect", {"serial": "emulator-5554", "package": "demo.notes"}
        )
        self.args = {"session": self.page["session"], "frame": self.page["frame"]}
        self.screen = self.e.link

    def test_cache_cost_and_ref(self):
        count = self.e.reads
        result = self.api.action("query", {"interactive": True}, **self.args)
        self.assertEqual(result["nodes"][0]["ref"], 2)
        self.assertEqual(self.e.reads, count)
        self.assertNotIn("bounds", result["nodes"][0])
        r = self.api.action("tap", {"ref": 2}, detail="diff", **self.args)
        self.assertTrue(r["screen"]["diff"])
        self.assertEqual(r["screen"]["nodes"][0]["text"], "编辑笔记")
        self.assertNotIn("session", r["completed"][0])

    def test_no_changes_empty_diff(self):
        r = self.api.action(
            "observe", {"limit": 3}, session=self.page["session"], detail="diff"
        )
        self.assertEqual(r["nodes"], [])
        with self.assertRaises(Halt):
            self.api.action("tap", {"ref": 2}, **self.args)

    def test_preview_matches_without_writing(self):
        r = self.api.action("tap", {"text": "新建笔记"}, preview=True, **self.args)
        self.assertTrue(r["preview"])
        self.assertEqual(r["target"]["ref"], 2)
        self.assertEqual(r["target"]["text"], "新建笔记")
        self.assertEqual(r["metrics"]["inputs_confirmed"], 0)
        self.assertNotEqual(r["screen"]["frame"], self.args["frame"])
        self.assertEqual(self.screen.inputs, [])

    def test_skip_optional_and_require(self):
        r = self.api.flow(
            **self.args,
            steps=[
                {"op": "tap", "text": "不可见", "if_visible": "可选项"},
                {"op": "assert", "until": "笔记列表", "gone": "加载中"},
                {"op": "wait", "until": "新建笔记"},
            ],
        )
        self.assertTrue(r["completed"][0]["skipped"])
        self.assertEqual(r["metrics"]["observations"], 1)
        self.assertEqual(self.screen.inputs, [])

    def test_failed_assert_and_invalid_plan_do_not_tap(self):
        r = self.api.flow(**self.args, steps=[{"op": "tap", "ref": 2}, {"op": "bad"}])
        self.assertFalse(r["ok"])
        self.assertEqual(r["stopped_at"], 2)
        r = self.api.flow(
            **self.args,
            steps=[
                {"op": "assert", "until": "找不到"},
                {"op": "tap", "text": "新建笔记"},
            ],
        )
        self.assertFalse(r["ok"])
        self.assertEqual(self.screen.inputs, [])

    def test_scroll_skips_existing_and_stops_at_end(self):
        r = self.api.action(
            "scroll", {"max_scrolls": 4, "until": "笔记列表"}, **self.args
        )
        self.assertEqual(r["metrics"]["inputs_confirmed"], 0)
        r = self.api.action(
            "scroll",
            {"max_scrolls": 4, "until": "不存在", "timeout_ms": 100},
            session=self.page["session"],
            frame=r["screen"]["frame"],
        )
        self.assertFalse(r["ok"])
        self.assertEqual(self.screen.inputs, ["swipe"])

    def test_partial_tree_never_asserts_absence(self):
        step = Step(op="wait", gone="加载中")
        self.assertFalse(ready({"truncated": True, "nodes": [{"text": "其他"}]}, step))
        self.assertFalse(ready({"nodes": []}, step))

    def test_stable_wait_resets_after_change(self):
        real_read = self.e._read
        pages = 0

        def delayed_change():
            nonlocal pages
            pages += 1
            if pages == 2:
                self.screen.revision += 1
            return real_read()

        with patch.object(self.e, "_read", side_effect=delayed_change):
            result = self.api.action("wait", {"stable_ms": 70}, **self.args)
        self.assertTrue(result["ok"])
        self.assertGreaterEqual(result["metrics"]["observations"], 3)
        self.assertEqual(self.screen.inputs, [])
        with self.assertRaises(ValidationError):
            Step(op="wait", stable_ms=500, timeout_ms=200)

    def test_window_change_stops_first_input(self):
        self.e.raw["window"] = 20
        result = self.api.action("tap", {"text": "新建笔记"}, **self.args)
        self.assertEqual(result["last_input"], "no")
        self.assertIn("window", result["reason"])
        self.assertFalse(self.screen.inputs)

    def test_unguarded_back_requires_same_page(self):
        self.screen.revision += 1
        result = self.api.action("back", **self.args)
        self.assertFalse(result["ok"])
        self.assertFalse(self.screen.inputs)

    def test_swipe_checks_settled_page(self):
        pages = []
        original = self.e._read

        def fake():
            data = original()
            data["reader"] = "active"
            if self.screen.inputs:
                pages.append(1)
                data["nodes"][0]["text"] = "过渡中" if len(pages) == 1 else "终点"
            return data

        with patch.object(self.e, "_read", side_effect=fake):
            result = self.api.action(
                "scroll",
                {"until": "终点", "max_scrolls": 4, "settle_ms": 0},
                **self.args,
            )
        self.assertTrue(result["ok"])
        self.assertEqual(self.screen.inputs, ["swipe"])
        self.assertGreaterEqual(len(pages), 3)

    def test_known_refusal_does_not_replay_or_report_unknown(self):
        original = self.screen.request

        def refuse(cmd):
            if cmd["op"] == "swipe":
                raise Refused("view_changed")
            return original(cmd)

        with patch.object(self.screen, "request", side_effect=refuse):
            result = self.api.action(
                "scroll", {"max_scrolls": 2, "until": "终点"}, **self.args
            )
        self.assertEqual(result["last_input"], "no")
        self.assertFalse(result["ok"])
        self.assertEqual(result["metrics"]["inputs_confirmed"], 0)

    def test_active_reader_respects_explicit_settle(self):
        original = self.e._read

        def active():
            return {**original(), "reader": "active"}

        with (
            patch.object(self.e, "_read", side_effect=active),
            patch("Agent_Mobile.engine.time.sleep") as sleep,
        ):
            r = self.api.action(
                "tap",
                {"text": "新建笔记", "until": "编辑笔记", "settle_ms": 450},
                **self.args,
            )
            self.assertTrue(r["ok"])
            sleep.assert_called_once_with(0.45)

    def test_context_restricts_duplicate_controls(self):
        page = {
            "nodes": [
                {"path": "r.0.0", "text": "甲"},
                {"path": "r.0.1", "text": "编辑", "key": "A"},
                {"path": "r.1.0", "text": "乙"},
                {"path": "r.1.1", "text": "编辑", "key": "B"},
            ]
        }
        node, card = resolve(Step(op="tap", text="编辑", within="乙"), page, page)
        self.assertEqual((node["key"], card["text"]), ("B", "乙"))
        page["nodes"].append({"path": "r.1.2", "text": "编辑"})
        with self.assertRaises(Halt):
            resolve(Step(op="tap", text="编辑", within="乙"), page, page)

    def test_read_pages_and_emoji(self):
        self.screen.state = "editor"
        self.screen.value = "🙂中文\n" * 210
        result = self.api.action(
            "read",
            {"resource": "demo.notes:id/body", "offset": 300, "limit": 37},
            **self.args,
        )
        self.assertEqual(
            result["completed"][0]["read"]["text"], self.screen.value[300:337]
        )
        self.assertEqual(result["metrics"]["inputs_confirmed"], 0)

    def test_stale_screen_ref(self):
        self.screen.revision = 1
        r = self.api.action("long_press", {"ref": 2}, **self.args)
        self.assertFalse(r["ok"])
        self.assertEqual(r["next"], "observe")
        self.assertEqual(self.screen.inputs, [])

    def test_screen_capture_race(self):
        def changed():
            self.screen.state = "editor"
            return b"ignored"

        self.screen.screenshot = changed
        with self.assertRaises(Halt):
            self.api.action("screenshot", session=self.page["session"])
        self.assertIsNone(self.e.frame)

    def test_ocr_crop_and_scale_bounds(self):
        buf = BytesIO()
        Image.new("RGB", (200, 120), "white").save(buf, "PNG")
        data = buf.getvalue()
        _, meta = window(data, (200, 120), [10, 10, 110, 60], 50)
        self.assertEqual(
            meta, {"origin": [10, 10], "pixels": [50, 25], "scale_to_device": [2, 2]}
        )
        with patch(
            "Agent_Mobile.vision.recognize",
            return_value=[{"text": "标 题", "bounds": [0, 5, 50, 25]}],
        ):
            r = ocr(data, (200, 120), [10, 10, 110, 60], query="标题")
        self.assertEqual(r["lines"][0]["bounds"], [10, 15, 60, 35])
        with self.assertRaises(Halt):
            window(data, (100, 100))
        with self.assertRaises(Halt):
            window(data, (200, 120), [100, 60, 20, 90])
