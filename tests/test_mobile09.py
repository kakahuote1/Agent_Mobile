"""0.9 offline regressions for call coalescing, gesture budgets and visual targeting."""

import asyncio
import io
import json
import unittest
from unittest.mock import patch, Mock
from PIL import Image, ImageDraw
from Agent_Mobile.agent import Agent
from Agent_Mobile.demo import Demo
from Agent_Mobile.fleet import Fleet
from Agent_Mobile.steps import Step


class Workflow(unittest.TestCase):
    def setUp(self):
        self.a = Agent(Demo())
        self.addCleanup(self.a.close)
        self.view = self.a.run(app="demo.notes")["view"]

    def test_follow_focus_without_an_intermediate_call(self):
        plan = [
            dict(op="tap", text="新建笔记", when="笔记列表", until="编辑笔记"),
            dict(
                op="fill",
                focused=True,
                when="编辑笔记",
                value="内容",
                until="已输入2字",
            ),
            dict(op="tap", text="保存草稿", when="已输入2字", until="打开草稿"),
        ]
        p = self.a.run(
            view=self.view, steps=plan, pick=["打开草稿", "新建笔记", "missing"]
        )
        self.assertEqual(p["confirmed"], 3, p)
        self.assertEqual([x["total"] for x in p["matches"]], [1, 1, 0])
        self.assertEqual(self.a.e.link.saved, "内容")
        self.assertEqual(len(self.a.e.link.inputs), 3)

    def test_one_frame_picks_and_redaction(self):
        out = self.a.run(view=self.view, steps=[dict(op="tap", text="新建笔记")])
        out = self.a.run(
            view=out["view"],
            steps=[
                dict(op="fill", focused=True, when="编辑笔记", value="not-for-output")
            ],
        )
        before = self.a.e.reads
        out = self.a.inspect(
            view=out["view"], pick=["编辑", "保存", "EditText", "missing"]
        )
        self.assertEqual(before, self.a.e.reads)
        self.assertEqual([r["total"] for r in out["matches"]], [1, 1, 1, 0])
        self.assertNotIn("not-for-output", json.dumps(out))
        self.assertEqual(out["matches"][2]["nodes"][0]["ref"], 2)
        self.assertIn("bounds", out["matches"][2]["nodes"][0])

    def test_bad_picks_and_focus_never_dispatch(self):
        for pick in ([""], ["a"] * 9, "label", ["a", "a"]):
            r = self.a.run(
                view=self.view, steps=[dict(op="tap", text="新建笔记")], pick=pick
            )
            self.assertEqual(r["input"], "not_sent")
        for kwargs in (
            dict(op="fill", focused=True, value="x"),
            dict(op="tap", focused=True, when="a"),
            dict(op="clear", ref=1, focused=True, when="x"),
        ):
            with self.assertRaises(ValueError):
                Step(**kwargs)
        self.assertEqual(self.a.e.link.inputs, [])

    def test_wait_for_delayed_focus(self):
        demo = self.a.e.link
        original = demo._screen

        def screen():
            p = original()
            if demo.state == "editor" and not getattr(demo, "late", False):
                demo.late = True
                p["nodes"][1].pop("focus", None)
            return p

        demo._screen = screen
        plan = [
            dict(op="tap", text="新建笔记", until="编辑笔记", settle_ms=0),
            dict(op="fill", focused=True, when="编辑笔记", value="正文", settle_ms=0),
        ]
        r = self.a.run(view=self.view, steps=plan)
        self.assertEqual(r["confirmed"], 2, r)
        self.assertEqual(demo.inputs, ["tap", "fill"])

    def test_ocr_failure_keeps_a_fresh_view(self):
        from Agent_Mobile.vision import OcrFailure

        demo = self.a.e.link
        demo.screenshot = Mock(return_value=b"mock")
        with (
            patch("Agent_Mobile.server.prepare") as warm,
            patch("Agent_Mobile.server.ocr", side_effect=OcrFailure("startup")),
        ):
            out = self.a.inspect(mode="ocr", view=self.view)
            warm.assert_called_once()
        self.assertEqual(out["code"], "OCR_FAILED", out)
        self.assertNotEqual(out["view"], self.view)
        self.assertTrue(self.a.inspect(view=out["view"])["cached"])
        self.assertFalse(demo.inputs)

    def test_visual_tail_failure_no_replay(self):
        steps = [dict(op="tap", text="新建笔记", when="笔记列表", settle_ms=0)]
        for bad in (
            {"mode": "send"},
            {"mode": "marker"},
            {"mode": "screenshot", "region": [10, 0, 1, 5]},
            {"mode": "ocr", "language": "_"},
        ):
            self.assertEqual(
                self.a.run(view=self.view, steps=steps, look=bad)["input"], "not_sent"
            )
        self.assertFalse(self.a.e.link.inputs)
        args = dict(
            view=self.view, steps=steps, look={"mode": "screenshot"}, request_id="once"
        )
        result = self.a.run(**args)
        self.assertEqual(result["confirmed"], 1)
        self.assertEqual(result["look"]["status"], "stopped")
        self.assertNotIn("page", result)
        self.assertTrue(self.a.run(**args)["replayed"])
        self.assertEqual(self.a.e.link.inputs, ["tap"])

    def test_tail_picks_only_the_latest_view(self):
        demo = self.a.e.link
        size = self.a.e.raw["width"], self.a.e.raw["height"]
        buf = io.BytesIO()
        Image.new("RGB", size).save(buf, "PNG")
        demo.screenshot = Mock(return_value=buf.getvalue())
        data, img = self.a.run(
            view=self.view,
            steps=[dict(op="swipe", direction="up", when="笔记列表", settle_ms=0)],
            look={"mode": "screenshot", "region": [12, 30, 240, 180]},
            pick=["新建笔记"],
        )
        self.assertEqual(data["confirmed"], 1)
        self.assertEqual(data["view"], self.a.e.frame)
        self.assertEqual(data["look"]["image"]["origin"], [12, 30])
        self.assertEqual(data["matches"][0]["total"], 1)
        self.assertEqual(Image.open(io.BytesIO(img)).size, (228, 150))
        demo.screenshot.assert_called_once()

    def test_ambiguous_focus_or_occupied_never_fills(self):
        self.a.run(view=self.view, steps=[dict(op="tap", text="新建笔记", settle_ms=0)])
        demo = self.a.e.link
        screen = demo._screen

        def duplicate():
            p = screen()
            p["nodes"].append(dict(p["nodes"][1], key="other"))
            return p

        for mode in ("ambiguous", "no_focus", "occupied"):
            demo._screen = duplicate if mode == "ambiguous" else screen
            demo.focus = mode != "no_focus"
            demo.value = " " if mode == "occupied" else ""
            view = self.a.inspect(mode="refresh")["view"]
            result = self.a.run(
                view=view,
                steps=[dict(op="fill", focused=True, when="编辑笔记", value="内容")],
            )
            self.assertEqual(result["input"], "not_sent", result)
        self.assertEqual(demo.inputs, ["tap"])

    def test_native_guard_rejects_ambiguous_list(self):
        from Agent_Mobile.common import Halt

        raw = self.a.e.raw
        for x in raw["nodes"]:
            x["scroll"] = True
        step = Step(op="scroll", when="笔记列表", direction="down", native=True)
        with self.assertRaises(Halt):
            self.a.e._command(step, raw)
        step = Step(
            op="scroll",
            when="笔记列表",
            direction="up",
            native=True,
            container=raw["nodes"][1]["id"],
        )
        cmd = self.a.e._command(step, raw)
        self.assertFalse(cmd["forward"])
        self.assertEqual(cmd["op"], "native_scroll")
        self.assertNotIn("gestureSteps", cmd)
        for args in (
            dict(direction="left", when="笔记列表"),
            dict(direction="up"),
            dict(when="笔记列表", gesture_steps=22),
        ):
            with self.assertRaises(ValueError):
                Step(op="scroll", native=True, **args)

    def test_trace_is_opt_in(self):
        from Agent_Mobile.interface import create_agent

        svc = create_agent(Fleet({"default": self.a}))

        async def test():
            tool = "Agent_Mobile_inspect"
            for trace in (False, True):
                data = await svc.call_tool(
                    tool, {"view": self.view, "pick": ["新建"], "trace": trace}
                )
                obj = json.loads(data[0].text)
                self.assertEqual("timing" in obj, trace)
                if trace:
                    self.assertGreaterEqual(obj["timing"]["service_ms"], 0)
                    self.assertNotIn("笔记", str(obj["timing"]))

        asyncio.run(test())

    def test_swipe_options(self):
        for bad in (1, 999, -1):
            with self.assertRaises(ValueError):
                Step(op="swipe", direction="up", gesture_steps=bad)
        full = self.a.e.raw
        self.assertEqual(
            self.a.e._command(Step(op="swipe", direction="up"), full)["gestureSteps"],
            32,
        )
        self.assertEqual(
            self.a.e._command(
                Step(op="swipe", xy=[300, 600, 300, 50], when="笔记列表"), full
            ).get("gestureSteps", 55),
            55,
        )
        self.assertEqual(
            self.a.e._command(
                Step(op="scroll", direction="down", gesture_steps=20), full
            )["gestureSteps"],
            20,
        )


