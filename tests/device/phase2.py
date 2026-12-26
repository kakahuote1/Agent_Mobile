"""Run on the isolated Bench activity. Includes real HTML and canvas renderers."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from phase1 import client, options, PKG


def accept(serial):
    with client(*options(serial), "--dom-app", PKG, profile="agent") as api:
        page = api("run", app="笔记")
        assert page.get("status") == "done" and page.get("view"), {
            k: page.get(k) for k in ("status", "code", "reason", "next")
        }

        def send(op, **kw):
            nonlocal page
            page = api("run", view=page["view"], steps=[dict(op=op, **kw)])
            assert page.get("status") == "done", str(page)[:380]
            return page

        def inspect(mode, **kw):
            nonlocal page
            page = api("inspect", view=page["view"], mode=mode, **kw)
            assert page.get("status") == "done", str(page)[:380]
            return page

        def home():
            send("tap", text="返回主页", until="测试笔记")

        send("tap", text="测试列表", until="选项 1")
        args = dict(
            when="测试滚动",
            query="选项",
            role="Button",
            first="选项 1",
            end="选项 19",
            expected=19,
            identity="text",
        )
        partial = send("collect", max_pages=1, **args)
        assert not partial["complete"] and partial["reason"] == "max_pages"
        full = send("collect", max_pages=6, **args)
        labels = [x["text"] for x in full["items"]]
        print("collection", len(labels), full["pages"], full["gaps"], flush=True)
        assert full["complete"] and labels == [
            "选项 " + str(n) for n in range(1, 20)
        ], labels
        home()
        r = send("tap", text="文章测试", until="长文")
        ref = next(x["ref"] for x in r["page"]["nodes"] if x.get("desc") == "长文")
        doc = inspect("article", ref=ref)
        print("article", doc["total"], flush=True)
        assert doc["text"] == "文章测量🙂\n" * 1200 and doc["complete"]
        home()
        send("tap", text="网页测试", until="网页就绪", timeout_ms=7800, stable_ms=180)
        dom = inspect("dom")
        print("DOM", dom["nodes"], flush=True)
        assert [n["text"] for n in dom["nodes"]] == ["Lesson One", "Open lesson"]
        result = inspect("locate", query="Open lesson")
        print("WebView source", result.get("source"), flush=True)
        assert result.get("source") == "tree"
        send("tap", text="Open lesson", until="Opened", timeout_ms=4500)
        home()
        send("tap", text="绘制测试", until="自绘页面", stable_ms=170)
        found = inspect("locate", query="CANVAS", language="en-US")
        assert found["source"] == "ocr" and found["ocr"]["matched"] == 1, found
        print("Canvas OCR", found["ocr"]["lines"], flush=True)
        home()
        assert send("disconnect")["closed"]
        print("phase2 OK")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--emulator", required=True)
    accept(p.parse_args().emulator)
