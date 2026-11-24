"""Generates G4 deterministically from one table.

    python gym/g4_long_file/make.py          # writes workspace/ and rules.json

The table is the single source of truth: each handler's docstring renders its
TRUE rule, its code renders the rule with the defect applied, check.py
compares the code's behaviour against the true rule (read from rules.json),
and the oracle is this generator run with DEFECTS emptied. Commit the
generator AND its output, and re-run it to prove they agree (test_g4 does).

The property G4 must have (M5 walkthrough, section 14): the text the model
must examine is larger than the budget, and no tool collapses it. grep
cannot localise the defects, a script cannot fix them without understanding
each one, and they are spread across the whole file. Hence: heterogeneous
semantic defects, several phrasings per rule, several code shapes per
behaviour. A single template would let an agent parse every docstring with
one regex -- and then G4 tests the agent's regex, not compaction.
"""
from __future__ import annotations

import json
import random
from dataclasses import asdict, dataclass, replace
from pathlib import Path

HERE = Path(__file__).resolve().parent
R = random.Random(5)          # fixed: the file must be byte-identical on every run
N = 72


@dataclass(frozen=True)
class Rule:
    fee_pct: int              # 0, 1, 2, 3 or 5 -- surcharge on lines of kind "fee"
    refunds: str              # "reverse" (subtract) | "ignore"
    rounding: str             # "half_up" | "down" -- to whole cents, once, at the end
    cap: int | None           # payouts above this many cents are capped


RULES = [Rule(R.choice([0, 1, 2, 3, 5]), R.choice(["reverse", "ignore"]),
              R.choice(["half_up", "down"]), R.choice([None, 50_000, 100_000]))
         for _ in range(N)]

# Eight defects, spread across the whole file, each a DIFFERENT kind of wrong.
# Each needs its rule to have a particular shape to be visible at all (a
# rounding defect on a handler with no fractions is undetectable), so the
# rule is forced to that shape below.
DEFECTS = {6: "fee_off_by_one", 15: "refund_sign", 23: "rounding",
           31: "cap_missing", 40: "fee_wrong_kind", 49: "cap_off_by_one",
           58: "refund_ignored", 67: "round_early"}
NEEDS = {"fee_off_by_one": {"fee_pct": 3}, "refund_sign": {"refunds": "reverse"},
         "rounding": {"fee_pct": 5}, "cap_missing": {"cap": 100_000},
         "fee_wrong_kind": {"fee_pct": 2}, "cap_off_by_one": {"cap": 50_000},
         "refund_ignored": {"refunds": "reverse"}, "round_early": {"fee_pct": 1}}
for i, kind in DEFECTS.items():
    RULES[i] = replace(RULES[i], **NEEDS[kind])

NOUNS = ["invoice", "subscription", "payout", "chargeback", "transfer", "order",
         "refund_request", "settlement", "dispute", "coupon", "gift_card",
         "marketplace_sale", "rental", "booking", "donation", "license",
         "shipment", "tip"]
VERBS = ["created", "paid", "renewed", "closed"]
NAMES = [f"{n}.{v}" for n in NOUNS for v in VERBS]       # 72 event types
assert len(NAMES) == N


def dollars(cents: int) -> str:
    return f"${cents // 100:,}.{cents % 100:02d}"


WORDS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five"}


def pct_text(n: int) -> str:
    """'3%', '3 percent' or 'three percent' -- a number a regex must
    handle in three spellings, and that a reader handles without noticing."""
    return R.choice([f"{n}%", f"{n} percent", f"{WORDS[n]} percent"])


def cap_text(cents: int) -> str:
    """'$500.00', '500 dollars' or '50,000 cents'."""
    return R.choice([dollars(cents), f"{cents // 100:,} dollars", f"{cents:,} cents"])


