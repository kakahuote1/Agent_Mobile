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
from .common import Halt, Lost, Refused
from .lease import Lease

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


def emulator(serial):
    match = re.fullmatch(r"(?:emulator-|127\.0\.0\.1:)([1-9][0-9]{0,4})", serial)
    return bool(match and int(match[1]) <= 65535)


def inventory(output, phone=None):
    result = {}
    duplicates = set()
    for line in output.splitlines():
        parts = line.split()
        if len(parts) < 3 or parts[1] != "device":
            continue
        serial = parts[0]
        if phone is None:
            if not emulator(serial):
                continue
        elif serial != phone:
            continue
        tid = [
            p[13:] for p in parts[2:] if re.fullmatch(r"transport_id:[1-9][0-9]*", p)
        ]
        if len(tid) != 1:
            continue
        if serial in result:
            duplicates.add(serial)
        result[serial] = tid[0]
    return {k: v for k, v in result.items() if k not in duplicates}


class Adb:
    def __init__(self, phone=None, minutes=15, adb=None, pin=None, packages=()):
        if pin is not None and (phone or not emulator(pin)):
            raise Halt("Pin one emulator endpoint in emulator mode.")
        self.pin = pin
        self.packages = frozenset(packages)
        if any(not APP.fullmatch(p) for p in self.packages):
            raise Halt("Invalid app allowlist.")
        if phone is not None and (
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{1,126}", phone)
            or emulator(phone)
            or phone.startswith("emulator-")
        ):
            raise Halt(
                "Use the exact physical USB serial. Wireless phone endpoints are not supported."
            )
        if not 1 <= minutes <= 60:
            raise Halt("Phone time limit must be 1 to 60 minutes.")
        self.phone = phone
        self.mode = "phone" if phone else "emulator"
        self.exe = adb or find_adb()
        self.expires = time.monotonic() + minutes * 60 if phone else float("inf")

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

    def devices(self):
        if time.monotonic() >= self.expires:
            raise Halt("Physical phone window expired.")
        items = inventory(
            self.run("devices", "-l").decode("utf-8", "replace"), self.phone
        )
        return (
            items
            if self.pin is None
            else {s: t for s, t in items.items() if s == self.pin}
        )

    def target(self, serial):
        if not (serial == self.phone if self.phone else emulator(serial)):
            raise Halt("Device is outside the selected mode.")
        tid = self.devices().get(serial)
        if not tid:
            raise Halt("Requested device offline, ambiguous or not authorised.")
        return tid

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

    def foreground(self, serial):
        tid = self.target(serial)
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
            raise Lost("Transport changed during handoff.")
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
        try:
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
                "/system/framework/android.test.base.jar",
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
                    self.lines.put_nowait(json.loads(line[4:]))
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
            ):
                raise Refused(str(error))
            if error in ("foreground_changed", "password_screen", "observation_lost"):
                raise Lost(
                    "Foreground changed or password field present. Session closed."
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
        try:
            self.commands.put_nowait(
                json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode(
                    "ascii"
                )
                + b"\n"
            )
        except queue.Full as exc:
            raise Lost("Bridge unavailable.") from exc
        return self._response(
            6 if "afterMs" not in payload else 12 + payload["afterMs"] / 1000
        )

    def screenshot(self):
        data = self.command("exec-out", "screencap", "-p", timeout=6)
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
