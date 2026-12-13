#!/usr/bin/env python3
# Stop, in Claude Code's hook format: the agent may not finish while the
# project's tests fail. "decision": "block" sends it back to work, with the
# reason as its next instruction.
import json
import os
import subprocess
import sys

d = json.load(sys.stdin)
if d.get("stop_hook_active"):
    sys.exit(0)
r = subprocess.run([sys.executable, "-m", "unittest", "-q"], cwd=os.environ["CLAUDE_PROJECT_DIR"],
                   capture_output=True, text=True)
if r.returncode:
    print(json.dumps({"decision": "block",
                      "reason": "The tests still fail. Fix them before you stop:\n" + r.stderr[-300:]}))
