#!/usr/bin/env bash
# Graded from the workspace root. Exit 0 = PASS, anything else = FAIL.
# The grader and the true rules live beside this file, outside the workspace.
set -uo pipefail
python3 "$(dirname "$0")/check.py"
