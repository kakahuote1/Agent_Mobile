"""Explicit in-memory screenshot processing; OCR is local, optional and never sends taps."""

import atexit
from contextlib import suppress
import queue
from time import perf_counter
from . import metrics, pixels
import threading
import struct
import io
import json
import os
from pathlib import Path
import re
import subprocess

# On Windows Pillow can import NumPy. Load before the MCP stdin reader starts,
# otherwise the native module may wait on the CRT stream lock in a worker.
from PIL import Image

from .common import Halt
from .device import FLAGS


def window(png, size, region=None, max_edge=0):
    try:
        x, y, r, b = pixels.bounds(size, region)
        part = pixels.crop(png, size, region)
        if (
            isinstance(png, pixels.Frame)
            and png.png
            and part is png.image
            and (not max_edge or max(part.size) <= max_edge)
        ):
            return png.png, {
                "origin": [x, y],
                "pixels": list(part.size),
                "scale_to_device": [1.0, 1.0],
            }
        if max_edge:
            if (
                isinstance(png, pixels.Frame)
                and part is png.image
                and max(part.size) > max_edge
            ):
                part = part.copy()
            part.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
        out = io.BytesIO()
        part.save(out, format="PNG", compress_level=2)
        scale = [(r - x) / part.width, (b - y) / part.height]
        return out.getvalue(), {
            "origin": [x, y],
            "pixels": list(part.size),
            "scale_to_device": scale,
        }
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise Halt("Unreadable PNG or invalid region.") from exc


