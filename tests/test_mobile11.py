"""Read-only recovery, page readiness and scoped input without a device."""

import io
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from Agent_Mobile.agent import Agent
from Agent_Mobile.demo import Demo
from Agent_Mobile.steps import Step


BOX = [0, 0, 320, 480]


def image(mode):
    pic = Image.new("RGB", (320, 480), "#f7f7f7")
    draw = ImageDraw.Draw(pic)
    if mode == "spinner":
        draw.ellipse((138, 218, 182, 262), outline="#131363", width=4)
    if mode == "lines":
        for y in (81, 181, 315, 405):
            draw.line((5, y, 300, y - 12), fill="#552277", width=6)
            draw.ellipse((123, y - 14, 138, y), fill="black")
    out = io.BytesIO()
    pic.save(out, "PNG")
    return out.getvalue()


class Flow(unittest.TestCase):
    def setUp(self):
        self.a = Agent(Demo())
        self.addCleanup(self.a.close)
        start = self.a.run(app="demo.notes")
        self.link = self.a.e.link
        self.orig = self.link._screen

        def screen():
            return {**self.orig(), "width": 320, "height": 480, "window": 3}

        self.link._screen = screen
        self.view = self.a.inspect(mode="refresh", view=start["view"])["view"]

    def call(self, *plan, **kw):
        return self.a.run(view=self.view, steps=list(plan), **kw)

    def test_blank_then_spinner_then_content(self):
        self.link.screenshot = Mock(
            side_effect=[image(x) for x in ("blank", "spinner", "lines", "lines")]
        )
        r = self.call(dict(op="wait", ready_region=BOX, timeout_ms=1800))
        self.assertEqual(r["status"], "done", r)
        self.assertGreaterEqual(self.link.screenshot.call_count, 3)
        self.assertFalse(self.link.inputs)

    def test_empty_canvas_stops_remaining_input_and_replays_only_receipt(self):
        self.link.screenshot = Mock(return_value=image("blank"))
        plan = [
            dict(
                op="tap",
                text="新建笔记",
                until="编辑笔记",
                ready_region=BOX,
                timeout_ms=350,
                settle_ms=0,
            ),
            dict(op="fill", text="正文", value="no"),
        ]
        r = self.call(*plan, request_id="once")
        self.assertEqual(r["code"], "PAGE_NOT_READY", r)
        self.assertEqual(r["recovery"], "refreshed")
        self.assertEqual(r["next"], "screenshot")
        self.assertNotEqual(r["view"], self.view)
        self.assertTrue(self.a.inspect(view=r["view"])["cached"])
        self.assertEqual(r["input"], "sent")
        self.assertEqual(r["confirmed"], 1)
        self.assertTrue(self.call(*plan, request_id="once")["replayed"])
        self.assertEqual(self.link.inputs, ["tap"])

    def test_bad_ready_bounds_rejected_before_input(self):
        r = self.call(dict(op="tap", text="新建笔记", ready_region=[0, 0, 100, 1000]))
        self.assertNotEqual(r["status"], "done")
        self.assertFalse(self.link.inputs)

    def test_scoped_vertical_list_defaults_native_and_respects_opt_out(self):
        page = self.a.e.raw
        page["nodes"][0].update(role="RecyclerView", scroll=True, bounds=BOX)
        for options, op in [
            ({}, "native_scroll"),
            ({"native": False}, "swipe"),
            ({"gesture_steps": 40}, "swipe"),
        ]:
            step = Step(op="scroll", when="笔记列表", container_ref=1, **options)
            cmd = self.a.e._command(step, page)
            self.assertEqual(cmd["op"], op)
            if op == "swipe":
                self.assertLessEqual(cmd["y"] - cmd["y2"], 150)

    def test_lost_container_stops_batch(self):
        def screen():
            p = self.orig()
            if not self.link.inputs:
                p["nodes"][0].update(role="RecyclerView", scroll=True, bounds=BOX)
            return p

        self.link._screen = screen
        self.view = self.a.inspect(mode="refresh")["view"]
        r = self.call(
            dict(op="scroll", container_ref=1, when="笔记列表", settle_ms=0),
            dict(op="tap", text="新建笔记", when="笔记列表"),
        )
        self.assertEqual(r["code"], "SCROLL_CONTEXT_CHANGED", r)
        self.assertEqual(r["recovery"], "refreshed")
        self.assertEqual(r["next"], "containers")
        self.assertEqual(self.link.inputs, ["native_scroll"])

    def visual(self, **kw):
        return self.call(
            dict(
                op="point",
                xy=[88, 201],
                when="笔记列表",
                verify="visual",
                verify_region=[0, 0, 300, 390],
                settle_ms=0,
            ),
            **kw,
        )

    def test_last_verified_frame_supplies_same_call_preview(self):
        self.link.screenshot = Mock(
            side_effect=[image("blank"), image("lines"), image("lines")]
        )
        with (
            patch("Agent_Mobile.vision.prepare"),
            patch("Agent_Mobile.vision.recognize", return_value=[]),
        ):
            r, png = self.visual(look=dict(mode="visual", region=BOX, max_edge=240))
        self.assertEqual(r["status"], "done", r)
        self.assertEqual(Image.open(io.BytesIO(png)).size, (160, 240))
        self.assertEqual(self.link.screenshot.call_count, 3)
        self.assertEqual(len(self.link.inputs), 1)

    def test_animation_recovers_without_second_input(self):
        original = self.link._screen
        frames = []

        def capture():
            frames.append(len(frames))
            return image("lines" if self.link.inputs else "blank")

        def screen():
            p = original()
            if len(frames) >= 2:
                p["nodes"][-1]["text"] = "详情"
            return p

        self.link._screen = screen
        self.link.screenshot = capture
        r = self.visual()
        self.assertEqual(r["status"], "done", r)
        self.assertEqual(len(frames), 4)
        self.assertEqual(len(self.link.inputs), 1)

    def test_rotation_during_capture_is_not_retried(self):
        original = self.link._screen

        def screen():
            p = original()
            if self.link.screenshot.call_count >= 2:
                p["rotation"] = 1
            return p

        self.link.screenshot = Mock(side_effect=[image("blank"), image("lines")])
        self.link._screen = screen
        r = self.visual()
        self.assertNotEqual(r["status"], "done")
        self.assertNotIn("recovery", r)
        self.assertEqual(self.link.screenshot.call_count, 2)
        self.assertEqual(len(self.link.inputs), 1)

    def test_shared_marker_frame_keeps_fingerprint_guard(self):
        from Agent_Mobile.markers import fingerprint

        label = [30, 350, 125, 381]
        for stale in (False, True):
            self.view = self.a.inspect(mode="refresh")["view"]
            self.a.e.markers = (
                label,
                [dict(xy=[50, 323])],
                fingerprint(image("lines" if stale else "blank"), (320, 480), label),
            )
            self.link.screenshot = Mock(
                side_effect=[image("blank"), image("lines"), image("lines")]
            )
            r = self.call(
                dict(
                    op="point",
                    marker=1,
                    when="笔记列表",
                    verify="visual",
                    verify_region=[0, 0, 300, 290],
                    settle_ms=0,
                )
            )
            self.assertEqual(r["status"], "stopped" if stale else "done", r)
            self.assertEqual(self.link.screenshot.call_count, 1 if stale else 3)
            self.assertEqual(len(self.link.inputs), 1)

    def test_automatic_webview_return_gate(self):
        from Agent_Mobile.engine import _ready_region

        step = Step(op="back", until="起点")
        before = dict(nodes=[dict(edit=True, focus=True)])
        page = {**self.a.e.raw, "webview": True, "nodes": [dict(text="起点")] * 24}
        self.assertEqual(_ready_region(step, before, page, False), (32, 120, 288, 360))
        self.assertIsNone(_ready_region(step, page, page, False))
        self.assertIsNone(_ready_region(step, before, {**page, "webview": False}, True))

    def test_last_frame_ocr_screenshot_and_no_cache_between_calls(self):
        for mode in ("screenshot", "ocr"):
            self.view = self.a.inspect(mode="refresh")["view"]
            self.link.screenshot = Mock(
                side_effect=[
                    image("blank"),
                    image("lines"),
                    image("lines"),
                    image("blank"),
                ]
            )
            with (
                patch("Agent_Mobile.vision.prepare"),
                patch("Agent_Mobile.vision.recognize", return_value=[]),
            ):
                out = self.visual(look=dict(mode=mode, region=BOX))
            r = out[0] if isinstance(out, tuple) else out
            self.assertEqual(r["look"]["status"], "done", r)
            self.assertEqual(self.link.screenshot.call_count, 3)
            self.a.inspect(mode="screenshot", view=r["view"])
            self.assertEqual(self.link.screenshot.call_count, 4)

    def test_blank_to_recovered_view_never_allows_old_marker(self):
        self.a.e.markers = ([30, 40, 90, 70], [dict(xy=[20, 40])], b"wrong")
        self.link.screenshot = Mock(return_value=image("blank"))
        r = self.call(dict(op="wait", ready_region=BOX, timeout_ms=120))
        self.assertEqual(r["code"], "PAGE_NOT_READY")
        self.assertNotIn("page", r)
        self.assertNotEqual(r["view"], self.view)
        self.assertIsNone(self.a.e.markers)
        self.assertFalse(self.link.inputs)

    def test_changed_surface_stops_readiness(self):
        original = self.link._screen

        def screen():
            p = original()
            if self.link.screenshot.called:
                p["window"] = 5
            return p

        self.link._screen = screen
        self.link.screenshot = Mock(return_value=image("lines"))
        r = self.call(dict(op="wait", ready_region=BOX, timeout_ms=1800))
        self.assertNotEqual(r["status"], "done")
        self.assertNotIn("recovery", r)
        self.assertEqual(self.link.screenshot.call_count, 1)


