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

Book: 2.8 (the agent SDK: hx as a headless, scriptable program).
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
# M17 built the last two (--fork-session, --name).
LATER: dict[str, str] = {}
MODES = ("default", "acceptEdits", "plan", "dontAsk", "bypass", "bypassPermissions")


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
    g.add_argument("-r", "--resume", metavar="ID", help="resume a session by id, name or path")
    # M17 (SES-7, SES-8)
    ap.add_argument("--fork-session", dest="fork_session", action="store_true",
                    help="with -c or -r: continue a copy; the original is left untouched")
    ap.add_argument("--name", help="name the session (hx -r NAME resumes it)")
    ap.add_argument("--model")
    ap.add_argument("--provider")
    ap.add_argument("--workspace", help="default: the current directory")
    ap.add_argument("--max-turns", type=_positive_int, help="rounds per exchange (200)")
    ap.add_argument("--max-budget-usd", type=_positive_float,
                    help="stop before the next round once the cost reaches this "
                         "(a run can end up to one round past it)")
    ap.add_argument("--task-wait", dest="task_wait", type=float, default=600, metavar="SECONDS",
                    help="print mode: wait this long for a background task to end before "
                         "stopping the rest (600; 0 stops them at once)")
    ap.add_argument("--append-system-prompt")
    ap.add_argument("--append-system-prompt-file", type=Path)
    ap.add_argument("--bare", action="store_true",
                    help="no hooks, skills or HX.md; every protection stays on")
    ap.add_argument("--sandbox", choices=("host", "docker"))
    # M22 (HDL-9): the Gym's session through the CLI -- `hx eval --via-cli`'s
    # driver, never a person's. Hidden: a checkout only, print mode only.
    ap.add_argument("--profile", choices=("gym",), help=argparse.SUPPRESS)
    ap.add_argument("--gym-task", type=Path, help=argparse.SUPPRESS)
    # M13: permissions (walkthrough section 17)
    ap.add_argument("--permission-mode", choices=MODES)
    ap.add_argument("--allowedTools", "--allowed-tools", dest="allowed", nargs="+",
                    action="extend", default=[], metavar="RULE", help="allow rules for this run")
    ap.add_argument("--disallowedTools", "--disallowed-tools", dest="disallowed", nargs="+",
                    action="extend", default=[], metavar="RULE", help="deny rules for this run")
    ap.add_argument("--settings", metavar="FILE|JSON", help="one more layer, above every file")
    ap.add_argument("--add-dir", dest="add_dir", action="append", default=[], metavar="DIR",
                    help="another readable and writable root (repeatable)")
    ap.add_argument("--trust-workspace", action="store_true",
                    help="load this folder's .hx/settings.json for this run only")
    ap.add_argument("--permission-prompt", choices=("stdio",),
                    help="asks go out and answers come in over stream-json")
    ap.add_argument("--verbose", action="store_true",
                    help="the live view on stderr (replies stream); stdout is unchanged")
    ap.add_argument("--include-partial-messages", dest="partials", action="store_true",
                    help="stream-json: also assistant_delta, tool_progress, model_retrying")
    ap.add_argument("--version", action="store_true")
    return ap


def version() -> str:
    """M22: the version from pyproject.toml only (core/buildinfo.py) -- the
    literal fallback that had to be edited by hand at every release is gone."""
    from .buildinfo import version as v
    from .trace import harness_sha
    return f"hx {v()} ({harness_sha()})"


