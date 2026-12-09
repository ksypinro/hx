#!/usr/bin/env python3
# PreToolUse: ask before anything touches a file named like a config.
import json
import sys

d = json.load(sys.stdin)
if "config" in json.dumps(d.get("tool_input", {})):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "ask",
        "permissionDecisionReason": "config files need a second look"}}))
