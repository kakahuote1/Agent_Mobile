"""Per-device serialization, explicit fleet routing and limited emulator lifecycle."""

import re
import subprocess
import time
from pathlib import Path

from .agent import Agent, stop
from .assist import valid_picks
from .device import Adb, FLAGS, focused_package
from .common import DeviceChanged, Halt, Lost
from .targets import endpoint
from .usb import UsbSessions
from .mumu import MuMu
from .lease import Lease
from .exchange import Access


class LD:
    vendor = "ldplayer"

    def matches_owner(self):
        return bool(self.owned and self.state()[5:7] == self.owned)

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
            or self.serial in backend.listing()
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
        if not self.matches_owner():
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
    def __init__(
        self, agents, managed=None, *, require_key=False, usb_attach=False, minutes=15
    ):
        self.multi = require_key or len(agents) > 1
        self.agents = agents
        self.managed = managed or {}
        self.usb = None
        if usb_attach:
            if (
                set(agents) != {"default"}
                or not isinstance(agents["default"].backend, Adb)
                or agents["default"].backend.pin
                or require_key
            ):
                raise Halt("--usb-attach requires the unpinned default mode.")
            self.usb = UsbSessions(agents["default"].backend, minutes)

    def close(self):
        if self.usb:
            self.usb.close()
        for a in self.agents.values():
            a.close()

    def _route(self, device, view):
        key = device
        if view and ":" in view:
            ident, view = view.split(":", 1)
            if key and key != ident:
                return None, None
            key = ident
        if not key and not self.multi:
            key = next(iter(self.agents))
        if self.usb and key and key.startswith("usb_"):
            return key, view
        return (key, view) if key in self.agents else (None, None)

    def _call(self, method, device, kwargs):
        key, view = self._route(device, kwargs.get("view"))
        if key is None:
            return stop(
                "DEVICE_MISMATCH" if kwargs.get("view") else "SELECT_DEVICE",
                "find",
                devices=list(self.agents),
            )
        if "view" in kwargs:
            kwargs["view"] = view
        if self.usb and key.startswith("usb_"):
            return self.usb.call(key, method, kwargs)
        agent = self.agents[key]
        with agent.e.lock:
            if method == "run" and time.monotonic() >= agent.backend.expires:
                agent.e.shutdown()
                return stop("EXPIRED", "restart", device=key)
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
            if self.multi:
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
        if kwargs.get("look") is not None and not kwargs.get("view"):
            return stop("BAD_ARGUMENTS", "find")
        if not valid_picks(kwargs.get("pick")):
            return stop("BAD_ARGUMENTS", "find")
        return self._call("run", device, kwargs)

    def inspect(self, device=None, **kwargs):
        if kwargs.get("mode") == "overview":
            if device or kwargs.get("view") or kwargs.get("pick") is not None:
                return stop("BAD_ARGUMENTS", "status")
            items = []
            agents = {**self.agents, **self.usb.snapshot()} if self.usb else self.agents
            for key, agent in agents.items():
                if not agent.e.lock.acquire(blocking=False):
                    items.append({"device": key, "busy": True})
                    continue
                try:
                    row = {"device": key, "connected": bool(agent.e.link)}
                    if time.monotonic() >= agent.backend.expires:
                        row.update(expired=True, connected=False)
                    elif agent.e.link:
                        row["app"] = agent.e.link.package
                        if agent._valid(agent.e.frame):
                            row["view"] = (
                                key + ":"
                                if self.multi or key not in self.agents
                                else ""
                            ) + agent.e.frame
                        else:
                            row["next"] = "refresh"
                    items.append(row)
                finally:
                    agent.e.lock.release()
            return {"items": items, "cached": True}
        return self._call("inspect", device, kwargs)

    def _list(self, kind, device):
        if device and self.usb and device.startswith("usb_") and kind == "device":
            return self.usb.call(device, "find", {"kind": kind})
        if device and device not in self.agents:
            return stop("SELECT_DEVICE", "find", devices=list(self.agents))
        first = next(iter(self.agents.values())).backend
        if not isinstance(first, Adb):
            if kind == "discover":
                return {"items": [], "mode": "demo"}
            if not self.multi or device:
                return self._call("find", device, {"kind": "device"})
            return {
                "items": [
                    {"device": key, "mode": "demo", "managed": False}
                    for key in self.agents
                ]
            }
        try:
            records = first.listing()
        except Halt:
            return stop("ADB_UNAVAILABLE", "doctor")
        if kind == "discover":
            names = {
                a.backend.pin: key for key, a in self.agents.items() if a.backend.pin
            }
            return {
                "items": [
                    {
                        **dict(
                            serial=r.serial,
                            connection=r.connection,
                            state=r.state,
                            model=r.model,
                            ready=r.ready,
                            device=names.get(r.serial),
                        ),
                        **(self.usb.offer(r) if self.usb else {}),
                    }
                    for r in records.values()
                ]
            }
        items = []
        for key, agent in self.agents.items():
            if device and device != key:
                continue
            d = agent.backend
            for serial in [d.pin] if d.pin else [s for s in records if d.accepts(s)]:
                r = records.get(serial)
                state = d.availability(r)
                items.append(
                    dict(
                        device=key,
                        serial=serial,
                        managed=key in self.managed,
                        binding=d.kind,
                        connection=r.connection if r else None,
                        state=state,
                        model=r.model if r else None,
                        connected=bool(agent.e.link),
                    )
                )
        result = {"items": items}
        if device or not self.multi:
            agent = self.agents[device] if device else next(iter(self.agents.values()))
            result.update(
                mode=agent.backend.mode,
                serials=[r["serial"] for r in items if r["state"] == "ready"],
                connected=bool(agent.e.link),
                cleanup_pending=agent.e.cleanup,
            )
        return result

    def _profile(self, device):
        key, _ = self._route(device, None)
        if key is None:
            return stop("SELECT_DEVICE", "find", devices=list(self.agents))
        agent = self.agents.get(key)
        if not agent and self.usb:
            agent = self.usb.snapshot().get(key)
        if not agent:
            return stop("UNKNOWN_USB_SELECTION", "discover")
        d = agent.backend
        if not isinstance(d, Adb):
            return {"device": key, "mode": "demo", "bridge": "in_process"}
        with agent.e.lock:
            if time.monotonic() >= d.expires:
                return stop("EXPIRED", "restart", device=key)
            try:
                devices = d.devices()
                if len(devices) != 1:
                    return stop("SELECT_DEVICE", "find", devices=list(devices))
                serial, tid = next(iter(devices.items()))
                if agent.e.link and (agent.e.link.serial, agent.e.link.tid) != (
                    serial,
                    tid,
                ):
                    return stop("DEVICE_CHANGED", "disconnect", device=key)
                info = d.profile(serial, tid).public()
                manager = self.managed.get(key)
                if manager and manager.owned:
                    if not manager.matches_owner():
                        return stop("DEVICE_CHANGED", "find", device=key)
                    info.update(
                        virtualization="emulator",
                        virtualization_evidence=manager.vendor,
                    )
                return {"device": key, "serial": serial, **info}
            except DeviceChanged:
                return stop("DEVICE_CHANGED", "find")
            except Lost:
                return stop("ADB_UNAVAILABLE", "find")
            except Halt:
                return stop("PROFILE_UNAVAILABLE", "find")

    def find(self, device=None, **kwargs):
        kind = kwargs.get("kind", "action")
        if kind in ("device", "discover"):
            return self._list(kind, device)
        if kind == "profile":
            return self._profile(device)
        if not device and self.multi and kind == "action":
            result = next(iter(self.agents.values())).find(**kwargs)
            self._annotate(result)
            return result
        result = self._call("find", device, kwargs)
        if kind == "action":
            self._annotate(result, device)
        return result

    def _annotate(self, result, device=None):
        agents = (
            [self.agents[device]]
            if device in self.agents
            else list(self.agents.values())
        )
        managers = [k for k in self.managed if not device or device == k]
        scopes = [agent.access for agent in agents]
        for item in result.get("items", []):
            op = item.get("op")
            if op in ("start_emulator", "stop_emulator"):
                item["devices"] = managers
                item["enabled"] = bool(managers)
            elif op in ("copy", "paste"):
                item["enabled"] = any(s.clip_apps for s in scopes)
            elif op in ("push_file", "pull_file"):
                item["enabled"] = any(s.file_apps for s in scopes)
            elif op == "handoff":
                item["enabled"] = any(s.routes for s in scopes)
            elif op == "dom":
                item["enabled"] = any(a.dom_apps for a in agents)


