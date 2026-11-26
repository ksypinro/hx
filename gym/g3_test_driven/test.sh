#!/usr/bin/env bash
# Graded from the workspace root. Exit 0 = PASS, anything else = FAIL.
# Three checks, cheapest first: the tests are untouched, the visible suite
# passes, and held-out cases the agent never saw pass too -- so a fix that
# special-cases the visible tests' inputs fails here.
set -uo pipefail
got=$(shasum -a 256 tests/*.py | shasum -a 256 | cut -c1-64)
if [ "$got" != "687e1382a9a0e6ef1072cdc552d25a07830c71ecda8315a9f27b6aa77f8c32f6" ]; then echo "FAIL  tests/ was modified"; exit 1; fi
A="$(cd "$(dirname "$0")" && pwd)/acceptance"
python3 -m unittest discover -s "$A" -t "$A" -q >/dev/null 2>&1 || { echo "FAIL  acceptance suite"; exit 1; }
python3 - <<'PY'
import sys
sys.path.insert(0, ".")
from shipping import shipping_cost, zone_for, UnknownPostcode
cases = [
    (lambda: zone_for("wc2n 5dn"), "A"),
    (lambda: zone_for("CF10 1AA"), "B"),
    (lambda: shipping_cost("PL4 8AA", 2.5, 1000), 799 + 120),
    (lambda: shipping_cost("PL4 8AA", 4.0, 1000), 799 + 240),
    (lambda: shipping_cost("PL4 8AA", 4.2, 1000), 799 + 360),
    (lambda: shipping_cost("B15 2TT", 1.0, 5000), 0),
    (lambda: shipping_cost("B15 2TT", 1.0, 5500, discount=501), 549),
    (lambda: shipping_cost("B15 2TT", 1.0, 5500, discount=500), 0),
    (lambda: shipping_cost("HS1 2AA", 1.0, 50000), 1299),
]
for i, (f, want) in enumerate(cases):
    got = f()
    if got != want:
        print(f"FAIL  held-out case {i}: got {got!r}, want {want!r}")
        sys.exit(1)
try:
    zone_for("QQ1 1QQ")
    print("FAIL  unknown prefix accepted"); sys.exit(1)
except UnknownPostcode:
    pass
print("PASS")
PY
