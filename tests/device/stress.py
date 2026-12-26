"""Repeat the LDPlayer baseline through the public agent tool set."""

import argparse
import time
from phase1 import client, options
from measure import stats


def stress(serial):
    samples = {}
    with client(*options(serial), profile="agent") as api:
        v = None

        def batch(label, *steps):
            nonlocal v
            t = time.perf_counter()
            r = api("run", steps=steps, **({"view": v} if v else {"app": "笔记"}))
            assert r["status"] == "done", (label, len(samples.get(label, [])), r)
            samples.setdefault(label, []).append((time.perf_counter() - t) * 1000)
            v = r.get("view")
            return r

        batch("open")
        for i in range(1, 101):
            expected = f"计数{i}"
            r = batch("tap", dict(op="tap", text="计数按钮", until=expected))
            assert r["confirmed"] == 1 and any(
                n.get("desc") == expected for n in r["page"]["nodes"]
            ), r
        print("counter", stats(samples["tap"]), flush=True)
        home = dict(op="tap", text="返回主页", until="测试笔记")
        for i in range(41):
            value = (
                f"测试第{i + 1}轮\n中文🙂 ABC 123" if i < 40 else "长文测试🙂\n" * 600
            )
            r = batch(
                "note" if i < 40 else "long_note",
                dict(op="tap", text="新建笔记", until="编辑笔记"),
                dict(
                    op="fill", text="正文", value=value, until=f"已输入{len(value)}字"
                ),
                dict(op="tap", text="保存草稿", until="打开草稿"),
                dict(op="tap", text="打开草稿", until="编辑笔记"),
                dict(op="read", text="正文", limit=4096),
                home,
            )
            assert r["confirmed"] == 5 and r["read"][0]["text"] == value
        print("notes and long readback verified", flush=True)
        for _ in range(12):
            r = batch(
                "scroll",
                dict(op="tap", text="测试列表", until="测试滚动"),
                dict(op="scroll", when="测试滚动", until="选项 19", max_scrolls=5),
                home,
            )
            assert 3 <= r["confirmed"] <= 7
        assert not batch("disconnect", dict(op="disconnect"))["cleanup_pending"]
        print({k: stats(v) for k, v in samples.items()}, flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--emulator", required=True)
    stress(p.parse_args().emulator)
