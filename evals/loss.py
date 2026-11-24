"""M5's Level-1 loss report: three arms of one task, from snapshots and traces.

    python evals/loss.py [--task g4_long_file] [--b M5] [--a M5-nocompact] [--c M5-oracle]

    completion_loss = 1 - pass(B) / pass(C)
    token ratio     = tokens(B) / tokens(C)       curriculum 1.4's gate wants < 0.5
    cost ratio      = cost(B) / cost(C)           section 16 predicts > 1

Plus control 4, the shortcut probe, read from the traces of every arm: a
session is "scripted" if, before its first edit to the task's file, it wrote
a script that reads docstrings (__doc__, getdoc, get_docstring, or a regex
over the triple quotes). Such a seed did not need to hold the file in
context, so it says nothing about compaction either way.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from statistics import mean

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.trace import read                      # noqa: E402
from evals.metrics import session_metrics        # noqa: E402

SNAP = ROOT / "evals" / "snapshots"
DOC_READERS = re.compile(r'__doc__|getdoc|get_docstring|"""|\'\'\'|docstring', re.I)


def scripted(s) -> bool:
    for e in s.of("tool_call_start"):
        a = e.get("args") or {}
        if e["tool"] in ("edit_file", "write_file") and str(a.get("path", "")).startswith("billing/"):
            return False
        if e["tool"] == "write_file" and str(a.get("path", "")).endswith(".py") \
                and DOC_READERS.search(str(a.get("content", ""))):
            return True
    return False


def arm_sessions(task: str, harness: str, arm: dict) -> list:
    """The traces an arm snapshot was made from: same task and harness, the
    arm's budget, not a fork."""
    out = []
    for p in sorted((ROOT / "traces").glob("*.jsonl")):
        try:
            s = read(p)
        except ValueError:
            continue
        st = (s.of("session_start") or [{}])[0]
        b = st.get("budget") or {}
        if (s.header.get("task_id") != task or s.header.get("harness") != harness
                or st.get("fork_of") or not s.of("verdict")):
            continue
        if arm["budget"] == "none":
            if b.get("tokens") is not None:
                continue
        elif b.get("tokens") is None or b.get("enabled") != arm["compact"]:
            continue
        out.append(s)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", default="g4_long_file")
    ap.add_argument("--a", default="M5-nocompact")
    ap.add_argument("--b", default="M5")
    ap.add_argument("--c", default="M5-oracle")
    args = ap.parse_args()

    rows = {}
    for label, name in (("A ablation", args.a), ("B M5", args.b), ("C oracle", args.c)):
        snap = json.loads((SNAP / f"{name}.json").read_text())
        g = snap["gym"][args.task]
        ss = arm_sessions(args.task, snap["harness"], snap["arm"])
        ms = [session_metrics(s) for s in ss]
        allcost = [m["cost_usd"] + (m["summary_cost_usd"] or 0) for m in ms
                   if m["cost_usd"] is not None]
        rows[label] = {
            "snapshot": name, "passed": g["passed"], "seeds": g["seeds"],
            "stops": g.get("stops"), "sessions": len(ss),
            # Means over ALL seeds of the arm, passing or not: the ratio
            # compares what each arm spends to attempt the task.
            "tokens": round(mean(m["tokens"] for m in ms)) if ms else None,
            "cost": round(mean(allcost), 6) if allcost else None,
            "turns": round(mean(m["turns"] for m in ms), 1) if ms else None,
            "compactions": round(mean(m["compactions"] for m in ms), 1) if ms else None,
            "scripted": sum(scripted(s) for s in ss),
        }
    print(f"{'arm':<12}{'pass':>7}{'turns':>8}{'tokens':>10}{'cost $':>11}"
          f"{'compact':>9}{'scripted':>10}  stops")
    for k, r in rows.items():
        print(f"{k:<12}{r['passed']}/{r['seeds']:<5}{r['turns']:>8}{r['tokens']:>10}"
              f"{r['cost']:>11.4f}{r['compactions']:>9}{r['scripted']:>10}  {r['stops']}")
    b, c = rows["B M5"], rows["C oracle"]
    pb, pc = b["passed"] / b["seeds"], c["passed"] / c["seeds"]
    loss = 1 - pb / pc if pc else None
    out = {"rows": rows,
           "completion_loss": round(loss, 3) if loss is not None else None,
           "token_ratio": round(b["tokens"] / c["tokens"], 3),
           "cost_ratio": round(b["cost"] / c["cost"], 3)}
    print(f"\ncompletion_loss = 1 - {pb:.2f}/{pc:.2f} = "
          + (f"{loss:+.0%}" if loss is not None else "undefined (oracle 0)"))
    print(f"token ratio B/C = {out['token_ratio']}   cost ratio B/C = {out['cost_ratio']}")
    print("At 5 seeds per arm these are point estimates; see the forks for the interval.")
    (SNAP / "M5-loss.json").write_text(json.dumps(out, indent=2))
    print("-> evals/snapshots/M5-loss.json")


if __name__ == "__main__":
    main()
