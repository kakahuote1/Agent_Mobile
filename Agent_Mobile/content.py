"""Bounded collection, explicit article reads and cooperating debug WebViews."""

from collections import Counter
import json
from time import monotonic
from typing import Literal
from pydantic import Field
from .common import Halt
from .steps import Step, Strict, Label
from .views import exact, matches, geometry


class Collect(Strict):
    op: Literal["collect"]
    when: Label
    query: str = Field(default="", max_length=120)
    role: Label | None = None
    identity: Literal["id", "text", "desc"] | None = None
    first: Label | None = None
    end: Label | None = None
    expected: int | None = Field(default=None, ge=1, le=200)
    max_pages: int = Field(default=5, ge=1, le=7)
    limit: int = Field(default=100, ge=1, le=200)


def actions():
    return {
        "foreground 当前应用 接管前台": dict(
            op="foreground", tool="run", example={"app": "@foreground"}
        ),
        "controls 可操作控件 交互控件": dict(
            op="controls", tool="inspect", example={"mode": "controls"}
        ),
        "changes 查看变化 页面差异": dict(
            op="changes", tool="inspect", example={"mode": "changes"}
        ),
        "overview 会话总览 多设备状态": dict(
            op="overview", tool="inspect", example={"mode": "overview"}
        ),
        "until_any 等待多个结果 任一出现": dict(
            op="wait",
            tool="run",
            example={"op": "wait", "until_any": ["已完成", "失败"]},
        ),
        "handoff 切换应用 跨应用 交接": dict(
            op="handoff", tool="run", example={"op": "handoff", "to": "笔记"}
        ),
        "push_file 上传文件 推送文件": dict(
            op="push_file", tool="run", example={"op": "push_file", "name": "file.txt"}
        ),
        "pull_file 下载文件 取回文件": dict(
            op="pull_file",
            tool="run",
            example={"op": "pull_file", "name": "file.txt", "as_name": "copy.txt"},
        ),
        "copy 复制 剪贴板": dict(
            op="copy", tool="run", example={"op": "copy", "ref": 1}
        ),
        "paste 粘贴 剪贴板": dict(
            op="paste", tool="run", example={"op": "paste", "text": "正文"}
        ),
        "start_emulator 启动模拟器 开机": dict(
            op="start_emulator",
            tool="run",
            example={"device": "test", "steps": [{"op": "start_emulator"}]},
        ),
        "stop_emulator 关闭模拟器 关机": dict(
            op="stop_emulator",
            tool="run",
            example={"device": "test", "steps": [{"op": "stop_emulator"}]},
        ),
        "collect 采集列表 长列表 翻页提取": dict(
            op="collect",
            tool="run",
            example={"op": "collect", "when": "资料", "query": "讲", "max_pages": 4},
        ),
        "dom 网页 webview": dict(op="dom", tool="inspect", example={"mode": "dom"}),
        "article 全文 长文": dict(
            op="article", tool="inspect", example={"mode": "article", "ref": 3}
        ),
        "locate 定位 查找文字": dict(
            op="locate", tool="inspect", example={"mode": "locate", "query": "资料"}
        ),
    }


class Accumulator:
    def __init__(self, plan):
        self.plan = plan
        self.items = []
        self.keys = {}
        self.previous = set()
        self.page = 0
        self.reasons = set()

    def add(self, raw):
        p = self.plan
        self.page += 1
        if raw.get("truncated"):
            self.reasons.add("partial_tree")
        selected = [
            n
            for n in raw["nodes"]
            if not n.get("edit")
            and (n.get("text") or n.get("desc"))
            and (not p.role or n.get("role") == p.role)
            and matches(n, p.query, False)
        ]
        if self.page == 1 and (
            not p.first or not selected or not exact(selected[0], p.first)
        ):
            self.reasons.add("start_unconfirmed")
        counts = Counter(n.get(p.identity) for n in selected)
        current = set()
        for i, n in enumerate(selected):
            key = n.get(p.identity)
            item = {k: n[k] for k in ("role", "text", "desc", "id") if n.get(k)}
            if n.get("cut_text") or n.get("cut_desc"):
                self.reasons.add("shortened_text")
            reliable = key and counts[key] == 1
            if not reliable:
                self.reasons.add("ambiguous_identity")
            else:
                current.add(key)
                if key in self.keys:
                    if self.keys[key] == item and key in self.previous:
                        continue
                    self.reasons.add("identity_reused")
                self.keys[key] = item
            if len(self.items) >= p.limit:
                self.reasons.add("item_limit")
                break
            self.items.append({**item, "page": self.page, "position": i + 1})
        if self.page > 1 and not current.intersection(self.previous):
            self.reasons.add("no_overlap")
        self.previous = current
        return bool(p.end and selected and exact(selected[-1], p.end))

    def result(self, reason):
        gaps = set(self.reasons)
        if self.plan.expected != len(self.items):
            gaps.add("count_unconfirmed")
        if reason != "end_marker":
            gaps.add("end_unconfirmed")
        return {
            "complete": not gaps,
            "reason": reason,
            "gaps": sorted(gaps),
            "pages": self.page,
            "items": self.items,
        }