def _reap() -> None:
    try:
        from .background import reap_stale
        from .store import hx_home
        for tid, pg in reap_stale(hx_home()):
            print(f"hx: stopped background task {tid} (process group {pg}) left by an hx "
                  "that exited without stopping it", file=sys.stderr)
    except Exception:                                      # noqa: BLE001
        pass                                               # never stops hx from starting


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
    _reap()                                # M20 (A6): a crashed hx's background tasks
    if args.sandbox:
        os.environ["HX_SANDBOX"] = args.sandbox
        from . import config
        config.SANDBOX = args.sandbox
    if not args.print:
        # M15 (CLI-1): hx, hx "prompt", hx -c, hx -r -- the interactive session.
        from .tui import run as interactive
        try:
            return interactive(args)
        except UsageError as exc:
            print(f"hx: {exc}", file=sys.stderr)
            return EXIT_USAGE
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
    check_session_flags(args)
    if getattr(args, "profile", None) == "gym":
        from .buildinfo import is_checkout
        if not is_checkout():
            raise UsageError("--profile gym needs a checkout of hx")
        if not args.print or resuming:
            raise UsageError("--profile gym runs one print-mode session")
        if args.gym_task is None or not (args.gym_task / "task.txt").is_file():
            raise UsageError("--profile gym needs --gym-task DIR (a Gym task)")
    append = args.append_system_prompt or ""
    if args.append_system_prompt_file:
        try:
            append = (append + "\n\n" if append else "") + \
                args.append_system_prompt_file.read_text(encoding="utf-8")
        except OSError as exc:
            raise UsageError(f"cannot read {args.append_system_prompt_file}: {exc}")
    perms, profile = permissions(args)
    provider = (args.provider or perms.eff.scalars.get("provider") or config.PROVIDER).strip().lower()
    if args.max_budget_usd and provider not in COST_REPORTING:
        # M16 (K5): a table price is enough; a model with neither is refused,
        # because a limit over unknown costs would never trip.
        from . import models
        mname = args.model or perms.eff.scalars.get("model") or config.MODEL
        if models.lookup(mname).price is None:
            raise UsageError(f"--max-budget-usd needs a known cost: {provider} reports none and "
                             f"{mname} has no price in core/models.json")
    piped = read_piped(need=not args.prompt) if args.input_format == "text" else None
    if args.input_format == "text" and not args.prompt and not (piped or "").strip():
        raise UsageError("no prompt: pass one, or pipe text to stdin")
    if args.partials and args.output_format != "stream-json":
        raise UsageError("--include-partial-messages needs --output-format stream-json")
    for note in profile_notes(perms):
        print(f"hx: {note}", file=sys.stderr)
    # M14: stream when someone is watching -- the live view or partial lines.
    # HX_STREAM=0 forces the non-streaming path (a misbehaving gateway, a bisect).
    stream = bool(args.verbose or args.partials) and os.getenv("HX_STREAM", "1") != "0"
    return {"append": append, "piped": piped, "provider": provider, "perms": perms,
            "profile": profile, "stream": stream}


def check_session_flags(args) -> None:
    """M17: --fork-session needs a session to fork; --name must be a name."""
    if getattr(args, "fork_session", False) and not (args.continue_ or args.resume):
        raise UsageError("--fork-session needs -c or -r ID: there is nothing to fork")
    if getattr(args, "name", None) is not None:
        from .store import BadName, check_name
        try:
            args.name = check_name(args.name)
        except BadName as exc:
            raise UsageError(f"--name: {exc}")


def _rules(flag: str, texts) -> tuple:
    """Each --allowedTools / --disallowedTools word is a rule; a comma-separated
    list is accepted too, except inside parentheses."""
    from .rules import RuleError, parse
    out = []
    for t in texts:
        depth, cur = 0, ""
        for ch in t:
            depth += ch == "("
            depth -= ch == ")"
            if ch == "," and depth == 0:
                out.append(cur.strip())
                cur = ""
            else:
                cur += ch
        if cur.strip():
            out.append(cur.strip())
    for i, r in enumerate(out):
        try:
            parse(r)
        except RuleError as exc:
            raise UsageError(f"{flag} [{i}]: {exc}")
    return tuple(out)


