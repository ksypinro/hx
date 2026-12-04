"""hx -- one entry point.

    hx -p PROMPT [flags]                    print mode: run, write the result, exit (M12)
    hx chat   [--continue | --resume ID]    a conversation in this directory (M11)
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
    """Accept a bare session id, a fixture name, or a path. M11: also the
    sessions `hx chat` keeps under ~/.hx/projects/ (OBS-1)."""
    from core import store
    cands = [Path(name), TRACES / f"{name}.jsonl", FIXTURES / f"{name}.jsonl"]
    cands += sorted((store.hx_home() / "projects").glob(f"*/{name}.jsonl"))
    for cand in cands:
        if cand.exists():
            return cand
    raise SystemExit(f"no trace named {name!r} in traces/, evals/fixtures/ "
                     "or ~/.hx/projects/")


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


async def cmd_chat(args) -> int:
    """M11 scaffold. Line mode, no editing, no approvals (asks are denied, as in
    every hx session until M13/M15). M12 adds `hx -p`; M15 replaces this whole
    function with the interactive prompt. Ctrl-C interrupts a running exchange;
    Ctrl-D at the prompt closes the session."""
    import signal
    from core import config, render, store
    from core.model import build
    from core.session import CannotResume, Session
    from core.trace import Trace
    ws = Path(args.workspace or ".").resolve()
    model = build(args.provider, args.model)
    if args.continue_ or args.resume:
        path = store.latest(ws) if args.continue_ else store.find(ws, args.resume)
        if path is None:
            raise SystemExit("no session to continue in this project")
        try:
            s = await Session.resume(path, model, workspace=ws)
        except (CannotResume, store.Locked) as exc:
            raise SystemExit(str(exc))
        print(f"resumed {path.stem}: {s.exchange} exchange(s) so far")
    else:
        # M12: the shared profile -- the operator hooks and skills the Gym
        # runs, not an accidentally bare session (core/profile.py).
        from core.profile import Profile, session_kwargs
        trace = Trace(root=store.project_dir(ws), lock=True, provider=args.provider or
                      config.PROVIDER, model=model.name)
        s = await Session.open(ws, model, trace,
                               **session_kwargs(Profile(), ws, trace, model))
        print(f"session {trace.session_id} · {model.name} · sandbox {config.SANDBOX}")
    show = asyncio.create_task(render.follow(s.events(), sys.stdout))

    loop = asyncio.get_running_loop()

    def on_ctrl_c():
        if s.busy:
            s.interrupt()                      # Esc's job, until M15 has an Esc
        else:
            print("\n(Ctrl-D closes the session)", flush=True)
    loop.add_signal_handler(signal.SIGINT, on_ctrl_c)
    try:
        while True:
            try:
                text = await asyncio.to_thread(input, "hx> ")
            except EOFError:
                break
            if text.strip():
                await s.send(text)
                await asyncio.sleep(0)          # let the renderer catch up
    finally:
        loop.remove_signal_handler(signal.SIGINT)
        await s.close()
        await show
    print()
    return 0


def cmd_delegate(argv: list[str], script: str) -> int:
    """`run` and `eval` are the existing entry points, unchanged."""
    import runpy
    sys.argv = [script, *argv]
    runpy.run_path(str(ROOT / script), run_name="__main__")
    return 0


SUBCOMMANDS = {"chat", "run", "eval", "replay", "trace"}


def entry() -> None:
    """The console script (pyproject.toml): `hx ...` from anywhere."""
    main()


def main() -> None:
    # M12: a known subcommand keeps its own parser; anything else -- `hx -p`,
    # `hx "a prompt"`, `hx --version` -- is the front door (core/cli.py).
    if len(sys.argv) < 2 or sys.argv[1] not in SUBCOMMANDS:
        from core import cli
        raise SystemExit(cli.main(sys.argv[1:],
                                  chat=lambda a: asyncio.run(cmd_chat(a))))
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

    c = sub.add_parser("chat", help="a conversation in a workspace (M11 scaffold)")
    c.add_argument("--workspace", help="default: the current directory")
    c.add_argument("--provider")
    c.add_argument("--model")
    g = c.add_mutually_exclusive_group()
    g.add_argument("-c", "--continue", dest="continue_", action="store_true",
                   help="resume this project's most recent session")
    g.add_argument("-r", "--resume", metavar="ID", help="resume a session by id or path")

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
    if args.cmd == "chat":
        raise SystemExit(asyncio.run(cmd_chat(args)))
    if args.cmd == "trace":
        raise SystemExit({"show": cmd_show, "stats": cmd_stats,
                          "diff": cmd_diff}[args.sub](args))


if __name__ == "__main__":
    main()
