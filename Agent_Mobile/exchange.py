"""Explicit capabilities for a device. Never use the host or Android system clipboard."""

from dataclasses import dataclass
import base64
import hashlib
from pathlib import Path
import re
import time
from typing import Literal
from pydantic import Field
from .steps import Strict, Step, Label
from .common import Halt, Lost

CAP = 4 * 1024 * 1024
FOLDER = "/sdcard/Download/Agent_Mobile"


@dataclass(frozen=True)
class Access:
    routes: frozenset = frozenset()
    clip_apps: frozenset = frozenset()
    file_apps: frozenset = frozenset()
    directory: Path | None = None


class Handoff(Strict):
    op: Literal["handoff"]
    to: Label


class Transfer(Strict):
    op: Literal["push_file", "pull_file"]
    name: Label
    as_name: Label | None = None


class Clip(Strict):
    op: Literal["copy", "paste"]
    ref: int | None = Field(default=None, ge=1, le=500)
    text: Label | None = None
    resource: Label | None = None
    within: Label | None = None
    when: Label | None = None


EXTENSIONS = {
    "handoff": Handoff,
    "push_file": Transfer,
    "pull_file": Transfer,
    "copy": Clip,
    "paste": Clip,
}


def local_name(root, name):
    if (
        not isinstance(name, str)
        or not re.fullmatch(r"[^\W_][\w.-]{0,89}", name)
        or len(name.encode("utf8")) > 180
        or name.endswith(".")
        or re.fullmatch(
            r"CON|NUL|PRN|AUX|COM[0-9¹²³]|LPT[0-9¹²³]", name.split(".")[0], re.I
        )
    ):
        raise Halt("Use a plain, non-reserved file name.")
    file = root / name
    if (
        root.resolve() != root
        or not root.is_dir()
        or file.is_symlink()
        or file.resolve().parent != root
    ):
        raise Halt("Invalid exchange path.")
    return file


def fresh(agent):
    e = agent.e
    p = e._read()
    if p != e.raw:
        e.frame = None
        raise Halt("Page changed. Refresh before continuing.")
    return p


def change_app(agent, spec):
    e = agent.e
    old = e.link
    to = agent.aliases.get(spec.to, spec.to)
    if (old.package, to) not in agent.access.routes:
        return {"status": "stopped", "code": "NOT_AUTHORIZED", "input": "not_sent"}
    fresh(agent)
    old.check()
    serial, tid = old.serial, old.tid
    e.close(e.sid)
    if to not in agent.access.clip_apps:
        agent.clip = None
    try:
        e.connect(serial, to, launch=True, detail="none", expected_tid=tid)
    except (Halt, OSError):
        agent.clip = None
        return {
            "status": "uncertain",
            "input": "unknown",
            "code": "HANDOFF_INTERRUPTED",
            "next": "status",
        }
    return {**agent._snapshot(), "completed": 1, "from": old.package, "to": to}


def clip(agent, spec):
    e = agent.e
    target = spec.model_dump(exclude_none=True, exclude={"op"})
    if spec.op == "copy":
        step = Step(op="read", limit=4096, **target)
        fresh(agent)
        agent.clip = None
        r = e.run(e.sid, e.frame, [step], detail="none", assist=True)
        if not r["ok"]:
            return agent._report(r, [step], e.raw)
        data = r["completed"][0]["read"]
        if data["total"] > 4096 or not data["text"]:
            return {
                "status": "stopped",
                "code": "CLIP_SIZE",
                "input": "not_sent",
                "view": e.frame,
            }
        agent.clip = (time.monotonic() + 90, data["text"])
        return {
            "status": "done",
            "view": e.frame,
            "length": data["total"],
            "completed": 1,
            "clipboard": "task",
        }
    if agent.clip is None or agent.clip[0] <= time.monotonic():
        agent.clip = None
        return {"status": "stopped", "code": "CLIP_EMPTY", "input": "not_sent"}
    step = Step(op="fill", value=agent.clip[1], **target)
    fresh(agent)
    # Consume before dispatch. Never retry a paste after an uncertain outcome.
    agent.clip = None
    r = e.run(e.sid, e.frame, [step], detail="none", assist=True)
    if not r["ok"]:
        return agent._report(r, [step], e.raw)
    return {
        "status": "done",
        "view": e.frame,
        "verified": True,
        "completed": 1,
        "clipboard": "task",
    }