def permissions(args):
    """M13: everything about permissions that can be a usage error, found
    before the session opens (rule C2)."""
    from . import config, settings
    from .profile import Profile, permissions_for
    if args.permission_prompt and not (args.input_format == "stream-json"
                                       and args.output_format == "stream-json"):
        raise UsageError("--permission-prompt stdio needs --input-format stream-json and "
                         "--output-format stream-json: requests go out and answers come in "
                         "as JSON lines")
    home = Path.home().resolve()
    for d in args.add_dir:
        real = Path(d).expanduser().resolve()
        if not real.is_dir():
            raise UsageError(f"--add-dir {d}: no such directory")
        if real in (Path("/"), home):
            raise UsageError(f"--add-dir {d}: refusing to let the agent write "
                             f"{'everywhere' if real == Path('/') else 'your whole home directory'}")
    profile = Profile(bare=args.bare, mode=args.permission_mode,
                      allowed=_rules("--allowedTools", args.allowed),
                      disallowed=_rules("--disallowedTools", args.disallowed),
                      settings_arg=args.settings,
                      add_dirs=tuple(str(Path(d).expanduser().resolve()) for d in args.add_dir),
                      trust_flag=args.trust_workspace, backend=args.sandbox)
    ws = Path(args.workspace or ".").resolve()
    try:
        perms, _state = permissions_for(profile, ws)
    except settings.SettingsError as exc:
        raise UsageError(str(exc))
    backend = perms.eff.backend or config.SANDBOX
    if backend != config.SANDBOX:            # a settings file asked for docker
        os.environ["HX_SANDBOX"] = backend
        config.SANDBOX = backend
    if perms.mode == "bypass" and hasattr(os, "geteuid") and os.geteuid() == 0 \
            and config.SANDBOX != "docker":
        raise UsageError("bypass mode as root needs the docker backend (--sandbox docker): "
                         "on the host, a mistake would be everyone's")
    return perms, profile


def profile_notes(perms) -> list[str]:
    from .profile import notes
    return notes(perms)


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

async def run_text(s, text: str, out, results: list) -> str | None:
    """M16 (K1): one line of input in print mode -- a command if it starts with
    "/" and names one, else a message. Returns a stop reason, or None."""
    from .commands import UnknownCommand, dispatch, parse
    try:
        found = parse(text, s.commands)
    except UnknownCommand as exc:
        print(f"hx: unknown command {exc} (/help lists them)", file=sys.stderr)
        return "bad_input"
    if found is None:
        results += await send_all(s, text, out)
        return None
    r = await dispatch(s, text, front="print")
    out.command(r)
    if r.then == "send":
        results += await send_all(s, r.message, out)
    elif r.then == "exit":
        return "closed"
    return None


async def read_stream(s, inbox: asyncio.Queue, approver=None, out=None) -> None:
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
            elif kind == "permission_response" and approver is not None:
                # M13: straight to the waiting ask, never the inbox -- the session
                # is blocked INSIDE a turn, and the inbox is read between
                # exchanges: routing it there would deadlock (section 16).
                if not approver.answer(msg) and not approver.stale(msg):
                    await inbox.put({"type": "bad_input",
                                     "line": f"no permission request {msg.get('id')!r} is waiting"})
                    return
            elif kind == "question_response" and approver is not None:
                # M18: the same rule as a permission_response -- the session is
                # waiting INSIDE a tool call; the inbox would deadlock.
                if not approver.answer_question(msg) and not approver.stale(msg):
                    await inbox.put({"type": "bad_input",
                                     "line": f"no question {msg.get('id')!r} is waiting"})
                    return
            elif kind == "user" and isinstance(msg.get("text"), str):
                if out is not None and s.busy and is_instrument(msg["text"], s.commands):
                    # M16 (CMD-5, K2): an instrument answers at once, mid-exchange.
                    from .commands import dispatch
                    asyncio.ensure_future(_answer(s, msg["text"], out))
                elif msg.get("steer") and s.busy:
                    # M15 (SES-4): at once, like an interrupt -- the message joins
                    # the RUNNING exchange at its next batch boundary.
                    s.steer(msg["text"])
                else:
                    await inbox.put(msg)
            elif kind == "permission_mode" and isinstance(msg.get("mode"), str):
                # M15: the engine's mode setter, recorded (H1).
                try:
                    s.permissions.set_mode(msg["mode"], s.trace, why="input")
                except (ValueError, PermissionError) as exc:
                    await inbox.put({"type": "bad_input", "line": str(exc)})
                    return
            elif kind == "close":
                break
            else:
                await inbox.put({"type": "bad_input", "line": f"unknown message {kind!r}"})
                return
        await inbox.put({"type": "close"})          # end of stdin closes the session
    finally:
        if transport is not None:
            transport.close()


def is_instrument(text: str, custom: dict | None = None) -> bool:
    from .commands import UnknownCommand, parse
    try:
        found = parse(text, custom)
    except UnknownCommand:
        return False
    return found is not None and found[0].kind == "instrument"


async def _answer(s, text: str, out) -> None:
    from .commands import dispatch
    out.command(await dispatch(s, text, front="print"))


