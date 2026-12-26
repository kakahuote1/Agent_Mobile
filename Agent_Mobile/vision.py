"""Explicit in-memory screenshot processing; OCR is local, optional and never sends taps."""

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
    if len(png) > 16_000_000:
        raise Halt("Capture too large.")
    try:
        picture = Image.open(io.BytesIO(png), formats=["PNG"])
        if picture.size != tuple(size) or picture.width * picture.height > 24_000_000:
            raise Halt("Screenshot dimensions do not match the current device.")
        rect = region or [0, 0, *size]
        x, y, r, b = rect
        if not (0 <= x < r <= picture.width and 0 <= y < b <= picture.height):
            raise Halt("Region must be [left, top, right, bottom] in device pixels.")
        part = picture.crop(rect)
        if max_edge:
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


def recognize(png, language):
    if os.name != "nt":
        raise Halt("Windows local OCR unavailable. Request a screenshot instead.")
    if not re.fullmatch("[A-Za-z0-9-]{2,30}", language):
        raise Halt("Invalid OCR language.")
    ps = (
        Path(os.environ["SystemRoot"])
        / "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    try:
        r = subprocess.run(
            [
                ps,
                "-NoProfile",
                "-NonInteractive",
                "-File",
                Path(__file__).with_name("ocr_windows.ps1"),
                "-Language",
                language,
            ],
            input=png,
            capture_output=True,
            creationflags=FLAGS,
            timeout=12,
        )
        if r.returncode:
            raise Halt(
                "Windows OCR failed. Check the installed language and PowerShell policy."
            )
        rows = json.loads(r.stdout.decode("utf-8-sig"))
        if not isinstance(rows, list):
            raise Halt("Unexpected OCR response.")
        return rows
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        raise Halt(
            "Local OCR failed or timed out. Request a screenshot instead."
        ) from exc


def ocr(png, size, region=None, language="zh-Hans-CN", query="", limit=30):
    data, meta = window(png, size, region, 2400)
    origin, scale = meta["origin"], meta["scale_to_device"]

    def norm(s):
        return "".join(s.split()).casefold()

    matches = []
    for row in recognize(data, language):
        if norm(query) not in norm(row["text"]):
            continue
        bounds = [
            round(origin[i % 2] + v * scale[i % 2]) for i, v in enumerate(row["bounds"])
        ]
        matches.append({"text": row["text"][:300], "bounds": bounds})
    return {
        "language": language,
        "matched": len(matches),
        "lines": matches[:limit],
        "coordinates": "device pixels; OCR is advisory",
    }