def chart(scale=1, side="left", shape="ring", second=False, night=False):
    bg = "#20232a" if night else "#f5f6f7"
    ink = "#ffb150" if night else "#7068b6"
    pic = Image.new("RGB", (460 * scale, 350 * scale), bg)
    draw = ImageDraw.Draw(pic)
    label = [170 * scale, 150 * scale, 278 * scale, 182 * scale]
    centers = {
        "left": (149, 166),
        "right": (299, 166),
        "top": (224, 129),
        "bottom": (224, 203),
    }

    def ring(where):
        x, y = centers[where]
        draw.line(
            (x * scale, y * scale, (x - 32) * scale, (y + 53) * scale),
            fill=ink,
            width=6 * scale,
        )
        box = [n * scale for n in (x - 12, y - 12, x + 12, y + 12)]
        if shape == "ring":
            draw.ellipse(box, fill=bg, outline=ink, width=3 * scale)
        if shape == "dot":
            draw.ellipse(box, fill=ink)
        if shape == "arc":
            draw.arc(box, 0, 245, fill=ink, width=3 * scale)
        if shape == "square":
            draw.rectangle(box, fill=bg, outline=ink, width=3 * scale)

    ring(side)
    if second:
        ring("right")
    draw.rectangle(label, outline="black")
    buf = io.BytesIO()
    pic.save(buf, "PNG")
    return buf.getvalue(), pic.size, label, [v * scale for v in centers[side]]


