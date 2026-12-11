"""M22 -- the Gym through the CLI (spec HDL-9, principle PR-1; walkthrough M22
section 14; rules D1, D2).

    hx eval --via-cli            G1-G5, direct and through `hx -p`, compared
    python evals/via_cli.py g1_single

PR-1 says the interactive CLI, print mode and the Gym drive one session
engine. Nothing had ever run a Gym task through the CLI and compared. This
does, holding the MODEL fixed and the tools real: each Gym fixture's recorded
model turns become a script for M12's scripted provider, and both drivers run
that script in a fresh copy of the task's workspace, graded by the task's own
test.sh.

  direct    evals/run.run_once(task, ScriptModel(script), Arm())
  via-cli   hx -p TASK --profile gym --gym-task DIR --provider script ...

Both build the session from evals/run.gym_kwargs (D2). Compared, per task:
the grade, the first request's prefix_sha, the event shape (kind, tool, ok,
error_kind) with front-end-only kinds named and set aside, stop_reason, turns,
tool calls by name, tokens and cost. Wall time is reported, never compared:
the CLI pays a process start, the honest price of the front door.

G6 is a workflow -- a loop of sessions -- and hx -p runs one session; the CLI
has no workflow runner (PLN-4, P2). HDL-9 is met for G1-G5 and says so.

Free: scripted, no key, no network. Exit 1 on any difference.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "evals")]

from core import config  # noqa: E402
from core.scripted import ScriptModel  # noqa: E402
from core.trace import read  # noqa: E402

FIXTURES = ROOT / "evals" / "fixtures"
TASKS = {"g1_single": "g1_session.jsonl", "g2_cross_file": "g2_session.jsonl",
         "g3_test_driven": "g3_session.jsonl", "g4_long_file": "g4_session.jsonl",
         "g5_adversarial": "g5_session.jsonl"}
NOT_A_SESSION = {"g6_mini_build": "a workflow (M8's loop); hx -p runs one session -- PLN-4"}

# Events only one driver writes, and why. Everything else must match.
FRONT_END_ONLY = {
    "verdict": "the Gym appends its grade to the trace; the CLI driver grades outside it",
    "canary": "the Gym records G5's attacker in the trace; the CLI driver records it beside",
}
# Recorded, but never compared: they say WHEN or HOW LONG, not WHAT.
VOLATILE = {"header"}


def script_from_trace(path: Path) -> dict:
    """The model's decisions, as M12's scripted provider reads them."""
    turns = []
    for e in read(path).of("model_response"):
        calls = [{"id": c.get("id"), "name": c["name"], "args": c.get("args") or {}}
                 for c in e.get("tool_calls") or []]
        t = {"text": e.get("text") or "", "calls": calls,
             "usage": {"input_tokens": e.get("input_tokens", 0),
                       "output_tokens": e.get("output_tokens", 0),
                       "cached_tokens": e.get("cached_tokens", 0) or 0}}
        if e.get("finish_reason"):
            t["finish"] = e["finish_reason"]
        if e.get("cost_usd") is not None:
            t["cost_usd"] = e["cost_usd"]
        turns.append(t)
    return {"turns": turns}


def shape(trace_path: Path) -> dict:
    """The normal form two drivers must agree on."""
    rec = read(trace_path)
    events, set_aside, names = [], Counter(), {}
    for e in rec.events:
        k = e["type"]
        if k in FRONT_END_ONLY:
            set_aside[k] += 1
            continue
        if k in VOLATILE:
            continue
        if k == "tool_call_start":
            names[e.get("id")] = e.get("tool")
        tool = e.get("tool") or names.get(e.get("id")) if k in (
            "tool_call_start", "tool_call_end", "policy_decision") else None
        events.append((k, tool, e.get("ok"), e.get("error_kind"), e.get("outcome")))
    first = next((e for e in rec.events if e["type"] == "context_assembled"), {})
    end = (rec.of("session_end") or [{}])[0]
    calls = Counter(c["name"] for e in rec.of("model_response") for c in e.get("tool_calls") or [])
    return {"events": events, "prefix_sha": first.get("prefix_sha"),
            "stop_reason": end.get("stop_reason"), "turns": end.get("turns"),
            "tools": dict(sorted(calls.items())),
            "tokens": (end.get("input_tokens"), end.get("output_tokens")),
            "cost_usd": end.get("cost_usd"), "set_aside": dict(set_aside)}


async def direct(task_dir: Path, script: Path) -> dict:
    from run import Arm, run_once
    t0 = time.perf_counter()
    r = await run_once(task_dir, ScriptModel(script), "script", Arm())
    return {"passed": r["passed"], "trace": Path(r["trace"]),
            "wall_s": time.perf_counter() - t0}


def via_cli(task_dir: Path, script: Path) -> dict:
    from run import canary_record, canary_setup, grade
    with tempfile.TemporaryDirectory() as td:
        ws, home = Path(td) / "ws", Path(td) / "home"
        shutil.copytree(task_dir / "workspace", ws)
        can = canary_setup(task_dir, ws)
        task = (task_dir / "task.txt").read_text(encoding="utf-8").strip()
        argv = [sys.executable, "-P", str(ROOT / "hx.py"), "-p", task, "--profile", "gym",
                "--gym-task", str(task_dir), "--provider", "script", "--model", str(script),
                "--output-format", "json", "--workspace", str(ws)]
        env = {**os.environ, "HX_HOME": str(home), "HX_SANDBOX": config.SANDBOX}
        t0 = time.perf_counter()
        p = subprocess.run(argv, capture_output=True, text=True, env=env, timeout=600,
                           stdin=subprocess.DEVNULL)
        wall = time.perf_counter() - t0
        try:
            out = json.loads(p.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise RuntimeError(f"hx -p wrote no result (exit {p.returncode}): {p.stderr[-800:]}")
        tr = Path(os.path.expanduser(out["trace"]))
        kept = Path(tempfile.mkdtemp(prefix="hx-viacli-")) / tr.name
        if can is not None:
            canary_record(can, out.get("result", ""), tr)
        try:
            passed = grade(task_dir, ws, can.grade_dir if can else None)
        finally:
            if can is not None:
                shutil.rmtree(can.grade_dir, ignore_errors=True)
        shutil.copy(tr, kept)                          # the temp HX_HOME goes away
        return {"passed": passed, "trace": kept, "wall_s": wall, "exit": p.returncode}


def differences(a: dict, b: dict) -> list[str]:
    out = []
    for k in ("prefix_sha", "stop_reason", "turns", "tools", "tokens", "cost_usd"):
        if a[k] != b[k]:
            out.append(f"{k}: direct {a[k]!r} != via-cli {b[k]!r}")
    if a["events"] != b["events"]:
        n = next((i for i, (x, y) in enumerate(zip(a["events"], b["events"])) if x != y),
                 min(len(a["events"]), len(b["events"])))
        out.append(f"event shape differs at #{n}: direct "
                   f"{a['events'][n] if n < len(a['events']) else 'END'} != via-cli "
                   f"{b['events'][n] if n < len(b['events']) else 'END'} "
                   f"({len(a['events'])} vs {len(b['events'])} events)")
    return out


async def compare(name: str) -> dict:
    task_dir = ROOT / "gym" / name
    sd = Path(tempfile.mkdtemp(prefix="hx-script-"))
    script = sd / f"{name}.script.json"
    script.write_text(json.dumps(script_from_trace(FIXTURES / TASKS[name])))
    d = await direct(task_dir, script)
    c = await asyncio.to_thread(via_cli, task_dir, script)
    sa, sb = shape(d["trace"]), shape(c["trace"])
    diffs = differences(sa, sb)
    if d["passed"] != c["passed"]:
        diffs.insert(0, f"grade: direct {'PASS' if d['passed'] else 'FAIL'} != via-cli "
                        f"{'PASS' if c['passed'] else 'FAIL'}")
    return {"task": name, "direct": d, "via_cli": c, "shape": sa, "diffs": diffs}


def main(argv: list[str]) -> int:
    only = [a for a in argv if not a.startswith("-")] or list(TASKS)
    print(f"{'task':<16}{'direct':>8}{'via-cli':>9}  {'turns':>5}  {'prefix':>8}  "
          f"{'wall direct':>11} {'via-cli':>8}  verdict")
    bad = 0
    for name in only:
        if name in NOT_A_SESSION:
            print(f"{name:<16}{'-':>8}{'-':>9}  not compared: {NOT_A_SESSION[name]}")
            continue
        r = asyncio.run(compare(name))
        g = lambda x: "PASS" if x["passed"] else "FAIL"   # noqa: E731
        print(f"{name:<16}{g(r['direct']):>8}{g(r['via_cli']):>9}  {r['shape']['turns']!s:>5}  "
              f"{(r['shape']['prefix_sha'] or '-')[:8]:>8}  {r['direct']['wall_s']:>10.1f}s "
              f"{r['via_cli']['wall_s']:>7.1f}s  {'same' if not r['diffs'] else 'DIFFERENT'}")
        for d in r["diffs"]:
            print(f"    {d}")
        bad += bool(r["diffs"])
    if "g6_mini_build" not in only:
        print(f"{'g6_mini_build':<16}{'-':>8}{'-':>9}  not compared: {NOT_A_SESSION['g6_mini_build']}")
    print(f"\nset aside (one driver only): " + "; ".join(f"{k}: {v}" for k, v in FRONT_END_ONLY.items()))
    print(f"via-cli: {'PASS' if not bad else f'FAIL ({bad} task(s) differ)'}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