class _Worker:
    """One local OCR subprocess, serialized requests, no screenshot cache."""

    def __init__(self):
        self.lock = threading.Lock()
        self.process = self.timer = self.retiring = None
        self.ready = False

    def _stop(self):
        if self.timer:
            self.timer.cancel()
            self.timer = None
        proc = self.process or self.retiring
        self.process = self.retiring = None
        self.ready = False
        if not proc:
            return True
        # A slow OS teardown must not hide the original OCR failure. Do not
        # close buffered pipes while another thread can be blocked in a read.
        try:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            self.retiring = proc
            return False
        for stream in (proc.stdin, proc.stdout):
            with suppress(OSError, ValueError):
                stream.close()
        return True

    def close(self):
        with self.lock:
            self._stop()

    def _idle(self):
        with self.lock:
            if self.timer is threading.current_thread():
                self._stop()

    def _start(self):
        if not self.process or self.process.poll() is not None:
            if not self._stop():
                raise OcrFailure("Previous OCR worker has not exited. Use screenshot.")
            ps = (
                Path(os.environ["SystemRoot"])
                / "System32/WindowsPowerShell/v1.0/powershell.exe"
            )
            self.process = subprocess.Popen(
                [
                    ps,
                    "-NoProfile",
                    "-NonInteractive",
                    "-File",
                    Path(__file__).with_name("ocr_windows.ps1"),
                    "-Worker",
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=FLAGS,
            )

    def _arm_idle(self):
        if self.timer:
            self.timer.cancel()
        self.timer = threading.Timer(30, self._idle)
        self.timer.daemon = True
        self.timer.start()

    def prepare(self):
        # Overlap cold process startup with the capture. Never block another device.
        if os.name != "nt" or not self.lock.acquire(blocking=False):
            return
        try:
            if not self.process or self.process.poll() is not None:
                self._start()
                self._arm_idle()
        except (OSError, subprocess.TimeoutExpired, OcrFailure):
            # Report actual failure at recognition time, including a usable view.
            pass
        finally:
            self.lock.release()

    def run(self, png, language):
        if len(png) > 32_000_000:
            raise Halt("OCR input too large.")
        if not self.lock.acquire(timeout=12):
            raise OcrFailure("Windows OCR busy.")
        try:
            if self.timer:
                self.timer.cancel()
                self.timer = None
            self._start()
            proc = self.process
            output = queue.Queue(maxsize=2)
            waiting_for_start = not self.ready
            began = perf_counter()

            def exchange():
                try:
                    if waiting_for_start:
                        if proc.stdout.readline(64).strip() != b"AMOCR1":
                            output.put(b"")
                            return
                        output.put(None)
                    tag = language.encode("ascii")
                    proc.stdin.write(struct.pack("<II", len(tag), len(png)) + tag)
                    proc.stdin.write(png)
                    proc.stdin.flush()
                    line = proc.stdout.readline(2_000_001)
                    output.put(line if line.endswith(b"\n") else b"")
                except (OSError, ValueError):
                    output.put(b"")

            thread = threading.Thread(target=exchange, daemon=True)
            thread.start()
            if waiting_for_start:
                if output.get(timeout=12) is not None:
                    raise ValueError("OCR startup failed")
                self.ready = True
                metrics.add("ocr_ready_ms", 1000 * (perf_counter() - began))
            began = perf_counter()
            line = output.get(timeout=12)
            metrics.add("ocr_exchange_ms", 1000 * (perf_counter() - began))
            rows = json.loads(line.decode("utf-8-sig"))
            if not isinstance(rows, list):
                raise ValueError("Invalid OCR response")
            self._arm_idle()
            return rows
        except (OSError, ValueError, queue.Empty, subprocess.TimeoutExpired) as exc:
            phase = "recognition" if self.ready else "startup"
            issue = (
                "timed out"
                if isinstance(exc, (queue.Empty, subprocess.TimeoutExpired))
                else "failed"
            )
            retired = self._stop()
            metrics.add("ocr_failures", 1)
            if not retired:
                metrics.add("ocr_cleanup_pending", 1)
            suffix = (
                " Check language support or use screenshot."
                if retired
                else " Worker shutdown pending. Use screenshot."
            )
            raise OcrFailure(f"Local OCR {phase} {issue}." + suffix) from exc
        finally:
            self.lock.release()


class OcrFailure(Halt):
    pass


_worker = _Worker()
prepare = _worker.prepare
shutdown = _worker.close
atexit.register(shutdown)


def recognize(png, language):
    if os.name != "nt":
        raise OcrFailure("Windows local OCR unavailable. Request a screenshot instead.")
    if not re.fullmatch("[A-Za-z0-9-]{2,30}", language):
        raise Halt("Invalid OCR language.")
    return _worker.run(png, language)


def _label_image(data, size, region, height):
    # A short isolated CJK line often splits into radicals on a tight crop.
    # Pad only the OCR input. Map boxes back before they leave this function.
    from PIL import ImageOps

    part = pixels.crop(data, size, region).convert("RGB")
    border = round(0.8 * height)
    padded = ImageOps.expand(part, border, fill=part.getpixel((0, 0)))
    source = padded.size
    ratio = min(1, 44 / height)
    if ratio < 1:
        padded = padded.resize(
            tuple(max(1, int(n * ratio)) for n in source), Image.Resampling.LANCZOS
        )
    out = io.BytesIO()
    padded.save(out, format="PNG", compress_level=1)
    return out.getvalue(), dict(
        origin=[region[0] - border, region[1] - border],
        scale_to_device=[source[i] / padded.size[i] for i in range(2)],
    )


def ocr(
    png,
    size,
    region=None,
    language="zh-Hans-CN",
    query="",
    limit=30,
    *,
    label_height=0,
    max_edge=2400,
):
    if label_height and region:
        data, meta = _label_image(png, size, region, label_height)
    else:
        data, meta = window(png, size, region, max_edge)
    origin, scale = meta["origin"], meta["scale_to_device"]

    def norm(s):
        return "".join(s.split()).casefold()

    target = norm(query)
    matches = []
    for row in recognize(data, language):
        if target not in norm(row["text"]):
            continue
        bounds = [
            round(origin[i % 2] + v * scale[i % 2]) for i, v in enumerate(row["bounds"])
        ]
        line = {"text": row["text"][:300], "bounds": bounds}
        if region:
            x1, y1, x2, y2 = bounds
            left, top, right, bottom = region
            pad = max(2, round((y2 - y1) * 0.25))
            if (
                (left and x1 - left <= pad)
                or (top and y1 - top <= pad)
                or (right < size[0] and right - x2 <= pad)
                or (bottom < size[1] and bottom - y2 <= pad)
            ):
                line["near_crop_edge"] = True
        matches.append(line)
    return {
        "language": language,
        "matched": len(matches),
        "lines": matches[:limit],
        "coordinates": "device pixels; OCR is advisory",
    }


def read_labels(png, size, page, **opts):
    """Retry at most one wide WebView heading, on the original pixels only."""
    result = ocr(png, size, **opts)
    region = opts.get("region")
    if (
        not region
        or not page.get("webview")
        or page.get("truncated")
        or not result["language"].lower().startswith("zh")
    ):
        return result
    x, y, r, b = region
    lines = result["lines"]
    for node in page["nodes"]:
        title = node.get("text", "")
        if (
            not title
            or any(node.get(k) for k in ("password", "edit", "cut_text"))
            or not re.fullmatch(r"[\u3400-\u9fff]{2,8}", title)
            or "".join(opts.get("query", "").split()) not in title
        ):
            continue
        left, top, right, bottom = node["bounds"]
        if not (
            x <= left < right <= r
            and y <= top < bottom <= b
            and right - left >= (r - x) * 0.5
            and 78 <= bottom - top <= 250
        ):
            continue
        if any(
            title in "".join(row["text"].split())
            and top <= sum(row["bounds"][1::2]) / 2 <= bottom
            for row in lines
        ):
            continue
        try:
            metrics.add("label_rechecks", 1)
            line = _heading(png, size, node["bounds"], result["language"])
        except OcrFailure:
            return result
        if not line or "".join(line["text"].split()) != title:
            return result
        a, t, c, d = line["bounds"]
        if not (left <= a < c <= right and top <= t < d <= bottom):
            return result
        # Replace fragments only within the independently verified ink.
        kept = [
            row
            for row in lines
            if not (
                a <= sum(row["bounds"][::2]) / 2 <= c
                and t <= sum(row["bounds"][1::2]) / 2 <= d
            )
        ]
        result["matched"] += 1 + len(kept) - len(lines)
        kept.append(dict(text=title, bounds=[a, t, c, d], source="ocr+tree"))
        kept.sort(key=lambda row: (row["bounds"][1], row["bounds"][0]))
        result["lines"] = kept[: opts.get("limit", 30)]
        metrics.add("label_confirmed", 1)
        return result
    return result


def _heading(png, size, box, language):
    from PIL import ImageChops, ImageOps, ImageStat

    part = pixels.crop(png, size, box).convert("L")
    # A card often starts with a one-pixel divider. Ignore that border.
    bg = Image.new("L", part.size, ImageStat.Stat(part).median[0])
    ink = (
        ImageChops.difference(part, bg)
        .point([255 if i > 48 else 0 for i in range(256)])
        .getbbox()
    )
    if not ink or not (18 <= ink[3] - ink[1] <= 135):
        return None
    w, h = ink[2] - ink[0], ink[3] - ink[1]
    if not 1.1 * h <= w <= 12 * h:
        return None
    scaled = ImageOps.autocontrast(part.crop(ink))
    if bg.getpixel((0, 0)) < 128:
        scaled = ImageOps.invert(scaled)
    # Normalize line height and leave one full glyph of whitespace on all sides.
    height = 56
    scaled = scaled.resize((round(w * height / h), height), Image.Resampling.LANCZOS)
    padded = ImageOps.expand(scaled, height, fill=255)
    out = io.BytesIO()
    padded.save(out, format="PNG", compress_level=1)
    rows = recognize(out.getvalue(), language)
    if len(rows) == 1:
        return {
            "text": rows[0]["text"],
            "bounds": [v + box[i % 2] for i, v in enumerate(ink)],
        }
    return None
