"""First-phase acceptance, scoped to the Bench fixture or the in-process demo."""

import argparse
import json
import sys
import time
import statistics
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from check_stdio import client
from Agent_Mobile.device import emulator

PKG = "local.agent_mobile.bench"


def options(serial):
    if not serial:
        return ["--demo"]
    if not emulator(serial):
        raise ValueError("Only emulator serials are accepted")
    return ["--emulator", serial, "--allow-app", PKG, "--alias", "笔记=" + PKG]


def accept(serial, rounds):
    with client(*options(serial), profile="agent") as api:

        def act(**kwargs):
            return api("run", **kwargs)

        defs = api.definitions
        assert "long_press" in str(defs)
        print(
            "tool count",
            len(defs),
            "definition bytes",
            len(json.dumps(defs, ensure_ascii=False, separators=(",", ":")).encode()),
            flush=True,
        )
        for phrase, op in (
            ("输入文字", "fill"),
            ("向下滑动", "scroll"),
            ("返回上一页", "back"),
        ):
            assert api("find", query=phrase)["items"][0]["op"] == op
        value = "周五交报告"
        field = {"text": "正文"} if serial else {"resource": "demo.notes:id/body"}
        begin = dict(
            op="tap",
            when="测试笔记" if serial else "笔记列表",
            text="新建笔记",
            until="编辑笔记",
        )
        steps = [
            begin,
            dict(op="fill", **field, value=value, until="已输入5字"),
            dict(op="tap", text="保存草稿", until="打开草稿"),
            dict(op="tap", text="打开草稿", until="编辑笔记"),
            dict(op="read", **field),
        ]
        bad = act(app="笔记", steps=[begin, dict(op="fill", value="PRIVATE")])
        assert bad["code"] == "INVALID_PLAN" and "PRIVATE" not in str(bad), bad
        t = time.perf_counter()
        r = act(app="笔记", steps=steps, request_id="one")
        assert r["status"] == "done" and r["read"][0]["text"] == value, r
        print("cold 5 steps ms", round(1000 * (time.perf_counter() - t)), flush=True)
        replay = act(app="笔记", steps=steps, request_id="one")
        assert replay["replayed"] and value not in str(replay)
        wrong = act(view=r["view"], steps=[dict(op="tap", text="保存")])
        assert wrong["code"] == "TARGET_NOT_FOUND" and wrong["input"] == "not_sent", (
            wrong
        )
        c = next(n for n in wrong["candidates"] if n.get("text") == "保存草稿")
        v = wrong["view"]
        q = api("inspect", view=v, query="保存")
        assert q["cached"] and q["view"] == v
        args = dict(view=v, steps=[dict(op="tap", ref=c["ref"], until="打开草稿")])
        r = act(**args)
        assert r["status"] == "done", r
        assert act(**args)["code"] == "STALE_VIEW"
        assert api("inspect", mode="status")["view"] == r["view"]
        print("find, invalid, replay, recovery, cache, stale OK", flush=True)
        samples = []
        for _ in range(rounds):
            tail = (
                dict(op="tap", text="返回主页", until="测试笔记")
                if serial
                else dict(op="back", when="编辑笔记", until="笔记列表")
            )
            t = time.perf_counter()
            r = act(view=r["view"], steps=steps + [tail])
            assert r["status"] == "done" and r["read"][0]["text"] == value, r
            samples.append((time.perf_counter() - t) * 1000)
        end = act(view=r["view"], steps=[dict(op="disconnect")])
        assert end["closed"] and not end["cleanup_pending"]
        print(
            "six-step samples",
            rounds,
            "median",
            round(statistics.median(samples), 1),
            "max",
            round(max(samples), 1),
            "ms",
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--emulator")
    p.add_argument("--rounds", type=int, choices=range(1, 51), default=5)
    args = p.parse_args()
    accept(args.emulator, args.rounds)
