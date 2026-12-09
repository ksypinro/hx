#!/usr/bin/env python3
# PermissionRequest: answer for the person -- allow ls, say nothing otherwise.
import json
import sys

d = json.load(sys.stdin)
cmd = d.get("tool_input", {}).get("command", "")
if d.get("tool_name") == "Bash" and cmd.startswith("ls"):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest",
                                             "decision": {"behavior": "allow"}}}))
