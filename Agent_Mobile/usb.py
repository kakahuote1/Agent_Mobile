"""Short-lived, single-package attachment to an explicitly selected USB transport."""

import secrets
import threading
import time
from collections import OrderedDict

from .agent import Agent, stop
from .assist import picks, valid_picks
from .common import Halt
from .device import APP, Adb
from .targets import endpoint


class UsbSessions:
    """Discovery only issues a selector. No shell or foreground probe until run."""

    def __init__(self, backend, minutes):
        self.base = backend
        self.minutes = min(15, minutes)
        self.lock = threading.Lock()
        self.offers = OrderedDict()
        self.active = {}

    def _trim(self):
        now = time.monotonic()
        while self.offers and next(iter(self.offers.values()))[0] <= now:
            self.offers.popitem(last=False)
        for token, client in list(self.active.items()):
            if client.backend.expires <= now and client.e.lock.acquire(blocking=False):
                try:
                    client.close()
                    del self.active[token]
                finally:
                    client.e.lock.release()

    def offer(self, record):
        if not record.ready or record.connection not in ("usb", "serial"):
            return {}
        try:
            binding = endpoint("usb:" + record.serial)
        except Halt:
            return {}
        with self.lock:
            self._trim()
            for name, client in self.active.items():
                if client.backend.pin == record.serial:
                    return (
                        {"device": name}
                        if client.backend.expected_tid == record.tid
                        else {}
                    )
            token = "usb_" + secrets.token_hex(8)
            self.offers[token] = (time.monotonic() + 90, binding, record.tid)
            if len(self.offers) > 64:
                self.offers.popitem(last=False)
            return {"attach": token}

    def snapshot(self):
        with self.lock:
            self._trim()
            return dict(self.active)

    def close(self):
        with self.lock:
            self.offers.clear()
            clients = list(self.active.values())
            self.active.clear()
        for client in clients:
            client.close()

    def call(self, token, method, kwargs):
        package = kwargs.get("app")
        if not valid_picks(kwargs.get("pick")):
            return stop("BAD_ARGUMENTS", "find")
        if package is not None and (
            not APP.fullmatch(package)
            or len(package) > 180
            or (self.base.packages and package not in self.base.packages)
            or kwargs.get("steps")
            or kwargs.get("view")
            or kwargs.get("preview")
            or kwargs.get("look") is not None
            or kwargs.get("request_id")
        ):
            return stop("USB_ATTACH_ONLY", "discover")
        with self.lock:
            self._trim()
            client = self.active.get(token)
            if not client:
                grant = self.offers.get(token)
                if not grant or not package or method != "run":
                    return stop("UNKNOWN_USB_SELECTION", "discover")
                _, binding, tid = grant
                if len(self.active) >= 8 or any(
                    a.backend.pin == binding.serial for a in self.active.values()
                ):
                    return stop("USB_BUSY", "overview")
                del self.offers[token]
                # Invalidate any other offers for this same connection.
                for old, (_, b, _) in list(self.offers.items()):
                    if b.serial == binding.serial:
                        del self.offers[old]
                client = Agent(
                    Adb(
                        binding=binding,
                        minutes=self.minutes,
                        adb=self.base.exe,
                        packages=[package],
                        expected_tid=tid,
                    )
                )
                self.active[token] = client
        with client.e.lock:
            with self.lock:
                if self.active.get(token) is not client:
                    return stop("UNKNOWN_USB_SELECTION", "discover")
            if package is not None:
                if client.e.link:
                    return stop("SESSION_ACTIVE", "status")
                if package not in client.backend.packages:
                    return stop("USB_ATTACH_ONLY", "status")
                # Never launch a package. Verify it twice: before attachment and
                # through the bridge's package guard on its first observation.
                try:
                    d = client.backend
                    if d.foreground(d.pin, expected_tid=d.expected_tid) != package:
                        raise Halt("Different foreground application")
                    client.e.connect(
                        d.pin,
                        package,
                        launch=False,
                        detail="none",
                        expected_tid=d.expected_tid,
                    )
                    result = client._snapshot()
                    if kwargs.get("pick"):
                        result["matches"] = picks(client.e.raw, kwargs["pick"])
                except (Halt, OSError):
                    client.close()
                    with self.lock:
                        self.active.pop(token, None)
                    return stop(
                        "ATTACH_FAILED",
                        "discover",
                        reason="Check the selected transport and foreground app.",
                    )
            else:
                result = getattr(client, method)(**kwargs)
            data = result[0] if isinstance(result, tuple) else result
            data["device"] = token
            if "retry" in data:
                data["retry"]["device"] = token
            if data.get("view"):
                data["view"] = token + ":" + data["view"]
            if data.get("status") == "needs_user" and not client.e.link:
                data["reconnect"] = {
                    "device": token,
                    "app": next(iter(client.backend.packages)),
                }
                data["resume_policy"] = (
                    "Check foreground and user authorization first. Reconnect only, never replay input."
                )
            if data.get("closed"):
                client.close()
                with self.lock:
                    self.active.pop(token, None)
            return result
