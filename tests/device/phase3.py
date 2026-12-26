"""Third-phase acceptance. Use disposable test emulators with the two local fixtures."""

import argparse
import tempfile
import time
from pathlib import Path
from uuid import uuid4
from phase1 import client, PKG, emulator, options

PEER = "local.agent_mobile.peer"
ROOT = Path(__file__).resolve().parents[2]


def transfers(serial):
    opts = options(serial) + [
        "--allow-app",
        PEER,
        "--alias",
        "伙伴=" + PEER,
        "--route",
        PKG + "=" + PEER,
        "--clipboard-app",
        PKG,
        "--clipboard-app",
        PEER,
        "--exchange-app",
        PKG,
    ]
    (ROOT / "tmp").mkdir(exist_ok=True)
    with (
        tempfile.TemporaryDirectory(dir=ROOT / "tmp") as directory,
        client(*opts, "--exchange-dir", directory, profile="agent") as api,
    ):
        data = bytes(range(256)) * 513 + b"\x00\r\nEND"
        folder = Path(directory)
        name = "aa" + uuid4().hex[:10] + ".bin"
        (folder / name).write_bytes(data)

        def step(r, op, **kw):
            return api("run", view=r["view"], steps=[dict(op=op, **kw)])

        def good(r, op, **kw):
            r = step(r, op, **kw)
            assert r["status"] == "done", r
            return r

        assert api("find", query="跨应用")["items"][0]["op"] == "handoff"
        r = api("run", app="笔记")
        assert r["status"] == "done", r
        assert step(r, "handoff", to="other.app")["code"] == "NOT_AUTHORIZED"
        assert step(r, "push_file", name="../no")["status"] == "stopped"
        r = good(r, "push_file", name=name)
        assert r["verified"] and r["bytes"] == len(data)
        assert "exists" in step(r, "push_file", name=name)["reason"]
        r = good(r, "pull_file", name=name, as_name="roundtrip.bin")
        assert r["verified"] and (folder / "roundtrip.bin").read_bytes() == data
        assert (
            "exists"
            in step(r, "pull_file", name=name, as_name="roundtrip.bin")["reason"]
        )
        print("binary roundtrip", r["bytes"], "bytes; overwrite and traversal refused")
        value = "跨应用测试"
        r = good(r, "tap", text="新建笔记", when="测试笔记", until="编辑笔记")
        r = good(r, "fill", text="正文", value=value, until="已输入5字")
        r = good(r, "copy", text="正文")
        assert r["length"] == len(value) and value not in str(r)
        before = r
        r = good(r, "handoff", to="伙伴")
        assert r["to"] == PEER and r["from"] == PKG
        assert step(before, "tap", ref=1)["code"] == "STALE_VIEW"
        assert step(r, "handoff", to=PKG)["code"] == "NOT_AUTHORIZED"
        assert step(r, "pull_file", name=name)["code"] == "NOT_AUTHORIZED"
        r = good(r, "tap", text="新建笔记", when="伙伴笔记", until="编辑笔记")
        r = good(r, "paste", text="正文")
        assert r["verified"] and step(r, "paste", text="正文")["code"] == "CLIP_EMPTY"
        r = good(r, "read", text="正文")
        assert r["read"][0]["text"] == value
        r = good(r, "tap", text="返回主页", until="伙伴笔记")
        assert good(r, "disconnect")["closed"]
        print("directed handoff, stale and reverse denied, isolated clipboard verified")


def dual(left, right, console, index, title):
    assert emulator(left) and emulator(right) and left != right
    opts = [
        "--target",
        "left=" + left,
        "--target",
        "right=" + right,
        "--ldconsole",
        console,
        "--ld-instance",
        f"right={index}:{title}",
        "--allow-app",
        PKG,
        "--allow-app",
        "com.android.settings",
    ]
    with client(*opts, profile="agent") as api:

        def manage(op):
            return api("run", device="right", steps=[dict(op=op + "_emulator")])

        assert len(api("find", kind="device")["items"]) == 2
        assert api("run", app=PKG)["code"] == "SELECT_DEVICE"
        assert manage("stop")["code"] == "NOT_OWNED"
        assert (
            api("run", device="left", steps=[dict(op="stop_emulator")])["code"]
            == "NOT_AUTHORIZED"
        )
        try:
            t = time.monotonic()
            r = manage("start")
            assert r.get("started"), r
            print("managed boot", round(time.monotonic() - t, 1), "s")
            a = api("run", device="left", app=PKG)
            assert a.get("view", "").startswith("left:"), a
            b = api("run", device="right", app="com.android.settings")
            assert b.get("view", "").startswith("right:"), b
            assert manage("stop")["code"] == "SESSION_ACTIVE"
            assert (
                api(
                    "run", view=a["view"], device="right", steps=[dict(op="tap", ref=1)]
                )["code"]
                == "DEVICE_MISMATCH"
            )
            a = api(
                "run",
                view=a["view"],
                steps=[dict(op="tap", text="新建笔记", until="编辑笔记")],
            )
            assert a["status"] == "done", a
            assert api("inspect", view=b["view"])["view"] == b["view"]
            b = api("inspect", mode="refresh", view=b["view"])
            assert b["status"] == "done" and b["device"] == "right", b
            assert api("inspect", mode="status", device="left")["view"] == a["view"]
            print("two live sessions, misrouting and premature stop refused")
        finally:
            for key in ("left", "right"):
                s = api("inspect", mode="status", device=key)
                if s.get("connected"):
                    v = s.get("view") or api("inspect", device=key, mode="refresh").get(
                        "view"
                    )
                    if v:
                        close = api("run", view=v, steps=[dict(op="disconnect")])
                        assert close["closed"] and not close["cleanup_pending"], close
            if api("inspect", mode="status", device="right").get("started_here"):
                r = manage("stop")
                assert r.get("stopped"), r
                print("managed shutdown confirmed")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--emulator", required=True)
    p.add_argument("--second")
    p.add_argument("--ldconsole")
    p.add_argument("--index", type=int)
    p.add_argument("--instance-name")
    args = p.parse_args()
    if args.second:
        if not args.ldconsole or args.index is None or not args.instance_name:
            p.error("Provide LDPlayer console, index and exact instance name")
        dual(args.emulator, args.second, args.ldconsole, args.index, args.instance_name)
    else:
        transfers(args.emulator)