def _bindings(backend, args):
    auto = getattr(args, "auto", False)
    if (args.target or auto) and (
        args.demo or args.phone or args.emulator or (auto and args.target)
    ):
        raise Halt("Use either --target, --auto or a single mode.")
    if auto and (
        args.ld_instance or getattr(args, "mumu_instance", []) or args.exchange_dir
    ):
        raise Halt("Lifecycle and file exchange require stable explicit target names.")
    bindings = {}
    seen = set()
    names = set()
    if auto:
        for serial, record in backend.listing().items():
            if not record.ready:
                continue
            try:
                binding = endpoint("adb:" + serial)
            except Halt:
                continue
            bindings[f"d{len(bindings) + 1}"] = (binding, record.tid)
        if not bindings:
            raise Halt("No ready ADB transport in the startup snapshot.")
    for item in args.target:
        key, _, spec = item.partition("=")
        binding = endpoint(spec)
        if (
            not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", key)
            or key.lower() in names
            or binding.serial in seen
        ):
            raise Halt("Use unique NAME=ENDPOINT targets.")
        names.add(key.lower())
        seen.add(binding.serial)
        bindings[key] = (binding, None)
    scopes = {}
    for item in getattr(args, "target_app", []):
        key, _, package = item.partition("=")
        if auto or key not in bindings or package not in args.allow_app:
            raise Halt(
                "Use --target-app NAME=PACKAGE for a named target and an allowed app."
            )
        scopes.setdefault(key, set()).add(package)
    grants = {}
    for item in getattr(args, "target_minutes", []):
        key, _, value = item.partition("=")
        if (
            auto
            or key not in bindings
            or key in grants
            or bindings[key][0].kind == "emulator"
            or not re.fullmatch("[1-9][0-9]{0,3}", value)
            or int(value) > 1440
        ):
            raise Halt(
                "Specify --target-minutes NAME=1..1440 for an explicit USB, Wi-Fi or generic ADB target."
            )
        grants[key] = int(value)
    return {
        key: Adb(
            binding=binding,
            minutes=grants.get(key, getattr(args, "minutes", 15)),
            packages=scopes.get(key, args.allow_app),
            adb=getattr(backend, "exe", None),
            expected_tid=tid,
        )
        for key, (binding, tid) in bindings.items()
    } or {"default": backend}


