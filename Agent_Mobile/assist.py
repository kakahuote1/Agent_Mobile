"""Compact, deterministic UI summaries. Approximate matches are suggestions only."""

from difflib import SequenceMatcher
from .catalog import CATALOG, schema_for
from .steps import Step
from .views import row, exact, row_nodes, geometry
from .common import Halt

SYNONYMS = {
    "tap": ("点击按钮", "点一下", "click", "按下"),
    "clear": ("清空输入框", "清空文本", "清除文字", "clear field"),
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
            result.append((rank, item))
    best = [item for _, item in sorted(result, key=lambda pair: pair[0])[:limit]]
    if schema:
        for item in best:
            if CATALOG[item["op"]].model is Step:
                item["schema"] = schema_for(item["op"])
    return best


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


def visible(n):
    return (
        n.get("text")
        or n.get("desc")
        or n.get("edit")
        or n.get("click")
        or n.get("long")
        or n.get("scroll")
    )


def _filter(nodes, query, controls, full):
    q = query.casefold()
    for i, n in enumerate(nodes, 1):
        if controls and not (
            n.get("click") or n.get("edit") or n.get("long") or n.get("scroll")
        ):
            continue
        if q:
            if not (
                q in n.get("text", "").casefold()
                or q in n.get("desc", "").casefold()
                or q in n.get("role", "").casefold()
                or q in n.get("id", "").casefold()
            ):
                continue
        elif not full and not visible(n):
            continue
        yield i, n


def brief(
    page,
    *,
    previous=None,
    query="",
    start=0,
    limit=20,
    full=False,
    controls=False,
    changes=False,
):
    title = label(page)
    meta = {"app": page["package"]}
    if title:
        meta["label"] = title
    if page.get("truncated"):
        meta["truncated"] = True
    if full:
        meta["size"] = [page["width"], page["height"]]
    nodes = page["nodes"]
    indexed = list(_filter(nodes, query, controls, full))
    if (
        previous
        and not (full or query or controls or start)
        and previous.get("window") == page.get("window")
        and geometry(previous) == geometry(page)
        and not (page.get("truncated") or previous.get("truncated"))
        and (
            (changes and label(previous) == title)
            or (
                title
                and label(previous) == title
                and len(nodes) == len(previous["nodes"])
            )
        )
    ):
        before = previous["nodes"]
        diff = [(i, n) for i, n in indexed if i > len(before) or n != before[i - 1]]
        removed = [
            i
            for i, n in enumerate(before, 1)
            if visible(n) and (i > len(nodes) or not visible(nodes[i - 1]))
        ]
        # A partial diff cannot be paged as a regular snapshot. Return a page
        # of the complete current view instead, preserving absolute refs.
        if len(diff) <= limit and (
            changes or (len(diff) + len(removed)) * 2 <= len(indexed)
        ):
            meta["diff"] = True
            if removed:
                meta["removed"] = removed
            indexed = diff
    meta["nodes"] = [
        safe_row(row(i, n, "full" if full else "brief"))
        for i, n in indexed[start : start + limit]
    ]
    if len(indexed) > start + limit:
        meta.update(next_start=start + limit, remaining=len(indexed) - start - limit)
    return meta


def candidates(page, step, limit=3):
    """Keep exact matches first and materialize context only for emitted rows."""
    q = step.text or step.resource or step.when
    if not q or step.ref:
        return [], 0
    eligible = []
    ranked = []
    for i, n in enumerate(page["nodes"], 1):
        edit = n.get("edit")
        if not n.get("enabled", True) or (step.op in {"fill", "clear"} and not edit):
            continue
        values = (n.get("desc", ""), n.get("id", ""), "" if edit else n.get("text", ""))
        if q in values:
            ranked.append((1, i, n))
        elif not ranked:
            eligible.append((i, n, values))
    if not ranked:
        # A long list often repeats IDs and labels. Cache per lookup only.
        scores = {}
        for i, n, values in eligible:
            score = 0
            for v in values:
                if not v:
                    continue
                if v not in scores:
                    scores[v] = (
                        0.92 if q in v else SequenceMatcher(None, q, v[:240]).ratio()
                    )
                score = max(score, scores[v])
            if score >= 0.46:
                ranked.append((score, i, n))
        ranked.sort(key=lambda item: -item[0])
    result = []
    for score, i, n in ranked[:limit]:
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
        result.append(info)
    return result, len(ranked) - len(result)


def valid_picks(pick):
    return pick is None or (
        isinstance(pick, list)
        and 1 <= len(pick) <= 8
        and all(isinstance(s, str) and s.strip() and len(s) <= 96 for s in pick)
        and len({s.casefold() for s in pick}) == len(pick)
    )


def picks(page, labels, controls=False):
    """Share one immutable observation, retain absolute refs, cap reply size."""
    terms = [s.casefold() for s in labels]
    rows = [{"query": s, "total": 0, "nodes": []} for s in labels]
    for index, n in enumerate(page["nodes"], 1):
        if controls and not any(n.get(k) for k in ("click", "edit", "long", "scroll")):
            continue
        values = [
            n[k].casefold()
            for k in ("role", "id", "text", "desc")
            if n.get(k) and not (n.get("edit") and k in ("text", "desc"))
        ]
        for term, group in zip(terms, rows):
            if any(term in value for value in values):
                group["total"] += 1
                if len(group["nodes"]) < 3:
                    item = safe_row(row(index, n, "full"))
                    if n.get("edit"):
                        item.pop("desc", None)
                    group["nodes"].append(item)
    return rows
