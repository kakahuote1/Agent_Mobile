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
    value: str | None = Field(default=None, min_length=1, max_length=4096)
    replace: bool = False
    notify_edit: bool = False
    when: Label | None = None
    if_visible: Label | None = None
    until: Label | None = None
    until_any: list[Label] | None = Field(default=None, min_length=1, max_length=8)
    gone: Label | None = None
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
        if sum(t is not None for t in (self.ref, self.text, self.resource)) != int(
            self.op in TARGETED
        ):
            raise ValueError("Use exactly one of text, resource or ref for a target")
        if self.op == "fill":
            if not self.value or "\0" in self.value:
                raise ValueError("fill needs nonempty text")
            if self.notify_edit and not (self.until or self.until_any or self.gone):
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
            self.until or self.until_any or self.gone or self.stable_ms
        ):
            raise ValueError("Expected a page condition")
        if self.stable_ms >= self.timeout_ms:
            raise ValueError("Stable duration must fit inside the timeout")
        if self.max_scrolls > 1 and not (self.until or self.until_any):
            raise ValueError("Set until to search over multiple swipes")
        if self.until and self.until == self.gone:
            raise ValueError("Conflicting conditions")
        if len(self.xy or []) != {"point": 2, "swipe": 4}.get(self.op, 0):
            raise ValueError("Invalid number of coordinates")
        return self


TARGETED = {"tap", "long_press", "clear", "fill", "read"}
INPUT = {"tap", "long_press", "clear", "fill", "swipe", "point", "back", "scroll"}


def fields_for(operation):
    names = {
        "when",
        "until",
        "until_any",
        "gone",
        "timeout_ms",
        "settle_ms",
        "if_visible",
    }
    if operation != "assert":
        names.add("stable_ms")
    if operation in TARGETED:
        names.update({"text", "resource", "ref", "within"})
    return names | {
        "fill": {"value", "replace", "notify_edit"},
        "read": {"offset", "limit"},
        "point": {"xy"},
        "swipe": {"xy"},
        "scroll": {"direction", "max_scrolls", "container"},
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
        if index and (step.ref or (step.xy and not step.when)):
            raise Halt("Refs and unguarded coordinates only apply to the first frame.")
        if index and step.op in {"back", "scroll"} and not step.when:
            raise Halt("Batched back or scroll needs an exact when guard.")