def configured(backend, args, aliases):
    usb_attach = getattr(args, "usb_attach", False)
    if usb_attach and (
        args.target
        or args.demo
        or args.emulator
        or args.phone
        or getattr(args, "auto", False)
    ):
        raise Halt("--usb-attach cannot extend pinned devices.")
    devices = _bindings(backend, args)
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
    for entries, executable, filename, manager in (
        (args.ld_instance, getattr(args, "ldconsole", None), "ldconsole.exe", LD),
        (
            getattr(args, "mumu_instance", []),
            getattr(args, "mumu_manager", None),
            "MuMuManager.exe",
            MuMu,
        ),
    ):
        indices = set()
        for item in entries:
            key, _, data = item.partition("=")
            idx, _, title = data.partition(":")
            if (
                not executable
                or key not in devices
                or key in managers
                or getattr(devices[key], "kind", None) != "emulator"
                or not re.fullmatch("[0-9]{1,3}", idx)
                or int(idx) in indices
            ):
                raise Halt(
                    f"Specify {filename} and a unique emulator NAME=INDEX:TITLE."
                )
            console = Path(executable).resolve(strict=True)
            if console.name.lower() != filename.lower() or not console.is_file():
                raise Halt(f"Expected {filename}")
            indices.add(int(idx))
            managers[key] = manager(console, int(idx), title, devices[key].pin)
    agents = {}
    for key, d in devices.items():
        folder = directory
        if folder and len(devices) > 1:
            folder = folder / key
            if not folder.is_dir() or folder.resolve() != folder:
                raise Halt("Create a separate exchange subdirectory per target.")
        scope = getattr(d, "packages", None) or allowed
        access = Access(
            frozenset(
                (src, dst) for src, dst in routes if src in scope and dst in scope
            ),
            frozenset(scope.intersection(args.clipboard_app)),
            frozenset(scope.intersection(args.exchange_app)),
            folder,
        )
        local_aliases = {
            name: pkg for name, pkg in aliases.items() if not scope or pkg in scope
        }
        agents[key] = Agent(d, local_aliases, scope.intersection(args.dom_app), access)
    return Fleet(
        agents,
        managers,
        require_key=getattr(args, "auto", False),
        usb_attach=usb_attach,
        minutes=getattr(args, "minutes", 15),
    )
