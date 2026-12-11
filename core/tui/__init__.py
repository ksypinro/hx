"""M15 -- the interactive prompt: hx with no -p (spec CLI-1; walkthrough section 19).

    stdin and stdout terminals (and TERM != dumb)   the TUI (core/tui/app.py)
    stdout a pipe, or TERM=dumb                     line mode (core/tui/line.py, TUI-10)
    stdin a pipe                                    exit 2: that is print mode's job (CLI-2)

The flags are print mode's wherever they make sense, through the same M12/M13
checks, so a flag cannot mean one thing here and another there. The first-run
trust question stays a plain line question, asked before anything takes raw
mode: it happens once per folder and content.

Book: none -- a terminal front end; it renders what the session records and implements no chapter.
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

PRINT_ONLY = ("output_format", "input_format", "partials", "permission_prompt")


def run(args) -> int:
    from .. import cli, config
    ws = Path(args.workspace or ".").resolve()
    if not ws.is_dir():
        raise cli.UsageError(f"no such workspace: {ws}")
    if sys.stdin is None or not sys.stdin.isatty():
        raise cli.UsageError("stdin is not a terminal; for piped input use print mode: hx -p")
    if args.output_format != "text" or args.input_format != "text" or args.partials \
            or args.permission_prompt:
        raise cli.UsageError("--output-format, --input-format, --include-partial-messages and "
                             "--permission-prompt are print-mode flags: add -p")
    resuming = bool(args.continue_ or args.resume)
    if resuming and (args.max_turns or args.max_budget_usd or args.bare
                     or args.append_system_prompt or args.append_system_prompt_file):
        raise cli.UsageError("a resumed session keeps the configuration it was started with")
    ask_trust(ws)
    perms, profile = cli.permissions(args)
    append = args.append_system_prompt or ""
    if args.append_system_prompt_file:
        try:
            append = (append + "\n\n" if append else "") + \
                args.append_system_prompt_file.read_text(encoding="utf-8")
        except OSError as exc:
            raise cli.UsageError(f"cannot read {args.append_system_prompt_file}: {exc}")
    provider = (args.provider or perms.eff.scalars.get("provider") or config.PROVIDER).strip().lower()
    for note in cli.profile_notes(perms):
        print(f"hx: {note}", file=sys.stderr)
    plan = {"append": append, "piped": None, "provider": provider, "perms": perms,
            "profile": profile, "deferred": True,
            "stream": os.getenv("HX_STREAM", "1") != "0"}     # M14: someone is watching
    tty = sys.stdout.isatty() and os.environ.get("TERM") != "dumb"
    if tty:
        return asyncio.run(_tui(args, plan, ws))
    from . import line
    return asyncio.run(line.main(args, plan, ws))


async def _tui(args, plan, ws: Path) -> int:
    from .. import cli
    from ..events import Events
    from ..render.style import Style
    from . import banner
    from .app import Tui
    ui = Tui(ws)
    plan.update(approve=ui.approve_tool, approve_network=ui.approve_network,
                ask=ui.ask,                            # M18: plans and questions
                approve_mcp=ui.approve_mcp,            # M21: a server's two steps
                defer_mcp=True)                        # M22: handshakes behind the prompt
    s, resumed = await cli._open(args, plan, Events())
    ui.s = s

    async def opener(resume_id):
        """/clear (None) and /resume ID: the same flags, a fresh or resumed session."""
        import copy
        a = copy.copy(args)
        a.prompt, a.continue_, a.resume = None, False, resume_id
        a.fork_session, a.name = False, None          # M17: never fork or rename again
        new, _ = await cli._open(a, plan, Events())
        return new
    ui.opener = opener
    # M17 (CKP-5): old checkpoints, collected in a thread once the prompt is up.
    from ..store import gc_quietly
    ui.cleanup_days = plan["perms"].eff.scalars.get("cleanupPeriodDays")
    asyncio.get_running_loop().call_later(
        0.5, lambda: asyncio.ensure_future(asyncio.to_thread(gc_quietly, ws, ui.cleanup_days)))
    banner.show(s, Style.detect(sys.stdout), provider=plan["provider"], version=cli.version(),
                resumed=(f"{s.trace.session_id}: {s.exchange} exchange(s) so far"
                         if resumed else None))
    return await ui.run(first=args.prompt)


def ask_trust(ws: Path) -> None:
    """M13 (TRU-1): ask, in line mode, only when there is something to trust."""
    from .. import trust
    store_ = trust.Store()
    if store_.state(ws) not in ("untrusted", "changed") or not sys.stdin.isatty():
        return
    from hx import trust_summary
    for line in trust_summary(ws):
        print(line)
    if input("Trust this folder at this content? [y/N] ").strip().lower() == "y":
        store_.trust(ws)
        print("trusted. A change to these files will need trusting again.")
