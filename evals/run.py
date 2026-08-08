"""The regression dashboard.

Runs every gym task N times, grades each with the task's test.sh, pulls probe
metrics out of the traces, and prints a delta table against a saved snapshot.
A milestone is not done until this prints green with no regressions.
"""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from statistics import mean

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import config                    # noqa: E402
from core.loop import run_session          # noqa: E402
from core.model import build               # noqa: E402
from core.replay import replay             # noqa: E402
from core.trace import (Trace, append_event, harness_sha,  # noqa: E402
                        read)
from evals.metrics import session_metrics  # noqa: E402

SNAP = ROOT / "evals" / "snapshots"
FIXTURES = ROOT / "evals" / "fixtures"


def replay_gate() -> dict:
    """Exact, free, and first.

    A harness that no longer reproduces its own recorded behaviour has no
    business spending money on the Gym -- so this runs before it, and a
    failure stops the run.
    """
    paths = sorted(FIXTURES.glob("*.jsonl"))
    if not paths:
        raise SystemExit(
            "no fixtures in evals/fixtures/ -- record one:\n"
            "  ./hx run --task gym/g1_single/task.txt --workspace /tmp/ws\n"
            "  python evals/make_fixture.py <session-id>")

    results = [asyncio.run(replay(p)) for p in paths]
    bad = [r for r in results if not r.ok]
    turns = sum(r.turns for r in results)
    calls = sum(r.calls for r in results)
    print(f"replay      {len(paths)} fixtures · {turns} turns · "
          f"{calls} tool calls   {'OK' if not bad else 'DIVERGED'}")
    for r in bad:
        print("\n" + r.report() + "\n")
    if bad:
        raise SystemExit(
            "Replay diverged, so the Gym was not run.\n"
            "Either you changed behaviour (fix it, or re-record the fixture on\n"
            "purpose and say so in the commit), or the fixture is stale --\n"
            f"compare its harness sha against {harness_sha()}.")
    return {"fixtures": len(paths), "turns": turns, "calls": calls}


def discover() -> list[Path]:
    return sorted(p for p in (ROOT / "gym").iterdir() if (p / "task.txt").exists())


def grade(task_dir: Path, ws: Path) -> bool:
    r = subprocess.run(["bash", str(task_dir / "test.sh")], cwd=ws,
                       capture_output=True, text=True, timeout=120)
    return r.returncode == 0