def device_read(link, path):
    # Path components are validated on both sides before constructing this fixed shell command.
    check = link.command(
        "shell",
        "-T",
        f"if [ -f {path} ] && [ ! -L {path} ]; then head -c {CAP + 1} {path} | sha256sum; fi",
    )
    if not re.match(rb"[0-9a-f]{64}\s", check):
        raise Halt("Missing or invalid device file.")
    value = link.command("exec-out", "head", "-c", str(CAP + 1), path, timeout=10)
    if len(value) > CAP:
        raise Halt("Exchange exceeds 4 MiB.")
    if hashlib.sha256(value).hexdigest().encode() != check[:64]:
        raise Halt("Device read verification failed.")
    return value


def transfer(agent, spec):
    e = agent.e
    root = agent.access.directory
    source = local_name(root, spec.name)
    dest = local_name(root, spec.as_name or spec.name)
    push = spec.op == "push_file"
    path = FOLDER + "/" + (dest.name if push else source.name)
    if push:
        if not source.is_file() or source.stat().st_nlink > 1:
            raise Halt("Require a plain source file.")
        with source.open("rb") as f:
            data = f.read(CAP + 1)
        if len(data) > CAP:
            raise Halt("Exchange exceeds 4 MiB.")
    elif dest.exists():
        raise Halt("Destination exists. Select another name.")
    page = fresh(agent)
    link = e.link
    check = link.command(
        "shell",
        "-T",
        f"if [ ! -L /sdcard/Download ] && [ ! -L {FOLDER} ] && mkdir -p {FOLDER}; then echo ok; fi",
    )
    if check.strip() != b"ok":
        raise Halt("Device exchange directory unavailable.")
    if push:
        exists = link.command(
            "shell", "-T", f"if [ -e {path} ] || [ -L {path} ]; then echo exists; fi"
        )
        if exists.strip():
            raise Halt("Destination exists. Select another name.")
    e.frame = None
    try:
        if push:
            link.check()
            # Android shell noclobber prevents overwriting a concurrently created file.
            # Some Windows adb builds treat 0x1a on stdin as EOF. Send ASCII only.
            result = link.adb.run(
                "-t",
                link.tid,
                "shell",
                "-T",
                f"set -C && base64 -d > {path} && echo written",
                input_data=base64.b64encode(data),
                timeout=12,
            )
            if result.strip() != b"written" or device_read(link, path) != data:
                raise Halt("Upload verification failed")
        else:
            data = device_read(link, path)
            fresh(agent)
            with dest.open("xb") as f:
                if f.write(data) != len(data):
                    raise Halt("Incomplete local write")
            if dest.read_bytes() != data:
                raise Halt("Download verification failed")
        if page != e._read():
            raise Lost("Foreground changed during transfer")
    except (OSError, Halt) as exc:
        if isinstance(exc, Lost):
            e.shutdown()
        return {
            "status": "uncertain",
            "code": "CHECK_TRANSFER",
            "input": "unknown",
            "next": "status",
        }
    e._publish(page, detail="none")
    return {
        "status": "done",
        "view": e.frame,
        "bytes": len(data),
        "file": dest.name,
        "verified": True,
        "completed": 1,
    }


def dispatch(agent, raw):
    item = EXTENSIONS[raw["op"]].model_validate(raw)
    if isinstance(item, Handoff):
        return change_app(agent, item)
    allowed = agent.access
    pkg = agent.e.link.package
    if isinstance(item, Clip) and pkg in allowed.clip_apps:
        return clip(agent, item)
    if isinstance(item, Transfer) and pkg in allowed.file_apps and allowed.directory:
        return transfer(agent, item)
    return {"status": "stopped", "code": "NOT_AUTHORIZED", "input": "not_sent"}
