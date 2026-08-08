"""hx -- one entry point.

    hx run    --task T --workspace W        one session against a live model
    hx eval   all [--seeds N] [--compare M] replay gate, then the Gym
    hx replay <session|fixture>             re-execute, report divergences
    hx trace  show  <session> [--turn N]    a session as a transcript
    hx trace  stats [<session> ...]         derived metrics
    hx trace  diff  <a> <b>                 where two sessions parted ways

The plan has been writing `hx eval all` since §0.2. Traces are the third
entry point, and three is where an entry point earns a front door.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from core.replay import replay                       # noqa: E402
from core.trace import read                          # noqa: E402
from evals.metrics import PENDING, diff, session_metrics, show  # noqa: E402

TRACES = ROOT / "traces"
FIXTURES = ROOT / "evals" / "fixtures"


def resolve(name: str) -> Path:
    """Accept a bare session id, a fixture name, or a path."""
    for cand in (Path(name), TRACES / f"{name}.jsonl", FIXTURES / f"{name}.jsonl"):
        if cand.exists():
            return cand
    raise SystemExit(f"no trace named {name!r} in traces/ or evals/fixtures/")


def latest() -> Path:
    found = sorted(TRACES.glob("*.jsonl"))
    if not found:
        raise SystemExit("no traces yet -- run `hx run` or `hx eval all` first.")
    return found[-1]


def cmd_replay(args) -> int:
    res = asyncio.run(replay(resolve(args.session)))
    print(res.report())
    return 0 if res.ok else 1


def cmd_show(args) -> int:
    path = resolve(args.session) if args.session else latest()
    print(show(read(path), turn=args.turn, full=args.full))
    return 0


def cmd_stats(args) -> int:
    named = bool(args.session)
    paths = [resolve(s) for s in args.session] or sorted(TRACES.glob("*.jsonl"))
    if not paths:
        raise SystemExit("no traces to summarise.")

    rows, skipped = [], []
    for p in paths:
        try:
            rows.append((p.stem, session_metrics(read(p))))
        except ValueError as e:
            # Scanning a corpus must survive one unreadable member -- a
            # pre-M1 trace in the directory should not blind you to the
            # forty that are fine. Naming a trace explicitly still fails
            # loudly, because then the unreadable one IS the question.
            if named:
                raise SystemExit(str(e))
            skipped.append((p.stem, str(e).rsplit("-- ", 1)[-1]))
    if not rows:
        raise SystemExit(f"no readable traces ({len(skipped)} skipped).")

    keys = ["turns", "tool_calls", "tokens", "tool_error_rate",
            "redundant_read", "repeat_reads", "latency_ms/turn",
            "stop_reason", "passed"]
    print("session".ljust(22) + "".join(k.rjust(17) for k in keys))
    for name, m in rows:
        print(name.ljust(22) + "".join(str(m[k]).rjust(17) for k in keys))
    if len(rows) > 1:
        num = [k for k in keys if isinstance(rows[0][1][k], (int, float))]
        print("mean".ljust(22) + "".join(
            str(round(sum(m[k] for _, m in rows) / len(rows), 3)).rjust(17)
            for k in num))
    if skipped:
        print(f"\nskipped {len(skipped)} unreadable trace(s): "
              f"{skipped[0][0]} ... ({skipped[0][1]})")
    print("\npending (the event that feeds it does not exist yet):")
    for k, when in PENDING.items():
        print(f"  {k:<22} {when}")
    return 0


def cmd_diff(args) -> int:
    print(diff(read(resolve(args.a)), read(resolve(args.b))))
    return 0


def cmd_delegate(argv: list[str], script: str) -> int:
    """`run` and `eval` are the existing entry points, unchanged."""
    import runpy
    sys.argv = [script, *argv]
    runpy.run_path(str(ROOT / script), run_name="__main__")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(prog="hx")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("replay", help="re-execute a recorded session")
    p.add_argument("session")

    t = sub.add_parser("trace", help="read traces").add_subparsers(
        dest="sub", required=True)
    s = t.add_parser("show", help="a session as a transcript")
    s.add_argument("session", nargs="?")
    s.add_argument("--turn", type=int)
    s.add_argument("--full", action="store_true", help="do not elide output")
    st = t.add_parser("stats", help="derived metrics")
    st.add_argument("session", nargs="*")
    d = t.add_parser("diff", help="where two sessions parted ways")
    d.add_argument("a")
    d.add_argument("b")

    sub.add_parser("run", help="one session (see main.py --help)",
                   add_help=False)
    sub.add_parser("eval", help="the dashboard (see evals/run.py --help)",
                   add_help=False)

    # `run` and `eval` forward their tails verbatim rather than re-declaring
    # every flag in two places.
    if len(sys.argv) > 1 and sys.argv[1] in ("run", "eval"):
        rest = sys.argv[2:]
        if sys.argv[1] == "eval":
            rest = [a for a in rest if a != "all"]
            raise SystemExit(cmd_delegate(rest, "evals/run.py"))
        raise SystemExit(cmd_delegate(rest, "main.py"))

    args = ap.parse_args()
    if args.cmd == "replay":
        raise SystemExit(cmd_replay(args))
    if args.cmd == "trace":
        raise SystemExit({"show": cmd_show, "stats": cmd_stats,
                          "diff": cmd_diff}[args.sub](args))


if __name__ == "__main__":
    main()