def load_oracle(task_dir: Path):
    spec = importlib.util.spec_from_file_location("oracle", task_dir / "oracle.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def check_verifier(task_dir: Path) -> str:
    """A grader that passes before the fix grades nothing. Prove it fails on
    the pristine workspace and passes on the oracle."""
    with tempfile.TemporaryDirectory() as td:
        ws = Path(td) / "ws"
        shutil.copytree(task_dir / "workspace", ws)
        if grade(task_dir, ws):
            return "BROKEN: passes with no fix"
        load_oracle(task_dir).apply(ws)
        if not grade(task_dir, ws):
            return "BROKEN: fails even with the oracle fix"
    return "ok"


async def run_once(task_dir: Path, model, provider: str = "?") -> dict:
    with tempfile.TemporaryDirectory() as td:
        ws = Path(td) / "ws"
        shutil.copytree(task_dir / "workspace", ws)   # agent never sees test.sh
        task = (task_dir / "task.txt").read_text(encoding="utf-8").strip()
        trace = Trace(root=str(ROOT / "traces"), provider=provider,
                      model=model.name, task_id=task_dir.name)
        res = await run_session(task, ws, model, trace)
        res["passed"] = grade(task_dir, ws)
        # The verdict goes into the trace itself. A session that does not
        # record its own outcome cannot be mined at M10 without joining two
        # datasets, and the join is exactly what goes stale.
        append_event(trace.path, "verdict", task=task_dir.name,
                     passed=res["passed"])
        s = read(trace.path)
        res["events"] = len(s.events)
        res["metrics"] = session_metrics(s)
        return res


async def collect(seeds: int, model, provider: str = "?") -> dict:
    gym, runs = {}, []
    for task_dir in discover():
        status = check_verifier(task_dir)
        print(f"verifier   {task_dir.name:<14} {status}")
        if status != "ok":
            raise SystemExit(f"Fix {task_dir.name}'s grader before evaluating.")
        results, errors = [], []
        for s in range(seeds):
            try:
                r = await run_once(task_dir, model, provider)
            except Exception as exc:
                # An infrastructure failure is not a task failure, and it must
                # not discard the seeds that already succeeded. Losing four
                # good runs to one dropped socket makes the dashboard -- the
                # deliverable of every milestone -- unusable on a flaky link.
                # Retries with a real error taxonomy are M4's job; isolating
                # the blast radius is this runner's.
                errors.append(f"{type(exc).__name__}: {str(exc)[:60]}")
                print(f"  seed {s}   ERROR  {errors[-1]}")
                continue
            print(f"  seed {s}   {'PASS' if r['passed'] else 'FAIL'}"
                  f"   turns={r['turns']}  stop={r['stop_reason']}")
            results.append(r)

        if not results:
            raise SystemExit(
                f"every seed on {task_dir.name} errored before finishing:\n  "
                + "\n  ".join(errors))
        # passed/completed, with errors counted separately -- folding an
        # error into the denominator would report a network blip as a
        # capability regression.
        gym[task_dir.name] = {"passed": sum(r["passed"] for r in results),
                              "seeds": len(results), "requested": seeds,
                              "errors": errors}
        if errors:
            print(f"  {len(errors)} of {seeds} seeds errored; scoring the "
                  f"{len(results)} that completed")
        runs += results

    solved = [r for r in runs if r["passed"]] or runs
    probes = {
        "turns/solved": round(mean(r["turns"] for r in solved), 1),
        "tokens/solved": round(mean(r["input_tokens"] + r["output_tokens"]
                                    for r in solved)),
        "trace_events": round(mean(r["events"] for r in solved)),
        # New at M1, and every one of them comes out of the traces rather
        # than out of anything the runner was holding in memory.
        "tool_error_rate": round(mean(r["metrics"]["tool_error_rate"]
                                      for r in solved), 3),
        "redundant_read": round(mean(r["metrics"]["redundant_read"]
                                     for r in solved), 3),
        "repeat_reads": round(mean(r["metrics"]["repeat_reads"]
                                   for r in solved), 3),
        "latency_ms/turn": round(mean(r["metrics"]["latency_ms/turn"]
                                      for r in solved)),
    }
    return {"gym": gym, "probes": probes}


def row(a, b, c, d) -> str:
    # Widths hold the longest thing each column carries: a milestone name plus
    # " (now)". Too narrow and the columns run together silently -- the header
    # reads "M0M0-gpt4omini (now)" and the table stops being a table.
    return (str(a).ljust(24) + str(b).rjust(14)
            + str(c).rjust(20) + str(d).rjust(9))


def delta(cur, old, pct=False) -> str:
    if old is None:
        return "new"
    if cur == old:
        return "="
    if pct and old:
        return f"{(cur - old) / old * 100:+.0f}%"
    return f"{cur - old:+g}"


def render(cur: dict, prev: dict | None, milestone: str) -> str:
    out = [row("GYM", prev["milestone"] if prev else "--", milestone + " (now)", "delta"), ""]
    notes = []
    for name, c in cur["gym"].items():
        o = (prev or {}).get("gym", {}).get(name)
        # A row scored over fewer seeds than were asked for is not the same
        # claim as a clean 5/5, so it never renders as one.
        mark = " *" if c.get("errors") else ""
        if mark:
            notes.append(f"* {name}: {len(c['errors'])} of "
                         f"{c.get('requested', c['seeds'])} seeds errored "
                         f"({c['errors'][0]})")
        out.append(row(name + mark,
                       f"{o['passed']}/{o['seeds']}" if o else "--",
                       f"{c['passed']}/{c['seeds']}",
                       delta(c["passed"], o["passed"] if o else None)))
    out += notes
    out += ["", row("PROBES", "", "", "")]
    for k, c in cur["probes"].items():
        o = (prev or {}).get("probes", {}).get(k)
        out.append(row(k, o if o is not None else "--", c,
                       delta(c, o, pct=k.startswith("tokens"))))
    return "\n".join(out)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--milestone", default="M0")
    ap.add_argument("--seeds", type=int, default=5)
    ap.add_argument("--provider", default=config.PROVIDER,
                    choices=["openrouter", "openai", "anthropic"])
    ap.add_argument("--model", default=config.MODEL,
                    help="model id; defaults to HX_MODEL in .env")
    ap.add_argument("--compare", default=None, help="snapshot name to diff against")
    args = ap.parse_args()

    SNAP.mkdir(parents=True, exist_ok=True)
    prev = None
    if args.compare and (SNAP / f"{args.compare}.json").exists():
        prev = json.loads((SNAP / f"{args.compare}.json").read_text())

    gate = replay_gate()
    model = build(args.provider, args.model)
    cur = asyncio.run(collect(args.seeds, model, args.provider))
    cur["probes"]["replay_ok"] = 1.0
    # Record what produced these numbers -- a snapshot without the model id
    # is not comparable to anything.
    cur["replay"] = gate
    cur["harness"] = harness_sha()
    cur["milestone"] = args.milestone
    cur["provider"] = args.provider
    cur["model"] = model.name
    print("\n" + render(cur, prev, args.milestone) + "\n")
    (SNAP / f"{args.milestone}.json").write_text(json.dumps(cur, indent=2))
    print(f"snapshot -> evals/snapshots/{args.milestone}.json")


if __name__ == "__main__":
    main()
