"""Opt-in MCP benchmark. Only targets the disposable Android application in this directory."""

import argparse
import json
from math import ceil
from pathlib import Path
from statistics import median
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from check_stdio import client  # noqa: E402
from Agent_Mobile.device import emulator  # noqa: E402

PACKAGE = "local.agent_mobile.bench"


def stats(times):
    return {
        "n": len(times),
        "median": round(median(times), 1),
        "p95": round(sorted(times)[ceil(0.95 * len(times)) - 1], 1),
        "max": round(max(times), 1),
    }


def benchmark(args):
    samples = {}
    verified = 0

    def call(label, tool="action", **fields):
        t = perf_counter()
        result = invoke(tool, **fields)
        duration = (perf_counter() - t) * 1000
        if result.get("ok") is False:
            brief = {
                k: result[k]
                for k in (
                    "code",
                    "stopped_at",
                    "last_input",
                    "next",
                    "reason",
                    "cleanup_pending",
                )
                if k in result
            }
            raise RuntimeError(
                f"{label} failed after {len(samples.get(label, []))} successes: {brief}"
            )
        samples.setdefault(label, []).append(duration)
        return result

    def act(name, operation, params=None, **opts):
        return call(
            name,
            operation=operation,
            arguments=params or {},
            session=page["session"],
            **opts,
        )

    def input_step(name, op, **fields):
        return act(name, op, fields, frame=page["frame"])

    def flow(name, steps):
        return call(
            name,
            "workflow",
            session=page["session"],
            frame=page["frame"],
            steps=steps,
            detail="diff",
        )

    def connect():
        p = call(
            "connect",
            operation="connect",
            arguments={"serial": args.emulator, "package": PACKAGE},
        )
        assert any(n.get("text") == "新建笔记" for n in p["nodes"]), (
            "Open the fixture home screen first"
        )
        return p

    def close():
        r = act("disconnect", "disconnect")
        assert r.get("closed") and not r.get("cleanup_pending"), (
            "Inspect temporary jar cleanup"
        )

    def note(value):
        nonlocal verified
        r = flow(
            "long_note" if len(value) > 1000 else "note",
            [
                {"op": "tap", "text": "新建笔记", "until": "编辑笔记"},
                {
                    "op": "fill",
                    "text": "正文",
                    "value": value,
                    "until": f"已输入{len(value)}字",
                },
                {"op": "tap", "text": "保存草稿", "until": "打开草稿"},
                {"op": "tap", "text": "打开草稿", "until": "编辑笔记"},
                {"op": "read", "text": "正文", "limit": 4096},
                {"op": "tap", "text": "返回主页", "until": "测试笔记"},
            ],
        )
        assert r["completed"][4]["read"]["text"] == value, "Saved text changed"
        assert r["metrics"]["inputs_confirmed"] == 5
        verified += 1
        return r["screen"]

    with client("--emulator", args.emulator, "--allow-app", PACKAGE) as invoke:
        try:
            assert call("devices", operation="devices")["serials"] == [args.emulator]
            for _ in range(args.reconnects - 1):
                page = connect()
                close()
            page = connect()
            for _ in range(args.reads):
                page = act("observe", "observe")
                assert (
                    act("query", "query", {"query": "计数按钮"}, frame=page["frame"])[
                        "matched"
                    ]
                    == 1
                )
            print("observations OK", flush=True)
            for i in range(1, args.taps + 1):
                page = input_step("tap", "tap", text="计数按钮", until=f"计数{i}")[
                    "screen"
                ]
                assert any(n.get("desc") == f"计数{i}" for n in page["nodes"]), (
                    "Wrong counter"
                )
            print("counter OK", args.taps, flush=True)
            for i in range(args.rounds):
                page = note(f"测试第{i + 1}轮\n中文🙂 ABC 123")
            print("notes OK", verified, flush=True)
            if args.extra:
                page = note("长文测试🙂\n" * 600)
                page = input_step(
                    "long_press", "long_press", text="计数按钮", until="长按成功"
                )["screen"]
                page = flow(
                    "delayed",
                    [
                        {
                            "op": "tap",
                            "text": "延时加载",
                            "until": "加载完成",
                            "gone": "加载中",
                        },
                        {"op": "tap", "text": "返回主页", "until": "测试笔记"},
                    ],
                )["screen"]
                page = act("screenshot", "screenshot", {"max_edge": 500})
                assert page["_png_length"] > 500
                if sys.platform == "win32":
                    page = act("ocr", "ocr", {"query": "笔记"})
                    assert page["ocr"]["matched"] >= 1, "OCR missed fixture title"
                for _ in range(args.scrolls):
                    result = flow(
                        "scroll",
                        [
                            {"op": "tap", "text": "测试列表", "until": "测试滚动"},
                            {
                                "op": "scroll",
                                "when": "测试滚动",
                                "until": "选项 19",
                                "max_scrolls": 5,
                            },
                            {"op": "tap", "text": "返回主页", "until": "测试笔记"},
                        ],
                    )
                    assert 1 <= result["completed"][1]["swipes"] <= 5
                    page = result["screen"]
                print("scroll OK", args.scrolls, flush=True)
            close()
        finally:
            print(
                json.dumps(
                    {
                        "verified_notes": verified,
                        "ms": {n: stats(values) for n, values in samples.items()},
                    },
                    ensure_ascii=True,
                ),
                flush=True,
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--emulator", required=True)
    parser.add_argument("--reads", type=int, default=20)
    parser.add_argument("--taps", type=int, default=20)
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--reconnects", type=int, default=2)
    parser.add_argument("--extra", action="store_true")
    parser.add_argument(
        "--scrolls",
        type=int,
        choices=range(1, 21),
        default=1,
        help="List traversals in --extra",
    )
    options = parser.parse_args()
    if not emulator(options.emulator) or not (
        1 <= options.reads <= 100
        and 1 <= options.taps <= 100
        and 1 <= options.rounds <= 40
        and 1 <= options.reconnects <= 8
    ):
        parser.error(
            "Use an explicit emulator, 1-100 reads/taps, 1-40 rounds, 1-8 connections."
        )
    benchmark(options)
