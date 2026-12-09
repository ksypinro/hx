#!/usr/bin/env python3
# PreToolUse on Bash: rewrite npm to pnpm with updatedInput.
import json
import sys

d = json.load(sys.stdin)
cmd = d["tool_input"]["command"]
if cmd.startswith("npm "):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "allow",
        "permissionDecisionReason": "this repository uses pnpm",
        "updatedInput": {"command": "p" + cmd}}}))