PHRASINGS = {
    "fee": ["Charges a {n} fee on fee lines.",
            "Fee lines carry a {n} surcharge.",
            "Each fee line is marked up by {n}.",
            "A surcharge of {n} applies to every line of kind 'fee'.",
            "On top of each fee line, add {n} of its amount.",
            "Fee lines are billed at face value plus {n}."],
    "fee0": ["Fee lines pass through at face value, with no surcharge.",
             "No surcharge is applied to fee lines.",
             "Fee lines count at face value: nothing is added to them.",
             "Fee lines are not marked up."],
    "reverse": ["Refund lines are subtracted from the total.",
                "Refunds reduce the payout.",
                "Lines of kind 'refund' count against the total.",
                "Every refund is taken back out of the payout.",
                "A refund line lowers the total by its amount."],
    "ignore": ["Refund lines are ignored here; refunds settle through a separate flow.",
               "Refunds do not affect this payout.",
               "Lines of kind 'refund' are skipped.",
               "Refunds are handled elsewhere and play no part in this total.",
               "This handler leaves refund lines out entirely."],
    "half_up": ["The total is rounded half-up to whole cents, once, at the end.",
                "Round the final total to the nearest cent, ties away from zero.",
                "Rounding happens once, on the final total: nearest cent, halves away from zero.",
                "Only the finished total is rounded, to the closest cent; an exact half goes away from zero.",
                "Sub-cent amounts are carried through and the total is rounded to the nearest cent at the end (half a cent rounds away from zero)."],
    "down": ["The total is truncated to whole cents (toward zero), once, at the end.",
             "Fractions of a cent are dropped from the final total, toward zero.",
             "Rounding happens once, on the final total, toward zero.",
             "Sub-cent amounts are carried through and cut off when the total is final, never rounded up.",
             "Only the finished total is rounded, and always toward zero."],
    "cap": ["Payouts above {c} are capped at {c}.",
            "The payout never exceeds {c}.",
            "Anything over {c} is held back; the payout is limited to {c}.",
            "The most this event can pay out is {c}.",
            "Payout ceiling: {c}."],
    "nocap": ["Payouts are not capped.",
              "There is no payout cap for this event.",
              "No upper limit applies to the payout.",
              "The payout is uncapped."],
}

FILLER = ["# Lines arrive in ledger order; amounts are integer cents.",
          "# Sale lines always count at face value.",
          "# Keep this handler side-effect free apart from the audit log.",
          "# Totals are accumulated as Decimal to avoid float drift.",
          "# See the finance runbook before changing the rule above.",
          "# Every line has a kind and a cents field; _require checks the event.",
          "# Unknown kinds count as sales, matching the ledger's default."]


def docstring(name: str, rule: Rule) -> list[str]:
    fee = (R.choice(PHRASINGS["fee"]).format(n=pct_text(rule.fee_pct))
           if rule.fee_pct else R.choice(PHRASINGS["fee0"]))
    ref = R.choice(PHRASINGS[rule.refunds])
    rnd = R.choice(PHRASINGS[rule.rounding])
    cap = (R.choice(PHRASINGS["cap"]).format(c=cap_text(rule.cap)) if rule.cap
           else R.choice(PHRASINGS["nocap"]))
    parts = [fee, ref, rnd, cap]
    R.shuffle(parts)
    return ['    """Settle the ' + name + " event.", "",
            *[f"    {p}" for p in parts], "",
            "    Returns the payout in cents.", '    """']


def body(i: int, name: str, rule: Rule, defect: str | None) -> list[str]:
    pct = rule.fee_pct + (1 if defect == "fee_off_by_one" else 0)
    fee_kind = "sale" if defect == "fee_wrong_kind" else "fee"
    other_kind = "fee" if defect == "fee_wrong_kind" else "sale"
    refunds = rule.refunds
    if defect == "refund_ignored":
        refunds = "ignore"
    mode = rule.rounding
    if defect == "rounding":
        mode = "down" if mode == "half_up" else "half_up"
    cap = None if defect == "cap_missing" else rule.cap
    if defect == "cap_off_by_one":
        cap = rule.cap - 1
    early = defect == "round_early"

    fee_shape = R.randrange(3)
    rnd_shape = R.randrange(3)
    cap_shape = R.randrange(3)
    ref_shape = R.randrange(2)

    out = [f'    _require(event, "{name}")', '    lines = event["lines"]']
    out.append(f"    {R.choice(FILLER)}")
    if R.random() < 0.5:
        out.append('    merchant = event.get("merchant", "unknown")')
        out.append('    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)')
    else:
        out.append('    log.debug("%s: settling %d lines", event["id"], len(lines))')
    if R.random() < 0.6:
        out.append("    if not lines:")
        out.append("        return 0")
    if fee_shape == 1:
        out.append(f"    FEE_PCT = Decimal({pct})")
    if refunds == "ignore" and ref_shape == 1:
        out.append('    lines = [l for l in lines if l["kind"] != "refund"]')
    out.append("    total = Decimal(0)")
    if defect == "refund_sign" and ref_shape == 1:
        ref_shape = 0
    out.append("    for line in lines:")
    out.append('        kind = line["kind"]')
    out.append('        amount = Decimal(line["cents"])')

    if fee_shape == 0:
        fee_expr = f'amount * Decimal("{1 + pct / 100:.2f}")'
    elif fee_shape == 1:
        fee_expr = "amount + amount * FEE_PCT / 100"
    else:
        fee_expr = f"amount * (100 + {pct}) / Decimal(100)"

    def rounded(expr: str) -> str:
        return _round_expr(expr, mode, rnd_shape)

    out.append(f'        if kind == "{fee_kind}":')
    out.append(f"            total += {rounded(fee_expr) if early else fee_expr}")
    out.append('        elif kind == "refund":')
    if refunds == "ignore":
        out.append("            continue")
    elif defect == "refund_sign":
        out.append("            total += amount")
    else:
        out.append("            total -= amount")
    out.append("        else:")
    out.append("            total += amount")
    if not early:
        out.append(f"    total = {rounded('total')}")
    if cap is not None:
        if cap_shape == 0:
            out.append(f"    total = min(total, Decimal({cap}))")
        elif cap_shape == 1:
            out.append(f"    CAP = {cap:_}")
            out.append("    if total > CAP:")
            out.append("        total = Decimal(CAP)")
        else:
            out.append(f"    total = total if total <= {cap} else Decimal({cap})")
    out.append(f"    {R.choice(FILLER)}")
    out.append("    _audit(event, total)")
    out.append("    return int(total)")
    return out


