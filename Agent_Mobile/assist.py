"""Compact, deterministic UI summaries. Approximate matches are suggestions only."""

from difflib import SequenceMatcher
from .catalog import CATALOG, schema_for
from .steps import Step
from .views import row, matches, exact, row_nodes
from .common import Halt

SYNONYMS = {
    "tap": ("点击按钮", "点一下", "click", "按下"),
    "fill": ("输入文字", "填写", "输入文本", "type", "write"),
    "scroll": ("向下滑动", "上翻", "往下翻", "翻页", "向上滑动", "下拉", "滚动"),
    "back": ("返回上一页", "返回上一级", "go back", "后退"),
    "read": ("复制文字内容", "读全文", "读取文字"),
    "long_press": ("长按", "按住", "hold"),
    "point": ("坐标点击",),
    "wait": ("等加载", "等待页面稳定"),
    "query": ("查找控件", "find element", "搜索按钮"),
    "screenshot": ("截屏", "截图"),
    "ocr": ("图像识别", "识别文字"),
    "disconnect": ("断开", "释放设备"),
}


def suggest(query, limit=3, schema=False):
    q = query.strip().casefold()
    result = []
    for name, spec in CATALOG.items():
        if name in {"apps", "devices", "doctor", "foreground"}:
            continue
        synonyms = SYNONYMS.get(name, ())
        rank = (
            0
            if q == name
            else 1
            if q in synonyms
            else 2
            if q and (q in spec.description.casefold() or q in name)
            else 3
            if any(q in s for s in synonyms)
            else 4
        )
        if not q or rank < 4:
            args = spec.example.copy()
            if name == "scroll" and q in ("向上滑动", "上翻"):
                args = {"direction": "up"}
            if name == "connect":
                example = {"app": "测试笔记"}
            elif spec.model is Step or name == "disconnect":
                example = {"op": name, **args}
            else:
                example = {"mode": {"observe": "refresh"}.get(name, name), **args}
            item = {
                "op": name,
                "tool": "run" if "mode" not in example else "inspect",
                "example": example,
            }
            if schema and spec.model is Step:
                item["schema"] = schema_for(name)
            result.append((rank, item))
    return [item for _, item in sorted(result, key=lambda pair: pair[0])[:limit]]


def safe_row(entry):
    data = entry.copy()
    if data.get("edit"):
        data["text_length"] = data.get("text_length", len(data.get("text", "")))
        data.pop("text", None)
    return data


def label(page):
    return next(
        (
            n["text"][:72]
            for n in page["nodes"]
            if n.get("role") == "TextView"
            and not n.get("edit")
            and n.get("text")
            and not n.get("click")
            and not n.get("cut_text")
        ),
        None,
    )


def brief(page, *, previous=None, query="", start=0, limit=20, full=False):
    title = label(page)
    meta = {"app": page["package"]}
    if title:
        meta["label"] = title
    if page.get("truncated"):
        meta["truncated"] = True
    if full:
        meta["size"] = [page["width"], page["height"]]
    nodes = page["nodes"]
    indexed = [
        (i, n)
        for i, n in enumerate(nodes, 1)
        if matches(n, query, False)
        and (
            full
            or n.get("text")
            or n.get("desc")
            or n.get("edit")
            or n.get("click")
            or n.get("long")
            or n.get("scroll")
            or query
        )
    ]
    if (
        previous
        and previous.get("window") == page.get("window")
        and title
        and label(previous) == title
        and len(nodes) == len(previous["nodes"])
        and not full
        and not query
    ):
        diff = [(i, n) for i, n in indexed if n != previous["nodes"][i - 1]]
        if len(diff) * 2 <= len(indexed):
            meta["diff"] = True
            indexed = diff
    meta["nodes"] = [
        safe_row(row(i, n, "full" if full else "brief"))
        for i, n in indexed[start : start + limit]
    ]
    if len(indexed) > start + limit:
        meta.update(next_start=start + limit, remaining=len(indexed) - start - limit)
    return meta


def candidates(page, step):
    q = step.text or step.resource or step.when
    if not q or step.ref:
        return []
    ranked = []
    for i, n in enumerate(page["nodes"], 1):
        if not n.get("enabled", True) or (step.op == "fill" and not n.get("edit")):
            continue
        values = [n.get("desc", ""), n.get("id", "")]
        if not n.get("edit"):
            values.append(n.get("text", ""))
        score = max(
            (
                1
                if q == v
                else 0.92
                if q in v
                else SequenceMatcher(None, q, v[:240]).ratio()
                for v in values
                if v
            ),
            default=0,
        )
        if score < 0.46:
            continue
        info = safe_row(row(i, n, "brief"))
        try:
            nearby = row_nodes(page, n)
        except Halt:
            nearby = []
        context = next(
            (
                x["text"][:60]
                for x in nearby
                if x != n
                and x.get("text")
                and not x.get("edit")
                and not x.get("click")
                and not exact(x, q)
            ),
            None,
        )
        if context:
            info["near"] = context
        info["match"] = "exact" if score == 1 else "similar"
        ranked.append((score, info))
    if any(score == 1 for score, _ in ranked):
        ranked = [(score, item) for score, item in ranked if score == 1]
    return [d for _, d in sorted(ranked, key=lambda x: -x[0])]