def collect(agent, p):
    e = agent.e
    old = e.raw
    deadline = monotonic() + 32
    data = Accumulator(p)
    view = e.frame
    first = e._read()
    if first != old:
        e.frame = None
        return {
            "status": "stopped",
            "code": "STALE_VIEW",
            "input": "not_sent",
            "next": "refresh",
        }
    reason = "max_pages"
    confirmed = 0
    for page in range(1, p.max_pages + 1):
        if (
            geometry(old) != geometry(e.raw)
            or old.get("window") != e.raw.get("window")
            or sum(exact(n, p.when) for n in e.raw["nodes"]) != 1
        ):
            reason = "context_changed"
            break
        if data.add(e.raw):
            reason = "end_marker"
            break
        if len(data.items) >= p.limit:
            reason = "item_limit"
            break
        if e.raw.get("truncated"):
            reason = "partial_tree"
            break
        if page == p.max_pages:
            break
        if monotonic() >= deadline:
            reason = "time_limit"
            break
        previous = e.raw
        step = Step(op="scroll", when=p.when)
        r = e.run(e.sid, e.frame, [step], detail="none", assist=True)
        confirmed += r["metrics"]["inputs_confirmed"]
        if not r["ok"]:
            error = agent._report(r, [step], previous)
            return {**data.result("scroll_stopped"), **error, "confirmed": confirmed}
        if previous["nodes"] == e.raw["nodes"]:
            reason = "unchanged"
            break
    if view == e.frame:
        e._publish(first, detail="none")
    return {
        "status": "done",
        "completed": 1,
        "confirmed": confirmed,
        "view": e.frame,
        **data.result(reason),
    }


def article(agent, ref):
    e = agent.e
    if type(ref) is not int or not 1 <= ref <= len(e.raw["nodes"]):
        raise Halt("Provide the current ref to read.")
    text = ""
    total = None
    for _ in range(4):
        before = e.raw
        step = Step(op="read", ref=ref, offset=len(text), limit=4096)
        r = e.run(e.sid, e.frame, [step], detail="none", assist=True)
        if not r["ok"]:
            return agent._report(r, [step], before)
        read = r["completed"][0]["read"]
        if total is not None and total != read["total"]:
            raise Halt("Content changed during reading.")
        total = read["total"]
        text += read["text"]
        if len(text) >= total or not read["text"]:
            break
    return {
        "status": "done",
        "view": e.frame,
        "text": text,
        "total": total,
        "complete": len(text) == total,
    }


def dom_rows(payload, query, limit):
    try:
        records = json.loads(payload)
    except (ValueError, RecursionError):
        raise Halt("Invalid app export.") from None
    if not isinstance(records, list) or len(records) > 128:
        raise Halt("Invalid app export.")
    rows = []
    for item in records:
        if not isinstance(item, dict):
            continue
        tag = item.get("tag")
        value = item.get("text")
        if tag not in (
            "H1",
            "H2",
            "H3",
            "P",
            "BUTTON",
            "LI",
            "A",
            "LABEL",
            "SPAN",
            "TD",
            "TH",
            "OPTION",
        ):
            continue
        if isinstance(value, str) and query.casefold() in value.casefold():
            rows.append({"tag": tag, "text": value[:240]})
    return rows[:limit]


def dom(agent, query, limit, *, observed=False):
    e = agent.e
    if e.link.package not in agent.dom_apps:
        return {"status": "stopped", "code": "DOM_NOT_ENABLED", "next": "query"}
    if not observed:
        e.observe(e.sid, detail="none")
    cmd = {
        k: e.raw[k]
        for k in ("stamp", "width", "height", "rotation", "window")
        if k in e.raw
    }
    doc = e.link.request({**cmd, "op": "dom"}).get("document", "")
    if not doc:
        return {
            "status": "stopped",
            "view": e.frame,
            "code": "NO_APP_EXPORT",
            "next": "ocr",
        }
    return {
        "status": "done",
        "view": e.frame,
        "source": "app_export",
        "nodes": dom_rows(doc, query, limit),
    }
