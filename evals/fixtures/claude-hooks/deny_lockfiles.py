#!/usr/bin/env python3
# PreToolUse on Edit|Write: deny edits to lock files, as JSON.
import json
import sys

d = json.load(sys.stdin)
path = d.get("tool_input", {}).get("file_path", "")
if path.endswith(".lock"):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": f"{path.rsplit('/', 1)[-1]} is generated; run the package manager"}}))