class Vision(unittest.TestCase):
    def test_ocr_startup_and_response_are_distinguished(self):
        from Agent_Mobile.vision import _Worker, OcrFailure

        worker = _Worker()
        self.addCleanup(worker.close)
        for msg, phase in [
            (b"NO\n", "startup"),
            (b"AMOCR1\ninvalid\n", "recognition"),
            (b"AMOCR1\n[]\n[]\n", None),
        ]:
            proc = Mock(stdin=io.BytesIO(), stdout=io.BytesIO(msg))
            proc.poll.return_value = None
            worker.process = proc
            if phase:
                with self.assertRaisesRegex(OcrFailure, phase):
                    worker.run(b"png", "en-US")
                self.assertIsNone(worker.process)
            else:
                self.assertEqual(worker.run(b"png", "en-US"), [])
                self.assertEqual(worker.run(b"png", "en-US"), [])
                self.assertTrue(worker.ready)

    def test_crop_advisory(self):
        from Agent_Mobile.vision import ocr

        data, size = chart()[:2]
        with patch(
            "Agent_Mobile.vision.recognize",
            return_value=[
                dict(text="edge", bounds=[2, 20, 90, 36]),
                dict(text="middle", bounds=[20, 20, 90, 36]),
            ],
        ):
            lines = ocr(data, size, region=[10, 10, 200, 70])["lines"]
            self.assertTrue(lines[0]["near_crop_edge"])
            self.assertNotIn("near_crop_edge", lines[1])
            self.assertEqual(lines[0]["bounds"], [12, 30, 100, 46])

    def test_geometry(self):
        from Agent_Mobile.markers import detect

        for scale in [1, 2, 3]:
            for side in ["left", "right", "top", "bottom"]:
                for night in (True, False):
                    png, size, label, pt = chart(scale, side, night=night)
                    with self.subTest(scale=scale, side=side, night=night):
                        got = detect(png, size, label)
                        self.assertEqual(len(got), 1, got)
                        self.assertLessEqual(
                            max(abs(a - b) for a, b in zip(pt, got[0]["xy"])), 2
                        )

    def test_reject_lines_squares_and_keep_alternatives(self):
        from Agent_Mobile.markers import detect

        for shape in ("none", "square", "dot", "arc"):
            self.assertEqual(detect(*chart(shape=shape)[:3]), [])
        self.assertEqual(len(detect(*chart(second=True)[:3])), 2)

    def test_phone_dimensions(self):
        from Agent_Mobile.markers import analyze

        p = Image.new("RGB", (1240, 2772), "#eeeeee")
        d = ImageDraw.Draw(p)
        d.line((440, 1770, 572, 1658), fill="#7256b0", width=8)
        d.ellipse((473, 1705, 513, 1745), fill="#ffffff", outline="#7256b0", width=6)
        f = io.BytesIO()
        p.save(f, "PNG")
        marks, digest, _ = analyze(f.getvalue(), p.size, [542, 1694, 714, 1746])
        self.assertEqual(len(marks), 1)
        self.assertIsNotNone(digest)
        self.assertLessEqual(
            max(abs(a - b) for a, b in zip(marks[0]["xy"], [493, 1725])), 2
        )

    def test_marker_guard(self):
        a = Agent(Demo())
        self.addCleanup(a.close)
        a.run(app="demo.notes")
        link = a.e.link
        orig = link._screen
        png, size, label, point = chart()

        def tree():
            p = orig()
            p["width"], p["height"] = size
            p["nodes"] = p["nodes"][:1]
            p["nodes"][0].update(bounds=label, text="站点")
            return p

        link._screen = tree
        link.screenshot = Mock(return_value=png)
        v = a.inspect(mode="refresh")["view"]
        out, preview = a.inspect(view=v, mode="marker", query="站点")
        self.assertEqual(out["markers"][0]["index"], 1)
        self.assertEqual(
            Image.open(io.BytesIO(preview)).size, tuple(out["preview"]["pixels"])
        )
        self.assertLess(len(preview), len(png))
        self.assertFalse(a.e.visual)
        self.assertFalse(link.inputs)
        link.screenshot.return_value = chart(second=True)[0]
        ambiguous, _ = a.inspect(view=out["view"], mode="marker", query="站点")
        self.assertEqual(ambiguous["total"], 2)
        refused = a.run(
            view=ambiguous["view"], steps=[dict(op="point", marker=1, when="站点")]
        )
        self.assertEqual(refused["input"], "not_sent")
        link.screenshot.return_value = png
        out, _ = a.inspect(
            view=a.inspect(mode="refresh")["view"], mode="marker", query="站点"
        )
        link.screenshot.return_value = chart(side="right")[0]
        r = a.run(view=out["view"], steps=[dict(op="point", marker=1, when="站点")])
        self.assertEqual(r["input"], "not_sent")
        self.assertFalse(link.inputs)
        v = a.inspect(mode="refresh")["view"]
        fresh, _ = a.inspect(view=v, mode="marker", query="站点")
        a.e.captured -= 20
        self.assertEqual(
            a.run(view=fresh["view"], steps=[dict(op="point", marker=1, when="站点")])[
                "input"
            ],
            "not_sent",
        )
        out, _ = a.inspect(
            view=a.inspect(mode="refresh")["view"], mode="marker", query="站点"
        )
        r = a.run(view=out["view"], steps=[dict(op="point", marker=1, when="站点")])
        self.assertEqual(r["confirmed"], 1, r)
        self.assertEqual(link.inputs, ["point"])
