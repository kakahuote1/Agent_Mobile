"""Repeatable, guarded read and edit cycles on the disposable Bench fixture only."""

import argparse
import json
from pathlib import Path
import statistics
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[2]
PKG = "local.agent_mobile.bench"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--emulator", required=True)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument(
        "--baseline", action="store_true", help="only operations shared with 0.6.0"
    )
    args = parser.parse_args()
    sys.path.insert(0, str(args.root.resolve()))
    from check_stdio import client
    from Agent_Mobile.device import emulator

    if not emulator(args.emulator) or not args.emulator.startswith("emulator-"):
        parser.error("Use the disposable Bench emulator number")
    new = not args.baseline
    samples = {}
    with client(
        "--emulator", args.emulator, "--allow-app", PKG, profile="agent"
    ) as api:

        def timed(op, **kw):
            t = perf_counter()
            reply = api("run", **kw)
            elapsed = (perf_counter() - t) * 1000
            assert reply.get("status") == "done", (
                op,
                reply.get("code"),
                reply.get("reason"),
            )
            samples.setdefault(op, []).append(elapsed)
            return reply

        def on(view, op, **step):
            return timed(op, view=view, steps=[dict(op=op, **step)])

        v = timed("open", app=PKG)["view"]
        r = on(v, "tap", text="新建笔记", until="编辑笔记")
        if new:
            controls = api("inspect", mode="controls", view=r["view"])
            assert any(n.get("edit") for n in controls["page"]["nodes"])
            assert api("inspect", mode="overview")["items"][0]["view"] == r["view"]
            assert on(r["view"], "disconnect")["closed"]
            r = timed("attach", app="@foreground")
            assert r["page"]["label"] == "编辑笔记"
            r = api("inspect", mode="changes", view=r["view"])
            assert r["page"]["diff"] and r["page"]["nodes"] == []
            r = on(r["view"], "wait", until_any=["异常", "编辑笔记"])
            assert r["matched"] == [dict(step=1, labels=["编辑笔记"])]
        value = "中文🙂\nAgent Mobile 实测" * 12
        r = on(
            r["view"], "fill", text="正文", value=value, until=f"已输入{len(value)}字"
        )
        for _ in range(21):
            r = on(r["view"], "read", text="正文")
            assert r["read"][0]["text"] == value
        for i in range(7):
            value += "\n" + str(i)
            r = on(
                r["view"],
                "fill",
                text="正文",
                value=value,
                replace=True,
                until=f"已输入{len(value)}字",
            )
            assert r["confirmed"] == 1
            r = on(r["view"], "read", text="正文")
            assert r["read"][0]["text"] == value
        if new:
            r = on(r["view"], "clear", text="正文", until="已输入0字")
            assert r["confirmed"] == 1
            r = on(r["view"], "read", text="正文")
            assert not r["read"][0]["text"]
            r = on(r["view"], "clear", text="正文")
            assert r["confirmed"] == 0 and r["skipped"] == [1]
        r = on(r["view"], "tap", text="返回主页", until="测试笔记")
        r = on(r["view"], "disconnect")
        assert r["closed"] and not r["cleanup_pending"]
        print(
            json.dumps(
                {
                    k: dict(
                        n=len(v),
                        median_ms=round(statistics.median(v), 2),
                        max_ms=round(max(v), 2),
                    )
                    for k, v in samples.items()
                }
            )
        )


if __name__ == "__main__":
    main()
