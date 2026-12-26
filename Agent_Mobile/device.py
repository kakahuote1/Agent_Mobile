"""ADB transport. No default, -d or -e device selection, and no generic shell tool."""

from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import re
import secrets
import shlex
import shutil
import subprocess
import threading
import time
from . import metrics as timing, pixels
from .common import CaptureChanged, DeviceChanged, Halt, Lost, Refused
from .lease import Lease
from .targets import PROFILE_CMD, DeviceProfile, emulator, endpoint, parse_listing

JAR = Path(__file__).with_name("bridge.jar")
APP = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+")
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def find_adb():
    binary = shutil.which("adb")
    if binary:
        return binary
    for key in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        home = os.getenv(key)
        if home and Path(home).is_absolute():
            path = (
                Path(home)
                / "platform-tools"
                / ("adb.exe" if os.name == "nt" else "adb")
            )
            if path.is_file():
                return str(path)
    return None


def focused_package(dump):
    match = re.search(rb"mCurrentFocus=[^\r\n]*?\s([A-Za-z0-9_.]+)/", dump)
    return match[1].decode("ascii") if match else None


def inventory(output, phone=None):
    return {
        serial: record.tid
        for serial, record in parse_listing(output).items()
        if record.ready and (serial == phone if phone is not None else emulator(serial))
    }


class Adb:
    def __init__(
        self,
        phone=None,
        minutes=15,
        adb=None,
        pin=None,
        packages=(),
        *,
        binding=None,
        expected_tid=None,
    ):
        if sum(v is not None for v in (phone, pin, binding)) > 1:
            raise Halt("Choose one device binding.")
        if phone is not None:
            binding = endpoint("usb:" + phone)
        if pin is not None:
            if not emulator(pin):
                raise Halt("Pin one emulator endpoint in emulator mode.")
            binding = endpoint(pin)
        self.pin = binding.serial if binding else None
        self.kind = binding.kind if binding else "default"
        self._binding_lock = threading.Lock()
        self.expected_tid = expected_tid
        self.packages = frozenset(packages)
        if any(not APP.fullmatch(p) for p in self.packages):
            raise Halt("Invalid app allowlist.")
        if not 1 <= minutes <= 1440:
            raise Halt("Access window must be 1 to 1440 minutes.")
        self.phone = self.pin if self.kind not in ("default", "emulator") else None
        self.mode = "phone" if self.phone else "emulator"
        self.exe = adb or find_adb()
        self.expires = time.monotonic() + minutes * 60 if self.phone else float("inf")

    def run(self, *args, timeout=5, input_data=None):
        if not self.exe:
            raise Halt("Android platform-tools adb not found.")
        try:
            return subprocess.run(
                [self.exe, *args],
                stdin=subprocess.DEVNULL if input_data is None else None,
                input=input_data,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=True,
                timeout=timeout,
                creationflags=FLAGS,
            ).stdout
        except (OSError, subprocess.SubprocessError) as exc:
            phase = "transport"
            for flag, label in (
                ("devices", "inventory"),
                ("dumpsys", "window check"),
                ("resolve-activity", "resolution"),
                ("start", "launch"),
                ("push", "bridge upload"),
                ("chmod", "bridge preparation"),
                ("getprop", "boot check"),
            ):
                if flag in args:
                    phase = label
                    break
            reason = (
                "timed out" if isinstance(exc, subprocess.TimeoutExpired) else "failed"
            )
            raise Lost(f"ADB {phase} {reason}. No automatic retry.") from exc

    def listing(self):
        return parse_listing(self.run("devices", "-l").decode("utf-8", "replace"))

    def accepts(self, serial):
        if self.pin is not None:
            return serial == self.pin
        return serial.startswith("emulator-") and emulator(serial)

    def availability(self, record):
        if time.monotonic() >= self.expires:
            return "expired"
        if record is None:
            return "absent"
        if record.state != "device":
            return record.state
        if not record.ready:
            return "missing_transport"
        with self._binding_lock:
            if self.expected_tid is not None and self.expected_tid != record.tid:
                return "changed"
            if self.phone and self.phone == record.serial:
                self.expected_tid = record.tid
        return "ready"

    def devices(self):
        if time.monotonic() >= self.expires:
            raise Halt("Device access window expired.")
        items = {
            s: r.tid
            for s, r in self.listing().items()
            if self.accepts(s) and self.availability(r) == "ready"
        }
        return items

    def target(self, serial):
        if not self.accepts(serial):
            raise Halt("Device is outside the selected mode.")
        tid = self.devices().get(serial)
        if not tid:
            raise Halt(
                "Requested device offline, changed, ambiguous or not authorised."
            )
        return tid

    def profile(self, serial, tid):
        if (
            not self.accepts(serial)
            or time.monotonic() >= self.expires
            or (self.expected_tid and self.expected_tid != tid)
        ):
            raise Halt("Device is outside the selected window.")
        data = self.run("-t", tid, "shell", PROFILE_CMD, timeout=8)
        if self.devices().get(serial) != tid:
            raise DeviceChanged("Transport changed during profile read.")
        return DeviceProfile.parse(data.decode("utf-8", "replace"))

    def apps(self, serial, query, limit=20):
        tid = self.target(serial)
        if not re.fullmatch("[A-Za-z0-9._]{2,100}", query):
            raise Halt("Supply at least two package-name characters.")
        out = self.run("-t", tid, "shell", "pm", "list", "packages", query)
        names = [
            r[8:]
            for r in out.decode("utf-8", "replace").splitlines()
            if r.startswith("package:")
        ]
        return sorted(
            x
            for x in names
            if APP.fullmatch(x)
            and query in x
            and (not self.packages or x in self.packages)
        )[:limit]

    def foreground(self, serial, expected_tid=None):
        tid = self.target(serial)
        if expected_tid is not None and tid != expected_tid:
            raise DeviceChanged("Transport changed before foreground check.")
        dump = self.run("-t", tid, "shell", "dumpsys", "window")
        name = focused_package(dump)
        if (
            not name
            or not APP.fullmatch(name)
            or (self.packages and name not in self.packages)
        ):
            raise Halt(
                "Cannot identify an allowed foreground app. Specify its package explicitly."
            )
        return name

    def connect(self, serial, package, launch=False, expected_tid=None):
        if (
            not APP.fullmatch(package)
            or len(package) > 180
            or (self.packages and package not in self.packages)
        ):
            raise Halt("Invalid or disallowed package.")
        tid = self.target(serial)
        if expected_tid is not None and tid != expected_tid:
            raise DeviceChanged("Transport changed before session start.")
        if not JAR.is_file():
            raise Halt("Compile the Android bridge first.")
        return Bridge(self, serial, tid, package, launch)