async def _next(inbox: asyncio.Queue, wake: asyncio.Event):
    get = asyncio.ensure_future(inbox.get())
    woke = asyncio.ensure_future(wake.wait())
    done, pending = await asyncio.wait({get, woke}, return_when=asyncio.FIRST_COMPLETED)
    for p in pending:
        p.cancel()
    return get.result() if get in done else None


def stdin_is_stream() -> bool:
    try:
        mode = os.fstat(0).st_mode
    except OSError:
        return False
    return stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode)


async def send_all(s, text: str, out=None) -> list:
    """M15: one exchange, then any messages still queued when it ended -- a
    steer that arrived during the final reply -- as the next exchange, joined.
    An interrupted exchange has given its queue back (H4): nothing follows."""
    results = []
    while True:
        r = await s.send(text)
        results.append(r)
        if r.stop_reason == "prompt_blocked":           # M19: the reason is the person's
            why = (getattr(s, "last_blocked", None) or {}).get("reason")
            print(f"hx: not sent: a UserPromptSubmit hook blocked this message"
                  + (f": {why}" if why else ""), file=sys.stderr)
        if out is not None:
            out.exchange(r.reply)
        left = s.take_queued() if r.stop_reason != "interrupted" else []
        if not left:
            return results
        text = "\n\n".join(left)


NOTICE_RUN = 3          # M20 (A9): notice exchanges in a row, at most


async def drain_tasks(s, out, results: list, wait_s: float) -> None:
    """M20 (A9). Print mode has no person to come back: a background task's
    notice opens its own exchange (origin "task"). It waits `wait_s` seconds
    for a running task to end -- measured from the last one that did -- then
    stops the rest, and the model hears that too. At most NOTICE_RUN notice
    exchanges, so a model that starts a task in every reply cannot loop."""
    bg = getattr(s, "bg", None)
    if bg is None:
        return
    for _ in range(NOTICE_RUN):
        if bg.running_count():
            if wait_s <= 0 or not await bg.wait_idle(wait_s):
                for tid, t in list(bg.items.items()):
                    if t.status == "running":
                        await bg.stop(tid, "print_wait")
        if not bg.unannounced():
            return
        r = await s.send("", origin="task")
        results.append(r)
        if out is not None:
            out.exchange(r.reply)
        if r.stop_reason in ("interrupted", "cost_limit", "model_error"):
            return


# ---------- the stdio approver (M13, walkthrough section 16) -------------------

