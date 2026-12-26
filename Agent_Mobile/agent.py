"""One MCP connection, one isolated Android engine and a bounded receipt history."""

from __future__ import annotations

import json
import re
import time
import hashlib
import threading
from collections import OrderedDict
from pydantic import ValidationError

from .assist import brief, candidates, safe_row, suggest
from .common import Halt, Lost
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
    ):
        with self.e.lock:
            try:
                if self.e.link:
                    self.e._require(self.e.sid)
                if mode == "status":
                    return self._status()
                if not self.e.link:
                    return stop("NOT_CONNECTED", "run")
                if not self._valid(view) and not (mode == "refresh" and view is None):
                    return stop("STALE_VIEW", "refresh")
                if not 0 <= start < 500 or not 1 <= limit <= 100 or len(query) > 180:
                    return stop("BAD_ARGUMENTS")
                if mode == "changes":
                    if start or query or full:
                        return stop("BAD_ARGUMENTS", "query")
                    before = self.e.raw
                    self.e.observe(self.e.sid, detail="none")
                    return {
                        **self._snapshot(previous=before, changes=True, limit=limit),
                        "cached": False,
                    }
                if mode == "article":
                    return article(self, ref)
                if mode == "dom":
                    return dom(self, query, limit)
                if mode == "locate":
                    if not query.strip():
                        return stop("QUERY_REQUIRED")
                    self.e.observe(self.e.sid, detail="none")
                    data = self._snapshot(query=query, limit=limit)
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
                    out = self.api.action(mode, args, session=self.e.sid)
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

    def run(self, app=None, view=None, steps=None, preview=False, request_id=None):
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
            try:
                result = self._run(
                    app, view, steps if steps is not None else [], preview
                )
            except (Lost, Halt, OSError, ValidationError) as exc:
                result = self._error(exc)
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
            return result

    def _run(self, app, view, steps, preview):
        if (
            (app is None) == (view is None)
            or not isinstance(steps, list)
            or len(steps) > 12
        ):
            return stop("BAD_ARGUMENTS", "find")
        if preview and (app is not None or len(steps) != 1):
            return stop("PREVIEW_REQUIRES_VIEW")
        if view is not None and not self._valid(view):
            return stop("STALE_VIEW", "refresh")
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
            self.e.sid, self.e.frame, plan, detail="none", preview=preview, assist=True
        )
        return self._report(result, plan, old)

    def _report(self, r, plan, old):
        events = r.get("completed", [])
        if not self.e.link:
            self.clip = None
        data = {"completed": len(events), "confirmed": r["metrics"]["inputs_confirmed"]}
        swipes = [
            {"step": x["step"], "count": x["swipes"]} for x in events if "swipes" in x
        ]
        if "partial_swipes" in r:
            swipes.append({"step": r["stopped_at"], "count": r["partial_swipes"]})
        matches = [
            dict(step=x["step"], labels=x["labels"]) for x in events if x.get("labels")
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
        }