class Title(unittest.TestCase):
    def test_sparse_routes_in_one_quarter_not_a_single_divider(self):
        from Agent_Mobile.pixels import has_content

        pic = Image.new("RGB", (114, 160), "white")
        draw = ImageDraw.Draw(pic)
        draw.line((0, 6, 91, 6), fill="orange", width=3)
        self.assertFalse(has_content(pic))
        draw.line((0, 36, 113, 36), fill="green", width=3)
        self.assertTrue(has_content(pic))
        self.assertTrue(has_content(pic.transpose(Image.Transpose.TRANSPOSE)))

    def test_recheck_needs_matching_pixels_and_tree(self):
        from Agent_Mobile.vision import read_labels

        title = dict(text="造字台", bounds=[0, 100, 320, 220])
        page = dict(webview=True, nodes=[title])
        pic = Image.new("RGB", (320, 480), "white")
        ImageDraw.Draw(pic).rectangle((20, 124, 173, 185), outline="black", width=5)
        out = io.BytesIO()
        pic.save(out, "PNG")
        broken = [dict(text="子 口", bounds=[30, 135, 150, 175])]
        for guess in ("造 字 台", "造 字 口", ""):
            with patch(
                "Agent_Mobile.vision.recognize",
                side_effect=[broken, [dict(text=guess, bounds=[40, 40, 115, 80])]],
            ) as worker:
                r = read_labels(out.getvalue(), (320, 480), page, region=BOX)
            self.assertEqual(worker.call_count, 2)
            if guess == "造 字 台":
                self.assertEqual(r["lines"][0]["source"], "ocr+tree")
                self.assertEqual(r["lines"][0]["text"], "造字台")
                self.assertEqual(r["matched"], 1)
            else:
                self.assertEqual(r["lines"][0]["text"], "子 口")
                self.assertNotIn("source", r["lines"][0])

    def test_skip_private_or_truncated_label(self):
        from Agent_Mobile.vision import read_labels

        for flag in ("password", "cut_text", "edit"):
            page = dict(
                webview=True,
                nodes=[dict(text="造字台", bounds=[0, 100, 320, 220], **{flag: True})],
            )
            with patch("Agent_Mobile.vision.recognize", return_value=[]) as worker:
                self.assertFalse(
                    read_labels(image("lines"), (320, 480), page, region=BOX)["lines"]
                )
                self.assertEqual(worker.call_count, 1)
