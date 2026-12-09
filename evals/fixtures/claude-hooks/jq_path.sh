#!/bin/sh
# PreToolUse with jq, the most common shape in the wild.
f=$(jq -r '.tool_input.file_path // empty')
case "$f" in
  *.env) echo "no .env edits" >&2; exit 2 ;;
esac
exit 0
