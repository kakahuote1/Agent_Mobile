"""ADB identities, explicit bindings, and capability probes independent of vendors."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import ipaddress
import re

from .common import Halt


def emulator(serial):
    """Legacy endpoint syntax. A local port is not proof of virtualization."""
    match = re.fullmatch(r"(?:emulator-|127\.0\.0\.1:)([1-9][0-9]{0,4})", serial)
    return bool(match and int(match[1]) <= 65535)


def _network(serial):
    match = re.fullmatch(
        r"(\[[a-fA-F0-9:.]+\]|[A-Za-z0-9][A-Za-z0-9.-]*):([1-9][0-9]{0,4})", serial
    )
    if not match or int(match[2]) > 65535:
        return False
    host = match[1]
    if host.startswith("[") or re.fullmatch(r"[0-9.]+", host):
        try:
            ipaddress.ip_address(host.strip("[]"))
            return True
        except ValueError:
            return False
    return all(
        re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", part)
        for part in host.split(".")
    )


def _connection(serial, usb=False):
    if emulator(serial):
        return "emulator" if serial.startswith("emulator-") else "loopback"
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*\._adb-tls-connect\._tcp\.?", serial):
        return "mdns"
    if _network(serial):
        return "network"
    return "usb" if usb else "serial"


@dataclass(frozen=True)
class Endpoint:
    serial: str
    kind: str


def endpoint(spec):
    if emulator(spec):
        return Endpoint(spec, "emulator")
    kind, sep, serial = spec.partition(":")
    if sep and 1 <= len(serial) <= 255:
        connection = _connection(serial)
        plain = (
            connection == "serial"
            and not serial.startswith("emulator-")
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", serial)
        )
        if (
            (kind in ("usb", "adb") and plain)
            or (
                kind in ("wifi", "adb")
                and connection in ("network", "mdns", "loopback")
            )
            or (kind == "adb" and connection == "emulator")
        ):
            return Endpoint(serial, kind)
    raise Halt(
        "Expected emulator-N, 127.0.0.1:PORT, usb:SERIAL, wifi:HOST:PORT, wifi:MDNS or adb:SERIAL."
    )


@dataclass(frozen=True)
class Record:
    serial: str
    state: str
    tid: str | None
    connection: str
    model: str | None

    @property
    def ready(self):
        return self.state == "device" and self.tid is not None


def parse_listing(output):
    """Fail closed on duplicate serials and duplicate transport IDs, even offline."""
    records = {}
    duplicates = set()
    counts = Counter()
    for line in output.splitlines():
        parts = line.split()
        if len(parts) < 2 or parts[0] in ("*", "List", "adb:", "adb"):
            continue
        serial, state = parts[:2]
        if state not in (
            "device",
            "offline",
            "unauthorized",
            "authorizing",
            "recovery",
            "bootloader",
            "sideload",
            "rescue",
            "connecting",
            "no",
            "host",
            "unknown",
        ):
            continue
        tokens = [p[13:] for p in parts[2:] if p.startswith("transport_id:")]
        counts.update(tokens)
        tid = (
            tokens[0]
            if len(tokens) == 1 and re.fullmatch("[1-9][0-9]{0,19}", tokens[0])
            else None
        )
        if serial in records:
            duplicates.add(serial)
        model = next((s[6:][:128] for s in parts[2:] if s.startswith("model:")), None)
        records[serial] = Record(
            serial,
            "no_permissions" if state == "no" else state,
            tid,
            _connection(serial, any(s.startswith("usb:") for s in parts[2:])),
            model,
        )
    for key, r in records.items():
        if key in duplicates or (r.tid and counts[r.tid] != 1):
            records[key] = Record(key, "ambiguous", None, r.connection, r.model)
    return records


# One read-only shell call per session, never assembled from user input.
_FIELDS = {
    "brand": "ro.product.brand",
    "model": "ro.product.model",
    "release": "ro.build.version.release",
    "sdk": "ro.build.version.sdk",
    "abi": "ro.product.cpu.abi",
    "qemu": "ro.kernel.qemu",
    "hardware_qemu": "ro.boot.qemu",
    "characteristics": "ro.build.characteristics",
}
PROFILE_CMD = "; ".join(
    [
        *(f'echo "{key}=$(getprop {prop})"' for key, prop in _FIELDS.items()),
        "if [ -r /system/framework/android.test.base.jar ]; then echo base=1; else echo base=0; fi",
        "if command -v uiautomator >/dev/null 2>&1; then echo runner=1; else echo runner=0; fi",
        'echo "boot_id=$(cat /proc/sys/kernel/random/boot_id 2>/dev/null)"',
        "wm size 2>/dev/null",
        "wm density 2>/dev/null",
        "true",
    ]
)


@dataclass(frozen=True)
class DeviceProfile:
    info: dict
    boot: str | None
    base: bool | None

    def public(self):
        return dict(self.info)

    @classmethod
    def parse(cls, text):
        fields = {}
        sizes = {}
        densities = {}
        for line in text.splitlines():
            key, sep, value = line.partition("=")
            if sep and value.strip():
                fields[key] = value.strip()[:128]
            if m := re.fullmatch(
                r"(Physical|Override) size:\s*([1-9]\d{1,4})x([1-9]\d{1,4})", line
            ):
                sizes[m[1]] = [int(m[2]), int(m[3])]
            if m := re.fullmatch(
                r"(Physical|Override) density:\s*([1-9]\d{1,4})", line
            ):
                densities[m[1]] = int(m[2])
        boot = fields.get("boot_id", "").lower()
        if not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", boot):
            boot = None
        sdk = (
            int(fields["sdk"])
            if re.fullmatch("[0-9]{1,3}", fields.get("sdk", ""))
            else None
        )
        runner = fields.get("runner")
        bridge = "unknown"
        if (sdk is not None and sdk < 23) or runner == "0":
            bridge = "unsupported"
        elif sdk and runner == "1":
            bridge = "candidate"
        chars = fields.get("characteristics", "").lower().split(",")
        form = next(
            (
                v
                for v in ["watch", "tv", "television", "automotive", "tablet", "phone"]
                if v in chars
            ),
            "unknown",
        )
        if form == "television":
            form = "tv"
        info = {k: fields.get(k) for k in ("brand", "model", "release", "abi")}
        size = sizes.get("Override", sizes.get("Physical"))
        density = densities.get("Override", densities.get("Physical"))
        qemu = "1" in (fields.get("qemu"), fields.get("hardware_qemu"))
        info.update(
            sdk=sdk,
            form_factor=form,
            virtualization="emulator" if qemu else "unknown",
            virtualization_evidence="qemu" if qemu else None,
            size=size,
            density=density,
            short_edge_dp=round(min(size) * 160 / density)
            if size and density
            else None,
            bridge=bridge,
            alias_protection="boot_id" if boot else "endpoint_only",
        )
        return cls(info, boot, {"0": False, "1": True}.get(fields.get("base")))
