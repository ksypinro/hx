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
import os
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
    rec = read(path)
    if args.full or args.turn or getattr(args, "transcript", False):
        print(show(rec, turn=args.turn, full=args.full))      # every byte, M1's transcript
        return 0
    # M14: the same renderer as the live session, over the recorded events --
    # the screen a person watching it saw, without the previews (rule S5).
    from core.render import LiveRenderer, Style
    view = LiveRenderer(sys.stdout, Style.detect(sys.stdout), text_of=rec.text, clock=None)
    for ev in rec.events:
        view.event(ev)
    view.close()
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


def _chat_trust(ws: Path) -> None:
    """M13 (TRU-1): ask, in line mode, only when there is something to trust."""
    from core import trust
    store_ = trust.Store()
    state = store_.state(ws)
    if state not in ("untrusted", "changed") or not sys.stdin.isatty():
        return
    for line in trust_summary(ws):
        print(line)
    if input("Trust this folder at this content? [y/N] ").strip().lower() == "y":
        store_.trust(ws)
        print("trusted. A change to these files will need trusting again.")


VIEW = None                     # M14: hx chat's renderer, paused while asking


async def _chat_approve(call, d):
    """M13: a line-mode approver for hx chat, until M15's dialog."""
    from core.policy import Answer
    if VIEW is not None:
        VIEW.pause()
    what = call.args.get("cmd") if call.name == "bash" else f"{call.name} {call.args.get('path', '')}"
    print(f"\n[ask] {what}\n      {d.rule}: {d.reason}")
    sug = ", ".join(x.rule for x in d.suggest)
    opts = "[y]es / " + (f"[a]lways ({sug}) / " if sug else "") + "[n]o"
    try:
        a = (await asyncio.to_thread(input, f"      {opts}: ")).strip().lower()
        if a == "a" and sug:
            return Answer(True, remember=True)
        if a == "y":
            return Answer(True)
        fb = (await asyncio.to_thread(input, "      what should it do instead? (enter to skip) ")).strip()
        return Answer(False, feedback=fb)
    finally:
        if VIEW is not None:
            VIEW.resume()


async def cmd_chat(args) -> int:
    """M11 scaffold. Line mode, no editing. M12 adds `hx -p`; M13 settings,
    trust and a line-mode approver; M15 replaces this whole function with the
    interactive prompt. Ctrl-C interrupts a running exchange; Ctrl-D at the
    prompt closes the session."""
    import signal
    from core import config, store
    streaming = os.getenv("HX_STREAM", "1") != "0"         # M14: someone is watching
    from core.model import build
    from core.session import CannotResume, Session
    from core.trace import Trace
    ws = Path(args.workspace or ".").resolve()
    from core.profile import Profile, notes, permissions_for
    from core.settings import SettingsError
    _chat_trust(ws)
    try:
        perms, _ = permissions_for(Profile(), ws)
    except SettingsError as exc:
        raise SystemExit(f"hx: {exc}")
    for n in notes(perms):
        print(f"hx: {n}", file=sys.stderr)
    model = build(args.provider or perms.eff.scalars.get("provider"),
                  args.model or perms.eff.scalars.get("model"))
    if args.continue_ or args.resume:
        path = store.latest(ws) if args.continue_ else store.find(ws, args.resume)
        if path is None:
            raise SystemExit("no session to continue in this project")
        try:
            s = await Session.resume(path, model, workspace=ws, permissions=perms, stream=streaming,
                                     approve=_chat_approve, add_dirs=tuple(perms.eff.dirs))
        except (CannotResume, store.Locked) as exc:
            raise SystemExit(str(exc))
        print(f"resumed {path.stem}: {s.exchange} exchange(s) so far")
    else:
        # M12: the shared profile -- the operator hooks and skills the Gym
        # runs, not an accidentally bare session (core/profile.py).
        from core.profile import session_kwargs
        trace = Trace(root=store.project_dir(ws), lock=True, provider=args.provider or
                      config.PROVIDER, model=model.name)
        s = await Session.open(ws, model, trace, approve=_chat_approve, stream=streaming,
                               **session_kwargs(Profile(), ws, trace, model, perms=perms))
        print(f"session {trace.session_id} · {model.name} · sandbox {config.SANDBOX}")
    # M14: the live renderer -- replies stream, tool lines, folded output, diffs.
    global VIEW
    from core.render import LiveRenderer, Style
    VIEW = LiveRenderer(sys.stdout, Style.detect(sys.stdout), spinner=True)
    show = asyncio.create_task(_follow(s.events(), VIEW))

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


async def _follow(subscription, view) -> None:
    """Feed a session's events to the renderer; tick the spinner meanwhile."""
    async def ticker():
        while True:
            await asyncio.sleep(0.1)
            view.tick()
    tick = asyncio.ensure_future(ticker())
    try:
        async for ev in subscription:
            view.event(ev)
    finally:
        tick.cancel()
        view.close()


def cmd_delegate(argv: list[str], script: str) -> int:
    """`run` and `eval` are the existing entry points, unchanged."""
    import runpy
    sys.argv = [script, *argv]
    runpy.run_path(str(ROOT / script), run_name="__main__")
    return 0


