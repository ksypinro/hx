"""M8: the cold-start measurement. LIVE -- costs money (~$0.01 per seed).

Curriculum 3.1: "How many turns does shift N+1 burn before producing useful
work? Measure it." G6 runs through the loop with every shift capped at
--shift-turns (default 6), so context deaths happen mid-feature, and each
shift's cold start -- turns before its first edit to source -- is read from
the run traces. The snapshot carries the hash of the shift prompt and the
brief template: change either, and test_cold_start.py fails until this is
re-run, because a measurement is evidence about the text it was taken with.

    HX_ROUTE_PROVIDER=Wafer .venv/bin/python -m evals.cold_start --seeds 3
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import config                         # noqa: E402
from core.model import build                    # noqa: E402
from core.trace import digest                   # noqa: E402
from evals.run import Arm, run_once             # noqa: E402
from workflows.coder import BRIEF, INVARIANT    # noqa: E402

SNAP = ROOT / "evals" / "snapshots" / "cold-start-M8.json"
G6 = ROOT / "gym" / "g6_mini_build"


async def main_(seeds: int, shift_turns: int, brief: bool) -> dict:
    model = build()
    rows = []
    for s in range(seeds):
        r = await run_once(G6, model, config.PROVIDER, Arm(shift_turns=shift_turns, brief=brief))
        m = r["metrics"]
        print(f"  seed {s}  {'PASS' if r['passed'] else 'FAIL'}  stop={r['stop_reason']}  "
              f"windows={m['windows']}  cold_start max={m['cold_start_max']} "
              f"missing={m['cold_start_missing']}  ${m.get('cost_usd') or 0:.4f}")
        rows.append({"seed": s, "passed": r["passed"], "stop": r["stop_reason"], "run": r["run"],
                     "windows": m["windows"], "cold_start_max": m["cold_start_max"],
                     "cold_start_mean": m["cold_start_mean"],
                     "cold_start_missing": m["cold_start_missing"],
                     "feature_regressions": m["feature_regressions"],
                     "cost_usd": m.get("cost_usd"), "report": r["report"]})
    cs = [r["cold_start_max"] for r in rows if r["cold_start_max"] is not None]
    return {"prompt_sha": digest(INVARIANT + BRIEF), "model": model.name,
            "route": config.ROUTE_PROVIDER or None, "shift_turns": shift_turns,
            "brief": brief, "seeds": seeds,
            "passed": sum(r["passed"] for r in rows),
            "cold_start_max": max(cs) if cs else None,
            "cold_start_missing": sum(r["cold_start_missing"] for r in rows),
            "rows": rows}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=3)
    ap.add_argument("--shift-turns", type=int, default=6)
    ap.add_argument("--brief", default="on", choices=["on", "off"])
    ap.add_argument("--label", default="M8",
                    help="snapshot name: cold-start-<label>.json. test_cold_start.py's gate "
                         "reads M8's; a later milestone re-measures under its own label (M9: "
                         "the brief's quoted parts are marked as data)")
    a = ap.parse_args()
    snap = asyncio.run(main_(a.seeds, a.shift_turns, a.brief == "on"))
    out = (SNAP.with_name(f"cold-start-{a.label}.json") if a.brief == "on"
           else SNAP.with_name(f"cold-start-{a.label}-nobrief.json"))
    out.write_text(json.dumps(snap, indent=1))
    print(f"cold_start_max {snap['cold_start_max']} · missing {snap['cold_start_missing']} · "
          f"passed {snap['passed']}/{snap['seeds']}\nsnapshot -> {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
