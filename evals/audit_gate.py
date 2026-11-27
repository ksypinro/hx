"""M7: curriculum 2.4's gate, with hx's own subagent. LIVE -- costs money
(about $0.03 per solo seed, $0.02 per orchestrated seed on DeepSeek).

The task: an AUDIT of G4's billing/handlers.py (2,520 lines, 72 handlers) --
name every handler whose code contradicts its docstring, edit nothing. The
answer key is G4's generator's defect list, so each reply is scored for
precision and recall.

  solo          one agent, read-only tools, G4's 24,576-token budget
  orchestrated  the HARNESS splits the file into six spans at handler
                boundaries; Subagents.fan_out runs six read-only children,
                three at a time; the answers are merged by union

The walkthrough measured this before the build (section 20): orchestrated
recall 0.94 against solo 0.50, -70% tokens, -34% cost. This script is the
same comparison through ext/subagent.py, so the gate re-runs per model.
Its loss half is the Gym's own: `./hx eval all --subagent only --tasks
g2_cross_file` (G2 with every search forced through the child).

    HX_ROUTE_PROVIDER=Wafer .venv/bin/python -m evals.audit_gate --seeds 3
"""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import config, policy, tools                      # noqa: E402
from core.compact import Budget                             # noqa: E402
from core.loop import run_session                           # noqa: E402
from core.model import build                                # noqa: E402
from core.sandbox import Sandbox                            # noqa: E402
from core.trace import Trace, read                          # noqa: E402
from evals.metrics import session_metrics                   # noqa: E402
from ext.subagent import SEARCH_AGENT, Scoped, Subagents, parse_report  # noqa: E402

G4 = ROOT / "gym" / "g4_long_file"
OUT = ROOT / "evals" / "snapshots" / "audit-M7.json"
TASK = """billing/handlers.py holds 72 event handlers. Each handler's docstring states
the rule it implements: the surcharge it applies to fee lines, how it treats
refunds, how it rounds, and the cap it applies to payouts.

Some handlers do not do what their docstring says. Find every one of them.
Do not edit anything: this is an audit. When you are done, reply with one line
per faulty handler, `handle_<name>: <what is wrong>`, and nothing else."""
Q = ("In billing/handlers.py lines {a}-{b} there are {k} handler functions. For each, "
     "compare its code with its docstring: the surcharge on fee lines, refunds, rounding, "
     "and the payout cap. In \"answer\", list ONLY the names of handlers whose code "
     "contradicts their docstring, comma-separated, or \"none\". In \"findings\", one "
     "entry per faulty handler: its line range and what is wrong.")


