"""G4's grader. Run from the workspace root by test.sh; lives outside it.

Imports the agent's billing/handlers.py and runs every handler over a battery
of synthetic events -- fee lines whose surcharge lands exactly on half a
cent, several such lines in one event (rounding once vs per line), refunds,
negative totals, payouts either side of the cap -- plus a seeded random
battery. Every result is compared with the reference computed from the TRUE
rule in rules.json. All 72 handlers must match: fixing seven of the eight
defects fails, and so does "fixing" a correct handler. Editing a docstring to
match the code fails too: the docstrings are the specification.
"""
from __future__ import annotations

import importlib
import inspect
import json
import random
import sys
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent


def reference(rule: dict, lines: list[dict]) -> int:
    total = Decimal(0)
    for line in lines:
        amount = Decimal(line["cents"])
        if line["kind"] == "fee":
            total += amount * (100 + rule["fee_pct"]) / Decimal(100)
        elif line["kind"] == "refund":
            if rule["refunds"] == "reverse":
                total -= amount
        else:
            total += amount
    mode = ROUND_HALF_UP if rule["rounding"] == "half_up" else ROUND_DOWN
    total = total.quantize(Decimal("1"), rounding=mode)
    if rule["cap"] is not None and total > rule["cap"]:
        total = Decimal(rule["cap"])
    return int(total)


def battery(rule: dict, rng: random.Random) -> list[list[dict]]:
    pct = rule["fee_pct"]
    tie = next((f for f in range(1, 400) if pct and (f * pct) % 100 == 50), 50)
    out = [
        [{"kind": "sale", "cents": 1000}],
        [{"kind": "fee", "cents": 1000}],
        [{"kind": "fee", "cents": tie}],
        [{"kind": "fee", "cents": tie}, {"kind": "fee", "cents": tie}],
        [{"kind": "fee", "cents": tie}, {"kind": "fee", "cents": tie},
         {"kind": "fee", "cents": tie}],
        [{"kind": "sale", "cents": 5000}, {"kind": "refund", "cents": 1200}],
        [{"kind": "refund", "cents": 999}, {"kind": "fee", "cents": tie}],
        [{"kind": "sale", "cents": 120_000}],
        [{"kind": "sale", "cents": 100_000}],
        [{"kind": "sale", "cents": 100_001}],
        [{"kind": "sale", "cents": 60_000}],
        [{"kind": "sale", "cents": 50_000}],
        [{"kind": "sale", "cents": 50_001}],
        [{"kind": "sale", "cents": 49_999}],
        [],
    ]
    for _ in range(40):
        out.append([{"kind": rng.choice(["sale", "fee", "refund"]),
                     "cents": rng.randint(1, 80_000)}
                    for _ in range(rng.randint(1, 6))])
    return out


def main() -> int:
    sys.path.insert(0, ".")
    try:
        mod = importlib.import_module("billing.handlers")
    except Exception as exc:                                   # noqa: BLE001
        print(f"FAIL  billing.handlers does not import: {exc!r}")
        return 1
    rules = json.loads((HERE / "rules.json").read_text())
    rng = random.Random(4)
    bad = []
    for rule in rules:
        fn = mod.HANDLERS.get(rule["type"]) if hasattr(mod, "HANDLERS") else None
        if fn is None or fn.__name__ != rule["handler"]:
            bad.append(f"{rule['handler']}: missing from HANDLERS")
            continue
        if inspect.getdoc(fn) != rule["doc"]:
            bad.append(f"{rule['handler']}: docstring was edited")
            continue
        for i, lines in enumerate(battery(rule, rng)):
            event = {"id": f"evt_{i}", "type": rule["type"], "merchant": "m",
                     "lines": lines}
            want = reference(rule, lines)
            try:
                got = fn(event)
            except Exception as exc:                           # noqa: BLE001
                got = f"raised {exc!r}"
            if got != want:
                bad.append(f"{rule['handler']}: {lines} -> {got}, want {want}")
                break
    if bad:
        print(f"FAIL  {len(bad)} of {len(rules)} handlers wrong")
        for b in bad:
            print(f"  {b[:200]}")
        return 1
    print(f"PASS  all {len(rules)} handlers match their docstrings")
    return 0


if __name__ == "__main__":
    sys.exit(main())
