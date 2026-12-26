"""Per-device serialization, explicit fleet routing and limited LDPlayer lifecycle."""

import re
import subprocess
import time
from pathlib import Path

from .agent import Agent, stop
from .device import Adb, FLAGS, emulator, focused_package
from .common import Halt
from .lease import Lease
from .exchange import Access


class LD:
    def __init__(self, console, index, title, serial):
        if (
            serial != "emulator-" + str(5554 + index * 2)
            or not 0 <= index <= 99
            or not title
            or "," in title
        ):
            raise Halt("LDPlayer index, title and serial must match.")
        self.console = console
        self.index = index
        self.title = title
        self.serial = serial
        self.owned = None

    def command(self, *args):
        try:
            cmd = subprocess.run(
                [self.console, *args],
                cwd=self.console.parent,
                timeout=12,
                creationflags=FLAGS,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                check=True,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise Halt(
                "LDPlayer command did not confirm success. Check instance state."
            ) from exc
        try:
            return cmd.stdout.decode("utf-8-sig")
        except UnicodeDecodeError:
            return cmd.stdout.decode("gb18030", "replace")

    def state(self):
        rows = [
            r.strip().split(",")
            for r in self.command("list2").splitlines()
            if r.strip()
        ]
        relevant = [
            r
            for r in rows
            if len(r) > 1 and (r[0] == str(self.index) or r[1] == self.title)
        ]
        if (
            len(relevant) != 1
            or len(relevant[0]) < 7
            or relevant[0][:2] != [str(self.index), self.title]
        ):
            raise Halt("LDPlayer instance identity mismatch.")
        return relevant[0]

    def start(self, backend):
        state = self.state()
        if (
            self.owned
            or state[4:7] != ["0", "-1", "-1"]
            or self.serial in backend.devices()
        ):
            return stop("ALREADY_RUNNING", "status")
        deadline = time.monotonic() + 70
        self.command("launch", "--index", str(self.index))
        stable = None
        while time.monotonic() < deadline:
            time.sleep(1)
            row = self.state()
            if all(x.isdigit() and int(x) > 0 for x in row[5:7]):
                if self.owned and self.owned != row[5:7]:
                    raise Halt("Instance restarted during launch.")
                self.owned = row[5:7]
            if row[4] == "1" and self.owned:
                tid = backend.devices().get(self.serial)
                if (
                    tid
                    and backend.run(
                        "-t", tid, "shell", "getprop", "sys.boot_completed"
                    ).strip()
                    == b"1"
                ):
                    # Boot may complete before there is a usable Android window.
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
                else:
                    stable = None
        return {"status": "uncertain", "code": "BOOT_INCOMPLETE", "next": "status"}

    def stop(self, backend):
        if not self.owned:
            return stop("NOT_OWNED", "status")
        if self.state()[5:7] != self.owned:
            return stop("INSTANCE_CHANGED", "status")
        self.command("quit", "--index", str(self.index))
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            time.sleep(0.6)
            if (
                self.state()[4:7] == ["0", "-1", "-1"]
                and self.serial not in backend.devices()
            ):
                self.owned = None
                return {"status": "done", "stopped": True, "completed": 1}
        return {"status": "uncertain", "code": "STOP_UNCONFIRMED", "next": "status"}


class Fleet:
    def __init__(self, agents, managed=None):
        self.agents = agents
        self.managed = managed or {}

    def close(self):
        for a in self.agents.values():
            a.close()

    def _route(self, device, view):
        key = device
        if view and ":" in view:
            ident, view = view.split(":", 1)
            if key and key != ident:
                return None, None
            key = ident
        if not key and len(self.agents) == 1:
            key = next(iter(self.agents))
        return (key, view) if key in self.agents else (None, None)

    def _call(self, method, device, kwargs):
        key, view = self._route(device, kwargs.get("view"))
        if key is None:
            return stop(
                "DEVICE_MISMATCH" if kwargs.get("view") else "SELECT_DEVICE",
                "find",
                devices=list(self.agents),
            )
        agent = self.agents[key]
        if "view" in kwargs:
            kwargs["view"] = view
        with agent.e.lock:
            if method == "run" and kwargs.get("steps") in (
                [{"op": "start_emulator"}],
                [{"op": "stop_emulator"}],
            ):
                manager = self.managed.get(key)
                if (
                    not manager
                    or not device
                    or view
                    or kwargs.get("app")
                    or kwargs.get("preview")
                    or kwargs.get("request_id")
                ):
                    return stop("NOT_AUTHORIZED", "find")
                if agent.e.link:
                    return stop("SESSION_ACTIVE", "disconnect")
                try:
                    with_device = Lease(manager.serial)
                    try:
                        if kwargs["steps"][0]["op"] == "start_emulator":
                            return manager.start(agent.backend)
                        return manager.stop(agent.backend)
                    finally:
                        with_device.close()
                except (OSError, Halt):
                    return {
                        "status": "uncertain",
                        "code": "CHECK_INSTANCE",
                        "next": "status",
                    }
            result = getattr(agent, method)(**kwargs)
            data = result[0] if isinstance(result, tuple) else result
            if len(self.agents) > 1:
                data["device"] = key
                if data.get("view"):
                    data["view"] = key + ":" + data["view"]
            if (
                method == "inspect"
                and kwargs.get("mode") == "status"
                and key in self.managed
            ):
                data["started_here"] = bool(self.managed[key].owned)
            return result

    def run(self, device=None, **kwargs):
        return self._call("run", device, kwargs)

    def inspect(self, device=None, **kwargs):
        return self._call("inspect", device, kwargs)

    def find(self, device=None, **kwargs):
        if not device and len(self.agents) > 1:
            if kwargs.get("kind") == "device":
                return {
                    "items": [
                        {
                            "device": key,
                            "serial": agent.backend.pin,
                            "managed": key in self.managed,
                        }
                        for key, agent in self.agents.items()
                    ]
                }
            if kwargs.get("kind", "action") == "action":
                result = next(iter(self.agents.values())).find(**kwargs)
                self._annotate(result)
                return result
        result = self._call("find", device, kwargs)
        if kwargs.get("kind", "action") == "action":
            self._annotate(result)
        return result

    def _annotate(self, result):
        scopes = [agent.access for agent in self.agents.values()]
        for item in result.get("items", []):
            op = item.get("op")
            if op in ("start_emulator", "stop_emulator"):
                item["devices"] = list(self.managed)
                item["enabled"] = bool(self.managed)
            elif op in ("copy", "paste"):
                item["enabled"] = any(s.clip_apps for s in scopes)
            elif op in ("push_file", "pull_file"):
                item["enabled"] = any(s.file_apps for s in scopes)
            elif op == "handoff":
                item["enabled"] = any(s.routes for s in scopes)
            elif op == "dom":
                item["enabled"] = any(a.dom_apps for a in self.agents.values())


def configured(backend, args, aliases):
    if args.target and (args.demo or args.phone or args.emulator):
        raise Halt("Use either --target or a single mode.")
    devices = {}
    for item in args.target:
        key, _, serial = item.partition("=")
        if (
            not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", key)
            or not emulator(serial)
            or key in devices
            or any(d.pin == serial for d in devices.values())
        ):
            raise Halt("Use unique NAME=SERIAL targets.")
        devices[key] = Adb(pin=serial, packages=args.allow_app)
    if not devices:
        devices["default"] = backend
    allowed = set(args.allow_app)
    if not set(args.clipboard_app + args.exchange_app + args.dom_app) <= allowed:
        raise Halt("Every optional capability requires an explicit --allow-app.")
    routes = set()
    for route in args.route:
        src, _, dest = route.partition("=")
        if src not in allowed or dest not in allowed or src == dest:
            raise Halt("Specify an allowed FROM_PACKAGE=TO_PACKAGE route.")
        routes.add((src, dest))
    if bool(args.exchange_dir) != bool(args.exchange_app):
        raise Halt("Use both --exchange-dir and --exchange-app.")
    directory = (
        Path(args.exchange_dir).resolve(strict=True) if args.exchange_dir else None
    )
    if directory and (not directory.is_dir() or directory.parent == directory):
        raise Halt("Choose a dedicated exchange directory.")
    managers = {}
    for item in args.ld_instance:
        key, _, data = item.partition("=")
        idx, _, title = data.partition(":")
        if (
            not args.ldconsole
            or key not in devices
            or key in managers
            or not idx.isdigit()
        ):
            raise Halt("Specify --ldconsole and --ld-instance NAME=INDEX:TITLE.")
        console = Path(args.ldconsole).resolve(strict=True)
        if console.name.lower() != "ldconsole.exe" or not console.is_file():
            raise Halt("Expected LDPlayer ldconsole.exe")
        managers[key] = LD(console, int(idx), title, devices[key].pin)
    agents = {}
    for key, d in devices.items():
        folder = directory
        if folder and len(devices) > 1:
            folder = folder / key
            if not folder.is_dir() or folder.resolve() != folder:
                raise Halt("Create a separate exchange subdirectory per target.")
        access = Access(
            frozenset(routes),
            frozenset(args.clipboard_app),
            frozenset(args.exchange_app),
            folder,
        )
        agents[key] = Agent(d, aliases, args.dom_app, access)
    return Fleet(agents, managers)
