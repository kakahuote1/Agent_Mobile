"""Decode bounded Android RGBA frames without an intermediate full-screen PNG."""

from dataclasses import dataclass
import io
import zlib
import struct
from PIL import Image
from .common import Halt, Lost

MAX_PACKET = 12_000_000
_END = b"AM3.\n"
_ENDINGS = (_END, b"AM3.\r\n", b"AM3.\r\r\n")


def read_frame(stream, count, escaped):
    """Return (compressed bytes, wire payload size) only at a verified boundary.

    An invalid *body* with a valid boundary is recoverable. An unknown boundary
    is fatal: never parse an arbitrary tail of a bitmap as a command reply.
    """
    if (
        type(count) is not int
        or not 0 < count <= MAX_PACKET
        or type(escaped) is not bool
    ):
        raise ValueError("Invalid frame header.")
    if not escaped:
        body = stream.read(count)
        if len(body) != count or stream.readline(len(_END)) != _END:
            raise ValueError("Missing raw frame terminator.")
        return body, count

    # Quoted frames contain no LF. One marker before the line ending keeps
    # legitimate trailing CR bytes intact, even across a second CRLF conversion.
    row = stream.readline(2 * count + len(_ENDINGS[-1]))
    for ending in _ENDINGS:
        if row.endswith(ending):
            break
    else:
        raise ValueError("Missing quoted frame terminator.")
    data = row[: -len(ending)]
    wire_size = len(data)
    del row
    if not count <= wire_size <= 2 * count:
        return None, wire_size
    # Decode LF before ESC to avoid interpreting a literal ESC + 01 twice.
    if data.count(b"\x1b") != wire_size - count:
        return None, wire_size
    body = data.replace(b"\x1b\x01", b"\n").replace(b"\x1b\x02", b"\x1b")
    return (body if len(body) == count else None), wire_size


def bounds(size, region):
    box = tuple(region) if region is not None else (0, 0, *size)
    if len(box) != 4 or any(type(v) is not int for v in box):
        raise Halt("Invalid capture rectangle.")
    lft, top, right, bottom = box
    if not (
        0 <= lft < right <= size[0]
        and 0 <= top < bottom <= size[1]
        and size[0] * size[1] <= 24_000_000
    ):
        raise Halt("Region must be [left, top, right, bottom] in device pixels.")
    return box


def combined(size, first, second):
    """One native capture for two crops, if both fit the bridge budget."""
    a = bounds(size, first)
    try:
        b = bounds(size, second)
    except Halt:
        return None
    box = (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))
    if (box[2] - box[0]) * (box[3] - box[1]) <= 4_500_000:
        return box
    return None


@dataclass(frozen=True)
class Frame:
    size: tuple
    box: tuple
    image: Image.Image
    png: bytes | None = None


def _chunk(tag, body):
    checksum = zlib.crc32(body, zlib.crc32(tag))
    return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", checksum)


def decode(payload, size, region):
    box = bounds(size, region)
    dims = box[2] - box[0], box[3] - box[1]
    stride = 1 + 4 * dims[0]
    expected = stride * dims[1]
    if (
        not isinstance(payload, bytes)
        or not 0 < len(payload) <= MAX_PACKET
        or dims[0] * dims[1] > 4_500_000
    ):
        raise Lost("Invalid frame length.")
    codec = zlib.decompressobj()
    try:
        buf = codec.decompress(payload, expected + 1)
    except zlib.error as exc:
        raise Lost("Bad frame encoding.") from exc
    if (
        len(buf) != expected
        or not codec.eof
        or codec.unused_data
        or codec.unconsumed_tail
    ):
        raise Lost("Invalid frame extent.")
    if any(f > 4 for f in buf[::stride]):
        raise Lost("Invalid PNG row filter.")
    del buf
    header = struct.pack(">IIBBBBB", *dims, 8, 6, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", payload)
        + _chunk(b"IEND", b"")
    )
    image = Image.open(io.BytesIO(png), formats=["PNG"])
    return Frame(tuple(size), box, image, png)


def crop(data, size, region=None):
    box = bounds(size, region)
    try:
        if isinstance(data, Frame):
            if tuple(size) != data.size or not (
                data.box[0] <= box[0]
                and data.box[1] <= box[1]
                and box[2] <= data.box[2]
                and box[3] <= data.box[3]
            ):
                raise Halt("Capture outside requested pixels.")
            if data.box == box:
                return data.image
            return data.image.crop(
                tuple(v - data.box[i % 2] for i, v in enumerate(box))
            )
        if not isinstance(data, bytes) or len(data) > 16_000_000:
            raise Halt("Invalid capture length.")
        image = Image.open(io.BytesIO(data), formats=["PNG"])
        if image.size != tuple(size):
            raise Halt("Screenshot dimensions do not match the current device.")
        if box == (0, 0, *size):
            image.load()
            return image
        return image.crop(box)
    except (Image.DecompressionBombError, OSError, ValueError) as exc:
        raise Halt("Unreadable PNG or invalid region.") from exc


def sample(data, size, region):
    part = crop(data, size, region).convert("RGB")
    part.thumbnail((160, 160), Image.Resampling.BILINEAR)
    return part


def has_content(part):
    """Look for distributed detail rather than a flat fill or small spinner."""
    from PIL import ImageChops, ImageFilter

    mono = part.convert("L")
    contrast = ImageChops.subtract(
        mono.filter(ImageFilter.MaxFilter(3)), mono.filter(ImageFilter.MinFilter(3))
    )
    edges = contrast.point([255 if n >= 18 else 0 for n in range(256)])
    tiles = edges.resize((6, 6), Image.Resampling.BOX).tobytes()
    active = [(i % 6, i // 6) for i, n in enumerate(tiles) if n >= 7]
    if len(active) < 5:
        return False
    xs, ys = zip(*active)
    if max(xs) - min(xs) >= 2 and max(ys) - min(ys) >= 2:
        return True
    # Sparse maps can fit in two adjacent coarse rows. Require two long,
    # separated runs of detail so a divider or lone spinner is insufficient.
    fine = edges.resize((16, 16), Image.Resampling.BOX)
    for grid in (fine, fine.transpose(Image.Transpose.TRANSPOSE)):
        values = grid.tobytes()
        bands = [
            row
            for row in range(16)
            if sum(v >= 38 for v in values[16 * row : 16 * row + 16]) >= 8
        ]
        if bands and bands[-1] - bands[0] >= 3:
            return True
    return False


def change_mask(before, after):
    from PIL import ImageChops

    if before.size != after.size:
        raise Halt("Effect unverified. Region changed size.")
    red, green, blue = ImageChops.difference(before, after).split()
    return ImageChops.lighter(red, ImageChops.lighter(green, blue)).point(
        [255 if i >= 32 else 0 for i in range(256)]
    )


def persistent(first, second, motion):
    from PIL import ImageChops

    # Ignore isolated antialiasing, tiny spinners and single-frame press ripples.
    retained = ImageChops.darker(first, second)
    overlap = retained.histogram()[255]
    unstable = ImageChops.darker(retained, motion).histogram()[255]
    return (
        overlap >= max(12, 0.025 * first.width * first.height)
        and unstable <= overlap * 0.15
    )
