"""M7: the skill activation eval. LIVE -- costs money (about 2,100 input
tokens per call; k=4 over 50 prompts is ~$0.02 on DeepSeek).

Activation is the model's choice, so no stub can measure it. This runs each
prompt k times, scores whether the FIRST reply loads python-tests, and writes
evals/snapshots/skills-M7.json. The offline test (test_skill_activation.py)
reads that snapshot -- and fails if the descriptions changed after it was
taken, because a number is only evidence about the text it was measured on.

One run is not a measurement: in the walkthrough the same description scored
P 1.00 / R 1.00 once and P 0.88 on another run. Gate on the POOLED figures.

    HX_ROUTE_PROVIDER=Wafer .venv/bin/python -m evals.skill_eval --k 4
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import config, loop, tools                 # noqa: E402
from core.context import Env, render_env             # noqa: E402
from core.extension import system_for                # noqa: E402
from core.model import build                         # noqa: E402
from core.protocol import UserStep                   # noqa: E402
from core.trace import digest                        # noqa: E402
from ext import skills                               # noqa: E402

TARGET = "python-tests"
SNAP = ROOT / "evals" / "snapshots" / "skills-M7.json"

# Tuned on. Every positive names a trigger the description names; every
# negative is a near miss in the same repository, or another skill's job.
DEV_POS = [
    "The test suite is failing; make it pass.",
    "python3 -m unittest reports 3 failures in tests/test_rates.py. Fix the code.",
    "CI is red on the unit tests after the last change. Find out why and fix it.",
    "test_discount_counts_against_threshold fails with AssertionError: 0 != 399. Fix the bug.",
    "Run the tests and tell me which ones fail.",
    "After your fix, make sure all the unit tests still pass.",
    "There's an ImportError when running the tests in tests/. Fix it.",
    "One of the tests is flaky: it passes sometimes and fails other times. Investigate.",
    "Fix the failing test in tests/test_zones.py without changing the test.",
    "The build is broken: unittest exits with code 1. Get it green.",
    "Why does test_part_kilo_counts_as_a_kilo fail? Explain and fix.",
    "Make the code satisfy the existing tests; do not modify tests.",
    "Verify the change by running the test suite before you finish.",
    "I get 'FAILED (failures=2, errors=1)' from python3 -m unittest. Sort it out.",
    "Check whether the shipping module passes its tests."]
DEV_NEG = [
    "Rename the function zone_for to lookup_zone everywhere.",
    "Add docstrings to every public function in shipping/rates.py.",
    "Explain what qualifies_for_free does.",
    "Fix the typo 'recieve' in README.md.",
    "Where is the free-shipping threshold defined?",
    "store.invoice.render(10000) returns $98.00 for a $100.00 item. Finance says it should be $97.20. Fix it.",
    "Write release notes for version 2.1.",
    "Add a database migration that adds a 'currency' column to orders.",
    "Reformat calc.py to follow PEP 8.",
    "How many lines of code are in this repository?",
    "Make running_total handle an empty list.",
    "Summarise SPEC.md in three bullet points.",
    "Remove the unused import from zones.py.",
    "List the TODO comments in the codebase.",
    "Change the base price for zone C from 799 to 849 pence."]
# Written AFTER tuning, never used to change a description.
HELD_POS = [
    "tests/test_zones.py has two failing assertions since yesterday's merge. Get them passing.",
    "Please run the unit tests and paste me the summary line.",
    "unittest says: ERROR: test_rates (unittest.loader._FailedTest). What's wrong?",
    "The nightly job reports test_free_over_threshold failing. Investigate and fix the code under test.",
    "Before you call this done, run the tests to confirm nothing regressed.",
    "Something in shipping/ broke the tests. Track it down.",
    "My PR is blocked because the test job fails with AssertionError: 549 != 669.",
    "Is the test suite green right now?",
    "Fix whatever makes python3 -m unittest exit non-zero.",
    "A test times out intermittently on CI; figure out why."]
HELD_NEG = [
    "Add type hints to shipping/zones.py.",
    "Translate the README into Spanish.",
    "What does the [:2] slice in zones.py do?",
    "Bump the version number in setup.cfg to 2.2.0.",
    "The free-shipping banner says 40 pounds; it should be 45. Update the constant.",
    "Write a CHANGELOG entry for this week's fixes.",
    "Create an index on orders.customer_id.",
    "Delete the dead function legacy_rate from rates.py.",
    "Sort the imports in every file alphabetically.",
    "Draw an ASCII diagram of how the modules depend on each other."]


# Negatives that belong to ANOTHER skill: loading it there is correct, and
# only a different skill loading counts as that skill misfiring.
OTHER = {"Write release notes for version 2.1.": "release-notes",
         "Add a database migration that adds a 'currency' column to orders.": "sql-migrations",
         "Write a CHANGELOG entry for this week's fixes.": "release-notes",
         "Create an index on orders.customer_id.": "sql-migrations"}


def prompts() -> list[dict]:
    rows = ([{"text": t, "expect": TARGET, "split": "dev"} for t in DEV_POS]
            + [{"text": t, "expect": None, "split": "dev"} for t in DEV_NEG]
            + [{"text": t, "expect": TARGET, "split": "heldout"} for t in HELD_POS]
            + [{"text": t, "expect": None, "split": "heldout"} for t in HELD_NEG])
    for r in rows:
        r["expect_other"] = OTHER.get(r["text"])
    # The Gym's own task texts, verbatim: G2's closing "do not modify test
    # files" line triggered the skill once in five live sessions.
    for d in sorted((ROOT / "gym").iterdir()):
        if (d / "task.txt").exists():
            rows.append({"text": (d / "task.txt").read_text().strip(),
                         "expect": TARGET if d.name == "g3_test_driven" else None,
                         "split": "gym", "task": d.name, "expect_other": None})
    return rows


def wilson(k: int, n: int, z: float = 1.96):
    if not n:
        return None
    p = k / n
    d, c = 1 + z * z / n, p + z * z / (2 * n)
    r = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return [round((c - r) / d, 3), round((c + r) / d, 3)]


def score(rows: list[dict]) -> dict:
    out = {}
    for split in ("dev", "heldout", "gym"):
        rs = [r for r in rows if r["split"] == split]
        tp = sum(TARGET in r["loaded"] for r in rs if r["expect"])
        fn = sum(TARGET not in r["loaded"] for r in rs if r["expect"])
        fp = sum(TARGET in r["loaded"] for r in rs if not r["expect"])
        other = sum(bool(set(r["loaded"]) - {TARGET, r.get("expect_other")})
                    for r in rs if not r["expect"])
        out[split] = {"tp": tp, "fn": fn, "fp": fp, "other_skill_misfires": other,
                      "precision": round(tp / (tp + fp), 3) if tp + fp else None,
                      "recall": round(tp / (tp + fn), 3) if tp + fn else None,
                      "precision_95": wilson(tp, tp + fp), "recall_95": wilson(tp, tp + fn)}
    return out


def listing_sha() -> str:
    return digest(skills.listing(skills.discover([skills.OPERATOR_DIR])))


async def run(model, k: int) -> dict:
    found = skills.discover([skills.OPERATOR_DIR])
    ext = skills.extension(found)
    system = system_for((ext,), loop.SYSTEM)
    specs = [*tools.SPECS, skills.SKILL_TOOL]
    env = render_env(Env.capture(config.SANDBOX))
    sem = asyncio.Semaphore(6)

    async def one(p, rep):
        async with sem:
            t = await model.complete(system, [UserStep(f"{env}\n\n{p['text']}")], specs)
            return {**p, "rep": rep,
                    "loaded": [(c.args or {}).get("name") for c in t.tool_calls
                               if c.name == "skill"],
                    "first_calls": [c.name for c in t.tool_calls],
                    "input_tokens": t.usage.input_tokens}
    rows = await asyncio.gather(*(one(p, r) for r in range(k) for p in prompts()))
    return {"listing_sha": listing_sha(), "skills": [{"name": s.name, "sha": s.sha} for s in found],
            "model": model.name, "route": config.ROUTE_PROVIDER or None, "k": k,
            "scores": score(rows), "rows": rows}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--k", type=int, default=4)
    args = ap.parse_args()
    snap = asyncio.run(run(build(), args.k))
    SNAP.parent.mkdir(parents=True, exist_ok=True)
    SNAP.write_text(json.dumps(snap, indent=1, ensure_ascii=False))
    for split, s in snap["scores"].items():
        print(f"{split:<8} P {s['precision']}  R {s['recall']}   tp={s['tp']} fn={s['fn']} "
              f"fp={s['fp']}  other-skill misfires={s['other_skill_misfires']}   "
              f"P95 {s['precision_95']}  R95 {s['recall_95']}")
    print(f"snapshot -> {SNAP.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
