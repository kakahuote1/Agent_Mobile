"""One worker, one transport, one foreground application. Observations are single-use for input."""

from __future__ import annotations

from functools import wraps
import secrets
import threading
import time

from .common import Halt, Lost, Refused
from .steps import Step, TARGETED, INPUT, validate_plan
from .views import (
    alternatives,
    exact,
    unique,
    resolve,
    ready,
    present,
    geometry,
    scroll_xy,
    row,
)


def locked(method):
    @wraps(method)
    def guarded(self, *a, **kw):
        with self.lock:
            return method(self, *a, **kw)

    return guarded


class Engine:
    def __init__(self, backend):
        self.backend = backend
        self.lock = threading.RLock()
        self.link = self.sid = self.frame = self.raw = self.timer = self.cleanup = None
        self.visual = False
        self.reads = 0

    @locked
    def devices(self):
        return {
            "mode": self.backend.mode,
            "serials": list(self.backend.devices()),
            "connected": bool(self.link),
            "cleanup_pending": self.cleanup,
        }

    def _stop(self):
        if self.timer:
            self.timer.cancel()
            self.timer = None
        link = self.link
        self.link = self.sid = self.frame = self.raw = None
        self.visual = False
        if link:
            self.cleanup = link.close() or self.cleanup

    @locked
    def shutdown(self):
        self._stop()

    @locked
    def _expire(self, session):
        if session == self.sid:
            self._stop()

    def _require(self, session):
        if not self.link or session != self.sid:
            raise Halt("No matching active session.")
        if time.monotonic() >= self.backend.expires:
            self._stop()
            raise Lost("Phone session expired.")

    def _fresh(self, session, frame):
        self._require(session)
        if (
            not self.frame
            or self.frame != frame
            or time.monotonic() - self.captured > 90
        ):
            raise Halt("Expired or consumed frame. Observe again.")

    @locked
    def close(self, session):
        self._require(session)
        self._stop()
        return {"closed": True, "cleanup_pending": self.cleanup}

    @locked
    def connect(self, serial, package, launch=False, detail="brief", expected_tid=None):
        if self.link:
            raise Halt("Disconnect the active session first.")
        opts = {"expected_tid": expected_tid} if expected_tid is not None else {}
        self.link = self.backend.connect(serial, package, launch, **opts)
        self.sid = secrets.token_hex(8)
        try:
            self._require(self.sid)
            if self.backend.mode == "phone":
                self.timer = threading.Timer(
                    max(0, self.backend.expires - time.monotonic()),
                    self._expire,
                    args=(self.sid,),
                )
                self.timer.daemon = True
                self.timer.start()
            return self._publish(self._read(), detail=detail)
        except Exception:
            self._stop()
            raise

    def _read(self, response=None):
        self.reads += 1
        page = (
            self.link.request({"op": "observe"})
            if response is None
            else self.link.decode(response)
        )
        if page.get("package") != self.link.package:
            raise Lost("Unexpected foreground app.")
        if page.get("sensitive"):
            raise Lost("Password control present; handle locally.")
        if (
            not isinstance(page.get("nodes"), list)
            or len(page["nodes"]) > 500
            or not all(
                isinstance(page.get(k), int) for k in ("width", "height", "rotation")
            )
        ):
            raise Lost("Bad bridge observation.")
        return page

    def _publish(self, page, *, visual=False, **opts):
        previous = self.raw
        self.raw = page
        self.frame = secrets.token_hex(8)
        self.visual = visual
        self.captured = time.monotonic()
        return present(
            page, self.sid, self.frame, self.backend.mode, previous=previous, **opts
        )

    @locked
    def cached(self, session, frame, **opts):
        self._fresh(session, frame)
        return {
            "cached": True,
            **present(self.raw, self.sid, self.frame, self.backend.mode, **opts),
        }

    @locked
    def observe(self, session, start=0, limit=40, screenshot=False, **opts):
        self._require(session)
        if not 0 <= start < 500 or not 1 <= limit <= 100:
            raise Halt("Invalid page range.")
        self.frame = None
        try:
            page = self._read()
            data = None
            if screenshot:
                data = self.link.screenshot()
                after = self._read()
                if (
                    geometry(page) != geometry(after)
                    or after["nodes"] != page["nodes"]
                    or page.get("window") != after.get("window")
                ):
                    raise Halt("Screen changed during capture. Observe again.")
                page = after
            return self._publish(
                page, start=start, limit=limit, visual=screenshot, **opts
            ), data
        except Lost:
            self._stop()
            raise

    def _command(self, step, page):
        cmd = {k: page[k] for k in ("width", "height", "rotation")}
        if "window" in page:
            cmd["window"] = page["window"]
        if "stamp" in page and step.op in {"point", "swipe", "scroll", "back"}:
            cmd["stamp"] = page["stamp"]
        cmd["op"] = step.op
        if step.when:
            if page.get("truncated"):
                raise Halt("Cannot prove unique guard on a partial page.")
            cmd["anchor"] = unique(n for n in page["nodes"] if exact(n, step.when))[
                "key"
            ]
        if step.op in TARGETED:
            node, anchor = resolve(step, page, self.raw)
            if anchor:
                cmd["within"] = anchor["key"]
            if not node.get("enabled", True) and step.op != "read":
                raise Halt("Disabled control.")
            cmd["key"] = node["key"]
            if step.op in {"fill", "clear"}:
                if not node.get("edit") or not node.get("focus"):
                    raise Halt("Focus the intended editable field first.")
                if step.op == "clear":
                    if (
                        not node.get("text", "")
                        and not node.get("length")
                        and not node.get("cut_text")
                    ):
                        cmd["already_empty"] = True
                    return cmd
                if node.get("text", "").strip(" \r\n\t\u200b") and not step.replace:
                    raise Halt("Refusing to overwrite a nonempty field.")
                cmd.update(
                    value=step.value, replace=step.replace, notify=step.notify_edit
                )
            elif step.op == "read":
                cmd.update(offset=step.offset, limit=step.limit)
        if step.op == "scroll":
            coords = scroll_xy(page, step.direction, step.container)
            cmd["op"] = "swipe"
        else:
            coords = step.xy
            if coords and not step.when and not self.visual:
                raise Halt("Coordinates require a page guard or a fresh screenshot.")
        for i, c in enumerate(coords or []):
            if c >= page[("width", "height")[i % 2]]:
                raise Halt("Coordinates out of range.")
            cmd[("x", "y", "x2", "y2")[i]] = c
        return cmd

    @staticmethod
    def delay(step, page):
        # Only poll early for a new, explicit postcondition on the active reader.
        # Fill already waited for verified readback in the Android bridge.
        if (
            "settle_ms" not in step.model_fields_set
            and step.op in {"tap", "fill", "long_press"}
            and page.get("reader") == "active"
            and not ready(page, step)
        ):
            return 0 if step.op == "fill" else 16
        return step.settle_ms

    def _wait(self, step, deadline, initial=None):
        end = min(time.monotonic() + step.timeout_ms / 1000, deadline)
        page = initial if initial is not None else self._read()
        unchanged_since = time.monotonic()
        poll = (
            0.04 if page.get("reader") == "active" and not ready(page, step) else 0.12
        )
        while True:
            now = time.monotonic()
            if ready(page, step) and now - unchanged_since >= step.stable_ms / 1000:
                return page
            if step.op == "assert" or now >= end:
                raise Halt("Page condition not met. Check state before continuing.")
            time.sleep(min(poll, end - now))
            poll = min(0.12, 2 * poll)
            previous = page
            page = self._read()
            if page != previous:
                unchanged_since = time.monotonic()

    def _settle_scroll(self, page, deadline):
        # A fast reader can see the middle of a fling. Do not send a second
        # swipe or accept a fleeting target until consecutive views agree.
        if page.get("reader") != "active":
            return page
        settled = self._wait(
            Step(op="wait", stable_ms=110, timeout_ms=1600), deadline, page
        )
        if geometry(settled) != geometry(page) or settled.get("window") != page.get(
            "window"
        ):
            raise Halt("Window changed during scrolling. Observe again.")
        return settled

    def _conditional_action(self, step):
        """Only prepare an exact target. The live bridge verifies the whole page first."""
        if (
            step.op not in {"tap", "fill", "long_press", "read"}
            or step.if_visible
            or self.raw.get("truncated")
            or type(self.raw.get("revision")) is not int
            or getattr(self.link, "inline", False) is not True
        ):
            return None
        try:
            return {
                **self._command(step, self.raw),
                "requireRevision": self.raw["revision"],
            }
        except Halt:
            return None

    @staticmethod
    def _validate_precheck(cmd, reply):
        if (
            "requireRevision" not in cmd
            or reply.get("sent") is not False
            or not isinstance(reply["precheck"], dict)
        ):
            raise Lost("Unconfirmed page check.")

    def _precheck(self, reply, step, session, deadline):
        # Re-resolve only after the bridge explicitly confirmed that it sent nothing.
        page = self._read(reply["precheck"])
        if (
            step.ref
            or geometry(page) != geometry(self.raw)
            or page.get("window") != self.raw.get("window")
        ):
            raise Halt("Stale reference. Observe again.")
        self._require(session)
        if time.monotonic() >= deadline:
            raise Halt("Batch deadline reached.")
        return page

    @locked
    def run(
        self,
        session,
        frame,
        steps: list[Step],
        *,
        detail="brief",
        preview=False,
        assist=False,
    ):
        self._fresh(session, frame)
        validate_plan(steps)
        if preview and len(steps) != 1:
            raise Halt("Preview one step on the current page.")
        events = []
        start = time.monotonic()
        reads = self.reads
        deadline = start + 32
        index = 0
        sent = "no"
        sent_count = 0
        current_swipes = 0
        self.frame = None

        def metrics():
            return {
                "elapsed_ms": round((time.monotonic() - start) * 1000),
                "observations": self.reads - reads,
                "inputs_confirmed": sent_count,
            }

        try:
            prepared = (
                self._conditional_action(steps[0]) if assist and not preview else None
            )
            page = self.raw if prepared else self._read()
            if geometry(page) != geometry(self.raw):
                raise Halt("Display changed since the last frame.")
            if assist and steps[0].ref and page["nodes"] != self.raw["nodes"]:
                raise Halt("Stale reference. Observe again.")
            if steps[0].op in INPUT and page.get("window") != self.raw.get("window"):
                raise Halt("Foreground window changed. Observe again.")
            if (
                steps[0].op in {"back", "scroll"}
                and not steps[0].when
                and page["nodes"] != self.raw["nodes"]
            ):
                raise Halt("Page changed. Observe again or specify a when guard.")
            if (
                steps[0].xy
                and not steps[0].when
                and (page["nodes"] != self.raw["nodes"] or start - self.captured > 15)
            ):
                raise Halt("Screen changed or screenshot expired.")
            for index, step in enumerate(steps):
                sent = "no"
                current_swipes = 0
                self._require(session)
                if time.monotonic() >= deadline:
                    raise Halt("Batch deadline reached.")
                event = {"step": index + 1, "op": step.op}
                if step.if_visible:
                    optional = [n for n in page["nodes"] if exact(n, step.if_visible)]
                    if page.get("truncated") or len(optional) > 1:
                        raise Halt("Optional condition is ambiguous.")
                    if not optional:
                        events.append({**event, "skipped": True, "sent": "no"})
                        continue
                cmd = prepared if index == 0 and prepared else self._command(step, page)
                if preview:
                    target = next(
                        (
                            row(i, n, "full")
                            for i, n in enumerate(page["nodes"], 1)
                            if n["key"] == cmd.get("key")
                        ),
                        None,
                    )
                    return {
                        "ok": True,
                        "preview": True,
                        "target": target,
                        "op": step.op,
                        "screen": self._publish(page, detail=detail),
                        "metrics": metrics(),
                    }
                if step.op == "clear" and cmd.get("already_empty"):
                    event["skipped"] = True
                elif step.op == "read":
                    reply = self.link.request(cmd)
                    if "precheck" in reply:
                        self._validate_precheck(cmd, reply)
                        page = self._precheck(reply, step, session, deadline)
                        reply = self.link.request(self._command(step, page))

                    if not isinstance(reply.get("text"), str):
                        raise Lost("Malformed readback.")
                    event["read"] = {
                        k: reply[k] for k in ("text", "offset", "total") if k in reply
                    }
                elif step.op in INPUT:
                    for iteration in range(step.max_scrolls):
                        if (
                            step.op == "scroll"
                            and (step.until or step.until_any)
                            and ready(page, step)
                        ):
                            break
                        if iteration:
                            if time.monotonic() >= deadline:
                                raise Halt("Batch deadline reached.")
                            self._require(session)
                            cmd = self._command(step, page)
                        delay = self.delay(step, page)
                        inline = getattr(self.link, "inline", False) is True
                        if inline:
                            cmd["afterMs"] = delay
                        prior = sent
                        sent = "unknown"
                        try:
                            reply = self.link.request(cmd)
                            if "precheck" in reply:
                                self._validate_precheck(cmd, reply)
                                sent = prior
                                page = self._precheck(reply, step, session, deadline)
                                cmd = self._command(step, page)
                                cmd["afterMs"] = self.delay(step, page)
                                sent = "unknown"
                                reply = self.link.request(cmd)
                        except Refused:
                            sent = prior
                            raise
                        if reply.get("sent") is not True:
                            raise Halt("Unconfirmed action.")
                        sent = "yes"
                        sent_count += 1
                        if step.op == "scroll":
                            current_swipes += 1
                        if (
                            step.op in {"fill", "clear"}
                            and reply.get("verified") is not True
                        ):
                            raise Halt(
                                "Text sent but readback mismatch. Inspect before proceeding."
                            )
                        previous = page
                        if inline:
                            if not isinstance(reply.get("after"), dict):
                                raise Lost("Missing post-action observation.")
                            page = self._read(reply["after"])
                        else:
                            if delay:
                                time.sleep(delay / 1000)
                            page = self._read()
                        if step.op in {"scroll", "swipe"}:
                            page = self._settle_scroll(page, deadline)
                        if step.op == "scroll":
                            event["swipes"] = iteration + 1
                            if previous["nodes"] == page["nodes"]:
                                break
                    if step.op == "scroll" and sent == "no":
                        event["swipes"] = 0
                page = self._wait(step, deadline, page)
                if step.until_any:
                    event["labels"] = alternatives(page, step)
                events.append({**event, "sent": sent})
            return {
                "ok": True,
                "completed": events,
                "screen": self._publish(page, detail=detail),
                "metrics": metrics(),
            }
        except (Halt, OSError) as error:
            if isinstance(error, (Lost, OSError)):
                self._stop()
            elif (
                assist
                and sent == "no"
                and str(error).startswith(("Target not found", "Ambiguous target"))
            ):
                # Only offer refs after rechecking the entire failed view.
                try:
                    verified = self._read()
                    if page == verified:
                        self._publish(verified, detail="none")
                except (Lost, OSError):
                    self._stop()
                except Halt:
                    pass
            return {
                "ok": False,
                "completed": events,
                "stopped_at": index + 1,
                "last_input": sent,
                **({"partial_swipes": current_swipes} if current_swipes else {}),
                "reason": str(error) if isinstance(error, Halt) else "I/O lost",
                "session_active": bool(self.link),
                "cleanup_pending": self.cleanup,
                "next": "observe" if self.link else "devices",
                "metrics": metrics(),
            }