def trust_summary(ws: Path) -> list[str]:
    """What trusting `ws` would load, and what the cap would drop (section 08)."""
    from core import settings, trust
    from core.permissions import Permissions, Unit, categorize  # noqa: F401
    from core.output import tilde
    ws = Path(ws).resolve()
    sha = trust.config_sha(ws)
    if sha is None:
        return [f"{tilde(ws)} has no workspace configuration: nothing to trust."]
    out = [f"{tilde(ws)} has workspace configuration: "
           + ", ".join(f for f in trust.CONFIG_FILES if (ws / f).exists())
           + f" (sha {sha[:8]}…)"]
    try:
        L = settings.read(ws / ".hx" / "settings.json", "project")
        eff = settings.resolve([L] if L else [], ws)
    except settings.SettingsError as exc:
        return out + [f"  ERROR  {exc}  (it would stop every run until fixed)"]
    if eff.mode_from == "project":
        out.append(f"  defaultMode  {eff.mode}")
    risky = {"network": "⚠ network", "destructive": "⚠ destructive", "outward": "⚠ outward"}
    for tier in ("allow", "ask", "deny"):
        for r in eff.rules[tier]:
            flag = ""
            if tier == "allow" and r.words:
                from core.permissions import categorize as cat
                from core.sandbox import Sandbox
                c = cat(list(r.words), Sandbox(ws)).category
                flag = risky.get(c, c)
            out.append(f"  {tier:<6} {r.raw:<40} {flag}")
    for i in eff.ignored:
        out.append(f"  dropped {i['key']}   {i['why']}")
    from core.permissions import LocalFile
    if eff.ignored:
        out.append(f"  (to grant a dropped key yourself, add it to {tilde(LocalFile(ws).path)})")
    for w in eff.warnings:
        out.append(f"  note   {w}")
    return out


def cmd_trust(args) -> int:
    """M13: hx trust [DIR] [--yes] | --revoke [DIR] | --list (TRU-1)."""
    from core import trust
    from core.output import tilde
    st = trust.Store()
    if args.list:
        for path, rec in sorted(st.folders().items()):
            state = st.state(Path(path)) if Path(path).is_dir() else "missing"
            print(f"{tilde(path)}  {state}  {rec.get('at', '')}")
        return 0
    ws = Path(args.dir or ".").resolve()
    if args.revoke:
        print("revoked" if st.revoke(ws) else "was not trusted")
        return 0
    for line in trust_summary(ws):
        print(line)
    if trust.config_sha(ws) is None:
        return 0
    if not args.yes:
        if not sys.stdin.isatty():
            print("hx: not a terminal; pass --yes to trust without asking", file=sys.stderr)
            return 2
        if input("Trust this folder at this content? [y/N] ").strip().lower() != "y":
            print("not trusted")
            return 1
    st.trust(ws)
    print("trusted. A change to these files will need trusting again.")
    return 0


def cmd_permissions(args) -> int:
    """M13: the effective permissions, each with its source; or one decision,
    stage by stage (`hx permissions check TOOL ARG`)."""
    from core.output import tilde
    from core.permissions import explain
    from core.profile import Profile, permissions_for
    from core.protocol import ToolCall
    from core.sandbox import Sandbox
    from core.settings import SettingsError
    ws = Path(args.workspace or ".").resolve()
    try:
        perms, state = permissions_for(Profile(mode=args.permission_mode), ws)
    except SettingsError as exc:
        print(f"hx: {exc}", file=sys.stderr)
        return 2
    if args.what == "check":
        if len(args.rest) < 2:
            print("usage: hx permissions check TOOL ARG", file=sys.stderr)
            return 2
        tool, arg = args.rest[0], " ".join(args.rest[1:])
        a = {"cmd": arg} if tool == "bash" else {"path": arg}
        if tool in ("edit_file", "write_file"):
            a.update(old_text="", new_text="")
        box = Sandbox(ws, write_extra=tuple(perms.eff.dirs))
        perms.workspace = ws
        for line in explain(perms, ToolCall("check", tool, a, "{}"), box):
            print(line)
        return 0
    e = perms.eff
    print(f"workspace  {tilde(ws)}")
    print(f"mode       {perms.mode}   (from {e.mode_from})")
    print(f"trust      {state}")
    for L in e.layers:
        print(f"layer      {L['scope']:<8} {L['path']}  sha {str(L['sha'])[:8]}")
    for tier in ("deny", "ask", "allow"):
        for r in perms.rules[tier]:
            print(f"{tier:<10} {r.raw:<40} {r.path or r.source}")
    for d in e.dirs:
        print(f"add-dir    {d}")
    for i in e.ignored:
        print(f"ignored    {i['path']} {i['key']}  {i['why']}")
    for w in e.warnings:
        print(f"warning    {w}")
    print("built-in   floor: M3/M9 hard denials + protected files; outward (git push, "
          "npm publish, pip install, ...) asked in every mode")
    return 0


SUBCOMMANDS = {"chat", "run", "eval", "replay", "trace", "trust", "permissions"}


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
    s.add_argument("--transcript", action="store_true",
                   help="M1's transcript instead of the rendered screen")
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

    tr = sub.add_parser("trust", help="trust a folder's .hx/settings.json, at its content (M13)")
    tr.add_argument("dir", nargs="?")
    tr.add_argument("--yes", action="store_true", help="do not ask")
    tr.add_argument("--revoke", action="store_true")
    tr.add_argument("--list", action="store_true")
    pm = sub.add_parser("permissions", help="effective permissions, or one decision explained (M13)")
    pm.add_argument("what", nargs="?", choices=("list", "check"), default="list")
    pm.add_argument("rest", nargs="*")
    pm.add_argument("--workspace")
    pm.add_argument("--permission-mode")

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
    if args.cmd == "trust":
        raise SystemExit(cmd_trust(args))
    if args.cmd == "permissions":
        raise SystemExit(cmd_permissions(args))
    if args.cmd == "trace":
        raise SystemExit({"show": cmd_show, "stats": cmd_stats,
                          "diff": cmd_diff}[args.sub](args))


if __name__ == "__main__":
    main()
