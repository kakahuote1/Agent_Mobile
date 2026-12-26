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


def label_matches(nodes, text, *, tap=False):
    """One clickable icon and its own passive caption are one hit area."""
    hits = [n for n in nodes if exact(n, text)]
    if len(hits) < 2:
        return [] if tap and hits and hits[0].get("edit") else hits
    if tap:
        # A focused search field can echo the exact result name. Never suppress
        # other editors or a label explicitly describing the field itself.
        echoes = [
            n
            for n in hits
            if n.get("edit")
            and n.get("focus")
            and n.get("text") == text
            and n.get("desc") != text
        ]
        others = [n for n in hits if not n.get("edit")]
        if (
            len(echoes) == len(others) == 1
            and echoes[0].get("bounds")
            and others[0].get("bounds")
            and echoes[0]["bounds"][3] <= others[0]["bounds"][1]
            and others[0].get("text") == text
            and others[0].get("role") in ("View", "TextView")
            and not any(
                others[0].get(k) for k in ("click", "long", "scroll", "cut_text")
            )
        ):
            return others
    if len(hits) != 2:
        return hits
    parent, child = sorted(hits, key=lambda n: len(n.get("path", "")))
    path, leaf = parent.get("path"), child.get("path", "")
    if not (
        path
        and leaf.startswith(path + ".")
        and parent.get("click")
        and not parent.get("cut_text")
        and not parent.get("cut_desc")
        and parent.get("enabled", True)
        and not parent.get("edit")
        and not parent.get("scroll")
    ):
        return hits
    for n in nodes:
        p = n.get("path", "")
        if p.startswith(path + ".") and (p == leaf or leaf.startswith(p + ".")):
            if not n.get("enabled", True) or any(
                n.get(k)
                for k in ("click", "long", "edit", "scroll", "cut_text", "cut_desc")
            ):
                return hits
    if not parent.get("bounds") or not child.get("bounds"):
        return hits
    x, y, r, b = parent["bounds"]
    left, top, right, bottom = child["bounds"]
    return [parent] if x <= left < right <= r and y <= top < bottom <= b else hits


def row_nodes(page, anchor):
    # Restrict duplicate labels to the nearest card, never the entire screen.
    path = anchor.get("path")
    if not path or path.count(".") < 2:
        raise Halt("No card boundary. Choose an explicit ref instead.")
    prefix = path.rsplit(".", 1)[0] + "."
    return [n for n in page["nodes"] if n.get("path", "").startswith(prefix)]


def resolve(step, page, previous, *, after_fill=False):
    nodes = page["nodes"]
    if page.get("truncated") and not step.ref:
        raise Halt("Partial hierarchy. Use a visible ref, not a global label.")
    anchor = None
    if step.within:
        anchor = unique(n for n in nodes if exact(n, step.within))
        nodes = row_nodes(page, anchor)
    if step.focused:
        node = unique(n for n in nodes if n.get("edit") and n.get("focus"))
    elif step.ref:
        if step.ref > len(previous["nodes"]):
            raise Halt("Ref out of range.")
        old = previous["nodes"][step.ref - 1]["key"]
        node = unique(n for n in nodes if n["key"] == old)
    elif step.resource:
        node = unique(n for n in nodes if n.get("id") == step.resource)
    else:
        node = unique(
            label_matches(nodes, step.text, tap=after_fill and step.when == step.text)
            if step.op == "tap"
            else (n for n in nodes if exact(n, step.text))
        )
    return node, anchor


def alternatives(page, step):
    return [
        label
        for label in step.until_any or ()
        if any(exact(n, label) for n in page["nodes"])
    ]


def ready(page, step):
    if step.until_result and (
        page.get("truncated")
        or not any(
            not n.get("edit") and exact(n, step.until_result) for n in page["nodes"]
        )
    ):
        return False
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


def scroll_xy(page, direction, container=None, *, target=None):
    left = top = 0
    w, h = page["width"], page["height"]
    if container or target is not None:
        if page.get("truncated"):
            raise Halt("Cannot select a scroll container on a partial page.")
        node = (
            target
            if target is not None
            else unique(n for n in page["nodes"] if n.get("id") == container)
        )
        if not node.get("scroll") or not node.get("enabled", True):
            raise Halt("Selected container is not scrollable.")
        x, y, x2, y2 = node["bounds"]
        left, top = max(0, x), max(0, y)
        w, h = min(w, x2) - left, min(h, y2) - top
        if min(w, h) < 24:
            raise Halt("Visible scroll container too small.")
    # Reduce fling distance inside a nested panel.
    start, end = (0.66, 0.38) if target is not None or container else (0.73, 0.32)
    a, b = (
        ((w // 2, int(h * start)), (w // 2, int(h * end)))
        if direction in ("up", "down")
        else ((int(w * 0.8), h // 2), (int(w * 0.2), h // 2))
    )
    a = (a[0] + left, a[1] + top)
    b = (b[0] + left, b[1] + top)
    return [*a, *b] if direction in ("down", "right") else [*b, *a]
