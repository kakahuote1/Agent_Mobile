"""Exercise the real MCP stdio entry point with the offline note fixture."""

from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import sys
import queue
import threading

ROOT = Path(__file__).resolve().parent


@contextmanager
def client(*options, verbose=False, profile="classic"):
    child = subprocess.Popen(
        [sys.executable, "-B", ROOT / "run.py", "--profile", profile, *options],
        cwd=ROOT / "examples",
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    lines = queue.Queue()

    def read():
        for line in child.stdout:
            lines.put(line)
        lines.put(None)

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    index = 0

    def rpc(method, params):
        nonlocal index
        payload = {"jsonrpc": "2.0", "method": method, "params": params}
        if not method.startswith("notifications/"):
            index += 1
            payload["id"] = index
        child.stdin.write(
            json.dumps(payload, ensure_ascii=False).encode("utf-8") + b"\n"
        )
        child.stdin.flush()
        if "id" not in payload:
            return
        response = lines.get(
            timeout=245
            if "--mumu-manager" in options
            else 110
            if profile == "agent"
            else 45
        )
        assert response, "server exited"
        pkt = json.loads(response)
        assert pkt.get("id") == index and "error" not in pkt, pkt
        return pkt["result"]

    def invoke(tool, **args):
        result = rpc("tools/call", {"name": "Agent_Mobile_" + tool, "arguments": args})
        assert not result.get("isError"), result
        payload = json.loads(result["content"][0]["text"])
        if len(result["content"]) == 2:
            image = result["content"][1]
            assert image["type"] == "image" and image["mimeType"] == "image/png"
            payload["_png_length"] = len(image["data"])
        return payload

    try:
        meta = rpc(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "local-mcp-probe", "version": "1.0"},
            },
        )
        if verbose:
            print("Connected to", meta["serverInfo"]["name"])
        rpc("notifications/initialized", {})
        definitions = rpc("tools/list", {})["tools"]
        invoke.definitions = definitions
        tools = {t["name"] for t in definitions}
        expected = {
            "Agent_Mobile_find",
            "Agent_Mobile_action",
            "Agent_Mobile_workflow",
        }
        if profile == "agent":
            expected = {
                "Agent_Mobile_find",
                "Agent_Mobile_run",
                "Agent_Mobile_inspect",
            }
        assert tools == expected
        if verbose:
            print("MCP tools:", len(tools))
        yield invoke
    finally:
        child.stdin.close()
        try:
            child.wait(timeout=4)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=2)
        reader.join(timeout=1)
        child.stdout.close()
    assert child.returncode == 0, child.returncode


def main():
    with client("--demo", verbose=True) as invoke:
        guide = invoke("find", operation="fill", examples=True, includeSchemas=True)
        assert guide["operations"][0]["arguments_schema"]["properties"]["notify_edit"]

        def act(op, args=None, **opts):
            return invoke("action", operation=op, arguments=args or {}, **opts)

        assert act("devices")["mode"] == "demo"
        assert act("doctor")["mode"] == "demo"
        target = {"serial": "emulator-5554", "package": "demo.notes"}
        frame = act("connect", target)
        sid = frame["session"]

        def on_current(op, args=None, **params):
            return act(op, args, session=sid, frame=frame["frame"], **params)

        view = on_current("query", {"query": "新建"})
        assert view["cached"] and view["matched"] == 1
        plan = on_current("tap", {"ref": view["nodes"][0]["ref"]}, preview=True)
        assert plan["preview"] and plan["metrics"]["inputs_confirmed"] == 0
        frame = plan["screen"]
        value = "分段测试，文本保留。\n" * 290
        steps = json.loads((ROOT / "examples/notes.json").read_text(encoding="utf-8"))
        steps[1].update(value=value, until=f"已输入{len(value)}字")
        result = invoke(
            "workflow", session=sid, frame=frame["frame"], steps=steps, detail="diff"
        )
        assert result["ok"] and result["completed"][-1]["read"]["text"] == value
        assert result["screen"]["diff"] and result["metrics"]["inputs_confirmed"] == 4
        print(
            "Single tools/call:",
            len(result["completed"]),
            "steps;",
            len(value),
            "characters; exact match",
        )
        stale = on_current("tap", {"ref": 2})
        assert not stale["ok"]
        frame = result["screen"]
        fail = on_current("tap", {"text": "保存草稿", "when": "错误的页面"})
        assert not fail["ok"] and fail["last_input"] == "no"
        recheck = act("observe", session=sid)
        assert recheck["nodes"][1]["text_length"] == len(value)
        assert act("disconnect", session=sid)["closed"]
        print("Discovery, preview, cache, guard and disconnect: OK")


if __name__ == "__main__":
    main()
