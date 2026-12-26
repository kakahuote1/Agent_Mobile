"""The public action catalogue is also the validation source for MCP discovery."""

from __future__ import annotations
from dataclasses import dataclass
from functools import lru_cache
from copy import deepcopy
from typing import Literal
from pydantic import Field
from .steps import Strict, Step, fields_for
from .common import Halt


class Target(Strict):
    serial: str = Field(min_length=1, max_length=128)


class Connect(Target):
    package: str = Field(
        pattern=r"^[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z][a-zA-Z0-9_]*)+$", max_length=180
    )
    launch: bool = False


class Apps(Target):
    query: str = Field(pattern="^[a-zA-Z0-9._]{2,100}$")
    limit: int = Field(ge=1, le=60, default=20)


class Page(Strict):
    start: int = Field(default=0, ge=0, lt=500)
    limit: int = Field(default=40, ge=1, le=100)
    query: str = Field(default="", max_length=180)
    interactive: bool = False


class Region(Strict):
    region: list[int] | None = Field(default=None, min_length=4, max_length=4)


class Screenshot(Region):
    max_edge: int = Field(default=0, ge=0, le=4096)


class Ocr(Region):
    language: str = Field(default="zh-Hans-CN", pattern="^[a-zA-Z0-9-]{2,30}$")
    query: str = Field(default="", max_length=128)
    limit: int = Field(default=30, ge=1, le=80)


@dataclass(frozen=True)
class Spec:
    group: str
    description: str
    example: dict
    model: type[Strict] = Strict
    needs: str = ""


CATALOG = {
    "doctor": Spec(
        "device", "Local dependencies, limits and device mode. 本机环境检查", {}
    ),
    "devices": Spec("device", "List eligible devices. 列出设备，不自动连接", {}),
    "apps": Spec(
        "device",
        "Filter package names by substring. 查应用包名",
        {"serial": "emulator-5554", "query": "notes"},
        Apps,
    ),
    "foreground": Spec(
        "device",
        "Current foreground package only. 当前应用",
        {"serial": "emulator-5554"},
        Target,
    ),
    "connect": Spec(
        "device",
        "Bind one serial and package. launch=true to open. 连接或启动应用",
        {"serial": "emulator-5554", "package": "demo.notes"},
        Connect,
    ),
    "disconnect": Spec(
        "device", "Release device and clean up. 断开并释放关联", {}, Strict, "session"
    ),
    "observe": Spec(
        "inspect",
        "Refresh controls and frame. 可见控件、页面快照、差异",
        {"interactive": True, "limit": 20},
        Page,
        "session",
    ),
    "query": Spec(
        "inspect",
        "Filter cached nodes, with stable refs. 搜索缓存与翻页，不读设备",
        {"query": "新建", "limit": 10},
        Page,
        "frame",
    ),
    "screenshot": Spec(
        "inspect",
        "Optional PNG. Region in device pixels, max_edge=0 is native. 按需截图裁剪",
        {"max_edge": 960},
        Screenshot,
        "session",
    ),
    "ocr": Spec(
        "inspect",
        "Windows offline OCR, device coordinates. 本地图片文字识别，不会自动点击",
        {"language": "zh-Hans-CN", "query": "笔记"},
        Ocr,
        "session",
    ),
}

for op, desc, example in (
    ("tap", "Click one control. 点击控件", {"text": "新建笔记", "until": "编辑笔记"}),
    ("long_press", "Long press a supported control. 长按", {"ref": 2}),
    (
        "fill",
        "Set focused text and verify. 中文输入、长文回读",
        {"resource": "demo.notes:id/body", "value": "你好", "until": "已输入2字"},
    ),
    (
        "read",
        "Read longer text from one control. 分段读取全文",
        {"ref": 2, "offset": 0, "limit": 700},
    ),
    ("clear", "Clear the focused editable field and verify. 清空输入框", {"ref": 2}),
    ("point", "Tap at device pixels. 坐标点击", {"xy": [300, 280], "when": "笔记列表"}),
    (
        "swipe",
        "Swipe by finger direction or xy device pixels. 定向滑动",
        {"xy": [500, 1450, 500, 640], "when": "笔记列表"},
    ),
    (
        "scroll",
        "Scroll through content, bounded search. 向下滚动查找",
        {"direction": "down", "until": "更多", "max_scrolls": 3},
    ),
    ("back", "System back key. 系统返回", {"when": "编辑笔记"}),
    (
        "wait",
        "Wait for a label, disappearance or stable tree. 等待出现、消失或页面稳定",
        {"gone": "加载中", "timeout_ms": 3000},
    ),
    ("assert", "Check a state immediately. 页面断言", {"until": "笔记列表"}),
):
    CATALOG[op] = Spec(
        "inspect" if op in {"read", "wait", "assert"} else "input",
        desc,
        example,
        Step,
        "frame",
    )

