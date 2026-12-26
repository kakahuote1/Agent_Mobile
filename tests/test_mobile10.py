"""Reproduce dynamic maps, delayed search and ambiguous lists without a device."""

import io
import unittest
import zlib
from unittest.mock import Mock, patch
from PIL import Image, ImageDraw
from Agent_Mobile import pixels, vision
from Agent_Mobile.agent import Agent
from Agent_Mobile.common import Halt, Lost
from Agent_Mobile.demo import Demo
from Agent_Mobile.steps import Step, validate_plan


def png(image):
    buf = io.BytesIO()
    image.save(buf, "PNG")
    return buf.getvalue()


class Frames(unittest.TestCase):
    def test_worker_timeout_does_not_mask_ocr_failure_or_duplicate_worker(self):
        import subprocess

        worker = vision._Worker()
        proc = Mock(stdin=io.BytesIO(), stdout=io.BytesIO(b"AMOCR1\ninvalid\n"))
        proc.poll.return_value = None
        proc.wait.side_effect = subprocess.TimeoutExpired("ocr", 2)
        worker.process = proc
        with self.assertRaisesRegex(
            vision.OcrFailure, "recognition failed.*shutdown pending"
        ):
            worker.run(b"fixture", "en-US")
        self.assertIs(worker.retiring, proc)
        with patch.object(vision.subprocess, "Popen") as start:
            with self.assertRaisesRegex(vision.OcrFailure, "not exited"):
                worker.run(b"fixture", "en-US")
            start.assert_not_called()
        proc.poll.return_value = 1
        proc.wait.side_effect = None
        worker.close()
        self.assertIsNone(worker.retiring)
        self.assertTrue(proc.stdout.closed)

    def test_bounded_codec(self):
        raw = bytes(range(64))
        filtered = b"".join(b"\0" + raw[i : i + 16] for i in range(0, len(raw), 16))
        payload = zlib.compress(filtered)
        region = [19, 22, 23, 26]
        frame = pixels.decode(payload, (100, 100), region)
        self.assertEqual(frame.image.tobytes(), raw)
        self.assertEqual(pixels.crop(frame, frame.size, [19, 22, 21, 24]).size, (2, 2))
        for bad in (
            payload[:-2],
            payload + b"xx",
            zlib.compress(b"\7" + filtered[1:]),
            zlib.compress(filtered[:-1]),
            zlib.compress(raw * 100),
            b"damaged",
        ):
            with self.assertRaises(Lost):
                pixels.decode(bad, (100, 100), region)
        for box in ([18, 22, 23, 26], [10, 10, 9, 22], [-1, 1, 30, 30], None):
            with self.assertRaises(Halt):
                pixels.crop(frame, frame.size, box)

    def test_png_parity_with_native_crop_and_thumbnail(self):
        src = Image.new("RGBA", (1240, 2772), "#ededed")
        d = ImageDraw.Draw(src)
        d.rectangle((368, 231, 600, 400), fill="#571245")
        box = (250, 180, 640, 464)
        raw = src.crop(box).tobytes()
        stride = (box[2] - box[0]) * 4
        filtered = b"".join(
            b"\0" + raw[i : i + stride] for i in range(0, len(raw), stride)
        )
        frame = pixels.decode(zlib.compress(filtered, 1), src.size, box)
        original = png(src)
        for edge in (0, 205, 640):
            expected, meta = vision.window(original, src.size, box, edge)
            actual, after = vision.window(frame, src.size, box, edge)
            self.assertEqual(meta, after)
            self.assertEqual(
                Image.open(io.BytesIO(expected)).tobytes(),
                Image.open(io.BytesIO(actual)).tobytes(),
            )
            if not edge:
                self.assertIs(actual, frame.png)


