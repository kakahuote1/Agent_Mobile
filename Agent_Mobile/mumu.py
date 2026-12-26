"""Lifecycle of an explicitly named, pre-existing local MuMu instance."""

from dataclasses import dataclass
import json
import subprocess
import time

from .agent import stop
from .common import Halt
from .device import FLAGS, focused_package
from .targets import emulator


class ManagerBusy(Halt):
    """A status query timed out during a VM transition."""


@dataclass(frozen=True)
class State:
    created: int
    pids: tuple
    running: bool
    ready: bool

    @property
    def identity(self):
        return (self.created, *self.pids)


class MuMu:
    vendor = "mumu"

    def matches_owner(self):
        state = self.state()
        return bool(self.owned and state.ready and state.identity == self.owned)

    def __init__(self, console, index, title, serial):
        if not (
            serial
            and serial.startswith("127.0.0.1:")
            and emulator(serial)
            and 0 <= index <= 999
            and title
            and title.isprintable()
        ):
            raise Halt("MuMu requires an index, exact title and loopback port.")
        self.console = console
        self.index = index
        self.title = title
        self.serial = serial
        self.owned = None
        self.created = None
        self.transport = None

    def command(self, *args):
        try:
            result = subprocess.run(
                [self.console, *args],
                cwd=self.console.parent,
                timeout=35 if args[0] == "control" else 12,
                creationflags=FLAGS,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                check=True,
            )
        except subprocess.TimeoutExpired as exc:
            if args[0] == "info":
                raise ManagerBusy("MuMu status timed out.") from exc
            raise Halt("MuMu control timed out. Do not repeat the command.") from exc
        except (OSError, subprocess.SubprocessError) as exc:
            raise Halt("MuMu command failed. Check instance state.") from exc
        try:
            reply = result.stdout.decode("utf-8-sig")
        except UnicodeDecodeError:
            reply = result.stdout.decode("gb18030", "replace")
        if args[0] == "control":
            try:
                response = json.loads(reply)
                if response["errcode"] != 0:
                    raise Halt("MuMu rejected the command.")
            except (ValueError, TypeError, KeyError) as exc:
                raise Halt("Unrecognized MuMu control reply.") from exc
        return reply

    def state(self):
        try:
            row = json.loads(self.command("info", "-v", str(self.index)))
            if (
                row["error_code"] != 0
                or str(row["index"]) != str(self.index)
                or row["name"] != self.title
                or type(row["is_process_started"]) is not bool
                or type(row["is_android_started"]) is not bool
            ):
                raise Halt("MuMu instance identity mismatch.")
            created = int(row["created_timestamp"])
            if created <= 0 or self.created not in (None, created):
                raise Halt("MuMu instance replaced.")
            pids = tuple(int(row.get(k) or 0) for k in ("pid", "headless_pid"))
            running = row["is_process_started"]
            booted = row["is_android_started"]
            port = row.get("adb_port")
            if port and str(port) != "0":
                if f"{row.get('adb_host_ip')}:{port}" != self.serial:
                    raise Halt("MuMu ADB address mismatch.")
            elif booted:
                raise Halt("MuMu ADB endpoint unavailable.")
            if not running and (booted or max(pids) > 0):
                raise ManagerBusy("MuMu is in a transitional state.")
            self.created = created
            return State(created, pids, running, booted and running and min(pids) > 0)
        except (TypeError, KeyError, ValueError) as exc:
            raise Halt("Unrecognized MuMu status.") from exc

    def start(self, backend):
        if self.owned or self.state().running or self.serial in backend.listing():
            return stop("ALREADY_RUNNING", "status")
        self.command("control", "-v", str(self.index), "launch")
        deadline = time.monotonic() + 145
        connected = False
        stable = None
        while time.monotonic() < deadline:
            time.sleep(1)
            try:
                state = self.state()
            except ManagerBusy:
                stable = None
                continue
            if self.owned and state.identity != self.owned:
                raise Halt("MuMu process changed.")
            if not state.ready:
                stable = None
                continue
            self.owned = state.identity
            record = backend.listing().get(self.serial)
            if not record and not connected:
                # Only the validated manager-reported local address can be connected.
                connected = True
                reply = backend.run("connect", self.serial, timeout=8).lower()
                if (
                    b"cannot connect" in reply
                    or b"failed" in reply
                    or b"refused" in reply
                ):
                    return {
                        "status": "uncertain",
                        "code": "ADB_CONNECT_FAILED",
                        "next": "check_local_adb",
                        "started_here": True,
                    }
            if not record or not record.ready:
                stable = None
                continue
            tid = record.tid
            if self.transport is not None and tid != self.transport:
                raise Halt("MuMu ADB transport changed during launch.")
            self.transport = tid
            if (
                backend.run("-t", tid, "shell", "getprop", "sys.boot_completed").strip()
                != b"1"
            ):
                stable = None
                continue
            focus = focused_package(
                backend.run("-t", tid, "shell", "dumpsys", "window", timeout=8)
            )
            if focus and stable == (tid, focus):
                return {
                    "status": "done",
                    "started": True,
                    "completed": 1,
                    "serial": self.serial,
                }
            stable = (tid, focus)
        return {"status": "uncertain", "code": "BOOT_INCOMPLETE", "next": "status"}

    def stop(self, backend):
        if not self.owned:
            return stop("NOT_OWNED", "status")
        if not self.matches_owner():
            return stop("INSTANCE_CHANGED", "status")
        # The player can close its control channel before the manager replies.
        # Never resend shutdown. Only a matching stopped VM and absent ADB
        # transport can confirm the outcome.
        try:
            self.command("control", "-v", str(self.index), "shutdown")
        except Halt:
            pass
        deadline = time.monotonic() + 35
        detached = False
        while time.monotonic() < deadline:
            time.sleep(1)
            try:
                state = self.state()
                if state.ready and state.identity != self.owned:
                    return stop("INSTANCE_CHANGED", "status")
                if state.running:
                    continue
                remaining = backend.listing().get(self.serial)
                if remaining is not None:
                    # ADB can keep an offline TCP entry indefinitely after shutdown.
                    # Release only the transport acquired on this launch.
                    if (
                        not detached
                        and self.transport
                        and remaining.state == "offline"
                        and remaining.tid == self.transport
                    ):
                        detached = True
                        backend.run("disconnect", self.serial)
                    continue
            except Halt:
                # Incomplete status/port fields are common during power down.
                # Re-read only. Never treat a failed identity check as success.
                continue
            self.owned = None
            self.transport = None
            return {"status": "done", "stopped": True, "completed": 1}
        return {"status": "uncertain", "code": "STOP_UNCONFIRMED", "next": "status"}