DETAIL = Literal["brief", "full", "diff", "none"]
STEP_HINTS = {
    "ref": "1-based current frame ref. First step only.",
    "text": "Exact full label or description. Use exactly one of text, resource, ref.",
    "resource": "Exact Android resource ID. Duplicates require within or ref.",
    "within": "Exact label in the same immediate container; no global fallback.",
    "when": "Require a unique visible label before acting.",
    "if_visible": "Skip this step only if the exact label is absent.",
    "until_any": "Wait for any exact label, report all matches. Mutually exclusive with until.",
    "until": "Wait for a visible substring after the action.",
    "gone": "Wait for a substring to disappear from the visible tree.",
    "settle_ms": "Post-input pause before checking. If omitted, supported readers can check an expected transition after 32ms.",
    "stable_ms": "Require unchanged UI observations for this duration after the condition holds. Must be shorter than timeout_ms.",
    "replace": "Explicitly overwrite a nonempty field.",
    "notify_edit": "Optional WebView workaround: stage a space and send a guarded Delete. Requires until or gone.",
    "image_xy": "Pixel in the last returned screenshot, including cropped or resized images. First step only.",
    "focused": "Select the unique focused editor under an exact when guard.",
    "native": "Vertical scroll by accessibility action on a unique container. Requires when; no gesture fallback.",
    "container_ref": "First guarded step only. Vertical RecyclerView and ListView use native scrolling unless native=false or gesture_steps is set. Re-read the ref after each scroll.",
    "verify": "change needs a changed tree or window. visual compares a specific region before and after.",
    "verify_region": "LTRB device pixels where the effect should persist. Required with visual.",
    "ready_region": "Wait for distributed visible detail in this device-pixel LTRB body region. Exclude toolbars. A flat canvas stops the plan without replay.",
    "touch": "A single physical centre tap on the resolved control. Requires when. Never auto-replay.",
    "until_result": "Wait for exact non-editor text, ignoring search box echoes.",
    "gesture_steps": "Touch samples (16-100). Fewer can increase fling distance.",
    "marker": "Index from inspect marker, requires when. Rechecks the marker.",
    "xy": "Native device coordinates. Point takes x,y; swipe takes x,y,x2,y2. Use when or fresh screenshot.",
    "max_scrolls": "Stop early at until or when the viewport stops changing.",
    "direction": "Content direction, down reveals lower content.",
    "container": "Exact resource ID of one enabled scrollable view. Restricts swipe geometry.",
    "offset": "Unicode code point offset.",
}


def parse_step(raw):
    if not isinstance(raw, dict):
        raise Halt("Each step must be an object.")
    return Step.model_validate(raw)


def schema_for(name):
    return deepcopy(_schema(name))


@lru_cache(maxsize=64)
def _schema(name):
    spec = CATALOG[name]
    model = spec.model.model_json_schema()
    model.pop("title", None)
    if spec.model is Step:
        fields = fields_for(name)
        props = {
            k: {**v, "description": STEP_HINTS[k]} if k in STEP_HINTS else v
            for k, v in model["properties"].items()
            if k in fields
        }
        model["properties"] = props
        model["required"] = {"fill": ["value"]}.get(name, [])
        if name in ("clear", "fill", "tap", "long_press", "read"):
            model["oneOf"] = [{"required": [k]} for k in ("ref", "resource", "text")]
        if name in ("fill", "clear"):
            model["oneOf"].append(
                {
                    "required": ["focused", "when"],
                    "properties": {"focused": {"const": True}},
                }
            )
        if name == "point":
            model["oneOf"] = [
                {"required": ["image_xy"]},
                {"required": ["xy"]},
                {"required": ["marker", "when"]},
            ]
        if name == "swipe":
            model["oneOf"] = [{"required": ["direction"]}, {"required": ["xy"]}]
        if name in ("assert", "wait"):
            model["anyOf"] = [
                {"required": [k]}
                for k in ("until", "until_result", "until_any", "gone")
            ]
            if name == "wait":
                model["anyOf"].append(
                    {
                        "required": ["stable_ms"],
                        "properties": {"stable_ms": {"minimum": 1}},
                    }
                )
        if "xy" in props:
            length = 2 if name == "point" else 4
            props["xy"] = {
                "type": "array",
                "minItems": length,
                "maxItems": length,
                "items": {"type": "integer", "minimum": 0, "maximum": 32767},
                "description": STEP_HINTS["xy"],
            }
    return model


def catalog(
    query="",
    operation="",
    group="",
    examples=False,
    includeSchemas=False,
    offset=0,
    limit=20,
):
    if offset < 0 or not 1 <= limit <= 30:
        raise Halt("Use offset >= 0 and limit 1..30.")
    rows = []
    for name, spec in CATALOG.items():
        if operation and name != operation or group and spec.group != group:
            continue
        search = (
            name
            + " "
            + spec.description
            + " "
            + spec.group
            + " "
            + " ".join(spec.example)
        ).casefold()
        if not all(word in search for word in query.casefold().split()):
            continue
        row = {"operation": name, "group": spec.group, "description": spec.description}
        if spec.needs:
            row["needs"] = "session+frame" if spec.needs == "frame" else "session"
        if spec.model is Step:
            row["workflow"] = True
        rows.append(row)
    selected = rows[offset : offset + limit]
    for row in selected:
        name = row["operation"]
        if examples:
            example = {"operation": name, "arguments": CATALOG[name].example}
            if "needs" in row:
                example["session"] = "<session>"
                if "frame" in row["needs"]:
                    example["frame"] = "<latest frame>"
            row["example"] = example
        if includeSchemas:
            row["arguments_schema"] = schema_for(name)
    return {
        "total": len(rows),
        "operations": selected,
        "next_offset": offset + limit if offset + limit < len(rows) else None,
        "start": "action devices → foreground/apps → connect → workflow. Use latest session/frame. Query the cached frame for details.",
    }
