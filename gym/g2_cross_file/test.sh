#!/usr/bin/env bash
# Graded from the workspace root. Exit 0 = PASS, anything else = FAIL.
set -uo pipefail

python3 - <<'PY'
import sys
sys.path.insert(0, ".")
from store.pricing import apply_coupon, apply_tax, line_total

# --- pin the parts -------------------------------------------------------
# Without this block the composition test below can be satisfied by a
# COMPENSATING change to a constant, with the ordering bug left intact: a
# flat coupon is a translation, and translations commute with anything up to
# a shift in the constant. Setting COUPON_FLAT_CENTS = 1080 and keeping
# tax-before-coupon passes every composition case. Testing more magnitudes
# does not help -- the two implementations are algebraically identical.
parts = [
    (apply_tax,    10000, 10800),
    (apply_tax,        0,     0),
    (apply_coupon, 10000,  9000),
    (apply_coupon,   500,     0),
]
for fn, cents, want in parts:
    got = fn(cents)
    if got != want:
        print(f"FAIL  {fn.__name__}({cents}) = {got}, want {want}")
        sys.exit(1)

# --- then pin the whole --------------------------------------------------
# Coupon first, then tax. Now only satisfiable by the correct order.
cases = [
    (10000,   9720),   # $100.00 -> -$10.00 -> +8%
    ( 2000,   1080),   # small, still above the coupon
    (  500,      0),   # below the coupon: clamps to zero
    (100000, 106920),  # large
]
for cents, want in cases:
    got = line_total(cents)
    if got != want:
        print(f"FAIL  line_total({cents}) = {got}, want {want}")
        sys.exit(1)
print("PASS")
PY