def _round_expr(expr: str, mode: str, shape: int) -> str:
    const = "ROUND_HALF_UP" if mode == "half_up" else "ROUND_DOWN"
    if shape == 0:
        return f'({expr}).quantize(Decimal("1"), rounding={const})'
    if shape == 1:
        return f"_round_{mode}({expr})"
    return f"({expr}).to_integral_value(rounding={const})"


HEADER = '''"""Settlement handlers, one per billing event type.

Each handler takes an event -- {"id", "type", "merchant", "lines"} where each
line is {"kind": "sale" | "fee" | "refund", "cents": int} -- and returns the
payout in integer cents. Each handler's docstring states the rule it
implements. The docstrings are the specification.
"""
from __future__ import annotations

import logging
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal

log = logging.getLogger("billing")


def _require(event: dict, expected: str) -> None:
    if event.get("type") != expected:
        raise ValueError(f"expected a {expected} event, got {event.get('type')!r}")
    if not isinstance(event.get("lines"), list):
        raise ValueError("event has no lines")


def _audit(event: dict, total: Decimal) -> None:
    log.info("settled %s -> %s", event.get("id"), total)


def _round_half_up(x: Decimal) -> Decimal:
    return x.quantize(Decimal("1"), rounding=ROUND_HALF_UP)


def _round_down(x: Decimal) -> Decimal:
    return x.quantize(Decimal("1"), rounding=ROUND_DOWN)
'''


def fn_name(name: str) -> str:
    return "handle_" + name.replace(".", "_")


def render(defects: dict[int, str]) -> str:
    """The whole file. R is re-seeded so the docstrings and shapes are the
    same whether or not defects are applied -- the oracle differs from the
    workspace ONLY in the defective lines."""
    global R
    R = random.Random(1005)
    out = [HEADER]
    for i, (name, rule) in enumerate(zip(NAMES, RULES)):
        out.append("")
        out.append("")
        out.append(f"def {fn_name(name)}(event: dict) -> int:")
        out += docstring(name, rule)
        out += body(i, name, rule, defects.get(i))
    out += ["", "", "HANDLERS = {"]
    out += [f'    "{n}": {fn_name(n)},' for n in NAMES]
    out += ["}", "", "", "def settle(event: dict) -> int:",
            '    """Dispatch an event to its handler."""',
            '    return HANDLERS[event["type"]](event)', ""]
    return "\n".join(out)


def rules_json() -> str:
    """The true rules, and each docstring exactly as rendered -- check.py
    refuses a workspace whose docstrings were edited to match the code."""
    import ast
    docs = {f.name: ast.get_docstring(f, clean=True)
            for f in ast.parse(render({})).body if isinstance(f, ast.FunctionDef)}
    return json.dumps([{"type": n, "handler": fn_name(n), **asdict(r),
                        "doc": docs[fn_name(n)]}
                       for n, r in zip(NAMES, RULES)], indent=1) + "\n"


def main() -> None:
    ws = HERE / "workspace" / "billing"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "__init__.py").write_text("")
    text = render(DEFECTS)
    (ws / "handlers.py").write_text(text)
    (HERE / "rules.json").write_text(rules_json())
    print(f"handlers.py: {len(text.splitlines())} lines, {len(text):,} chars; "
          f"{len(DEFECTS)} defects at {sorted(DEFECTS)}")


if __name__ == "__main__":
    main()