def unpack_row(row):
    """Mirror AgentMobileBridge.visit without changing public node semantics."""
    if not isinstance(row, list) or len(row) != 8:
        raise Lost("Malformed compact node.")
    key, role, label, desc, resource, length, flags, bounds = row
    if (
        any(not isinstance(s, str) for s in (key, role, label, desc, resource))
        or "-" not in key
        or type(flags) is not int
        or not 0 <= flags <= 511
        or type(length) is not int
        or length < len(label)
        or not isinstance(bounds, list)
        or len(bounds) != 4
        or any(type(c) is not int for c in bounds)
    ):
        raise Lost("Invalid compact node.")
    return dict(
        key=key,
        path=key.split("-", 1)[0],
        role=role,
        text=label,
        desc=desc,
        id=resource,
        length=length,
        bounds=bounds,
        click=bool(flags & 1),
        edit=bool(flags & 2),
        enabled=not flags & 4,
        long=bool(flags & 8),
        selected=bool(flags & 16),
        focus=bool(flags & 32),
        scroll=bool(flags & 64),
        cut_text=bool(flags & 128),
        cut_desc=bool(flags & 256),
    )


class Bridge:
    def __init__(self, adb, serial, tid, package, launch):
        self.adb, self.serial, self.tid, self.package = adb, serial, tid, package
        self.remote = "/data/local/tmp/am_" + secrets.token_hex(12) + ".jar"
        self.lines = queue.Queue(maxsize=4)
        self.proc = None
        self.pushed = False
        self.closed = False
        self.commands = queue.Queue(maxsize=2)
        self.lease = Lease(serial)
        self.boot_lease = None
        try:
            profile = adb.profile(serial, tid)
            if profile.info["bridge"] == "unsupported":
                raise Halt(
                    "This device needs Android API 23+ and the uiautomator command."
                )
            if profile.boot:
                self.boot_lease = Lease("boot-" + profile.boot)
            if launch:
                self._launch()
            self.pushed = True
            self.command("push", str(JAR), self.remote, timeout=10)
            self.command("shell", "chmod", "444", self.remote)
            # Android 16 devices can require this system jar for the legacy test runner.
            self.check()
            cmd = [
                adb.exe,
                "-t",
                tid,
                "shell",
                "-T",
                "uiautomator",
                "runtest",
                self.remote,
                *(
                    []
                    if profile.base is False
                    else ["/system/framework/android.test.base.jar"]
                ),
                "-c",
                "AgentMobileBridge",
                "-e",
                "target",
                package,
            ]
            self.proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=FLAGS,
            )
            self.reader = threading.Thread(target=self._read, daemon=True)
            self.writer = threading.Thread(target=self._write, daemon=True)
            self.reader.start()
            self.writer.start()
            hello = self._response(12)
            if hello.get("ready") is not True:
                raise Lost("Bridge did not start.")
            self.inline = hello.get("inline") is True
            # V3 writes a literal LF on the same stream used for frames.
            # Older bridges have no reliable framing probe. Keep them on PNG.
            ending = hello.get("_ending")
            self.escape_lf = ending in (b"\r\n", b"\r\r\n")
            self.fast_pixels = hello.get("region") == 3 and (
                ending == b"\n" or self.escape_lf
            )
        except BaseException:
            self.close()
            raise

    def _launch(self):
        if focused_package(self.command("shell", "dumpsys", "window")) == self.package:
            return  # Preserve the current editor/navigation state on reconnect.
        # Launcher activities need not declare CATEGORY_DEFAULT. A package-only
        # start may therefore return exit code zero while leaving the old app up.
        intent = (
            "-a",
            "android.intent.action.MAIN",
            "-c",
            "android.intent.category.LAUNCHER",
        )
        reply = self.command(
            "shell",
            "cmd",
            "package",
            "resolve-activity",
            "--brief",
            *intent,
            "-p",
            self.package,
        )
        pattern = re.compile(
            re.escape(self.package) + r"/\.?[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*",
            re.ASCII,
        )
        choices = [
            line.strip()
            for line in reply.decode("utf-8", "replace").splitlines()
            if pattern.fullmatch(line.strip())
        ]
        if len(choices) != 1:
            raise Halt(
                "No unique launcher for the requested package. Open it manually and connect without launch."
            )
        status = self.command(
            "shell",
            "am",
            "start",
            "-W",
            *intent,
            # NEW_TASK | RESET_TASK_IF_NEEDED | SINGLE_TOP (reuse launcher activity).
            "-f",
            "0x30200000",
            "-n",
            shlex.quote(choices[0]),
            timeout=20,
        )
        lines = [line.strip() for line in status.splitlines()]
        if b"Status: ok" not in lines or any(
            line.startswith(b"Error:") for line in lines
        ):
            raise Halt(
                "Android did not confirm launch. Check the foreground before continuing."
            )

    def check(self):
        if self.closed or self.adb.devices().get(self.serial) != self.tid:
            raise Lost(
                "Device disconnected or transport changed. Explicit reconnect required."
            )

    def command(self, *args, timeout=5):
        self.check()
        return self.adb.run("-t", self.tid, *args, timeout=timeout)

    def _read(self):
        try:
            while not self.closed:
                line = self.proc.stdout.readline(2_000_000)
                if not line or len(line) >= 2_000_000:
                    break
                if line.startswith(b"AM1 "):
                    packet = json.loads(line[4:])
                    if isinstance(packet, dict) and packet.get("ready") is True:
                        packet["_ending"] = line[len(line.rstrip(b"\r\n")) :]
                    if isinstance(packet, dict) and "frameBytes" in packet:
                        count = packet["frameBytes"]
                        if (
                            type(count) is not int
                            or not 0 <= count <= pixels.MAX_PACKET
                        ):
                            break
                        if count:
                            body, size = pixels.read_frame(
                                self.proc.stdout, count, packet.get("escaped")
                            )
                            packet["_pixels"], packet["_wire_bytes"] = body, size
                            del body
                    self.lines.put_nowait(packet)
        except (OSError, ValueError, queue.Full):
            pass
        finally:
            self.proc.stdout.close()
            try:
                self.lines.put_nowait(None)
            except queue.Full:
                pass

    def _write(self):
        try:
            while True:
                data = self.commands.get()
                if data is None:
                    break
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
        except (ValueError, OSError):
            pass
        finally:
            try:
                self.proc.stdin.close()
            except OSError:
                pass

    def _response(self, timeout):
        try:
            packet = self.lines.get(timeout=timeout)
        except queue.Empty as exc:
            raise Lost(
                "Bridge timeout. Last action outcome unknown. Do not retry."
            ) from exc
        return self.decode(packet)

    def decode(self, packet):
        if not isinstance(packet, dict):
            raise Lost("Bridge disconnected. Check the screen before reconnecting.")
        if "error" in packet:
            error = packet["error"]
            if error in (
                "layout_changed",
                "window_changed",
                "view_changed",
                "target_changed",
                "guard_changed",
                "context_changed",
                "disabled_control",
                "scroll_target_changed",
                "invalid_gesture",
            ):
                raise Refused(str(error))
            if error == "foreground_changed":
                raise Lost("Foreground app changed. Session closed.")
            if error == "password_screen":
                raise Lost("Password control present. Session closed.")
            if error == "observation_lost":
                raise Lost(
                    "Post-input observation lost. Check state; do not replay input."
                )
            raise Halt(str(error))
        if "packed" in packet or "unchanged" in packet:
            stamp = packet.get("stamp")
            if type(stamp) is not int or "nodes" in packet:
                raise Lost("Malformed observation.")
            if "unchanged" in packet:
                # The bridge compared the complete serialized rows, not only a hash.
                cached = getattr(self, "_rows", None)
                if (
                    packet.pop("unchanged") is not True
                    or "packed" in packet
                    or not cached
                    or cached[0] != stamp
                ):
                    raise Lost("No matching observation for reuse.")
                packet["nodes"] = cached[1]
            else:
                rows = packet.pop("packed")
                if not isinstance(rows, list) or len(rows) > 500:
                    raise Lost("Invalid node count.")
                packet["nodes"] = [unpack_row(r) for r in rows]
                self._rows = (stamp, packet["nodes"])
        return packet

    def request(self, payload):
        # The open shell is bound to one transport and cannot reconnect to a different one.
        if (
            self.closed
            or self.proc.poll() is not None
            or time.monotonic() >= self.adb.expires
        ):
            raise Lost("Device disconnected or session expired.")
        trace = timing.current.get() is not None
        if trace:
            started = time.perf_counter()
            payload = {**payload, "trace": True}
        try:
            self.commands.put_nowait(
                json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode(
                    "ascii"
                )
                + b"\n"
            )
        except queue.Full as exc:
            raise Lost("Bridge unavailable.") from exc
        reply = self._response(
            6 if "afterMs" not in payload else 12 + payload["afterMs"] / 1000
        )
        if trace:
            timing.add("bridge_calls", 1)
            timing.add("bridge_ms", 1000 * (time.perf_counter() - started))
            for key in (
                "precheck_us",
                "input_us",
                "after_us",
                "gesture_steps",
                "encode_us",
            ):
                value = reply.pop(key, None)
                if type(value) is int and value >= 0:
                    timing.add(key, value)
        return reply

    def capture(self, page, region):
        size = (page["width"], page["height"])
        left, top, right, bottom = pixels.bounds(size, region)
        if (
            not getattr(self, "fast_pixels", False)
            or "window" not in page
            or (right - left) * (bottom - top) > 4_500_000
        ):
            return self.screenshot()
        started = time.perf_counter()
        reply = self.request(
            dict(
                op="capture",
                escapeLF=self.escape_lf,
                width=size[0],
                height=size[1],
                rotation=page["rotation"],
                window=page["window"],
                left=left,
                top=top,
                right=right,
                bottom=bottom,
            )
        )
        length = reply.get("frameBytes")
        if type(length) is not int:
            raise Lost("Missing region reply.")
        if not length:
            return self._fallback(page, started, "unsupported")
        if reply.get("escaped") is not self.escape_lf:
            raise Lost("Unexpected frame mode.")
        try:
            frame = pixels.decode(reply["_pixels"], size, (left, top, right, bottom))
        except Lost:
            # read_frame verified the boundary. A decode error affects this
            # image only. Never catch errors from request() or replay an input.
            return self._fallback(page, started, "corrupt", reply["_wire_bytes"])
        timing.add("capture_ms", 1000 * (time.perf_counter() - started))
        timing.add("capture_bytes", reply["_wire_bytes"])
        if self.escape_lf:
            timing.add("escaped_frames", 1)
            timing.add("escape_bytes", reply["_wire_bytes"] - length)
        timing.add("region_frames", 1)
        timing.add("captures", 1)
        return frame

    def _capture_guard(self):
        current = self.request({"op": "observe"})
        if (
            current.get("package") != self.package
            or current.get("sensitive") is not False
        ):
            raise Lost("Capture target is no longer available.")
        return current

    def _fallback(self, page, started, reason, discarded=0):
        self.fast_pixels = False
        timing.add("fallback_" + reason, 1)
        if discarded:
            timing.add("fallback_bytes", discarded)
            timing.add("capture_bytes", discarded)
        # A fallback is a second read. Recheck before taking a new screenshot,
        # even though Engine checks the page again before exposing any pixels.
        current = self._capture_guard()
        keys = ("window", "width", "height", "rotation", "nodes", "truncated")
        if any(current.get(k) != page.get(k) for k in keys):
            raise CaptureChanged("Screen changed before PNG fallback. Observe again.")
        elapsed = 1000 * (time.perf_counter() - started)
        timing.add("fallback_ms", elapsed)
        timing.add("capture_ms", elapsed)
        return self.screenshot()

    def screenshot(self):
        started = time.perf_counter()
        self.check()
        try:
            data = self.adb.run(
                "-t", self.tid, "exec-out", "screencap", "-p", timeout=6
            )
        except Lost as exc:
            # exec-out is a separate process. Keep the session only if the
            # original transport and its foreground bridge are both still live.
            self.check()
            self._capture_guard()
            raise Halt("PNG capture failed. Inspect the current page again.") from exc
        timing.add("capture_ms", 1000 * (time.perf_counter() - started))
        timing.add("captures", 1)
        timing.add("capture_bytes", len(data))
        timing.add("png_frames", 1)
        if not data.startswith(b"\x89PNG\r\n\x1a\n") or len(data) > 16_000_000:
            raise Halt("Invalid or oversized image.")
        return data

    def close(self):
        self._rows = None
        if self.closed:
            return
        self.closed = True
        try:
            return self._cleanup()
        finally:
            if getattr(self, "boot_lease", None):
                self.boot_lease.close()
            self.lease.close()

    def _cleanup(self):
        if self.proc is not None:
            try:
                self.commands.put_nowait(b'{"op":"close"}\n')
                self.commands.put_nowait(None)
                self.proc.wait(timeout=1.5)
            except (queue.Full, subprocess.TimeoutExpired):
                self.proc.kill()
                try:
                    self.proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
            for thread in (self.reader, self.writer):
                if thread.is_alive():
                    thread.join(timeout=0.5)
        if self.pushed:
            try:
                current = inventory(
                    self.adb.run("devices", "-l").decode("utf-8", "replace"),
                    self.adb.phone,
                )
                if current.get(self.serial) == self.tid:
                    self.adb.run(
                        "-t", self.tid, "shell", "rm", "-f", self.remote, timeout=3
                    )
                    return
            except Halt:
                pass
            return self.remote
