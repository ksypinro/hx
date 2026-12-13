"""hx -- one entry point.

    hx -p PROMPT [flags]                    print mode: run, write the result, exit (M12)
    hx [PROMPT] / hx chat [-c | -r ID]      the interactive session in this directory (M15)
    hx run    --task T --workspace W        one session against a live model
    hx eval   all [--seeds N] [--compare M] replay gate, then the Gym
    hx eval   --via-cli [TASK...]          M22: the Gym direct and through hx -p, compared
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
    from core.replay import NoSession
    try:
        res = asyncio.run(replay(resolve(args.session)))
    except NoSession as exc:
        print(f"hx replay: {exc}", file=sys.stderr)
        return 1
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


def chat_argv(args) -> list[str]:
    """M15: `hx chat` is an alias of `hx` (M11's name for the interactive
    session): the same front door, the same flags (core/cli.py, core/tui/)."""
    argv = ["--workspace", args.workspace] if args.workspace else []
    argv += ["--provider", args.provider] if args.provider else []
    argv += ["--model", args.model] if args.model else []
    argv += ["-c"] if args.continue_ else (["-r", args.resume] if args.resume else [])
    argv += ["--permission-mode", args.permission_mode] if args.permission_mode else []
    return argv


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
    files = trust.config_files(ws)
    shown = files if len(files) <= 6 else files[:5] + [f"and {len(files) - 5} more"]
    out = [f"{tilde(ws)} has workspace configuration: " + ", ".join(shown)
           + f" (sha {sha[:8]}…)"]
    # M19: what changed since it was trusted, file by file -- "trust again?"
    # with no detail teaches people to type y.
    changes = trust.Store().changes(ws) if trust.Store().state(ws) == "changed" else []
    for rel, how in changes:
        out.append(f"  {how:<8} {rel}")
    # M19: every hook, skill and command it would load, before asking.
    from core import extend
    out += extend.describe(ws)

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


def cmd_sessions(args) -> int:
    """M17 (SES-8): this project's sessions, computed from the trace files
    every time -- id, name, age, exchanges, responses, cost, first prompt."""
    import json as _json
    from core import store
    ws = Path(args.workspace or ".").resolve()
    rows = store.listing(ws)
    if args.json:
        print(_json.dumps(rows, indent=1))
        return 0
    if not rows:
        print(f"no sessions in {store.project_dir(ws)}")
        return 0
    print(f"{'id':<18} {'name':<16} {'age':>4} {'exch':>5} {'resp':>5} {'cost':>9}  first prompt")
    for r in rows:
        cost = f"${r['cost_usd']:.4f}" + ("+" if r["cost_unknown"] else "")
        fork = f"(fork of {r['fork_of']['session']}) " if r["fork_of"] else ""
        print(f"{r['id']:<18} {(r['name'] or '')[:16]:<16} {r['age']:>4} {r['exchanges']:>5} "
              f"{r['responses']:>5} {cost:>9}  {fork}{r['first'][:60]}")
    print(f"{len(rows)} session(s) · {store.project_dir(ws)} · checkpoints kept "
          f"{cleanup_days(ws)} days (cleanupPeriodDays)")
    return 0


def cleanup_days(ws) -> int:
    """cleanupPeriodDays from the settings layers (M13), default 30."""
    try:
        from core.profile import Profile, permissions_for
        perms, _ = permissions_for(Profile(), Path(ws))
        return int(perms.eff.scalars.get("cleanupPeriodDays") or 30)
    except Exception:                                   # noqa: BLE001 -- a listing never fails on this
        return 30


SUBCOMMANDS = {"chat", "run", "eval", "replay", "trace", "trust", "permissions", "sessions",
               "mcp", "config", "doctor"}


def entry() -> None:
    """The console script (pyproject.toml): `hx ...` from anywhere."""
    main()


def main() -> None:
    # M12: a known subcommand keeps its own parser; anything else -- `hx -p`,
    # `hx "a prompt"`, `hx --version` -- is the front door (core/cli.py).
    if len(sys.argv) < 2 or sys.argv[1] not in SUBCOMMANDS:
        from core import cli
        raise SystemExit(cli.main(sys.argv[1:]))
    if sys.argv[1] == "mcp":
        # M21 (CMD-2): its own parser, because "--" hands the rest to the server.
        from core.mcp import cli as mcp_cli
        raise SystemExit(mcp_cli.main(sys.argv[2:]))
    if sys.argv[1] == "config":
        # M22 (CFG-4): one key, one scope, validated as a session validates it.
        from core import config_cli
        raise SystemExit(config_cli.main(sys.argv[2:]))
    if sys.argv[1] == "doctor":
        # M22 (CLI-5): what is wrong before a session starts. Read-only.
        from core import doctor
        raise SystemExit(doctor.main(sys.argv[2:]))
    ap = argparse.ArgumentParser(prog="hx")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("replay", help="re-execute a recorded session")
    p.add_argument("session")

    t = sub.add_parser("trace", help="read traces").add_subparsers(
        dest="sub", required=True)
    s = t.add_parser("show", help="a session as a transcript")
    s.add_argument("session", nargs="?")
    s.add_argument("--turn", help="a turn (every branch), or BRANCH:TURN (M17)")
    s.add_argument("--full", action="store_true", help="do not elide output")
    s.add_argument("--transcript", action="store_true",
                   help="M1's transcript instead of the rendered screen")
    st = t.add_parser("stats", help="derived metrics")
    st.add_argument("session", nargs="*")
    d = t.add_parser("diff", help="where two sessions parted ways")
    d.add_argument("a")
    d.add_argument("b")

    c = sub.add_parser("chat", help="the interactive session (an alias of hx, M15)")
    c.add_argument("--workspace", help="default: the current directory")
    c.add_argument("--provider")
    c.add_argument("--model")
    g = c.add_mutually_exclusive_group()
    g.add_argument("-c", "--continue", dest="continue_", action="store_true",
                   help="resume this project's most recent session")
    g.add_argument("-r", "--resume", metavar="ID", help="resume a session by id or path")
    c.add_argument("--permission-mode")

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

    ss = sub.add_parser("sessions", help="this project's sessions (M17)")
    ss.add_argument("--workspace", help="default: the current directory")
    ss.add_argument("--json", action="store_true")

    sub.add_parser("run", help="one session (see main.py --help)",
                   add_help=False)
    sub.add_parser("eval", help="the dashboard (see evals/run.py --help)",
                   add_help=False)

    # `run` and `eval` forward their tails verbatim rather than re-declaring
    # every flag in two places.
    if len(sys.argv) > 1 and sys.argv[1] in ("run", "eval"):
        rest = sys.argv[2:]
        if sys.argv[1] == "eval":
            from core.buildinfo import is_checkout
            if not is_checkout():
                # M22: the Gym, its fixtures and the dashboard are the author's
                # tools and are not packaged (pyproject.toml).
                print("hx eval needs a checkout of hx: git clone https://github.com/ksypinro/hx",
                      file=sys.stderr)
                raise SystemExit(2)
            rest = [a for a in rest if a != "all"]
            if "--via-cli" in rest:
                # M22 (HDL-9): G1-G5 direct and through hx -p, compared
                rest = [a for a in rest if a != "--via-cli"]
                raise SystemExit(cmd_delegate(rest, "evals/via_cli.py"))
            raise SystemExit(cmd_delegate(rest, "evals/run.py"))
        raise SystemExit(cmd_delegate(rest, "main.py"))

    args = ap.parse_args()
    if args.cmd == "replay":
        raise SystemExit(cmd_replay(args))
    if args.cmd == "chat":
        from core import cli
        raise SystemExit(cli.main(chat_argv(args)))
    if args.cmd == "trust":
        raise SystemExit(cmd_trust(args))
    if args.cmd == "permissions":
        raise SystemExit(cmd_permissions(args))
    if args.cmd == "sessions":
        raise SystemExit(cmd_sessions(args))
    if args.cmd == "trace":
        raise SystemExit({"show": cmd_show, "stats": cmd_stats,
                          "diff": cmd_diff}[args.sub](args))


if __name__ == "__main__":
    main()
