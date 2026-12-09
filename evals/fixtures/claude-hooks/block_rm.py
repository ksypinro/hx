#!/usr/bin/env python3
# PreToolUse on Bash: refuse rm -rf, with the reason on stderr (exit 2).
import json
import sys

d = json.load(sys.stdin)
cmd = d.get("tool_input", {}).get("command", "")
if d.get("tool_name") == "Bash" and "rm -rf" in cmd:
    print("rm -rf is not allowed in this repository", file=sys.stderr)
    sys.exit(2)
sys.exit(0)
