#!/usr/bin/env python3
# UserPromptSubmit: block a prompt that pastes a key.
import json
import re
import sys

d = json.load(sys.stdin)
if re.search(r"sk-[A-Za-z0-9]{8,}", d.get("prompt", "")):
    print(json.dumps({"decision": "block", "reason": "the prompt contains an API key; remove it"}))
else:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                             "additionalContext": "Ticket: HX-1234"}}))
