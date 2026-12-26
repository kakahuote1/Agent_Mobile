"""Local image checks. No device. Run this script from a source checkout."""

import io
import hashlib
import os
from pathlib import Path
import sys
import statistics
import time

from PIL import Image, ImageFont, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from Agent_Mobile import vision, markers, pixels  # noqa: E402
from Agent_Mobile.metrics import measured  # noqa: E402
from test_bridge import BridgeProtocol  # noqa: E402


def pipes():
    BridgeProtocol.setUpClass()
    try:
        for raw, compatible in (
            ("test_active_region_binary_pipe", "test_active_crlf_region"),
            ("test_active_texture", "test_active_crlf_texture"),
        ):
            original = _measure_pipe(raw)
            escaped = _measure_pipe(compatible)
            assert original == escaped, "pixel mismatch across transports"
    finally:
        BridgeProtocol.doClassCleanups()


def _measure_pipe(method):
    case = BridgeProtocol(method)
    try:
        case.setUp()

        def capture(box):
            def shot():
                info, frame = case.engine.observe(
                    case.engine.sid, screenshot=True, capture_region=box
                )
                assert isinstance(frame, pixels.Frame)
                return info, frame

            return measured(shot, {}, time.perf_counter())

        full, src = capture(None)
        buf = io.BytesIO()
        src.image.save(buf, "PNG")
        png = buf.getvalue()
        crop = [0, 410, 1080, 850] if "texture" in method else [240, 810, 636, 1090]
        expected = pixels.crop(png, src.size, crop).tobytes()
        rows = []
        for i in range(19):
            info, frame = capture(crop)
            assert frame.image.tobytes() == expected
            assert info["timing"]["bridge_calls"] == 3
            if i >= 3:
                rows.append(info["timing"])
        print(
            "CRLF" if "crlf" in method else "raw",
            src.size,
            "full PNG bytes",
            len(png),
            "full wire bytes",
            full["timing"]["capture_bytes"],
            "region",
            frame.image.size,
            "wire bytes",
            rows[-1]["capture_bytes"],
            "escape bytes",
            rows[-1].get("escape_bytes", 0),
            "region median ms",
            statistics.median(r["service_ms"] for r in rows),
            "capture median ms",
            statistics.median(r["capture_ms"] for r in rows),
        )
        return hashlib.sha256(src.image.tobytes()).digest()
    finally:
        case.doCleanups()


def maps():
    if os.name != "nt":
        return
    for factor in (1, 2):
        for side in (-1, 1):
            pic = Image.new("RGB", (1240, 2772), "#f6f7f8")
            text = "西安南站" if side < 0 else "造字台"
            font = ImageFont.truetype(
                str(Path(os.environ["SystemRoot"]) / "Fonts/msyh.ttc"), 44 * factor
            )
            draw = ImageDraw.Draw(pic)
            x, y = 640, 1570
            draw.text((x, y), text, font=font, fill="#15151a", anchor="mm")
            bounds = list(draw.textbbox((x, y), text, font=font, anchor="mm"))
            # Match the extra vertical padding of a real accessibility node.
            bounds[1] -= 5 * factor
            bounds[3] += 5 * factor
            cy = (bounds[1] + bounds[3]) // 2
            cx = (bounds[0] if side < 0 else bounds[2]) + side * 48 * factor
            radius = 20 * factor
            color = "#7766b6"
            draw.line(
                (cx, cy, cx + side * 85 * factor, cy - 140 * factor),
                fill=color,
                width=10 * factor,
            )
            draw.ellipse(
                (cx - radius, cy - radius, cx + radius, cy + radius),
                outline=color,
                fill="#f6f7f8",
                width=6 * factor,
            )
            b = io.BytesIO()
            pic.save(b, "PNG")
            raw = b.getvalue()
            stale = [v - 370 if i % 2 else v for i, v in enumerate(bounds)]
            assert markers.locate(raw, pic.size, stale, text, local=True) is None
            for local in (True, False):
                label = markers.locate(
                    raw, pic.size, bounds if local else stale, text, local=local
                )
                assert label, (text, factor, local, vision.ocr(raw, pic.size)["lines"])
                candidates, _, _ = markers.analyze(raw, pic.size, label)
                assert len(candidates) == 1, (text, local, bounds, label, candidates)
                err = max(abs(a - b) for a, b in zip((cx, cy), candidates[0]["xy"]))
                assert err <= 3, err
                print(
                    "OCR",
                    factor,
                    side,
                    "local" if local else "relocated",
                    "maximum error px",
                    err,
                )
    vision.shutdown()


if __name__ == "__main__":
    pipes()
    maps()
