"""References always address the current unfiltered tree, even in paged and diff views."""

from .common import Halt


def exact(n, text):
    return (n.get("text") == text and not n.get("cut_text")) or (
        n.get("desc") == text and not n.get("cut_desc")
    )


def contains(n, text):
    return text in n.get("text", "") or text in n.get("desc", "")


def unique(nodes):
    items = list(nodes)
    if not items:
        raise Halt("Target not found. Inspect the current page.")
    if len(items) > 1:
        raise Halt("Ambiguous target. Use within or a fresh ref.")
    return items[0]


def row_nodes(page, anchor):
    # Restrict duplicate labels to the nearest card, never the entire screen.
    path = anchor.get("path")
    if not path or path.count(".") < 2:
        raise Halt("No card boundary. Choose an explicit ref instead.")
    prefix = path.rsplit(".", 1)[0] + "."
    return [n for n in page["nodes"] if n.get("path", "").startswith(prefix)]


def resolve(step, page, previous):
    nodes = page["nodes"]
    if page.get("truncated") and not step.ref:
        raise Halt("Partial hierarchy. Use a visible ref, not a global label.")
    anchor = None
    if step.within:
        anchor = unique(n for n in nodes if exact(n, step.within))
        nodes = row_nodes(page, anchor)
    if step.ref:
        if step.ref > len(previous["nodes"]):
            raise Halt("Ref out of range.")
        old = previous["nodes"][step.ref - 1]["key"]
        node = unique(n for n in nodes if n["key"] == old)
    elif step.resource:
        node = unique(n for n in nodes if n.get("id") == step.resource)
    else:
        node = unique(n for n in nodes if exact(n, step.text))
    return node, anchor


def alternatives(page, step):
    return [
        label
        for label in step.until_any or ()
        if any(exact(n, label) for n in page["nodes"])
    ]


def ready(page, step):
    if step.until_any and not alternatives(page, step):
        return False
    if step.until and not any(contains(n, step.until) for n in page["nodes"]):
        return False
    if step.gone and (
        page.get("truncated")
        or not page["nodes"]
        or any(contains(n, step.gone) for n in page["nodes"])
    ):
        return False
    return True


def matches(n, query, interactive):
    if interactive and not any(n.get(k) for k in ("click", "edit", "scroll", "long")):
        return False
    return not query or any(
        query.casefold() in n.get(k, "").casefold()
        for k in ("text", "desc", "role", "id")
    )


def row(i, n, detail):
    r = {"ref": i, "role": n["role"]}
    if detail == "full":
        r["bounds"] = n["bounds"]
    for k in (
        "text",
        "desc",
        "id",
        "edit",
        "focus",
        "click",
        "selected",
        "scroll",
        "long",
    ):
        if n.get(k):
            r[k] = n[k]
    if n.get("length", 0) > len(n.get("text", "")):
        r["text_length"] = n["length"]
    if n.get("cut_desc"):
        r["desc_truncated"] = True
    if not n.get("enabled", True):
        r["disabled"] = True
    return r


def present(
    page,
    session,
    frame,
    mode,
    *,
    start=0,
    limit=40,
    detail="brief",
    query="",
    interactive=False,
    previous=None,
):
    rows = page["nodes"]
    result = {
        "session": session,
        "frame": frame,
        "mode": mode,
        "package": page["package"],
        "size": [page["width"], page["height"]],
        "total": len(rows),
    }
    if page.get("truncated"):
        result["truncated"] = True
    if detail == "none":
        return result
    before = previous["nodes"] if previous and detail == "diff" else None
    if before is not None:
        result["removed"] = [i + 1 for i in range(len(rows), len(before))]
        result["diff"] = True
    selected = [
        (i, n)
        for i, n in enumerate(rows, 1)
        if matches(n, query, interactive)
        and (before is None or i > len(before) or before[i - 1] != n)
    ]
    result["matched"] = len(selected)
    result["nodes"] = [row(i, n, detail) for i, n in selected[start : start + limit]]
    if start + limit < len(selected):
        result["next_start"] = start + limit
    return result


def geometry(page):
    return (page["width"], page["height"], page["rotation"])


def scroll_xy(page, direction, container=None):
    left = top = 0
    w, h = page["width"], page["height"]
    if container:
        if page.get("truncated"):
            raise Halt("Cannot select a scroll container on a partial page.")
        node = unique(n for n in page["nodes"] if n.get("id") == container)
        if not node.get("scroll") or not node.get("enabled", True):
            raise Halt("Selected container is not scrollable.")
        x, y, x2, y2 = node["bounds"]
        left, top = max(0, x), max(0, y)
        w, h = min(w, x2) - left, min(h, y2) - top
        if min(w, h) < 24:
            raise Halt("Visible scroll container too small.")
    a, b = (
        ((w // 2, int(h * 0.73)), (w // 2, int(h * 0.32)))
        if direction in ("up", "down")
        else ((int(w * 0.8), h // 2), (int(w * 0.2), h // 2))
    )
    a = (a[0] + left, a[1] + top)
    b = (b[0] + left, b[1] + top)
    return [*a, *b] if direction in ("down", "right") else [*b, *a]
