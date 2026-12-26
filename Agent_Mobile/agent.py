"""One MCP connection, one isolated Android engine and a bounded receipt history."""

from __future__ import annotations

import json
import re
import time
import hashlib
import threading
from typing import get_args
from collections import OrderedDict
from pydantic import ValidationError

from .assist import brief, candidates, safe_row, suggest, picks, valid_picks
from .common import Halt, Lost, CaptureChanged
from .catalog import CATALOG
from .content import Collect, collect, dom, article
from .exchange import Access, EXTENSIONS, dispatch
from .device import APP, Adb
from .server import Operations, doctor
from .steps import Step, validate_plan, INPUT


def stop(code, next_action="inspect", **extra):
    return {
        "status": "stopped",
        "code": code,
        "input": "not_sent",
        "next": next_action,
        **extra,
    }


def valid_look(spec, steps, preview, view):
    """Validate the optional read before dispatching any part of the plan."""
    if spec is None:
        return True
    if not view or preview or not steps or not isinstance(spec, dict):
        return False
    if not isinstance(steps, list) or not all(
        isinstance(s, dict)
        and s.get("op") in get_args(Step.model_fields["op"].annotation)
        for s in steps
    ):
        return False
    opts = spec.copy()
    mode = opts.pop("mode", None)
    if mode == "marker":
        q = opts.get("query")
        return (
            len(opts) == 1 and isinstance(q, str) and bool(q.strip()) and len(q) <= 180
        )
    if mode == "visual":
        edge = opts.pop("max_edge", 960)
        if type(edge) is not int or not 0 <= edge <= 4096:
            return False
        mode = "ocr"
    if mode not in ("ocr", "screenshot"):
        return False
    try:
        args = CATALOG[mode].model.model_validate(opts)
    except ValidationError:
        return False
    if args.region:
        x, y, r, b = args.region
        return 0 <= x < r and 0 <= y < b
    return True


def invalid(number, exc, raw):
    fields = []
    if isinstance(exc, ValidationError):
        for err in exc.errors(include_input=False, include_context=False)[:3]:
            fields.append(
                {
                    "field": ".".join(map(str, err["loc"])) or "step",
                    "issue": err["msg"][:150]
                    if err["type"] == "value_error"
                    else err["type"],
                }
            )
    op = raw.get("op") if isinstance(raw, dict) else ""
    hint = suggest(op, 1) if isinstance(op, str) and op else []
    return stop(
        "INVALID_PLAN",
        "correct_steps",
        stopped_at=number,
        completed=0,
        errors=fields,
        example=hint[0]["example"] if hint else {"op": "tap", "text": "下一步"},
    )


