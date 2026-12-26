"""Reproducible offline benchmark over real stdio. Run from the checkout with Python."""

import json
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from check_stdio import client  # noqa: E402

LABELS = ["打开草稿", "新建笔记", "笔记列表"]


def cycle(call, mode):
    # Setup and tool negotiation are not part of the measured transaction.
    view = call("run", app="demo.notes")["view"]
    open_step = dict(
        op="tap", text="新建笔记", when="笔记列表", until="编辑笔记", settle_ms=0
    )
    fill = dict(
        op="fill", when="编辑笔记", value="行程", until="已输入2字", settle_ms=0
    )
    save = dict(
        op="tap", text="保存草稿", when="已输入2字", until="打开草稿", settle_ms=0
    )
    replies = []

    def ask(tool, **kwargs):
        result = call(tool, **kwargs)
        assert result["status"] == "done", result
        replies.append(result)
        return result

    began = time.perf_counter_ns()
    if mode == "batch":
        result = ask(
            "run",
            view=view,
            steps=[open_step, dict(fill, focused=True), save],
            pick=LABELS,
            trace=True,
        )
        assert result["confirmed"] == 3 and result["timing"]["service_ms"] >= 0
        assert [g["total"] for g in result["matches"]] == [1, 1, 1]
        nodes = [g["nodes"][0] for g in result["matches"]]
    else:
        if mode == "known":
            result = ask(
                "run",
                view=view,
                steps=[open_step, dict(fill, resource="demo.notes:id/body"), save],
            )
            assert result["confirmed"] == 3
        else:
            edit = ask("run", view=view, steps=[open_step])
            refs = [
                n["ref"]
                for n in edit["page"]["nodes"]
                if n.get("edit") and n.get("focus")
            ]
            assert len(refs) == 1 and edit["confirmed"] == 1
            result = ask(
                "run", view=edit["view"], steps=[dict(fill, ref=refs[0]), save]
            )
            assert result["confirmed"] == 2
        if mode == "individual":
            nodes = [
                ask("inspect", view=result["view"], query=q, full=True)["page"][
                    "nodes"
                ][0]
                for q in LABELS
            ]
        else:
            nodes = ask("inspect", view=result["view"], full=True)["page"]["nodes"]
    ms = (time.perf_counter_ns() - began) / 1e6
    assert (
        call("run", view=result["view"], steps=[{"op": "disconnect"}])["status"]
        == "done"
    )
    fields = sorted((n["text"], n["ref"], tuple(n["bounds"])) for n in nodes)
    assert [f[0] for f in fields] == sorted(LABELS)
    size = sum(
        len(json.dumps(r, ensure_ascii=False, separators=(",", ":")).encode())
        for r in replies
    )
    return fields, len(replies), ms, size


def main():
    with client("--demo", profile="agent") as call:
        version = call("find", kind="doctor")["version"]
        print("version", version)
        modes = ["individual", "full", "known"]
        if any("pick" in t["inputSchema"]["properties"] for t in call.definitions):
            modes.append("batch")
        baseline = cycle(call, "full")[0]
        samples = {name: [] for name in modes}
        for i in range(16):
            for mode in modes:
                fields, calls, ms, size = cycle(call, mode)
                assert fields == baseline
                samples[mode].append((calls, ms, size))
            modes = modes[1:] + modes[:1]
        for name, rows in samples.items():
            calls, ms, size = zip(*rows)
            print(
                name,
                "calls",
                max(calls),
                "median_ms",
                round(statistics.median(ms), 3),
                "reply_bytes",
                int(statistics.median(size)),
            )


if __name__ == "__main__":
    main()
