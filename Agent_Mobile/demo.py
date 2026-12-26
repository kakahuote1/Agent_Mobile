"""A deterministic, in-process Android stand-in. No ADB, files or network."""

from .common import Halt, Lost


class Demo:
    mode = "demo"
    expires = float("inf")

    def devices(self):
        return {"emulator-5554": "91"}

    def foreground(self, serial):
        if serial not in self.devices():
            raise Halt("Unknown demo device.")
        return "demo.notes"

    def apps(self, serial, query, limit=20):
        return [self.foreground(serial)] if query in "demo.notes" else []

    def connect(self, serial, package, launch=False):
        if serial not in self.devices() or package != "demo.notes":
            raise Halt("Demo supports emulator-5554 and demo.notes only.")
        return DemoScreen(package)


class DemoScreen:
    def __init__(self, package):
        self.package = package
        self.foreground = package
        self.state = "home"
        self.value = ""
        self.saved = ""
        self.focus = False
        self.inputs = []
        self.closed = False
        self.sensitive = False
        self.duplicate = False
        self.disappear = False
        self.can_verify = True
        self.rotation = 0
        self.revision = 0

    def close(self):
        self.closed = True

    def screenshot(self):
        raise Halt("Demo has no pixel output.")

    def _screen(self):
        nodes = []

        def add(role, label, name, **extra):
            y = 140 + 130 * len(nodes)
            nodes.append(
                {
                    "role": role,
                    "text": label[:240],
                    "length": len(label),
                    "id": "demo.notes:id/" + name,
                    "key": f"{self.state}:{name}:{self.revision}:{label[:16]}",
                    "path": f"r.1.{len(nodes)}",
                    "cut_text": len(label) > 240,
                    "bounds": [40, y, 1040, y + 100],
                    "enabled": True,
                    **extra,
                }
            )

        if self.state == "home":
            add("TextView", "笔记列表", "list")
            add("Button", "新建笔记", "new", click=True)
            if self.duplicate:
                add("Button", "新建笔记", "another", click=True)
            if self.saved:
                add("Button", "打开草稿", "open", click=True)
        else:
            add("TextView", "编辑笔记", "title")
            add("EditText", self.value, "body", edit=True, focus=self.focus, click=True)
            add("TextView", f"已输入{len(self.value)}字", "count")
            add("Button", "保存草稿", "save", click=True)
        return {
            "package": self.foreground,
            "width": 1080,
            "height": 2160,
            "rotation": self.rotation,
            "nodes": nodes,
            "sensitive": self.sensitive,
        }

    def request(self, cmd):
        if self.closed:
            raise Lost("Closed.")
        page = self._screen()
        if cmd["op"] == "observe":
            return page
        if cmd["op"] == "read":
            text = (
                self.value
                if ":body:" in cmd["key"]
                else next(n["text"] for n in page["nodes"] if n["key"] == cmd["key"])
            )
            start = cmd["offset"]
            return {
                "text": text[start : start + cmd["limit"]],
                "offset": start,
                "total": len(text),
            }
        if self.disappear:
            raise Lost("Simulated disconnection.")
        if self.foreground != self.package:
            raise Lost("Foreground changed.")
        self.inputs.append(cmd["op"])
        if cmd["op"] == "tap":
            key = next(
                x["id"].split("/")[-1] for x in page["nodes"] if x["key"] == cmd["key"]
            )
            if key in ("new", "open"):
                self.value = self.saved if key == "open" else ""
                self.state = "editor"
                self.focus = True
            elif key == "save":
                self.saved = self.value
                self.state = "home"
                self.focus = False
            elif key == "body":
                self.focus = True
        elif cmd["op"] in {"fill", "clear"}:
            self.value = "" if cmd["op"] == "clear" else cmd["value"]
            return {"sent": True, "verified": self.can_verify}
        elif cmd["op"] == "back":
            self.state = "home"
        return {"sent": True}
