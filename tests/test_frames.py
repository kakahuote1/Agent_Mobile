"""Binary screenshot framing, without any ADB installation or device."""

import io
import unittest
from unittest.mock import Mock

from Agent_Mobile import pixels
from Agent_Mobile.common import Lost, Refused
from Agent_Mobile.device import Bridge


def quoted(body):
    return body.replace(b"\x1b", b"\x1b\x02").replace(b"\n", b"\x1b\x01")


class Framing(unittest.TestCase):
    def test_binary_roundtrip_and_adjacent_reply(self):
        control = b'AM1 {"ready":true}\n'
        for body in (
            bytes(range(256)) * 1024,
            b"\n" * 65537,
            b"\x1b" * 65537,
            b"\x1b\x01\x1b\x02\r\nAM3.\r\n" + control + b"\r\r",
        ):
            for ending in (b"\n", b"\r\n", b"\r\r\n"):
                escaped = ending != b"\n"
                data = quoted(body) if escaped else body
                buf = io.BytesIO(data + b"AM3." + ending + control)
                self.assertEqual(
                    pixels.read_frame(buf, len(body), escaped), (body, len(data))
                )
                self.assertEqual(buf.read(), control)

    def test_bad_body_with_known_boundary_is_discarded(self):
        for bad in (b"\x1b\x03", b"\x1b", b"A", b"\x1b\x1b"):
            buf = io.BytesIO(bad + b"AM3.\r\nnext")
            self.assertEqual(pixels.read_frame(buf, 2, True), (None, len(bad)))
            self.assertEqual(buf.read(), b"next")

    def test_ambiguous_boundaries_and_oversize_are_fatal(self):
        for data, count, mode in (
            (b"partial", 10, False),
            (b"truncated", 9, True),
            (b"xyzAM1 {}\n", 3, False),
            (b"abc\ndefAM3.\n", 6, True),
            (b"A" * 100 + b"AM3.\n", 4, True),
            (b"", pixels.MAX_PACKET + 1, False),
            (b"", True, True),
            (b"", 2, "false"),
        ):
            with self.assertRaises(ValueError):
                pixels.read_frame(io.BytesIO(data), count, mode)

    def test_failed_request_never_falls_back(self):
        link = Bridge.__new__(Bridge)
        link.fast_pixels, link.escape_lf = True, False
        link.screenshot = Mock()
        page = dict(width=240, height=320, rotation=0, window=1)
        for issue in (Lost("disconnect"), Refused("window_changed")):
            link.request = Mock(side_effect=issue)
            with self.assertRaises(type(issue)):
                link.capture(page, None)
            link.request.assert_called_once()
            link.screenshot.assert_not_called()
            self.assertTrue(link.fast_pixels)

    def test_fallback_does_not_capture_sensitive_or_other_app(self):
        link = Bridge.__new__(Bridge)
        link.fast_pixels, link.escape_lf = True, False
        link.screenshot = Mock()
        link.package = "fixture.notes"
        page = dict(width=240, height=320, rotation=0, window=1)
        for target in (
            dict(package="fixture.notes", sensitive=True),
            dict(package="different.app", sensitive=False),
        ):
            link.fast_pixels = True
            link.request = Mock(side_effect=[{"frameBytes": 0}, {**page, **target}])
            with self.assertRaises(Lost):
                link.capture(page, None)
            link.screenshot.assert_not_called()

    def test_failed_png_cannot_hide_changed_transport(self):
        link = Bridge.__new__(Bridge)
        link.tid = "13"
        link.check = Mock(side_effect=[None, Lost("transport changed")])
        link.adb = Mock()
        link.adb.run.side_effect = Lost("transport failed")
        link.request = Mock()
        with self.assertRaisesRegex(Lost, "transport changed"):
            link.screenshot()
        link.request.assert_not_called()
        link.adb.run.assert_called_once_with(
            "-t", "13", "exec-out", "screencap", "-p", timeout=6
        )
