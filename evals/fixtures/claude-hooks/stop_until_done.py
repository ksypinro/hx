#!/usr/bin/env python3
# Stop: keep working until DONE exists (decision block + reason).
import json
import os
import sys

d = json.load(sys.stdin)
if not os.path.exists(os.path.join(os.environ["CLAUDE_PROJECT_DIR"], "DONE")):
    print(json.dumps({"decision": "block", "reason": "DONE is missing; create it, then stop"}))
