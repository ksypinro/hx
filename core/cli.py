"""M12 -- the front door: hx -p, its flags, stdin, signals and exit codes.

Five channels (M12 walkthrough, section 03): argv in, stdin in, stdout = the
contract and nothing else, stderr = for humans, the exit status = a function
of the result. This module decides none of the agent's behaviour (rule C5):
the session's configuration comes from core/profile.py, limits live in the
Session, and denials are read off the event stream (core/output.py).

    0    the last exchange ended end_turn
    1    any other stop -- max_turns, max_budget, context_budget, output_limit,
         stop_rejected, tool_budget, model_error, interrupted, bad_input
    2    usage error, found before the session opened; nothing on stdout
    130  SIGINT       143  SIGTERM   (128 + the signal number)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import select
import signal
import stat
import sys
import time
from pathlib import Path

EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_SIGINT, EXIT_SIGTERM = 0, 1, 2, 130, 143
STDIN_CAP = 10 * 1024 * 1024        # 10 MB, as Claude Code; above it, exit 2
# A pipe that never sends anything -- a CI runner or supervisor that hands the
# process an open stdin -- would block a prompt-carrying run forever. Wait this
# long for the first byte, then ignore stdin, with a note on stderr.
STDIN_WAIT_S = float(os.getenv("HX_STDIN_WAIT", "3"))
COST_REPORTING = {"openrouter", "script"}   # providers whose responses carry cost

# Flags a later milestone adds. Accepting and ignoring one would hand a script
# a run that silently did not do what it asked; refusing names the milestone.
LATER = {"--permission-mode": "M13", "--allowedTools": "M13", "--allowed-tools": "M13",
         "--disallowedTools": "M13", "--disallowed-tools": "M13", "--settings": "M13",
         "--add-dir": "M13", "--include-partial-messages": "M14",
         "--fork-session": "M17", "--name": "M17"}


class UsageError(Exception):
    """The run cannot start. Exit 2, a message on stderr, nothing on stdout."""


def _positive_int(v: str) -> int:
    n = int(v)
    if n < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return n


def _positive_float(v: str) -> float:
    x = float(v)
    if x <= 0:
        raise argparse.ArgumentTypeError("must be more than 0")
    return x


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="hx", description="hx: a coding-agent harness.",
        epilog="Subcommands: hx chat | run | eval | replay | trace (hx <cmd> --help).")
    ap.add_argument("prompt", nargs="?", help="the first message")
    ap.add_argument("-p", "--print", action="store_true",
                    help="print mode: run, write the result, exit")
    ap.add_argument("--output-format", choices=("text", "json", "stream-json"),
                    default="text")
    ap.add_argument("--input-format", choices=("text", "stream-json"), default="text")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("-c", "--continue", dest="continue_", action="store_true",
                   help="resume this project's most recent session")
    g.add_argument("-r", "--resume", metavar="ID", help="resume a session by id or path")
    ap.add_argument("--model")
    ap.add_argument("--provider")
    ap.add_argument("--workspace", help="default: the current directory")
    ap.add_argument("--max-turns", type=_positive_int, help="rounds per exchange (200)")
    ap.add_argument("--max-budget-usd", type=_positive_float,
                    help="stop when the session's reported cost reaches this")
    ap.add_argument("--append-system-prompt")
    ap.add_argument("--append-system-prompt-file", type=Path)
    ap.add_argument("--bare", action="store_true",
                    help="no hooks, skills or HX.md; every protection stays on")
    ap.add_argument("--sandbox", choices=("host", "docker"))
    ap.add_argument("--verbose", action="store_true", help="progress to stderr")
    ap.add_argument("--version", action="store_true")
    return ap


def version() -> str:
    from .trace import harness_sha
    try:
        from importlib.metadata import version as pkg_version
        v = pkg_version("hx-agent")
    except Exception:
        v = "0.12.0"
    return f"hx {v} ({harness_sha()})"


def main(argv: list[str], chat=None) -> int:
    later = next((a.split("=")[0] for a in argv if a.split("=")[0] in LATER), None)
    if later:
        print(f"hx: {later} arrives in {LATER[later]}; this build does not have it",
              file=sys.stderr)
        return EXIT_USAGE
    try:
        args = parser().parse_args(argv)
    except SystemExit as exc:              # argparse already wrote to stderr
        return EXIT_USAGE if exc.code else EXIT_OK
    if args.version:
        print(version())                   # the one stdout line that is not a result
        return EXIT_OK
    if args.sandbox:
        os.environ["HX_SANDBOX"] = args.sandbox
        from . import config
        config.SANDBOX = args.sandbox
    if not args.print:
        if chat is None:
            print("hx: the interactive prompt arrives in M15; use hx -p or hx chat",
                  file=sys.stderr)
            return EXIT_USAGE
        return chat(args)                  # M11's scaffold, until M15
    try:
        plan = prepare(args)
    except UsageError as exc:
        print(f"hx: {exc}", file=sys.stderr)
        return EXIT_USAGE
    try:
        return asyncio.run(run_print(args, plan))
    except UsageError as exc:              # found while opening, before any result
        print(f"hx: {exc}", file=sys.stderr)
        return EXIT_USAGE


# ---------- before the session: everything that can be a usage error -------

def read_piped(need: bool) -> str | None:
    """`need`: there is no prompt, so stdin IS the prompt -- wait for it as
    long as it takes. With a prompt, a pipe gets STDIN_WAIT_S for its first
    byte. Files and /dev/null are read at once; they cannot block."""
    if sys.stdin is None or sys.stdin.isatty():
        return None
    fd = sys.stdin.fileno()
    mode = os.fstat(fd).st_mode
    if not need and (stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode)):
        ready, _, _ = select.select([fd], [], [], STDIN_WAIT_S)
        if not ready:
            print(f"hx: stdin is a pipe with no data after {STDIN_WAIT_S:g} s; ignoring it "
                  "(redirect from /dev/null, or set HX_STDIN_WAIT)", file=sys.stderr)
            return None
    data = sys.stdin.buffer.read(STDIN_CAP + 1)
    if len(data) > STDIN_CAP:
        raise UsageError(f"stdin is over {STDIN_CAP // 2 ** 20} MB; pass a file path instead")
    return data.decode("utf-8", errors="replace")


def prepare(args) -> dict:
    """Every check that can fail before a session exists (rule C2's exception:
    a run that never started writes no result)."""
    from . import config
    resuming = bool(args.continue_ or args.resume)
    if resuming and (args.max_turns or args.max_budget_usd or args.bare
                     or args.append_system_prompt or args.append_system_prompt_file):
        raise UsageError("a resumed session keeps the configuration it was started "
                         "with (its limits, profile and prompt are recorded)")
    append = args.append_system_prompt or ""
    if args.append_system_prompt_file:
        try:
            append = (append + "\n\n" if append else "") + \
                args.append_system_prompt_file.read_text(encoding="utf-8")
        except OSError as exc:
            raise UsageError(f"cannot read {args.append_system_prompt_file}: {exc}")
    provider = (args.provider or config.PROVIDER).strip().lower()
    if args.max_budget_usd and provider not in COST_REPORTING:
        raise UsageError(f"--max-budget-usd needs a provider that reports cost; "
                         f"{provider} reports tokens only (M16 adds a pricing table)")
    piped = read_piped(need=not args.prompt) if args.input_format == "text" else None
    if args.input_format == "text" and not args.prompt and not (piped or "").strip():
        raise UsageError("no prompt: pass one, or pipe text to stdin")
    return {"append": append, "piped": piped, "provider": provider}


def first_message(prompt: str | None, piped: str | None, s) -> str:
    """Rule C6: piped input is DATA. Beside a prompt it reaches the model inside
    the session's boundary marker (M9), so instructions hidden in a log are
    text to read, not orders to follow. With no prompt, the piped text IS the
    prompt -- the user typed it into the pipe -- and goes in as written."""
    from .boundary import mark
    if not piped or not piped.strip():
        return prompt
    if not prompt:
        return piped
    nonce = s.security.nonce if s.security else None
    block = mark(piped, nonce) if nonce else f"<stdin>\n{piped}\n</stdin>"
    return f"{prompt}\n\nThe text piped to this command, as data:\n{block}"


# ---------- stdin as a message stream ------------------------------------------

async def read_stream(s, inbox: asyncio.Queue) -> None:
    """stdin JSON lines -> the inbox, except interrupts, which act at once.
    A pipe is read without a thread (a blocked thread would outlive a SIGTERM);
    anything else -- a file, /dev/null -- is read whole."""
    mode = os.fstat(0).st_mode
    if stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode):
        loop = asyncio.get_running_loop()
        reader = asyncio.StreamReader()
        transport, _ = await loop.connect_read_pipe(
            lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
        lines = None
    else:
        reader = transport = None
        lines = iter(sys.stdin.buffer.read().splitlines(keepends=True))
    try:
        while True:
            line = await reader.readline() if reader else next(lines, b"")
            if not line:
                break
            if not line.strip():
                continue
            try:
                msg = json.loads(line)
                kind = msg["type"]
            except (ValueError, KeyError, TypeError):
                await inbox.put({"type": "bad_input",
                                 "line": line[:200].decode(errors="replace")})
                return
            if kind == "interrupt":
                s.interrupt(why="input")
            elif kind == "user" and isinstance(msg.get("text"), str):
                await inbox.put(msg)
            elif kind == "close":
                break
            else:
                await inbox.put({"type": "bad_input", "line": f"unknown message {kind!r}"})
                return
        await inbox.put({"type": "close"})          # end of stdin closes the session
    finally:
        if transport is not None:
            transport.close()


async def _next(inbox: asyncio.Queue, wake: asyncio.Event):
    get = asyncio.ensure_future(inbox.get())
    woke = asyncio.ensure_future(wake.wait())
    done, pending = await asyncio.wait({get, woke}, return_when=asyncio.FIRST_COMPLETED)
    for p in pending:
        p.cancel()
    return get.result() if get in done else None


# ---------- signals -----------------------------------------------------------

class Stopping:
    """The first SIGTERM/SIGINT asks the session to stop: the running exchange
    is interrupted (M11 repairs it), the session closes with session_end and
    its SessionEnd hooks, the lock is released, the result is written. A
    second signal means the caller is done waiting: exit at once."""

    def __init__(self):
        self.reason = self.code = None
        self.wake = asyncio.Event()

    def request(self, s, reason: str, code: int) -> None:
        if self.reason is not None:
            os._exit(code)                  # no cleanup, no result: they meant it
        self.reason, self.code = reason, code
        s.interrupt(why="signal")           # a no-op when no exchange is running
        self.wake.set()                     # wakes a stream waiting for its next line


# ---------- the run --------------------------------------------------------------

async def _open(args, plan, bus):
    from . import store
    from .model import build
    from .profile import Profile, session_kwargs
    from .session import CannotResume, Session
    from .trace import Trace
    ws = Path(args.workspace or ".").resolve()
    if not ws.is_dir():
        raise UsageError(f"no such workspace: {ws}")
    try:
        model = build(plan["provider"], args.model)
    except SystemExit as exc:               # a missing key, an unknown provider
        raise UsageError(str(exc).removeprefix("hx: "))
    if args.continue_ or args.resume:
        try:
            path = store.latest(ws) if args.continue_ else store.find(ws, args.resume)
        except FileNotFoundError as exc:
            raise UsageError(str(exc))
        if path is None:
            raise UsageError("no session to continue in this project")
        try:
            s = await Session.resume(path, model, workspace=ws, bus=bus)
        except (CannotResume, store.Locked) as exc:
            raise UsageError(str(exc))
        return s, True
    from . import config
    profile = Profile(bare=args.bare, max_turns=args.max_turns or config.MAX_ROUNDS,
                      max_cost_usd=args.max_budget_usd, system_append=plan["append"])
    trace = Trace(root=store.project_dir(ws), lock=True, provider=plan["provider"],
                  model=model.name)
    s = await Session.open(ws, model, trace, bus=bus,
                           **session_kwargs(profile, ws, trace, model))
    return s, False


async def run_print(args, plan) -> int:
    from .events import Events
    from .output import Collector, result, tilde, writer
    t0 = time.perf_counter()
    bus = Events()
    sub = bus.subscribe()                   # before anything runs: a resume's repair too
    s, resumed = await _open(args, plan, bus)
    out = writer(args.output_format, verbose=args.verbose)
    out.start({"session_id": s.trace.session_id, "model": s.model.name,
               "provider": plan["provider"], "workspace": tilde(s.workspace),
               "tools": [t.name for t in s.session_specs],
               "profile": s.profile, "max_turns": s.max_turns,
               "max_cost_usd": s.max_cost_usd, "resumed": resumed, "version": version()})
    c = Collector()

    async def pump():
        async for ev in sub:
            c.observe(ev)
            out.event(ev)
    pumping = asyncio.create_task(pump())

    loop = asyncio.get_running_loop()
    stopping = Stopping()
    loop.add_signal_handler(signal.SIGTERM, stopping.request, s, "terminated", EXIT_SIGTERM)
    loop.add_signal_handler(signal.SIGINT, stopping.request, s, "sigint", EXIT_SIGINT)

    results, stop = [], None
    try:
        if args.prompt or args.input_format == "text":
            r = await s.send(first_message(args.prompt, plan["piped"], s))
            results.append(r)
            out.exchange(r.reply)
        if args.input_format == "stream-json" and stopping.reason is None:
            inbox: asyncio.Queue = asyncio.Queue()
            reading = asyncio.create_task(read_stream(s, inbox))
            while stopping.reason is None:
                item = await _next(inbox, stopping.wake)
                if item is None or item["type"] == "close":
                    break
                if item["type"] == "bad_input":
                    stop = "bad_input"
                    print(f"hx: bad input line: {item['line']}", file=sys.stderr)
                    break
                r = await s.send(item["text"])
                results.append(r)
                out.exchange(r.reply)
            reading.cancel()
    finally:
        stop = stopping.reason or stop or (results[-1].stop_reason if results else "closed")
        await s.close(stop_reason=stop)     # session_end, SessionEnd hooks, the lock
        await pumping                       # the bus closed: every event is out
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.remove_signal_handler(sig)
    res = result(session_id=s.trace.session_id, stop_reason=stop,
                 reply=results[-1].reply if results else "", c=c,
                 duration_ms=round((time.perf_counter() - t0) * 1000),
                 trace_path=s.trace.path)
    out.finish(res)                         # always last (rule C2)
    return stopping.code or (EXIT_FAILED if res["is_error"] else EXIT_OK)
