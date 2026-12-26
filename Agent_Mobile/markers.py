"""Advisory circular map marks next to a known label, using only local pixels."""

from collections import deque
import hashlib
import io
import math

from PIL import Image, ImageChops

from . import pixels


def _norm(label):
    return "".join(label.split()).casefold()


def locate(data, size, label, text, *, local):
    """Require one whole OCR line, never the nearest substring or an editor echo."""
    from .vision import ocr

    left, top, right, bottom = label
    w, h = right - left, bottom - top
    pad = max(3, round(h * 0.13))
    box = (
        max(0, left - pad),
        max(0, top - pad),
        min(size[0], right + pad),
        min(size[1], bottom + pad),
    )
    result = ocr(
        data,
        size,
        region=box if local else None,
        query=text,
        limit=64,
        label_height=h if local else 0,
    )
    # OCR rasterization can split short words when line boxes have an odd
    # height. Retry with symmetric even padding on the same pixels once.
    if local and not result["matched"] and h % 2:
        result = ocr(data, size, region=box, query=text, limit=64, label_height=h + 1)
    if not local and not result["matched"] and h > 30:
        # Second scale on the existing image, never more than one new capture.
        edge = min(2100, round(max(size) * 22 / h))
        if edge < min(2400, max(size)):
            result = ocr(data, size, query=text, limit=64, max_edge=edge)
    hits = [row for row in result["lines"] if _norm(row["text"]) == _norm(text)]
    if len(hits) != 1 or result["matched"] > len(result["lines"]):
        return None
    a, b, c, d = hits[0]["bounds"]
    if not (0.40 * h <= d - b <= 1.35 * h and 0.53 * w <= c - a <= 1.48 * w):
        return None
    if local:
        if abs(a + c - left - right) > 0.42 * h or abs(b + d - top - bottom) > 0.42 * h:
            return None
        return label
    # OCR boxes are tighter than accessibility line boxes. Keep the trusted
    # font height, translating the search window to the observed line centre.
    x, y = round((a + c - w) / 2), round((b + d - h) / 2)
    relocated = [x, y, x + w, y + h]
    return relocated if region(size, relocated) else None


def _holes(mask):
    # Enumerate enclosed light/dark interiors. Lines, dots and open arcs
    # don't surround an interior. Work only in a bounded, normalized crop.
    w, h = mask.size
    pixels = bytearray(mask.tobytes())
    for start in range(len(pixels)):
        if pixels[start]:
            continue
        pixels[start] = 1
        pending = deque([start])
        x0 = y0 = max(w, h)
        x1 = y1 = count = 0
        while pending:
            offset = pending.popleft()
            y, x = divmod(offset, w)
            count += 1
            x0 = min(x0, x)
            y0 = min(y0, y)
            x1 = max(x1, x)
            y1 = max(y1, y)
            for p in (offset - 1, offset + 1, offset - w, offset + w):
                if (
                    p < 0
                    or p >= len(pixels)
                    or pixels[p]
                    or (p == offset - 1 and x == 0)
                    or (p == offset + 1 and x == w - 1)
                ):
                    continue
                pixels[p] = 1
                pending.append(p)
        if x0 and y0 and x1 < w - 1 and y1 < h - 1:
            yield x0, y0, x1, y1, count


def region(size, label):
    w, h = size
    left, t, r, b = label
    height = b - t
    if not (
        0 <= left < r <= w
        and 0 <= t < b <= h
        and 10 <= height <= 256
        and r - left <= 18 * height
    ):
        return None
    pad = 2 * height
    x0, y0 = max(0, left - pad), max(0, t - pad)
    box = (x0, y0, min(w, r + pad), min(h, b + pad))
    return box


def _patch(png, size, label):
    box = region(size, label)
    if not box:
        return None
    return pixels.crop(png, size, box).convert("RGB"), box[0], box[1]


def analyze(png, size, label):
    patch = _patch(png, size, label)
    if patch is None:
        return [], None, None
    crop, x0, y0 = patch
    found = _circles(crop, x0, y0, label)
    digest = hashlib.sha256(crop.tobytes()).digest() if len(found) == 1 else None
    return found, digest, patch


def preview(patch):
    crop, x, y = patch
    crop.thumbnail((640, 384), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    crop.save(out, format="PNG", compress_level=2)
    return {
        "origin": [x, y],
        "pixels": list(crop.size),
        "review_only": True,
    }, out.getvalue()


def detect(png, size, label):
    return analyze(png, size, label)[0]


def _circles(crop, x0, y0, label):
    left, t, r, b = label
    height = b - t
    factor = min(1, 30 / height)
    scaled = crop.resize(
        (round(crop.width * factor), round(crop.height * factor)),
        Image.Resampling.BILINEAR,
    )
    channels = scaled.split()
    red, green, blue = channels
    hi = ImageChops.lighter(red, ImageChops.lighter(green, blue))
    lo = ImageChops.darker(red, ImageChops.darker(green, blue))
    mask = ImageChops.subtract(hi, lo).point(
        [255 if i >= 40 else 0 for i in range(256)]
    )
    sx, sy = crop.width / scaled.width, crop.height / scaled.height
    matches = []
    for a, c, d, e, count in _holes(mask):
        dx, dy = d - a + 1, e - c + 1
        span = max(dx, dy)
        if (
            span < 5
            or min(dx, dy) < span * 0.81
            or not 0.62 < count / (dx * dy) < 0.91
            or not 0.27 <= span * sx / height <= 1.14
        ):
            continue
        x = round(x0 + (a + d + 1) * sx / 2 - 0.5)
        y = round(y0 + (c + e + 1) * sy / 2 - 0.5)
        radius = round(span * max(sx, sy) / 2)
        gap_x = max(left - x, x - r, 0)
        gap_y = max(t - y, y - b, 0)
        if max(gap_x, gap_y) < radius or max(gap_x, gap_y) > 1.52 * height:
            continue
        if gap_x and abs(y - (t + b) / 2) > 0.65 * height:
            continue
        if gap_y and abs(x - (left + r) / 2) > max(0.65 * height, (r - left) * 0.36):
            continue
        # Require an approximately uniform coloured rim at the inner radius.
        rim = []
        for i in range(16):
            angle = math.pi * i / 8
            # Avoid sampling only the antialiased inner edge on dark maps.
            samples = []
            for delta in (0, 0.6, 1.2, 1.8):
                u = round((a + d) / 2 + (dx / 2 + delta) * math.cos(angle))
                v = round((c + e) / 2 + (dy / 2 + delta) * math.sin(angle))
                if (
                    0 <= u < scaled.width
                    and 0 <= v < scaled.height
                    and mask.getpixel((u, v))
                ):
                    samples.append(scaled.getpixel((u, v)))
            if samples:
                rim.append(max(samples, key=lambda p: max(p) - min(p)))
        if len(rim) < 14:
            continue
        median = [sorted(ch)[len(rim) // 2] for ch in zip(*rim)]
        if (
            sum(max(abs(a - b) for a, b in zip(pixel, median)) < 72 for pixel in rim)
            < 12
        ):
            continue
        matches.append(
            dict(xy=[x, y], radius=radius, distance=round(math.hypot(gap_x, gap_y)))
        )
    return sorted(matches, key=lambda m: m["distance"])


def fingerprint(png, size, label):
    # Store only a digest of the symbol and its surrounding label.
    patch = _patch(png, size, label)
    return hashlib.sha256(patch[0].tobytes()).digest() if patch else None