class Flow(unittest.TestCase):
    def setUp(self):
        self.a = Agent(Demo())
        self.addCleanup(self.a.close)
        self.view = self.a.run(app="demo.notes")["view"]
        self.link = self.a.e.link
        self.original = self.link._screen

    def refresh(self):
        self.view = self.a.inspect(mode="refresh")["view"]

    def run_steps(self, *steps, **opts):
        return self.a.run(view=self.view, steps=list(steps), **opts)

    def test_result_wait_is_not_satisfied_by_editor(self):
        self.link.state = "editor"
        self.link.focus = True
        self.refresh()
        result = self.run_steps(
            dict(
                op="fill",
                focused=True,
                value="站名",
                until_result="站名",
                when="编辑笔记",
                timeout_ms=155,
                settle_ms=0,
            )
        )
        self.assertEqual(result["input"], "sent", result)
        self.assertEqual(self.link.inputs, ["fill"])

    def test_delayed_next_guard(self):
        self.link.state = "editor"
        self.link.focus = True
        calls = 0

        def pending():
            nonlocal calls
            p = self.original()
            if self.link.value:
                calls += 1
                if calls >= 3:
                    p["nodes"][2].update(text="6号线")
            return p

        self.link._screen = pending
        self.refresh()
        r = self.run_steps(
            dict(
                op="fill",
                focused=True,
                value="站名",
                when="编辑笔记",
                until="站名",
                settle_ms=0,
            ),
            dict(op="clear", focused=True, when="6号线", gone="站名", settle_ms=0),
        )
        self.assertEqual(r["confirmed"], 2, r)
        self.assertEqual(self.link.inputs, ["fill", "clear"])

    def test_delayed_non_editor_result(self):
        self.link.state = "editor"
        self.link.focus = True
        calls = 0

        def pending():
            nonlocal calls
            p = self.original()
            if self.link.value:
                calls += 1
                if calls >= 3:
                    p["nodes"][2].update(text="站名")
            return p

        self.link._screen = pending
        self.refresh()
        r = self.run_steps(
            dict(
                op="fill",
                focused=True,
                value="站名",
                when="编辑笔记",
                until_result="站名",
                settle_ms=0,
            )
        )
        self.assertEqual(r["status"], "done", r)
        self.assertGreaterEqual(calls, 3)

    def test_no_effect_blocks_another_input_and_does_not_retry(self):
        silent = dict(op="point", xy=[250, 400], when="笔记列表", settle_ms=0)
        args = [silent, dict(op="tap", text="新建笔记", when="笔记列表")]
        result = self.run_steps(*args, request_id="noop")
        self.assertEqual(result["code"], "UNVERIFIED_EFFECT", result)
        self.assertEqual(result["confirmed"], 1)
        self.assertEqual(result["input"], "sent")
        self.assertTrue(self.run_steps(*args, request_id="noop")["replayed"])
        self.assertEqual(self.link.inputs, ["point"])

    def test_change_rejects_preexisting_guard(self):
        r = self.run_steps(
            dict(
                op="point",
                xy=[250, 410],
                when="笔记列表",
                verify="change",
                until="笔记列表",
                timeout_ms=150,
                settle_ms=0,
            )
        )
        self.assertEqual(r["code"], "UNVERIFIED_EFFECT", r)
        self.assertEqual(self.link.inputs, ["point"])

    def test_verified_touch_dispatch(self):
        orig = self.link.request
        self.link.request = Mock(side_effect=orig)
        r = self.run_steps(
            dict(
                op="tap",
                text="新建笔记",
                touch=True,
                when="笔记列表",
                verify="change",
                until="编辑笔记",
                settle_ms=0,
            )
        )
        self.assertEqual(r["effect"], "condition_met", r)
        self.assertEqual(
            len(
                [x for x in self.link.request.call_args_list if x.args[0].get("touch")]
            ),
            1,
        )

    def _before_after(self, variants):
        def tree():
            p = self.original()
            p.update(width=300, height=640, webview=True)
            return p

        self.link._screen = tree
        self.refresh()
        self.link.screenshot = Mock(
            side_effect=[png(Image.new("RGB", (300, 640), c)) for c in variants]
        )
        return self.run_steps(
            dict(
                op="point",
                xy=[88, 201],
                when="笔记列表",
                verify="visual",
                verify_region=[20, 120, 288, 560],
                settle_ms=0,
            )
        )

    def test_persistent_canvas_change(self):
        out = self._before_after(["white", "black", "black"])
        self.assertEqual(out["effect"], "visual_change", out)
        self.assertEqual(self.link.inputs, ["point"])

    def test_moving_pixels_are_not_stable(self):
        out = self._before_after(["white", "red", "green", "blue"])
        self.assertEqual(out["code"], "UNVERIFIED_EFFECT", out)
        self.assertEqual(self.link.inputs, ["point"])

    def test_transient_press_is_not_confirmation(self):
        out = self._before_after(["white", "black", "white", "white"])
        self.assertEqual(out["code"], "UNVERIFIED_EFFECT", out)
        self.assertEqual(self.link.inputs, ["point"])

    def test_visual_and_ocr_one_capture(self):
        self.link.screenshot = Mock(
            return_value=png(Image.new("RGB", (1080, 2160), "white"))
        )
        with (
            patch.object(vision, "prepare"),
            patch.object(
                vision,
                "recognize",
                return_value=[dict(text="正文", bounds=[8, 12, 48, 32])],
            ),
        ):
            r, image = self.run_steps(
                dict(op="tap", text="新建笔记", settle_ms=0),
                look=dict(mode="visual", region=[100, 125, 700, 525], max_edge=300),
            )
        self.link.screenshot.assert_called_once()
        self.assertEqual(Image.open(io.BytesIO(image)).size, (300, 200))
        self.assertEqual(r["look"]["ocr"]["lines"][0]["bounds"], [108, 137, 148, 157])
        self.assertEqual(r["look"]["image"]["scale_to_device"], [2.0, 2.0])

    def test_visual_keeps_preview_after_ocr_failure(self):
        self.link.screenshot = Mock(
            return_value=png(Image.new("RGB", (1080, 2160), "white"))
        )
        with (
            patch.object(vision, "prepare"),
            patch.object(
                vision, "recognize", side_effect=vision.OcrFailure("unsupported")
            ),
        ):
            r, image = self.a.inspect(
                view=self.view, mode="visual", region=[0, 200, 260, 455]
            )
        self.assertIn("ocr_error", r)
        self.assertTrue(image)
        self.link.screenshot.assert_called_once()

    def lists(self):
        def tree():
            p = self.original()
            for i, n in enumerate(p["nodes"]):
                n.update(
                    scroll=True, id="", bounds=[15, 40 + i * 600, 900, 540 + i * 600]
                )
            return p

        self.link._screen = tree
        self.refresh()

    def test_scroll_index_keeps_absolute_refs(self):
        self.lists()
        reads = self.a.e.reads
        result = self.a.inspect(mode="containers", view=self.view, start=1, limit=1)
        self.assertEqual(result["total"], 2)
        self.assertEqual(result["containers"][0]["ref"], 2)
        self.assertEqual(self.a.e.reads, reads)
        self.assertNotIn("id", result["containers"][0])

    def test_select_idless_container(self):
        self.lists()
        raw = self.a.e.raw
        for native in [True, False]:
            step = Step(
                op="scroll",
                container_ref=2,
                native=native,
                direction="down",
                when="笔记列表",
            )
            cmd = self.a.e._command(step, raw)
            if native:
                self.assertEqual(cmd["key"], raw["nodes"][1]["key"])
            else:
                self.assertTrue(640 < cmd["y2"] < cmd["y"] < 1140)

    def test_container_changed_after_view(self):
        self.lists()
        self.link._screen = self.original
        r = self.run_steps(
            dict(op="scroll", container_ref=2, when="笔记列表", native=True)
        )
        self.assertEqual(r["input"], "not_sent")
        self.assertFalse(self.link.inputs)

    def test_invalid_mixes_rejected(self):
        for spec in (
            dict(op="tap", text="x", touch=True),
            dict(op="scroll", container_ref=2),
            dict(op="scroll", container_ref=2, container="list", when="x"),
            dict(op="point", xy=[1, 2], verify="visual"),
            dict(op="tap", text="x", until_result="x", until="x"),
        ):
            with self.assertRaises(ValueError):
                Step(**spec)
        with self.assertRaises(Halt):
            validate_plan(
                [
                    Step(op="assert", until="x"),
                    Step(op="scroll", container_ref=1, when="x"),
                ]
            )

    def map(self):
        src = Image.new("RGB", (680, 500), "#f6f6f6")
        ImageDraw.Draw(src).ellipse(
            (351, 224, 379, 252), fill="white", outline="#7068b6", width=4
        )

        def tree():
            p = self.original()
            p.update(width=680, height=500, webview=True)
            p["nodes"] = p["nodes"][:1]
            p["nodes"][0].update(text="西安南站", bounds=[110, 120, 240, 160])
            return p

        self.link._screen = tree
        self.refresh()
        self.link.screenshot = Mock(return_value=png(src))

    def test_relocate_from_same_full_frame_and_recheck(self):
        self.map()
        with (
            patch.object(vision, "prepare"),
            patch.object(
                vision,
                "ocr",
                side_effect=[
                    dict(matched=0, lines=[]),
                    dict(
                        matched=1,
                        lines=[dict(text="西 安 南 站", bounds=[399, 222, 517, 254])],
                    ),
                ],
            ),
        ):
            r, _ = self.a.inspect(view=self.view, mode="marker", query="西安南站")
        self.assertEqual(r["label_source"], "relocated_ocr")
        self.assertEqual(r["total"], 1, r)
        self.assertLessEqual(abs(r["markers"][0]["xy"][0] - 365), 2)
        self.assertEqual(self.link.screenshot.call_count, 2)
        self.view = r["view"]
        self.link.screenshot.return_value = png(Image.new("RGB", (680, 500), "white"))
        r = self.run_steps(dict(op="point", marker=1, when="西安南站"))
        self.assertEqual(r["input"], "not_sent")
        self.assertFalse(self.link.inputs)

    def test_no_nearest_or_partial_text_fallback(self):
        self.map()
        for names in (["西安南站广场"], ["西安南站", "西安南站"], ["其他站"]):
            rows = [dict(text=t, bounds=[399, 222, 517, 254]) for t in names]
            with (
                patch.object(vision, "prepare"),
                patch.object(
                    vision, "ocr", return_value=dict(matched=len(rows), lines=rows)
                ),
            ):
                out = self.a.inspect(view=self.view, mode="marker", query="西安南站")
            self.assertEqual(out["code"], "LABEL_UNVERIFIED", out)
            self.assertIsNone(self.a.e.markers)
            self.view = out["view"]
        self.assertFalse(self.link.inputs)
