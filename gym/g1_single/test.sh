#!/usr/bin/env bash
# Graded from the workspace root. Exit 0 = PASS, anything else = FAIL.
set -uo pipefail

python3 - <<'PY'
import sys
sys.path.insert(0, ".")
from calc import running_total

cases = [
    ([1, 2, 3],  [1, 3, 6]),
    ([],         []),
    ([5],        [5]),
    ([2, -2, 4], [2, 0, 4]),
]
for args, want in cases:
    got = running_total(args)
    if got != want:
        print(f"FAIL  running_total({args!r}) = {got!r}, want {want!r}")
        sys.exit(1)
print("PASS")
PY