class StdioApprover:
    """Asks go out as permission_request lines; read_stream() hands each
    permission_response to answer(). An interrupt or a signal cancels the
    wait, and M11 repairs the call as interrupted -- an ask is a place where
    a session can be stopped, like any other."""

    def __init__(self, out):
        self.out, self.pending, self.n = out, {}, 0
        self.questions, self.q = {}, 0                 # M18
        # Ids already asked and settled -- answered, or cancelled by an
        # interrupt. An answer to one crossed the interrupt on the wire (the
        # person clicked Allow as Esc landed): the client cannot know, so it
        # is dropped. Only an id hx never sent is the client's bug.
        self.settled: set[str] = set()

    def stale(self, msg: dict) -> bool:
        return msg.get("id") in self.settled

    async def __call__(self, call, d):
        from .policy import Answer
        self.n += 1
        rid = f"pr_{self.n}"
        fut = asyncio.get_running_loop().create_future()
        self.pending[rid] = fut
        self.out.line({"type": "permission_request", "id": rid, "tool": call.name,
                       "args": call.args, "category": d.category, "rule": d.rule,
                       "reason": d.reason, "mode": d.mode,
                       "suggest": [x.to_json() for x in d.suggest]})
        try:
            return await fut
        finally:
            self.pending.pop(rid, None)
            self.settled.add(rid)

    def answer(self, msg: dict) -> bool:
        from .policy import Answer
        fut = self.pending.get(msg.get("id"))
        if fut is None or fut.done():
            return False
        fut.set_result(Answer(bool(msg.get("allow")), bool(msg.get("remember")),
                              str(msg.get("feedback") or "")[:2000]))
        return True

    # -- M18 (walkthrough section 15): plans and questions, the same way --

    async def ask(self, kind: str, payload: dict):
        """The session's ask callback: a question_request line out, the
        question_response routed straight back by read_stream()."""
        self.q += 1
        qid = f"q_{self.q}"
        fut = asyncio.get_running_loop().create_future()
        self.questions[qid] = fut
        self.out.line({"type": "question_request", "id": qid, "kind": kind, **payload})
        try:
            return await fut
        finally:
            self.questions.pop(qid, None)
            self.settled.add(qid)

    def answer_question(self, msg: dict) -> bool:
        from .policy import Reply
        fut = self.questions.get(msg.get("id"))
        if fut is None or fut.done():
            return False
        c = msg.get("choice")
        fut.set_result(Reply(c if isinstance(c, int) and not isinstance(c, bool) else None,
                             str(msg.get("text") or "")[:2000], "person"))
        return True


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
    path = None
    if args.continue_ or args.resume:
        try:
            path = store.latest(ws) if args.continue_ else store.find(ws, args.resume)
        except FileNotFoundError as exc:
            raise UsageError(str(exc))
        if path is None:
            raise UsageError("no session to continue in this project")
        if getattr(args, "fork_session", False):
            # M17 (SES-7): continue a COPY. The original is read once and never
            # written, so its hash stays what it was (R8).
            try:
                path = store.fork(path, ws, name=getattr(args, "name", None))
            except (OSError, ValueError) as exc:
                raise UsageError(f"cannot fork {path}: {exc}")
    # M16 (MOD-1): /model, then --model, then HX_MODEL / settings. A resumed
    # session continues with the model it last switched to.
    name = args.model or (last_model(path) if path else None) \
        or plan["perms"].eff.scalars.get("model")
    try:
        model = build(plan["provider"], name, deferred=plan.get("deferred", False))
    except SystemExit as exc:               # a missing key, an unknown provider
        raise UsageError(str(exc).removeprefix("hx: "))
    from . import models
    if models.lookup(model.name).tools is False:  # M16 (MOD-6): the capability check
        raise UsageError(f"{model.name} cannot call tools (core/models.json); "
                         "hx needs a model that can")
    if path is not None:
        try:
            s = await Session.resume(path, model, workspace=ws, bus=bus,
                                     permissions=plan["perms"], approve=plan.get("approve"),
                                     stream=plan.get("stream", False),
                                     add_dirs=tuple(plan["perms"].eff.dirs),
                                     approve_network=plan.get("approve_network"),
                                     ask=plan.get("ask"))
        except (CannotResume, store.Locked) as exc:
            raise UsageError(str(exc))
        s.provider = plan["provider"]
        if getattr(args, "name", None) and not getattr(args, "fork_session", False):
            s.rename(args.name)                 # M17: -r ID --name NAME renames it
        return s, True
    from . import config
    if getattr(args, "profile", None) == "gym":
        # M22 (HDL-9, D2): exactly the Gym's session -- evals/run.py's own
        # function builds the arguments, so the two drivers cannot drift.
        # No Permissions, no front-end tools, the task's budget and hooks.
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        from evals.run import gym_kwargs
        task_dir = args.gym_task.resolve()
        trace = Trace(root=store.project_dir(ws), lock=True, provider=plan["provider"],
                      model=model.name, task_id=task_dir.name)
        s = await Session.open(ws, model, trace, bus=bus,
                               **gym_kwargs(task_dir, ws, trace, model))
        s.provider = plan["provider"]
        return s, False
    from dataclasses import replace as _replace
    rounds = plan["perms"].eff.scalars.get("maxToolRounds")
    profile = _replace(plan["profile"], max_turns=args.max_turns or rounds or config.MAX_ROUNDS,
                       max_cost_usd=args.max_budget_usd, system_append=plan["append"])
    trace = Trace(root=store.project_dir(ws), lock=True, provider=plan["provider"],
                  model=model.name)
    s = await Session.open(ws, model, trace, bus=bus, approve=plan.get("approve"),
                           stream=plan.get("stream", False),
                           approve_network=plan.get("approve_network"),
                           name=getattr(args, "name", None), ask=plan.get("ask"),
                           approve_mcp=plan.get("approve_mcp"),   # M21: None in print mode (X3)
                           # M22 (D7): interactive only -- print mode's init event
                           # lists the servers' states, so it waits for them.
                           defer_mcp=plan.get("defer_mcp", False),
                           **session_kwargs(profile, ws, trace, model, perms=plan["perms"],
                                            can_ask=plan.get("ask") is not None))
    s.provider = plan["provider"]
    return s, False


