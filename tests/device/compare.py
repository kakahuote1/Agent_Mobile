"""Measure actual MCP payloads on identical tasks, excluding JSON-RPC framing."""

import argparse
import json
from phase1 import client, options, PKG


def size(obj):
    return len(
        json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )


def compare(serial, agent):
    args = options(serial)
    if not agent:
        args = args[:4]
    with client(*args, profile="agent" if agent else "classic") as api:
        costs = {}
        v = None
        session = None

        def call(label, tool, **kw):
            result = api(tool, **kw)
            if label:
                cost = costs.setdefault(label, [0, 0, 0])
                cost[0] += 1
                cost[1] += size(kw)
                cost[2] += size(result)
            return result

        def batch(label, *steps, fail=False):
            nonlocal v, session
            if agent:
                fields = {"view": v} if v else {"app": "笔记"}
                r = call(label, "run", **fields, steps=steps)
                assert r["status"] == ("stopped" if fail else "done"), r
                v = r["view"]
                if fail:
                    assert (
                        r["input"] == "not_sent"
                        and r["confirmed"] == 0
                        and r["candidates"]
                    ), r
                    return r["candidates"]
                return r
            if not session:
                s = call(
                    label,
                    "action",
                    operation="connect",
                    arguments={"serial": serial, "package": PKG, "launch": True},
                )
                session = s["session"]
                v = s["frame"]
            r = call(
                label, "workflow", session=session, frame=v, steps=steps, detail="diff"
            )
            assert r["ok"] != fail, r
            if fail:
                assert r["last_input"] == "no"
                s = call(label, "action", operation="observe", session=session)
                v = s["frame"]
                return s["nodes"]
            v = r["screen"]["frame"]
            return r

        def tap(text, **kwargs):
            return dict(op="tap", text=text, **kwargs)

        new = tap("新建笔记", when="测试笔记", until="编辑笔记")
        home = tap("返回主页", until="测试笔记")
        value = "周五交报告"
        r = batch(
            "known",
            new,
            dict(op="fill", text="正文", value=value, until="已输入5字"),
            tap("保存草稿", until="打开草稿"),
            tap("打开草稿", until="编辑笔记"),
            dict(op="read", text="正文"),
        )
        assert (r["read"][0] if agent else r["completed"][-1]["read"])["text"] == value
        choices = batch("recover", tap("保存"), fail=True)
        target = next(n for n in choices if n.get("text") == "保存草稿")
        batch("recover", dict(op="tap", ref=target["ref"], until="打开草稿"))
        batch(None, tap("同名测试", until="课程列表"))
        choices = batch("duplicate", tap("查看"), fail=True)
        assert len([x for x in choices if x.get("text") == "查看"]) == 2, choices
        if agent:
            assert {x["near"] for x in choices} == {"工程概论", "高等数学"}, choices
        batch("duplicate", tap("查看", within="工程概论", until="工程概论详情"))
        batch(None, home)
        if agent:
            batch(None, tap("同名测试", until="课程列表"))
            previous = v
            batch(None, tap("交换次序", when="课程列表"))
            assert (
                call(
                    None,
                    "run",
                    view=previous,
                    steps=[dict(op="tap", ref=choices[0]["ref"])],
                )["code"]
                == "STALE_VIEW"
            )
            batch(None, tap("查看", within="高等数学", until="高等数学详情"), home)
            close = call(None, "run", view=v, steps=[dict(op="disconnect")])
        else:
            close = call(None, "action", session=session, operation="disconnect")
        assert close["closed"] and not close["cleanup_pending"]
        print("agent" if agent else "classic", size(api.definitions), costs, flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--emulator", required=True)
    args = p.parse_args()
    for use_agent in [True, False]:
        compare(args.emulator, use_agent)
