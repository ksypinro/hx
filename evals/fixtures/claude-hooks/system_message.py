#!/usr/bin/env python3
# PostToolUse: a note for the person (systemMessage) and one for the model.
import json
import sys

json.load(sys.stdin)
print(json.dumps({"systemMessage": "formatted with the house style",
                  "hookSpecificOutput": {"hookEventName": "PostToolUse",
                                         "additionalContext": "the file was reformatted"}}))