def last_model(path) -> str | None:
    """The model a recorded session last switched to (M16), or None."""
    import json as _json
    name = None
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"model_switch"' in line:
                    try:
                        name = _json.loads(line).get("new") or name
                    except ValueError:
                        pass
    except OSError:
        return None
    return name


async def run_print(args, plan) -> int:
    from .events import Events
    from .output import Collector, result, tilde, writer
    t0 = time.perf_counter()
    bus = Events()
    sub = bus.subscribe()                   # before anything runs: a resume's repair too
    out = writer(args.output_format, verbose=args.verbose, partials=args.partials)
    approver = StdioApprover(out) if args.permission_prompt == "stdio" else None
    plan["approve"] = approver
    plan["ask"] = approver.ask if approver is not None else None   # M18 (P6)
    s, resumed = await _open(args, plan, bus)
    out.start({"session_id": s.trace.session_id, "model": s.model.name,
               "provider": plan["provider"], "workspace": tilde(s.workspace),
               "tools": [t.name for t in s.session_specs],
               # M21: each server and how it started (never a value)
               "mcp_servers": [{"name": c.name, "status": c.status, "source": c.cfg.source,
                                **({"error": c.error} if c.error else {})}
                               for c in (s.mcp.by_server.values() if s.mcp else ())],
               "profile": s.profile, "max_turns": s.max_turns,
               "max_cost_usd": s.max_cost_usd, "resumed": resumed, "version": version(),
               # M13: HDL-2's "init lists ... the permission mode"
               "permission_mode": s.permissions.mode, "trust": s.permissions.eff.trust,
               # M14
               "streaming": bool(getattr(s, "stream", False)), "partial_messages": args.partials})
    c = Collector(model=s.model.name, table_pricing=bool(getattr(s, "table_pricing", False)))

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
    reading = None
    inbox: asyncio.Queue = asyncio.Queue()
    try:
        if args.input_format == "stream-json" and stdin_is_stream():
            # M15: read BEFORE the first exchange, so a steer sent during a -p
            # prompt's exchange reaches it instead of waiting in the pipe.
            reading = asyncio.create_task(read_stream(s, inbox, approver, out))
        if args.prompt or args.input_format == "text":
            if args.prompt and args.prompt.startswith("/") and not plan["piped"]:
                stop = await run_text(s, args.prompt, out, results)       # M16: a command
            else:
                results += await send_all(s, first_message(args.prompt, plan["piped"], s), out)
                if stopping.reason is None and args.input_format == "text":
                    await drain_tasks(s, out, results, args.task_wait)        # M20
        if args.input_format == "stream-json" and stopping.reason is None:
            if reading is None:
                reading = asyncio.create_task(read_stream(s, inbox, approver, out))
            while stopping.reason is None and stop is None:
                item = await _next(inbox, stopping.wake)
                if item is None or item["type"] == "close":
                    break
                if item["type"] == "bad_input":
                    stop = "bad_input"
                    print(f"hx: bad input line: {item['line']}", file=sys.stderr)
                    break
                stop = await run_text(s, item["text"], out, results)
    finally:
        if reading is not None:
            reading.cancel()
        stop = stopping.reason or stop or (results[-1].stop_reason if results else "closed")
        await s.close(stop_reason=stop)     # session_end, SessionEnd hooks, the lock
        await pumping                       # the bus closed: every event is out
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.remove_signal_handler(sig)
    res = result(session_id=s.trace.session_id, stop_reason=stop,
                 reply=results[-1].reply if results else getattr(out, "command_text", ""), c=c,
                 duration_ms=round((time.perf_counter() - t0) * 1000),
                 trace_path=s.trace.path)
    out.finish(res)                         # always last (rule C2)
    # M17 (CKP-5): collect old checkpoints after the result, where it delays nothing.
    from .store import gc_quietly
    gc_quietly(s.workspace, plan["perms"].eff.scalars.get("cleanupPeriodDays"))
    return stopping.code or (EXIT_FAILED if res["is_error"] else EXIT_OK)
