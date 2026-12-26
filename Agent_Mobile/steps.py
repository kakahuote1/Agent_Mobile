"""Validated action definitions shared by discovery and the executor."""

from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

Label = Annotated[str, Field(min_length=1, max_length=240)]
Pixel = Annotated[int, Field(ge=0, le=32767)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Step(Strict):
    op: Literal[
        "tap",
        "long_press",
        "fill",
        "clear",
        "read",
        "wait",
        "assert",
        "swipe",
        "scroll",
        "point",
        "back",
    ]
    text: Label | None = None
    resource: Label | None = None
    ref: int | None = Field(default=None, ge=1, le=500)
    within: Label | None = None
    focused: bool = False
    native: bool = False
    container_ref: int | None = Field(default=None, ge=1, le=500)
    touch: bool = False
    verify: Literal["change", "visual"] | None = None
    verify_region: list[Pixel] | None = Field(default=None, min_length=4, max_length=4)
    ready_region: list[Pixel] | None = Field(default=None, min_length=4, max_length=4)
    until_result: Label | None = None
    gesture_steps: int | None = Field(default=None, ge=16, le=100)
    marker: int | None = Field(default=None, ge=1, le=1)
    value: str | None = Field(default=None, min_length=1, max_length=4096)
    replace: bool = False
    notify_edit: bool = False
    when: Label | None = None
    if_visible: Label | None = None
    until: Label | None = None
    until_any: list[Label] | None = Field(default=None, min_length=1, max_length=8)
    gone: Label | None = None
    image_xy: list[Pixel] | None = Field(default=None, min_length=2, max_length=2)
    xy: list[Pixel] | None = Field(default=None, max_length=4)
    direction: Literal["down", "up", "left", "right"] = "down"
    container: Label | None = None
    max_scrolls: int = Field(default=1, ge=1, le=6)
    offset: int = Field(default=0, ge=0, le=65536)
    limit: int = Field(default=1200, ge=1, le=4096)
    timeout_ms: int = Field(default=2600, ge=100, le=8000)
    stable_ms: int = Field(default=0, ge=0, le=1800)
    settle_ms: int = Field(default=100, ge=0, le=1200)

    @model_validator(mode="after")
    def check_op(self):
        unsupported = self.model_fields_set - fields_for(self.op) - {"op"}
        if unsupported:
            raise ValueError("Unsupported fields for this operation")
        if self.container_ref and (
            not self.when or self.container or self.max_scrolls != 1
        ):
            raise ValueError(
                "container_ref requires when and one scroll without a container ID"
            )
        if self.touch and not self.when:
            raise ValueError("Touch needs an exact page guard")
        if self.until_result and (
            not self.until_result.strip()
            or self.until
            or self.until_any
            or self.until_result == self.gone
        ):
            raise ValueError("Use one nonempty result condition")
        if (self.verify == "visual") != (self.verify_region is not None):
            raise ValueError(
                "Visual verification requires a device-pixel verify_region"
            )
        if self.verify_region:
            left, top, right, bottom = self.verify_region
            if right - left < 16 or bottom - top < 16:
                raise ValueError("Verify a region of at least 16 x 16 pixels")
        if self.ready_region:
            left, top, right, bottom = self.ready_region
            if right - left < 32 or bottom - top < 32:
                raise ValueError("Ready region needs at least 32 x 32 pixels")
        if self.focused and (not self.when or self.within or self.replace):
            raise ValueError(
                "focused requires when and never overwrites an occupied editor"
            )
        if int(self.focused) + sum(
            t is not None for t in (self.ref, self.text, self.resource)
        ) != int(self.op in TARGETED):
            raise ValueError(
                "Use exactly one target: text, resource, ref or a guarded focused editor"
            )
        if self.op == "fill":
            if not self.value or "\0" in self.value:
                raise ValueError("fill needs nonempty text")
            if self.notify_edit and not (
                self.until or self.until_result or self.until_any or self.gone
            ):
                raise ValueError("notify_edit requires an app-side postcondition")
        if self.until_any is not None and (
            self.until
            or self.gone in self.until_any
            or len(set(self.until_any)) != len(self.until_any)
            or any(not t.strip() for t in self.until_any)
        ):
            raise ValueError(
                "Use distinct nonblank alternatives without until or conflicting gone"
            )
        if self.op in {"wait", "assert"} and not (
            self.until
            or self.until_result
            or self.until_any
            or self.gone
            or self.stable_ms
            or self.ready_region
        ):
            raise ValueError("Expected a page condition")
        if self.stable_ms >= self.timeout_ms:
            raise ValueError("Stable duration must fit inside the timeout")
        if self.max_scrolls > 1 and not (
            self.until or self.until_result or self.until_any
        ):
            raise ValueError("Set until to search over multiple swipes")
        if self.until and self.until == self.gone:
            raise ValueError("Conflicting conditions")
        if self.native and (
            not self.when
            or self.direction not in ("up", "down")
            or self.gesture_steps is not None
        ):
            raise ValueError(
                "Native scroll needs a guard and a vertical direction, without gesture_steps"
            )
        if self.marker is not None:
            if self.image_xy is not None or self.xy is not None or not self.when:
                raise ValueError(
                    "Marker needs an exact when guard and no other coordinates"
                )
            return self
        if self.image_xy is not None:
            if self.xy is not None:
                raise ValueError("Use image_xy or xy, not both")
            return self
        if self.op == "swipe" and "direction" in self.model_fields_set:
            if self.xy is not None:
                raise ValueError("Use direction or xy, not both")
            return self
        if len(self.xy or []) != {"point": 2, "swipe": 4}.get(self.op, 0):
            raise ValueError("Invalid number of coordinates")
        return self


TARGETED = {"tap", "long_press", "clear", "fill", "read"}
INPUT = {"tap", "long_press", "clear", "fill", "swipe", "point", "back", "scroll"}


def fields_for(operation):
    names = {
        "when",
        "until",
        "until_result",
        "until_any",
        "gone",
        "timeout_ms",
        "settle_ms",
        "if_visible",
    }
    if operation != "assert":
        names.add("stable_ms")
    if operation in {"tap", "point", "back"}:
        names.update({"verify", "verify_region"})
    if operation in {"tap", "point", "back", "wait", "assert"}:
        names.add("ready_region")
    if operation == "tap":
        names.add("touch")
    if operation in TARGETED:
        names.update({"text", "resource", "ref", "within"})
    return names | {
        "fill": {"value", "replace", "notify_edit", "focused"},
        "clear": {"focused"},
        "read": {"offset", "limit"},
        "point": {"xy", "image_xy", "marker"},
        "swipe": {"xy", "direction", "gesture_steps"},
        "scroll": {
            "direction",
            "max_scrolls",
            "container",
            "container_ref",
            "gesture_steps",
            "native",
        },
    }.get(operation, set())


def validate_plan(steps):
    from .common import Halt

    if not 1 <= len(steps) <= 12:
        raise Halt("Use 1 to 12 steps.")
    if sum(s.max_scrolls for s in steps) > 24:
        raise Halt("Limit a plan to 24 total operations including scrolls.")
    branch = None
    for index, step in enumerate(steps):
        if branch and step.op in INPUT:
            if step.when not in branch:
                raise Halt(
                    "Guard the next input with when set to one of the until_any labels."
                )
            if not step.if_visible:
                branch = None
        if step.until_any:
            branch = step.until_any
        if (
            step.verify == "visual"
            and any(other.op in INPUT for other in steps[index + 1 :])
            and not (step.until or step.until_result or step.until_any or step.gone)
        ):
            raise Halt(
                "Guard subsequent inputs with a page condition after visual verification."
            )
        if index and (
            step.ref
            or step.container_ref
            or step.marker
            or step.image_xy
            or (step.xy and not step.when)
        ):
            raise Halt("Refs and unguarded coordinates only apply to the first frame.")
        if index and step.op in {"back", "scroll", "swipe"} and not step.when:
            raise Halt("Batched back or scroll needs an exact when guard.")