class Agent:
    def __init__(self, backend, aliases=None, dom_apps=(), access=None):
        self.access = access or Access()
        self._clipboard = self._expiry = None
        self.dom_apps = frozenset(dom_apps)
        self.api = Operations(backend)
        self.e = self.api.engine
        self.backend = backend
        self.aliases = dict(aliases or {})
        if backend.mode == "demo":
            self.aliases.setdefault("笔记", "demo.notes")
        self.receipts = OrderedDict()
        self.last = None

    @property
    def clip(self):
        return self._clipboard

    @clip.setter
    def clip(self, item):
        if self._expiry:
            self._expiry.cancel()
            self._expiry = None
        self._clipboard = item
        if item:
            expires = min(item[0], self.backend.expires)
            self._expiry = threading.Timer(
                max(0, expires - time.monotonic()), self._clear_clip, args=(item[0],)
            )
            self._expiry.daemon = True
            self._expiry.start()

    def _clear_clip(self, expiry):
        with self.e.lock:
            if self.clip and self.clip[0] == expiry:
                self.clip = None

    def close(self):
        self.clip = None
        self.e.shutdown()
        self.receipts.clear()
        self.last = None

    def _valid(self, view):
        return bool(
            self.e.link
            and view
            and view == self.e.frame
            and time.monotonic() - self.e.captured <= 90
            and time.monotonic() < self.backend.expires
        )

    def _status(self):
        return {
            "status": "done",
            "connected": bool(self.e.link),
            "view": self.e.frame if self._valid(self.e.frame) else None,
            "last": self.last,
            "cleanup_pending": self.e.cleanup,
        }

    def _snapshot(self, previous=None, **kwargs):
        page = brief(self.e.raw, previous=previous, **kwargs)
        if self.e.raw.get("webview"):
            page["webview"] = True
        if previous is None:
            pkg = self.e.link.package
            caps = page["capabilities"] = ["tree", "article", "collect", "screenshot"]
            if pkg in self.dom_apps:
                caps.append("dom")
            if pkg in self.access.clip_apps:
                caps.extend(["copy", "paste"])
            if pkg in self.access.file_apps:
                caps.extend(["push_file", "pull_file"])
            routes = sorted(dest for src, dest in self.access.routes if src == pkg)
            if routes:
                caps.append("handoff")
                page["destinations"] = routes
        return {"status": "done", "view": self.e.frame, "page": page}

    def _error(self, exc):
        if isinstance(exc, CaptureChanged):
            if self._valid(self.e.frame):
                return {**self._snapshot(), **stop("CAPTURE_CHANGED", "query")}
            return stop("CAPTURE_CHANGED", "refresh", retry={"mode": "refresh"})
        if isinstance(exc, Lost):
            self.clip = None
            self.e.shutdown()
            return {
                **stop("LOST", "check_device", reason=str(exc)),
                "status": "needs_user",
            }
        if isinstance(exc, ValidationError):
            return stop("BAD_ARGUMENTS", "find")
        return stop(
            "STOPPED", reason=str(exc) if isinstance(exc, Halt) else "Local I/O failed"
        )

    def find(self, query="", kind="action", limit=3, schema=False):
        with self.e.lock:
            try:
                if not 1 <= limit <= 20 or len(query) > 160:
                    return stop("BAD_ARGUMENTS", "find")
                if kind == "action":
                    from .content import actions

                    extra = [
                        v
                        for k, v in actions().items()
                        if query.strip() and query.strip().casefold() in k
                    ]
                    if schema:
                        for item in extra:
                            model = EXTENSIONS.get(
                                item["op"], Collect if item["op"] == "collect" else None
                            )
                            if model:
                                item["schema"] = model.model_json_schema()
                    return {"items": (extra + suggest(query, limit, schema))[:limit]}
                if kind == "doctor":
                    return doctor(self.backend)
                if kind == "device":
                    return self.e.devices()
                if kind == "app":
                    items = [
                        {"alias": n, "package": p}
                        for n, p in self.aliases.items()
                        if query.casefold() in (n + " " + p).casefold()
                    ]
                    if re.fullmatch("[A-Za-z0-9._]{2,100}", query):
                        ids = self.backend.devices()
                        if len(ids) == 1:
                            listed = {i["package"] for i in items}
                            items.extend(
                                {"package": x}
                                for x in self.backend.apps(
                                    next(iter(ids)), query, limit
                                )
                                if x not in listed
                            )
                    return {"items": items[:limit], "total": len(items)}
                return stop("BAD_ARGUMENTS", "find")
            except (Lost, Halt, OSError, ValidationError) as exc:
                return self._error(exc)

    def _visual(
        self,
        region=None,
        max_edge=960,
        language="zh-Hans-CN",
        query="",
        limit=20,
        *,
        data=None,
        mode="visual",
    ):
        """One capture, one view for both the preview and native-pixel OCR."""
        from . import vision, pixels
        from .catalog import Ocr, Screenshot

        opts = Ocr(region=region, query=query, language=language, limit=min(80, limit))
        Screenshot(region=region, max_edge=max_edge)
        if mode != "screenshot":
            vision.prepare()
        if data is None:
            info, data = self.e.observe(
                self.e.sid,
                screenshot=True,
                capture_region=region,
                recover_capture=True,
                detail="none",
            )
            size = info["size"]
        else:
            from . import metrics as timing
            from .views import geometry

            self.e._require(self.e.sid)
            size = geometry(self.e.raw)[:2]
            timing.add("look_frame_reused", 1)
        if not isinstance(data, pixels.Frame):
            data = pixels.Frame(
                tuple(size),
                pixels.bounds(size, region),
                pixels.crop(data, size, region),
            )
        if mode == "ocr":
            try:
                found = vision.read_labels(data, size, self.e.raw, **opts.model_dump())
            except vision.OcrFailure as exc:
                return {
                    **stop("OCR_FAILED", "screenshot", reason=str(exc)),
                    "view": self.e.frame,
                }
            return {
                "view": self.e.frame,
                "status": "done",
                "source": "ocr",
                "ocr": found,
                "next": "review" if found["matched"] else "screenshot",
            }
        preview, meta = vision.window(data, size, region, max_edge)
        self.e.visual = True
        self.e.image_meta = meta
        if mode == "screenshot":
            return {"view": self.e.frame, "status": "done", "image": meta}, preview
        result = {
            "view": self.e.frame,
            "status": "done",
            "image": meta,
            "source": "visual",
            "next": "review",
        }
        try:
            result["ocr"] = vision.read_labels(
                data, size, self.e.raw, **opts.model_dump()
            )
        except vision.OcrFailure as exc:
            result["ocr_error"] = str(exc)
        return result, preview

    def _marker(self, query, ref):
        from .views import exact, unique, geometry
        from .markers import analyze, preview, region, locate
        from . import vision

        if bool(query) == (ref is not None) or self.e.raw.get("truncated"):
            return stop("NEED_UNIQUE_LABEL", "query")
        old = self.e.raw
        if ref is not None:
            if type(ref) is not int or not 1 <= ref <= len(old["nodes"]):
                return stop("INVALID_REF", "query")
            anchor = old["nodes"][ref - 1]
        else:
            anchor = unique(
                n for n in old["nodes"] if exact(n, query) and not n.get("edit")
            )
        text = query or anchor.get("text") or anchor.get("desc")
        if (
            anchor.get("edit")
            or not text
            or not text.strip()
            or not exact(anchor, text)
        ):
            return stop("NEED_UNIQUE_LABEL", "query")
        label = anchor["bounds"]
        size = geometry(old)[:2]
        rect = region(size, label)
        if not rect:
            return stop("BAD_LABEL_BOUNDS", "screenshot")
        crosscheck = bool(old.get("webview") or self.e.panned)
        if crosscheck:
            vision.prepare()

        def capture(box):
            _, png = self.e.observe(
                self.e.sid,
                screenshot=True,
                capture_region=box,
                recover_capture=True,
                detail="none",
            )
            self.e.visual = False
            page = self.e.raw
            if (
                geometry(old) != geometry(page)
                or old.get("window") != page.get("window")
                or page.get("truncated")
                or (ref is not None and old["nodes"] != page["nodes"])
            ):
                return None
            anchors = [n for n in page["nodes"] if exact(n, text) and not n.get("edit")]
            if ref is None and len(anchors) != 1:
                return None
            return png

        png = capture(rect)
        if png is None:
            return {**stop("STALE_LABEL", "query"), "view": self.e.frame}
        label_source = "tree"
        if crosscheck:
            try:
                if locate(png, size, label, text, local=True):
                    label_source = "local_ocr"
                else:
                    # One read-only recovery, reusing the same full frame for
                    # both the exact label search and the circle matcher.
                    png = capture(None)
                    if png is None:
                        return {**stop("STALE_LABEL", "query"), "view": self.e.frame}
                    label = locate(png, size, label, text, local=False)
                    if label is None:
                        return {
                            **stop("LABEL_UNVERIFIED", "screenshot"),
                            "view": self.e.frame,
                        }
                    label_source = "relocated_ocr"
            except vision.OcrFailure as exc:
                return {
                    **stop("OCR_FAILED", "screenshot", reason=str(exc)),
                    "view": self.e.frame,
                }
        elif old["nodes"] != self.e.raw["nodes"]:
            return {**stop("STALE_LABEL", "query"), "view": self.e.frame}
        found, digest, patch = analyze(png, size, label)
        if not patch:
            return {**stop("BAD_LABEL_BOUNDS", "screenshot"), "view": self.e.frame}
        candidates = [dict(m, index=i) for i, m in enumerate(found[:4], 1)]
        if len(found) == 1:
            self.e.markers = (label, candidates, digest)
        meta, image = preview(patch)
        return {
            "status": "done",
            "source": "marker",
            "view": self.e.frame,
            "size": list(size),
            "label_bounds": label,
            "label_source": label_source,
            "markers": candidates,
            "total": len(found),
            "preview": meta,
            "next": "review" if len(found) == 1 else "screenshot",
        }, image

    def inspect(
        self,
        mode="query",
        view=None,
        query="",
        start=0,
        limit=20,
        full=False,
        region=None,
        max_edge=960,
        language="zh-Hans-CN",
        ref=None,
        pick=None,
    ):
        with self.e.lock:
            try:
                if self.e.link:
                    self.e._require(self.e.sid)
                if pick is not None and (
                    not valid_picks(pick)
                    or mode not in ("query", "controls", "refresh", "changes")
                    or query
                    or start
                ):
                    return stop("BAD_ARGUMENTS", "query")
                if mode == "status":
                    return self._status()
                if not self.e.link:
                    return stop("NOT_CONNECTED", "run")
                if not self._valid(view) and not (mode == "refresh" and view is None):
                    return stop("STALE_VIEW", "refresh", retry={"mode": "refresh"})
                if not 0 <= start < 500 or not 1 <= limit <= 100 or len(query) > 180:
                    return stop("BAD_ARGUMENTS")
                if pick and mode != "changes":
                    if mode == "refresh":
                        self.e.observe(self.e.sid, detail="none")
                    return {
                        "status": "done",
                        "view": self.e.frame,
                        "cached": mode != "refresh",
                        "matches": picks(self.e.raw, pick, mode == "controls"),
                        "truncated": bool(self.e.raw.get("truncated")),
                    }
                if mode == "containers":
                    if query or ref is not None:
                        return stop("BAD_ARGUMENTS", "query")
                    rows = [
                        dict(
                            ref=i,
                            role=n["role"],
                            bounds=n["bounds"],
                            enabled=n.get("enabled", True),
                            **({"id": n["id"]} if n.get("id") else {}),
                        )
                        for i, n in enumerate(self.e.raw["nodes"], 1)
                        if n.get("scroll")
                    ]
                    return {
                        "status": "done",
                        "view": self.e.frame,
                        "cached": True,
                        "containers": rows[start : start + limit],
                        "total": len(rows),
                        "truncated": bool(self.e.raw.get("truncated")),
                    }
                if mode == "changes":
                    if start or query or full:
                        return stop("BAD_ARGUMENTS", "query")
                    before = self.e.raw
                    self.e.observe(self.e.sid, detail="none")
                    return {
                        **self._snapshot(previous=before, changes=True, limit=limit),
                        **({"matches": picks(self.e.raw, pick)} if pick else {}),
                        "cached": False,
                    }
                if mode == "visual":
                    return self._visual(region, max_edge, language, query, limit)
                if mode == "marker":
                    return self._marker(query, ref)
                if mode == "article":
                    return article(self, ref)
                if mode == "dom":
                    return dom(self, query, limit)
                if mode == "locate":
                    if not query.strip():
                        return stop("QUERY_REQUIRED")
                    self.e.observe(self.e.sid, detail="none")
                    data = self._snapshot(
                        query=query,
                        limit=limit,
                        full=full or bool(self.e.raw.get("webview")),
                    )
                    if data["page"]["nodes"]:
                        return {**data, "source": "tree"}
                    if self.e.link.package in self.dom_apps:
                        found = dom(self, query, limit, observed=True)
                        if found.get("nodes"):
                            return found
                    mode = "ocr"
                if mode in {"screenshot", "ocr"}:
                    args = {"region": region}
                    args.update(
                        {"max_edge": max_edge}
                        if mode == "screenshot"
                        else {
                            "language": language,
                            "limit": min(limit, 80),
                            "query": query,
                        }
                    )
                    from .vision import OcrFailure

                    try:
                        out = self.api.action(
                            mode, args, session=self.e.sid, recover_capture=True
                        )
                    except OcrFailure as exc:
                        return {
                            **stop("OCR_FAILED", "screenshot", reason=str(exc)),
                            "view": self.e.frame,
                        }
                    meta = {"status": "done", "view": self.e.frame}
                    if mode == "ocr":
                        return {
                            **meta,
                            "source": "ocr",
                            "ocr": out["ocr"],
                            "next": "screenshot"
                            if not out["ocr"]["matched"]
                            else "review",
                        }
                    return {**meta, "image": out[0]["image"]}, out[1]
                if mode == "refresh":
                    self.e.observe(self.e.sid, detail="none")
                elif mode not in ("query", "controls"):
                    return stop("BAD_ARGUMENTS", "find")
                return {
                    **self._snapshot(
                        start=start,
                        limit=limit,
                        query=query,
                        full=full,
                        controls=mode == "controls",
                    ),
                    "cached": mode in ("query", "controls"),
                }
            except (Lost, Halt, OSError, ValidationError) as exc:
                return self._error(exc)

    def run(
        self,
        app=None,
        view=None,
        steps=None,
        preview=False,
        request_id=None,
        pick=None,
        look=None,
    ):
        if not valid_picks(pick) or not valid_look(look, steps, preview, view):
            return stop("BAD_ARGUMENTS", "find")
        with self.e.lock:
            now = time.monotonic()
            while self.receipts and next(iter(self.receipts.values()))[0] < now:
                self.receipts.popitem(last=False)
            if request_id is not None:
                if not re.fullmatch("[a-zA-Z0-9_.:-]{1,96}", request_id):
                    return stop("BAD_REQUEST_ID")
                fingerprint = hashlib.sha256(
                    json.dumps([app, view, steps, preview], sort_keys=True).encode()
                ).digest()
                if request_id in self.receipts:
                    _, previous, receipt = self.receipts[request_id]
                    if previous != fingerprint:
                        return stop("ID_CONFLICT", "status")
                    return {**receipt, "replayed": True, "next": "status"}
            tail = (
                {"region": look.get("region")}
                if look and look["mode"] in {"visual", "ocr", "screenshot"}
                else None
            )
            try:
                result = self._run(
                    app, view, steps if steps is not None else [], preview, tail
                )
            except (Lost, Halt, OSError, ValidationError) as exc:
                result = self._error(exc)
            image = None
            if (
                look
                and result.get("status") == "done"
                and self._valid(result.get("view"))
            ):
                # Preserve the action receipt even if the optional capture fails.
                # Never expose obsolete refs from the pre-capture snapshot.
                if tail is not None and "data" in tail:
                    try:
                        inspected = self._visual(data=tail.pop("data"), **look)
                    except (Lost, Halt, OSError, ValidationError) as exc:
                        inspected = self._error(exc)
                else:
                    inspected = self.inspect(view=result["view"], **look)
                visual, image = (
                    inspected if isinstance(inspected, tuple) else (inspected, None)
                )
                visual.pop("view", None)
                visual.pop("page", None)
                result.pop("page", None)
                result.pop("view", None)
                result["look"] = visual
                if self._valid(self.e.frame):
                    result.update(self._snapshot())
                elif not self.e.link:
                    result.update(
                        status="needs_user",
                        next="status",
                        code="SESSION_ENDED_AFTER_ACTION",
                    )
                else:
                    result["next"] = "refresh"
                if visual["status"] != "done":
                    result["after_action"] = (
                        "Inspect only. Do not repeat the confirmed input."
                    )
            if (
                pick
                and result.get("status") == "done"
                and self._valid(result.get("view"))
            ):
                result["matches"] = picks(self.e.raw, pick)
                # With pick, keep only non-overlapping summary rows. All matched
                # rows already include their absolute ref and full bounds.
                if result.get("page") and not result.get("preview"):
                    page = result["page"]
                    refs = {
                        n["ref"] for group in result["matches"] for n in group["nodes"]
                    }
                    if refs and page.get("nodes"):
                        page["nodes"] = [
                            n for n in page["nodes"] if n["ref"] not in refs
                        ]
                        page["matched_separately"] = True
                if self.e.raw.get("truncated"):
                    result["truncated"] = True
            # Never retain readback, screen text, selectors or editor contents in receipts.
            receipt = {
                k: result[k]
                for k in (
                    "status",
                    "code",
                    "completed",
                    "stopped_at",
                    "input",
                    "confirmed",
                    "next",
                )
                if k in result
            }
            self.last = receipt
            if request_id is not None:
                self.receipts[request_id] = (now + 300, fingerprint, receipt)
                if len(self.receipts) > 256:
                    self.receipts.popitem(last=False)
            return (result, image) if image else result

    def _run(self, app, view, steps, preview, tail=None):
        if (
            (app is None) == (view is None)
            or not isinstance(steps, list)
            or len(steps) > 12
        ):
            return stop("BAD_ARGUMENTS", "find")
        if preview and (app is not None or len(steps) != 1):
            return stop("PREVIEW_REQUIRES_VIEW")
        if view is not None and not self._valid(view):
            return stop("STALE_VIEW", "refresh", retry={"mode": "refresh"})
        if (
            len(steps) == 1
            and isinstance(steps[0], dict)
            and isinstance(steps[0].get("op"), str)
            and steps[0]["op"] in EXTENSIONS
        ):
            if app is not None or preview:
                return stop("VIEW_REQUIRED")
            return dispatch(self, steps[0])
        if (
            len(steps) == 1
            and isinstance(steps[0], dict)
            and steps[0].get("op") == "collect"
        ):
            if app is not None or preview:
                return stop("VIEW_REQUIRED")
            try:
                spec = Collect.model_validate(steps[0])
            except ValidationError as exc:
                return invalid(1, exc, steps[0])
            return collect(self, spec)
        if steps == [{"op": "disconnect"}]:
            if app is not None or preview:
                return stop("VIEW_REQUIRED")
            self.clip = None
            return {"status": "done", "completed": 1, **self.e.close(self.e.sid)}
        plan = []
        for i, raw in enumerate(steps, 1):
            try:
                plan.append(Step.model_validate(raw))
            except ValidationError as exc:
                return invalid(i, exc, raw)
        if plan:
            try:
                validate_plan(plan)
            except Halt as exc:
                return stop(
                    "INVALID_PLAN", "correct_steps", completed=0, reason=str(exc)
                )
        if app is not None:
            if plan and plan[0].container_ref:
                return stop("VIEW_REQUIRED")
            if self.e.link:
                return stop("SESSION_ACTIVE", "status")
            attach = app == "@foreground"
            package = self.aliases.get(app, app)
            if not attach and (not APP.fullmatch(package) or len(package) > 180):
                return stop(
                    "UNKNOWN_APP",
                    "find",
                    candidates=[n for n in self.aliases if app and app in n][:3],
                )
            devices = self.backend.devices()
            if len(devices) != 1:
                return stop("SELECT_DEVICE", "find", devices=list(devices))
            serial, tid = next(iter(devices.items()))
            if attach:
                package = (
                    self.backend.foreground(serial, expected_tid=tid)
                    if isinstance(self.backend, Adb)
                    else self.backend.foreground(serial)
                )
            self.clip = None
            self.e.connect(
                serial,
                package,
                launch=not attach,
                detail="none",
                expected_tid=tid if isinstance(self.backend, Adb) else None,
            )
            first = next((s for s in plan if s.op in INPUT), None)
            if (first and not first.when) or (plan and plan[0].ref):
                return {
                    **self._snapshot(),
                    **stop("WHEN_REQUIRED", "choose_target", completed=0),
                }
        if not plan:
            return self._snapshot()
        old = self.e.raw
        result = self.e.run(
            self.e.sid,
            self.e.frame,
            plan,
            detail="none",
            preview=preview,
            assist=True,
            tail=tail,
        )
        return self._report(result, plan, old)

    def _report(self, r, plan, old):
        events = r.get("completed", [])
        if not self.e.link:
            self.clip = None
        data = {"completed": len(events), "confirmed": r["metrics"]["inputs_confirmed"]}
        swipes = [
            dict(
                step=x["step"],
                count=x["swipes"],
                **({"method": x["method"]} if x.get("method") else {}),
            )
            for x in events
            if "swipes" in x
        ]
        if "partial_swipes" in r:
            swipes.append({"step": r["stopped_at"], "count": r["partial_swipes"]})
        matches = [
            dict(step=x["step"], labels=x["labels"]) for x in events if x.get("labels")
        ]
        effects = [
            dict(step=x["step"], effect=x["effect"]) for x in events if x.get("effect")
        ]
        if effects:
            data["effects"] = effects
        if any(x.get("content_ready") for x in events):
            data["content_ready"] = [
                x["step"] for x in events if x.get("content_ready")
            ]
        if matches:
            data["matched"] = matches
        if swipes:
            data["swipes"] = swipes
        if any(x.get("skipped") for x in events):
            data["skipped"] = [x["step"] for x in events if x.get("skipped")]
        if r["ok"]:
            if r.get("preview"):
                return {
                    **self._snapshot(),
                    **data,
                    "preview": True,
                    "target": safe_row(r["target"]) if r["target"] else None,
                }
            reads = [{"step": x["step"], **x["read"]} for x in events if "read" in x]
            if reads:
                data["read"] = reads
            if events and events[-1].get("effect"):
                data["effect"] = events[-1]["effect"]
                if data["effect"] == "no_tree_change":
                    data["next"] = "screenshot"
            return {**self._snapshot(previous=old), **data}
        reason = r["reason"]
        step = plan[r["stopped_at"] - 1]
        data.update(
            reason=reason,
            stopped_at=r["stopped_at"],
            input={"yes": "sent", "no": "not_sent", "unknown": "unknown"}[
                r["last_input"]
            ],
        )
        if data["input"] == "unknown":
            return {
                "status": "uncertain",
                "code": "UNCONFIRMED",
                "next": "status",
                **data,
            }
        if not r["session_active"]:
            return {
                "status": "needs_user",
                "code": "SESSION_ENDED",
                "next": "status",
                **data,
            }
        for prefix, code, mode in (
            ("Page not ready.", "PAGE_NOT_READY", "screenshot"),
            ("Scroll container changed.", "SCROLL_CONTEXT_CHANGED", "containers"),
        ):
            if reason.startswith(prefix):
                if self._valid(self.e.frame):
                    return {
                        **stop(code, mode),
                        **data,
                        "recovery": "refreshed",
                        "view": self.e.frame,
                        "retry": {
                            "mode": mode,
                            **(
                                {"region": list(r["check_region"])}
                                if r.get("check_region")
                                else {}
                            ),
                        },
                    }
                return {**stop(code, "refresh"), **data, "retry": {"mode": "refresh"}}
        if data["input"] == "sent" and (
            reason.startswith(
                (
                    "Effect unverified",
                    "No visible WebView",
                    "Screen changed during effect",
                )
            )
            or step.verify
        ):
            return {
                **stop("UNVERIFIED_EFFECT", "refresh"),
                **data,
                "retry": {"mode": "refresh"},
            }
        if self._valid(self.e.frame):
            choices, remaining = candidates(self.e.raw, step)
            return {
                **stop(
                    "AMBIGUOUS"
                    if reason.startswith("Ambiguous")
                    else "TARGET_NOT_FOUND",
                    "choose_target" if choices else "query",
                ),
                **data,
                "view": self.e.frame,
                "candidates": choices,
                "remaining": remaining,
            }
        return {
            **stop(
                "STALE_VIEW"
                if "stale" in reason.lower() or reason.startswith("Target not found")
                else "STEP_STOPPED",
                "refresh",
            ),
            **data,
            "retry": {"mode": "refresh"},
        }
