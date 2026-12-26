"""One worker, one transport, one foreground application. Observations are single-use for input."""

from __future__ import annotations

from functools import wraps
import secrets
import threading
import time

from .common import Halt, Lost, Refused, CaptureChanged
from . import metrics as timing
from .steps import Step, TARGETED, INPUT, validate_plan
from .views import (
    alternatives,
    label_matches,
    exact,
    unique,
    resolve,
    ready,
    present,
    geometry,
    scroll_xy,
    row,
)


def _same_surface(first, second):
    return geometry(first) == geometry(second) and first.get("window") == second.get(
        "window"
    )


def _ready_region(step, previous, page, after_clear):
    if step.ready_region:
        return step.ready_region
    if not (
        step.op in {"tap", "point", "back"}
        and page.get("webview")
        and (
            after_clear
            or any(n.get("edit") and n.get("focus") for n in previous["nodes"])
        )
        and not any(n.get("edit") and n.get("focus") for n in page["nodes"])
        and (step.until or step.until_result or step.until_any)
        and (after_clear or len(page["nodes"]) >= 20)
    ):
        return None
    # WebViews can restore their toolbar and stale rows before painting the body.
    w, h = geometry(page)[:2]
    return (w // 10, h // 4, 9 * w // 10, 3 * h // 4)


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
        self.image_meta = None
        self.markers = None
        self.reads = 0
        self.panned = False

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
        self.image_meta = None
        self.markers = None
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
        self.panned = False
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
        timing.add("observations", 1)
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
        self.image_meta = None
        self.markers = None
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

    def _capture(self, page, region=None):
        if callable(getattr(type(self.link), "capture", None)):
            return self.link.capture(page, region)
        return self.link.screenshot()

    @locked
    def observe(
        self,
        session,
        start=0,
        limit=40,
        screenshot=False,
        recover_capture=False,
        capture_region=None,
        **opts,
    ):
        self._require(session)
        if not 0 <= start < 500 or not 1 <= limit <= 100:
            raise Halt("Invalid page range.")
        self.frame = None
        try:
            page = self._read()
            data = None
            if screenshot:
                self.visual = False
                for attempt in range(2):
                    data = self._capture(page, capture_region)
                    after = self._read()
                    same = geometry(page) == geometry(after) and page.get(
                        "window"
                    ) == after.get("window")
                    if (
                        same
                        and after["nodes"] == page["nodes"]
                        and page.get("truncated") == after.get("truncated")
                    ):
                        page = after
                        break
                    data = None
                    if not recover_capture or not same:
                        raise CaptureChanged(
                            "Screen changed during capture. Observe again."
                        )
                    if attempt or page.get("truncated") or after.get("truncated"):
                        self._publish(after, detail="none")
                        raise CaptureChanged("Dynamic page. Inspect the latest tree.")
                    self._require(session)
                    time.sleep(0.06)
                    page = self._read()
                    if geometry(page) != geometry(after) or page.get(
                        "window"
                    ) != after.get("window"):
                        raise CaptureChanged("Window changed before capture.")
            return self._publish(
                page, start=start, limit=limit, visual=screenshot, **opts
            ), data
        except Lost:
            self._stop()
            raise

    def _checked_marker(self, index, page, frame=None):
        from .markers import fingerprint, region

        if (
            not self.markers
            or page["nodes"] != self.raw["nodes"]
            or page.get("truncated")
            or time.monotonic() - self.captured > 15
        ):
            raise Halt("Stale marker. Inspect marker again.")
        label, candidates, digest = self.markers
        if index > len(candidates):
            raise Halt("Unknown marker.")
        if frame is None:
            png = self._capture(page, region(geometry(page)[:2], label))
            after = self._read()
        else:
            png, after = frame, page
            timing.add("marker_frame_reused", 1)
        if (
            geometry(page) != geometry(after)
            or page.get("window") != after.get("window")
            or page["nodes"] != after["nodes"]
            or after.get("truncated")
            or time.monotonic() - self.captured > 15
            or fingerprint(png, geometry(after)[:2], label) != digest
        ):
            raise Halt("Map changed. Inspect marker again.")
        return candidates[index - 1]["xy"]

    def _stable_capture(self, page, region):
        data = self._capture(page, region)
        after = self._read()
        if not _same_surface(page, after):
            raise Halt("Effect unverified. Window changed during capture.")
        if after["nodes"] != page["nodes"] or after.get("truncated") != page.get(
            "truncated"
        ):
            raise CaptureChanged("Screen changed during effect verification.")
        return data

    def _sample(self, page, region):
        from .pixels import sample

        return sample(self._stable_capture(page, region), geometry(page)[:2], region)

    def _verify_pixels(self, previous, page, step, before, deadline, tail=None):
        from .pixels import change_mask, persistent, sample, combined

        if geometry(previous) != geometry(page):
            raise Halt("Effect unverified after rotation. Inspect before continuing.")
        surface = page
        size = geometry(page)[:2]
        # Let a WebView finish its initial layout before paying for a screenshot.
        if (
            page.get("webview")
            and page.get("reader") == "active"
            and not step.stable_ms
        ):
            if time.monotonic() + 0.075 < deadline:
                time.sleep(0.075)
                self._require(self.sid)
                page = self._read()
                if not _same_surface(surface, page):
                    raise Halt("Effect unverified. Window changed before capture.")
        combined_box = (
            combined(size, step.verify_region, tail["region"])
            if tail is not None
            else None
        )
        changed = prior = None
        samples = 0
        for attempt in range(5):
            if time.monotonic() >= deadline:
                break
            if attempt:
                if time.monotonic() + 0.105 >= deadline:
                    break
                time.sleep(0.105)
                self._require(self.sid)
                last = page
                page = self._read()
                if not _same_surface(surface, page):
                    break
                if last["nodes"] != page["nodes"] or last.get("truncated") != page.get(
                    "truncated"
                ):
                    changed = prior = None
                    timing.add("verify_rechecks", 1)
            if not ready(page, step):
                changed = prior = None
                continue
            self._require(self.sid)
            box = combined_box if changed is not None else None
            try:
                data = self._stable_capture(page, box or step.verify_region)
            except CaptureChanged:
                timing.add("verify_rechecks", 1)
                changed = prior = None
                continue
            part = sample(data, size, step.verify_region)
            samples += 1
            current = change_mask(before, part)
            if changed is not None and persistent(
                changed, current, change_mask(prior, part)
            ):
                if box:
                    tail["data"] = data
                return page
            if samples >= 3 and changed is not None:
                break
            changed, prior = current, part
        raise Halt(
            "Effect unverified. No persistent visual change. Inspect without replay."
        )

    def _command(self, step, page, *, after_fill=False, marker_frame=None):
        cmd = {k: page[k] for k in ("width", "height", "rotation")}
        if "window" in page:
            cmd["window"] = page["window"]
        if "stamp" in page and step.op in {"point", "swipe", "scroll", "back"}:
            cmd["stamp"] = page["stamp"]
        cmd["op"] = step.op
        if step.when:
            if page.get("truncated"):
                raise Halt("Cannot prove unique guard on a partial page.")
            cmd["anchor"] = unique(
                label_matches(
                    page["nodes"],
                    step.when,
                    tap=after_fill and step.op == "tap" and step.text == step.when,
                )
            )["key"]
        scroll_target = None
        if step.container_ref:
            if (
                page.get("truncated")
                or page["nodes"] != self.raw["nodes"]
                or page.get("window") != self.raw.get("window")
                or step.container_ref > len(page["nodes"])
            ):
                raise Halt("Stale scroll container. Refresh controls.")
            scroll_target = page["nodes"][step.container_ref - 1]
            if not scroll_target.get("scroll") or not scroll_target.get(
                "enabled", True
            ):
                raise Halt("Selected container is not scrollable.")
        if step.op in TARGETED:
            node, anchor = resolve(step, page, self.raw, after_fill=after_fill)
            if anchor:
                cmd["within"] = anchor["key"]
            if not node.get("enabled", True) and step.op != "read":
                raise Halt("Disabled control.")
            cmd["key"] = node["key"]
            if step.touch:
                cmd["touch"] = True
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
                if step.focused and (node.get("length") or node.get("cut_text")):
                    raise Halt("Refusing to overwrite a nonempty focused editor.")
                if node.get("text", "").strip(" \r\n\t\u200b") and not step.replace:
                    raise Halt("Refusing to overwrite a nonempty field.")
                cmd.update(
                    value=step.value, replace=step.replace, notify=step.notify_edit
                )
            elif step.op == "read":
                cmd.update(offset=step.offset, limit=step.limit)
        if step.marker:
            coords = self._checked_marker(step.marker, page, marker_frame)
        elif step.image_xy:
            meta = self.image_meta
            if (
                not self.visual
                or not meta
                or time.monotonic() - self.captured > 15
                or page["nodes"] != self.raw["nodes"]
            ):
                raise Halt("Stale image. Capture a new screenshot.")
            if any(v >= w for v, w in zip(step.image_xy, meta["pixels"])):
                raise Halt("Point outside screenshot.")
            coords = [
                offset + int((c + 0.5) * scale)
                for c, offset, scale in zip(
                    step.image_xy, meta["origin"], meta["scale_to_device"]
                )
            ]
        elif step.op == "scroll" and (
            step.native
            or (
                scroll_target
                and "native" not in step.model_fields_set
                and not step.gesture_steps
                and step.direction in {"down", "up"}
                and scroll_target.get("role")
                in {"RecyclerView", "ListView", "AbsListView"}
            )
        ):
            if page.get("truncated"):
                raise Halt("Cannot identify a native scroll target on a partial tree.")
            target = scroll_target or unique(
                n
                for n in page["nodes"]
                if n.get("scroll")
                and n.get("enabled", True)
                and (not step.container or n.get("id") == step.container)
            )
            cmd.update(
                op="native_scroll", key=target["key"], forward=step.direction == "down"
            )
            coords = None
        elif step.op == "scroll":
            coords = scroll_xy(
                page, step.direction, step.container, target=scroll_target
            )
            cmd["op"] = "swipe"
        elif step.op == "swipe" and step.xy is None:
            # swipe names the finger movement. scroll names content navigation.
            coords = scroll_xy(
                page,
                {"up": "down", "down": "up", "left": "right", "right": "left"}[
                    step.direction
                ],
            )
        else:
            coords = step.xy
            if coords and not step.when and not self.visual:
                raise Halt("Coordinates require a page guard or a fresh screenshot.")
        if cmd["op"] == "swipe":
            # Preserve the legacy sampling of explicit xy paths and scroll searches.
            default_steps = 32 if step.op == "swipe" and not step.xy else 55
            cmd["gestureSteps"] = step.gesture_steps or default_steps
        for i, c in enumerate(coords or []):
            if c >= page[("width", "height")[i % 2]]:
                raise Halt("Coordinates out of range.")
            cmd[("x", "y", "x2", "y2")[i]] = c
        return cmd

    @staticmethod
    def delay(step, page):
        if (
            step.op in {"swipe", "scroll"}
            and not (step.until or step.until_result or step.until_any or step.gone)
            and "settle_ms" not in step.model_fields_set
            and page.get("reader") == "active"
        ):
            # The bridge has finished the gesture, but we still require the
            # full 110ms of stability before returning or scrolling again.
            return 48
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

    def _wait(
        self,
        step,
        deadline,
        initial=None,
        result_label=None,
        await_editor=False,
        next_guard=None,
        change_from=None,
    ):
        end = min(time.monotonic() + step.timeout_ms / 1000, deadline)
        page = initial if initial is not None else self._read()
        # Python 3.11/Windows monotonic() can advance in 15.6 ms ticks.
        # Use the high-resolution clock only for elapsed stability intervals.
        unchanged_since = time.perf_counter()
        poll = (
            0.04 if page.get("reader") == "active" and not ready(page, step) else 0.12
        )
        while True:
            now = time.monotonic()
            found = ready(page, step) and (
                not result_label
                or any(
                    not n.get("edit") and exact(n, result_label) for n in page["nodes"]
                )
            )
            if found and next_guard:
                found = any(exact(n, next_guard) for n in page["nodes"])
            if found and change_from is not None:
                found = (
                    page.get("window") != change_from.get("window")
                    or geometry(page) != geometry(change_from)
                    or page["nodes"] != change_from["nodes"]
                )
            if found and await_editor:
                found = any(n.get("edit") and n.get("focus") for n in page["nodes"])
            remaining = step.stable_ms / 1000 - (time.perf_counter() - unchanged_since)
            if found and remaining <= 0:
                return page
            if step.op == "assert" or now >= end:
                if change_from is not None:
                    raise Halt("Effect unverified. Inspect without replay.")
                raise Halt("Page condition not met. Check state before continuing.")
            wait = min(poll, end - now)
            if found and step.stable_ms:
                wait = min(wait, max(0.005, remaining))
            time.sleep(wait)
            poll = min(0.12, 2 * poll)
            previous = page
            page = self._read()
            if page != previous:
                unchanged_since = time.perf_counter()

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

    def _check_scroll_target(self, step, previous, page, deadline):
        if not step.container_ref:
            return page
        target = previous["nodes"][step.container_ref - 1]
        lft, top, right, bottom = target["bounds"]
        area = (right - lft) * (bottom - top)

        def matches(node):
            if not (
                node.get("scroll")
                and node.get("enabled", True)
                and node.get("role") == target.get("role")
                and node.get("id") == target.get("id")
            ):
                return False
            x, y, r, b = node["bounds"]
            overlap = max(0, min(r, right) - max(x, lft)) * max(
                0, min(b, bottom) - max(y, top)
            )
            return area > 0 and overlap >= 0.5 * max(area, (r - x) * (b - y))

        for attempt in range(2):
            if not _same_surface(previous, page):
                break
            if not page.get("truncated") and sum(map(matches, page["nodes"])) == 1:
                return page
            if attempt or time.monotonic() + 0.12 >= deadline:
                break
            time.sleep(0.12)
            self._require(self.sid)
            page = self._read()
            timing.add("scroll_rechecks", 1)
        raise Halt("Scroll container changed. Inspect before continuing.")

    def _content_ready(self, page, step, region, deadline):
        from .pixels import has_content

        end = min(deadline, time.monotonic() + step.timeout_ms / 1000)
        first = page
        for attempt in range(4):
            if attempt:
                pause = (0.08, 0.18, 0.32)[attempt - 1]
                if step.op == "assert" or time.monotonic() + pause >= end:
                    break
                time.sleep(pause)
                self._require(self.sid)
                page = self._read()
                timing.add("ready_rechecks", 1)
            if not _same_surface(first, page):
                raise CaptureChanged("Window changed while waiting for content.")
            if not ready(page, step):
                continue
            try:
                timing.add("ready_checks", 1)
                part = self._sample(page, region)
            except CaptureChanged:
                continue
            if has_content(part):
                return page
            timing.add("blank_frames", 1)
        raise Halt(
            "Page not ready. Content missing or still changing. Inspect without replay."
        )

    def _conditional_action(self, step):
        """Only prepare an exact target. The live bridge verifies the whole page first."""
        gesture = (
            step.op in {"swipe", "scroll"}
            and step.when
            and type(self.raw.get("stamp")) is int
            and not (
                step.op == "scroll"
                and (step.until or step.until_result or step.until_any)
            )
        )
        if (
            (step.op not in {"tap", "fill", "long_press", "read"} and not gesture)
            or step.if_visible
            or step.verify == "visual"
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
            or step.container_ref
            or step.focused
            or (step.xy and page["nodes"] != self.raw["nodes"])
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
        tail=None,
    ):
        self._fresh(session, frame)
        validate_plan(steps)
        from .pixels import bounds

        for planned in steps:
            if planned.ready_region:
                bounds(geometry(self.raw)[:2], planned.ready_region)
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
            if (
                assist
                and (steps[0].ref or steps[0].focused)
                and page["nodes"] != self.raw["nodes"]
            ):
                raise Halt("Stale reference. Observe again.")
            if steps[0].op in INPUT and page.get("window") != self.raw.get("window"):
                raise Halt("Foreground window changed. Observe again.")
            if (
                steps[0].op in {"back", "scroll", "swipe"}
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
                region = None
                current_swipes = 0
                self._require(session)
                if time.monotonic() >= deadline:
                    raise Halt("Batch deadline reached.")
                event = {"step": index + 1, "op": step.op}
                if step.if_visible:
                    optional = label_matches(page["nodes"], step.if_visible)
                    if page.get("truncated") or len(optional) > 1:
                        raise Halt("Optional condition is ambiguous.")
                    if not optional:
                        events.append({**event, "skipped": True, "sent": "no"})
                        continue
                after_fill = bool(
                    index
                    and step.op == "tap"
                    and step.text
                    and step.when == step.text
                    and steps[index - 1].op == "fill"
                    and steps[index - 1].value == step.text
                    and events[-1].get("sent") == "yes"
                )
                before_pixels = marker_frame = None
                if step.verify == "visual" and not preview:
                    from . import pixels, markers

                    size = geometry(page)[:2]
                    if step.marker and self.markers:
                        patch = markers.region(size, self.markers[0])
                        box = (
                            pixels.combined(size, step.verify_region, patch)
                            if patch
                            else None
                        )
                        if box:
                            marker_frame = self._stable_capture(page, box)
                    before_pixels = (
                        pixels.sample(marker_frame, size, step.verify_region)
                        if marker_frame is not None
                        else self._sample(page, step.verify_region)
                    )
                    self._require(session)
                    if time.monotonic() >= deadline:
                        raise Halt("Batch deadline reached.")
                cmd = (
                    prepared
                    if index == 0 and prepared
                    else self._command(
                        step, page, after_fill=after_fill, marker_frame=marker_frame
                    )
                )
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
                            and (step.until or step.until_result or step.until_any)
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
                            self.panned = True
                            settling = time.perf_counter()
                            page = self._settle_scroll(page, deadline)
                            page = self._check_scroll_target(
                                step, previous, page, deadline
                            )
                            if step.op == "scroll":
                                event["method"] = (
                                    "native"
                                    if cmd["op"] == "native_scroll"
                                    else "gesture"
                                )
                            timing.add(
                                "settle_ms", 1000 * (time.perf_counter() - settling)
                            )
                        if step.op == "scroll":
                            event["swipes"] = iteration + 1
                            if previous["nodes"] == page["nodes"]:
                                break
                    if step.op == "scroll" and sent == "no":
                        event["swipes"] = 0
                following = steps[index + 1] if index + 1 < len(steps) else None
                result_label = (
                    step.value
                    if (
                        following
                        and step.op == "fill"
                        and sent == "yes"
                        and following.op == "tap"
                        and following.when == following.text == step.value
                        and step.until == step.value
                    )
                    else None
                )
                needs_next = bool(
                    following
                    and following.when
                    and not following.if_visible
                    and sent == "yes"
                    and not step.until_any
                    and step.op in {"tap", "point", "fill", "clear"}
                    and (
                        step.until
                        or step.until_result
                        or step.gone
                        or following.focused
                    )
                )
                await_editor = bool(
                    needs_next and following.focused and step.op in {"tap", "point"}
                )
                click = step.op in {"tap", "point", "back"} and sent == "yes"
                page = self._wait(
                    step,
                    deadline,
                    page,
                    result_label,
                    await_editor=await_editor,
                    next_guard=following.when if needs_next else None,
                    change_from=previous if click and step.verify == "change" else None,
                )
                if click:

                    def unchanged():
                        return (
                            page.get("window") == previous.get("window")
                            and geometry(page) == geometry(previous)
                            and page["nodes"] == previous["nodes"]
                        )

                    if before_pixels is not None:
                        page = self._verify_pixels(
                            previous,
                            page,
                            step,
                            before_pixels,
                            deadline,
                            tail if index + 1 == len(steps) else None,
                        )
                        event["effect"] = "visual_change"
                    else:
                        specified = bool(
                            step.until
                            or step.gone
                            or step.until_any
                            or step.until_result
                        )
                        if unchanged() and not (specified or step.stable_ms):
                            # Only read again. A successful RPC is never a reason to re-tap.
                            for delay_s in (
                                (0.08, 0.16) if previous.get("webview") else (0.095,)
                            ):
                                if time.monotonic() + delay_s >= deadline:
                                    break
                                time.sleep(delay_s)
                                self._require(session)
                                page = self._read()
                                if not unchanged():
                                    break
                        if unchanged():
                            event["effect"] = "no_tree_change"
                            if any(x.op in INPUT for x in steps[index + 1 :]) and (
                                previous.get("webview")
                                or not specified
                                or ready(previous, step)
                            ):
                                raise Halt(
                                    "No visible WebView change after input. Inspect before continuing."
                                    if previous.get("webview")
                                    else "Effect unverified. No visible change after input. Inspect without replay."
                                )
                        elif specified and not ready(previous, step):
                            event["effect"] = "condition_met"
                        else:
                            event["effect"] = "tree_change"
                region = _ready_region(
                    step,
                    previous if click else page,
                    page,
                    index > 0 and steps[index - 1].op == "clear",
                )
                if region:
                    if tail is not None:
                        tail.pop("data", None)
                    page = self._content_ready(page, step, region, deadline)
                    event["content_ready"] = True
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
                and sent != "unknown"
                and time.monotonic() < deadline
                and str(error).startswith(
                    ("Page not ready.", "Scroll container changed.")
                )
            ):
                # Refresh the read-only context once. Never mark a failed step
                # successful or carry image coordinates over to the new view.
                try:
                    self._require(session)
                    verified = self._read()
                    if _same_surface(page, verified) and not verified.get("truncated"):
                        self._publish(verified, detail="none")
                        timing.add("recovery_refreshes", 1)
                except (Lost, OSError):
                    self._stop()
                except Halt:
                    pass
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
                **(
                    {"check_region": region}
                    if str(error).startswith("Page not ready.")
                    else {}
                ),
                **({"partial_swipes": current_swipes} if current_swipes else {}),
                "reason": str(error) if isinstance(error, Halt) else "I/O lost",
                "session_active": bool(self.link),
                "cleanup_pending": self.cleanup,
                "next": "observe" if self.link else "devices",
                "metrics": metrics(),
            }
