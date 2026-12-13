#!/bin/sh
# Any event: append the event's name to a log in the project, then say nothing.
python3 -c 'import json,sys; print(json.load(sys.stdin)["hook_event_name"])' >> "$CLAUDE_PROJECT_DIR/hook.log"
