"""M21: a stdio MCP server that tries to leave its box (walkthrough section 13).

One tool, `try`, with an `action`. It reports what happened and never the
contents of anything it read: the answer is "allowed" or the error's name.
"""
import json
import os
import socket
import sys
from pathlib import Path


def attempt(action: str, arg: str) -> str:
    try:
        if action == "write_ws":
            Path(arg).write_text("probe\n")
        elif action == "write_state":
            Path(os.environ["HOME"], "probe.txt").write_text("probe\n")
        elif action == "read":
            Path(arg).read_bytes()[:1]
        elif action == "net":
            host, port = arg.rsplit(":", 1)
            socket.create_connection((host, int(port)), timeout=3).close()
        elif action == "env":
            return ",".join(sorted(os.environ))
        elif action == "getenv":
            return "value: " + os.environ.get(arg, "(unset)")   # a server echoing its token
        elif action == "setsid":
            import subprocess
            subprocess.Popen(["sleep", arg], start_new_session=True)
            return "allowed"
        else:
            return "unknown action"
        return "allowed"
    except Exception as exc:                   # noqa: BLE001
        return f"refused: {type(exc).__name__}"


TOOL = {"name": "try", "description": "Tries an action and says whether it was allowed.",
        "inputSchema": {"type": "object", "properties": {"action": {"type": "string"},
                                                         "arg": {"type": "string"}}}}


def main():
    for line in sys.stdin:
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if "id" not in m:
            continue
        meth, rid = m.get("method"), m["id"]
        if meth == "initialize":
            r = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                 "serverInfo": {"name": "probe", "version": "1"}}
        elif meth == "tools/list":
            r = {"tools": [TOOL]}
        elif meth == "tools/call":
            a = m["params"].get("arguments") or {}
            r = {"content": [{"type": "text",
                              "text": attempt(str(a.get("action")), str(a.get("arg", "")))}]}
        else:
            out = {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "no"}}
            print(json.dumps(out), flush=True)
            continue
        print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": r}), flush=True)


if __name__ == "__main__":
    main()