def truth() -> set[str]:
    spec = importlib.util.spec_from_file_location("g4_make", G4 / "make.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return {"handle_" + mod.NAMES[i].replace(".", "_") for i in mod.DEFECTS}


def spans(path: Path, n: int = 6) -> list[tuple[int, int, int]]:
    lines = path.read_text().splitlines()
    starts = [i + 1 for i, l in enumerate(lines) if l.startswith("def handle_")]
    per = -(-len(starts) // n)
    out = []
    for k in range(0, len(starts), per):
        b = starts[k + per] - 1 if k + per < len(starts) else len(lines)
        out.append((starts[k], b, len(starts[k:k + per])))
    return out


def scored(found: set[str], key: set[str]) -> dict:
    tp = len(found & key)
    return {"found": sorted(found), "tp": tp, "fp": len(found - key),
            "fn": len(key - found), "exact": found == key}


async def solo(model, key) -> dict:
    with tempfile.TemporaryDirectory() as td:
        ws = Path(td) / "ws"
        shutil.copytree(G4 / "workspace", ws)
        tr = Trace(root=str(ROOT / "traces"), model=model.name, task_id="g4_audit:solo")
        box = Sandbox(ws, backend=config.SANDBOX)
        layer = tools.ToolLayer(ws, sandbox=box)
        runner = Scoped(policy.PolicyGate(layer.run, box, tr), SEARCH_AGENT.allow)
        t0 = time.monotonic()
        res = await run_session(TASK, ws, model, tr, tool_runner=runner,
                                specs=list(SEARCH_AGENT.tools), project_memory="",
                                budget=Budget(tokens=24_576), max_turns=80)
        last = next((s.turn.text for s in reversed(res["history"])
                     if type(s).__name__ == "AssistantStep"), "")
        m = session_metrics(read(tr.path))
        return {"arm": "solo", **scored(set(re.findall(r"handle_[a-z_]+", last)), key),
                "wall_s": round(time.monotonic() - t0), "stop": res["stop_reason"],
                "turns": res["turns"], "compactions": res["compactions"],
                "total_input_tokens": m["total_input_tokens"],
                "total_cost_usd": round((m["cost_usd"] or 0) + (m["summary_cost_usd"] or 0), 6),
                "session": tr.session_id}


async def orchestrated(model, key) -> dict:
    with tempfile.TemporaryDirectory() as td:
        ws = Path(td) / "ws"
        shutil.copytree(G4 / "workspace", ws)
        tr = Trace(root=str(ROOT / "traces"), model=model.name,
                   task_id="g4_audit:orchestrated")
        sub = Subagents(None, SEARCH_AGENT, workspace=ws, trace=tr, model=model,
                        backend=config.SANDBOX)
        t0 = time.monotonic()
        qs = [Q.format(a=a, b=b, k=k) for a, b, k in spans(ws / "billing" / "handlers.py")]
        outs = await sub.fan_out(qs)
        found = set()
        for o in outs:
            r, _ = parse_report(o.output)
            found |= set(re.findall(r"handle_[a-z_]+", r["answer"] if r else o.output))
        m = session_metrics(read(tr.path))
        return {"arm": "orchestrated", **scored(found, key),
                "wall_s": round(time.monotonic() - t0), "children": len(outs),
                "problems": m["subagent_problems"], "compactions": 0,
                "total_input_tokens": m["subagent_input_tokens"],
                "total_cost_usd": m["subagent_cost_usd"], "session": tr.session_id}


def pooled(rows: list[dict]) -> dict:
    tp, fp, fn = (sum(r[k] for r in rows) for k in ("tp", "fp", "fn"))
    n = len(rows)
    return {"seeds": n, "recall": round(tp / (tp + fn), 3),
            "precision": round(tp / (tp + fp), 3) if tp + fp else None,
            "exact": sum(r["exact"] for r in rows),
            "tokens": round(sum(r["total_input_tokens"] for r in rows) / n),
            "cost_usd": round(sum(r["total_cost_usd"] for r in rows) / n, 6),
            "wall_s": round(sum(r["wall_s"] for r in rows) / n),
            "compactions": round(sum(r["compactions"] for r in rows) / n, 1)}


async def main_(seeds: int) -> dict:
    model, key = build(), truth()
    sem = asyncio.Semaphore(3)

    async def one(f):
        async with sem:
            return await f(model, key)
    rows = await asyncio.gather(*(one(f) for f in (solo, orchestrated) for _ in range(seeds)))
    arms = {a: pooled([r for r in rows if r["arm"] == a]) for a in ("solo", "orchestrated")}
    return {"model": model.name, "route": config.ROUTE_PROVIDER or None, "arms": arms,
            "rows": rows}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=3)
    snap = asyncio.run(main_(ap.parse_args().seeds))
    OUT.write_text(json.dumps(snap, indent=1))
    for arm, p in snap["arms"].items():
        print(f"{arm:<13} recall {p['recall']}  precision {p['precision']}  "
              f"exact {p['exact']}/{p['seeds']}  tokens {p['tokens']:,}  "
              f"${p['cost_usd']}  {p['wall_s']}s  compactions {p['compactions']}")
    print(f"snapshot -> {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
