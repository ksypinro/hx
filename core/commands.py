"""M16 -- slash commands: one registry for every front end (spec CMD-1, CMD-2,
CMD-5; walkthrough sections 07, 08, 16).

A command is input that STARTS with "/" and names an entry here. It is never
sent to the model. The TUI, line mode and print mode parse with parse() and
run with dispatch(), so a command cannot behave one way in one front end and
another way in the next (PR-1, K1). Four kinds; the kind decides WHEN it runs:

    instrument  reads the session, changes nothing, records nothing:
                answers at once, even while an exchange runs (K2, CMD-5)
    control     changes the conversation; waits for the exchange to end and is
                recorded where it acts: compaction{trigger: manual}, model_switch (K3)
    session     ends or replaces the session -- the FRONT END does it, from
                CommandResult.then, because only it knows how it was started
    project     works on the workspace on the person's behalf (/init sends a
                message: an ordinary exchange, through the gate)
"""
from __future__ import annotations

import asyncio
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable

KINDS = ("instrument", "control", "session", "project")


@dataclass(frozen=True)
class Command:
    name: str
    kind: str
    help: str
    args: str
    run: Callable[..., Awaitable["CommandResult"]]


@dataclass
class CommandResult:
    name: str
    text: str
    data: dict = field(default_factory=dict)
    ok: bool = True
    then: str | None = None            # "send" | "clear" | "resume" | "fork" | "exit" -- the front end's
    message: str | None = None         # then="send": the message; then="resume": the session id

    def to_json(self) -> dict:
        d = {"type": "command_result", "name": self.name, "ok": self.ok, "text": self.text,
             "data": self.data}
        if self.then:
            d["then"] = self.then
        return d


class UnknownCommand(ValueError):
    pass


class MustWait(RuntimeError):
    """A control, session or project command typed while an exchange runs."""


REGISTRY: dict[str, Command] = {}


def command(name: str, kind: str, help: str, args: str = ""):
    assert kind in KINDS and name.startswith("/")

    def register(fn):
        REGISTRY[name] = Command(name, kind, help, args, fn)
        return fn
    return register


def parse(text: str):
    """(Command, args) | None. Only the START of the input names a command, and
    a path is not one: "/etc/hosts is wrong" is a message (two slashes in the
    first word). An unknown name raises: a typo is never sent to the model."""
    if not text.startswith("/"):
        return None
    name, _, rest = text.strip().partition(" ")
    if "/" in name[1:] or name == "/":
        return None
    cmd = REGISTRY.get(name)
    if cmd is None:
        raise UnknownCommand(name)
    return cmd, rest.strip()


def is_command(text: str) -> bool:
    try:
        return parse(text) is not None
    except UnknownCommand:
        return True


async def dispatch(session, text: str, *, front: str = "tui") -> CommandResult:
    found = parse(text)
    if found is None:
        raise ValueError("not a command")
    cmd, args = found
    if session.busy and cmd.kind != "instrument":
        raise MustWait(cmd.name)
    if front == "print" and cmd.kind == "session" and cmd.name != "/exit":
        return CommandResult(cmd.name, f"{cmd.name} is a front-end command: in print mode a "
                             "process is one session -- start another (hx -p), or continue "
                             "one with -c / -r ID", ok=False)
    return await cmd.run(session, args)


# ---------- instruments -----------------------------------------------------------

@command("/help", "instrument", "keys and every command")
async def _help(s, args):
    lines = ["commands (instruments answer at once; the rest wait for the exchange to end)"]
    for name, c in sorted(REGISTRY.items()):
        lines.append(f"  {(name + ' ' + c.args).strip():<20} {c.kind:<11} {c.help}")
    return CommandResult("/help", "\n".join(lines),
                         {"commands": [{"name": n, "kind": c.kind, "args": c.args, "help": c.help}
                                       for n, c in sorted(REGISTRY.items())]})


@command("/context", "instrument", "the window by category; the total is the provider's count")
async def _context(s, args):
    from .report import context_report, context_text
    r = context_report(s)
    return CommandResult("/context", context_text(r), r)


@command("/cost", "instrument", "tokens, cache and cost by model, each with its source")
async def _cost(s, args):
    from .report import cost_report, cost_text
    r = cost_report(session_events(s))
    r["session"] = r["session"] or s.trace.session_id
    return CommandResult("/cost", cost_text(r), r)


@command("/status", "instrument", "model, mode, trust, sandbox, memory, git, budget")
async def _status(s, args):
    from . import config, models
    from .output import tilde
    info = models.lookup(s.model.name)
    box = getattr(s, "box", None)
    d = {"session": s.trace.session_id, "model": s.model.name, "model_known": info.known,
         "window": info.window, "tools": info.tools, "mode": s.permissions.mode,
         "trust": s.permissions.eff.trust, "sandbox": config.SANDBOX,
         "egress": getattr(box, "egress", None), "memory_files": list(s.memory_files),
         "git_branch": s.git.branch if s.git else None, "context_layout": s.layout,
         "budget": s.budget.tokens, "budget_from": s.budget_from,
         "exchanges": s.exchange, "workspace": tilde(s.workspace)}
    lines = [f"session   {d['session']} · {d['exchanges']} exchange(s) · {d['workspace']}",
             f"model     {d['model']}" + ("" if info.known else " (not in core/models.json)")
             + (f" · window {info.window:,}" if info.window else " · window unknown")
             + ("" if info.tools is not None else " · tool calling not verified"),
             f"mode      {d['mode']} · trust {d['trust']}",
             f"sandbox   {d['sandbox']} · {d['egress']}",
             "memory    " + (", ".join(f"{m['path']} ({m['chars']} chars)" for m in s.memory_files)
                            or "none"),
             f"git       {d['git_branch'] or 'not a repository (or not captured)'}",
             f"context   layout {s.layout} · budget {s.budget.tokens or 'unbounded'} "
             f"(from {s.budget_from})"]
    return CommandResult("/status", "\n".join(lines), d)


@command("/permissions", "instrument", "the mode and every rule, with its source")
async def _permissions(s, args):
    p = s.permissions
    out = [f"mode       {p.mode}   (ring: {' -> '.join(p.ring())})", f"trust      {p.eff.trust}"]
    rules = []
    for tier in ("deny", "ask", "allow"):
        for r in p.rules[tier]:
            out.append(f"{tier:<10} {r.raw:<40} {r.path or r.source}")
            rules.append({"tier": tier, "rule": r.raw, "source": r.path or r.source})
    if not rules:
        out.append("no rules: the mode decides (hx permissions for the full listing)")
    return CommandResult("/permissions", "\n".join(out), {"mode": p.mode, "rules": rules})


@command("/memory", "instrument", "the memory files loaded, in order, with sizes")
async def _memory(s, args):
    files = list(s.memory_files)
    lines = [f"  {i}. {m['path']}  {m['chars']} chars" for i, m in enumerate(files, 1)] \
        or ["  no memory files loaded"]
    warn = local_not_ignored(s.workspace)
    if warn:
        lines.append(f"  ! {warn}")
    if s.compact_instructions:
        lines.append("  ## Compact instructions: given to every compaction's summary")
    lines.append("  an edit takes effect in the next session (or after /clear): the opening "
                 "message is never rewritten mid-session")
    return CommandResult("/memory", "\n".join(["memory, least specific first"] + lines),
                         {"files": files, "warning": warn})


@command("/diff", "instrument", "the working tree's diff (never sent to the model)")
async def _diff(s, args):
    ws = str(s.workspace)
    try:
        stat = _git(ws, "diff", "--stat")
        body = _git(ws, "diff")
    except (OSError, subprocess.TimeoutExpired) as exc:
        return CommandResult("/diff", f"git failed: {exc}", ok=False)
    if stat is None:
        return CommandResult("/diff", "not a git repository", ok=False)
    text = (stat.strip() + "\n\n" + body) if stat.strip() else "no changes in the working tree"
    cap = 20_000
    data = {"stat": stat, "diff": body[:cap], "truncated": len(body) > cap}
    return CommandResult("/diff", text if len(text) <= cap else text[:cap] + "\n... (truncated)",
                         data)


# ---------- controls --------------------------------------------------------------

@command("/compact", "control", "compact now, keeping what the focus names", "[focus]")
async def _compact(s, args):
    from .compact import NothingToCompact
    try:
        ev = await s.compact_now(args)
    except NothingToCompact as exc:
        return CommandResult("/compact", f"nothing to compact: {exc}", ok=False)
    text = (f"compacted: {ev['folded_turns']} rounds folded ({ev['strategy']}) · "
            f"{ev.get('after_tokens', 0):,} tokens after" + (f" · focus kept: {args}" if args else ""))
    return CommandResult("/compact", text, {k: ev.get(k) for k in (
        "strategy", "folded_turns", "kept_turns", "after_tokens", "summary_cost_usd")})


@command("/model", "control", "switch the model for the next exchange", "[name]")
async def _model(s, args):
    from . import models
    if not args:
        lines = [f"current: {s.model.name}", "in core/models.json:"]
        for name, m in sorted(models.table().items()):
            p = m.get("price")
            price = (f"${p['input']}/{p['cached_input']}/{p['output']} per M" if p else "no price")
            win = f"window {m['window']:,}" if m.get("window") else "window unknown"
            lines.append(f"  {name:<34} {win:<18} {price}")
        return CommandResult("/model", "\n".join(lines), {"current": s.model.name})
    try:
        ev = await s.switch_model(args)
    except ValueError as exc:
        return CommandResult("/model", str(exc), ok=False)
    cold = f"${ev['est_cold_usd']:.5f}" if ev["est_cold_usd"] is not None else "unknown"
    warm = f"${ev['est_warm_usd']:.5f}" if ev["est_warm_usd"] is not None else "unknown"
    text = (f"model: {ev['old']} -> {ev['new']} · the next request is cold: about "
            f"{ev['cold_tokens']:,} tokens uncached ({cold} instead of {warm}) · budget "
            f"{ev['budget']['tokens']} (from {ev['budget_from']})")
    return CommandResult("/model", text, ev)


@command("/rewind", "control", "list checkpoints, or restore one", "[N both|conversation|code]")
async def _rewind(s, args):
    """CKP-2. No argument: the checkpoints of this conversation, newest first.
    `N MODE [--overwrite]` acts; `undo` undoes the last code restore. Headless,
    files changed after hx last wrote them are skipped unless --overwrite says
    the decision is made (CKP-4, R4)."""
    words = args.split()
    if not words:
        rows = await asyncio.to_thread(s.checkpoint_list)
        if not rows:
            return CommandResult("/rewind", "no checkpoints yet: one opens with each message",
                                 {"checkpoints": []})
        lines = ["checkpoints, newest first (/rewind N both|conversation|code)"]
        for r in rows:
            label = f"undo the restore after #{r['exchange']}" if r["undo"] else f"#{r['exchange']}"
            files = f"{len(r['files'])} file(s)" if r["files"] else "no files"
            out = f" · {len(r['outside'])} outside" if r["outside"] else ""
            unk = "" if r["outside_known"] else " · outside changes not known"
            lines.append(f"  {label:<26} {r['prompt'].splitlines()[0][:48] if r['prompt'] else '':<48} "
                         f"{files}{out}{unk}")
        return CommandResult("/rewind", "\n".join(lines), {"checkpoints": rows})
    overwrite_all = "--overwrite" in words
    words = [w for w in words if w != "--overwrite"]
    undo = words[0] == "undo"
    try:
        if undo:
            point = next((r for r in await asyncio.to_thread(s.checkpoint_list) if r["undo"]), None)
            if point is None:
                return CommandResult("/rewind", "no code restore to undo", ok=False)
            to, mode = point["exchange"], "code"
        else:
            to = int(words[0].lstrip("#"))
            mode = words[1] if len(words) > 1 else "both"
        overwrite = ()
        if overwrite_all and s.checkpoints is not None:
            overwrite = [r for r in s.checkpoints.last_written] + \
                [rel for m in s.checkpoints.manifests for rel in m.files]
        ev = await s.rewind(to, mode, overwrite=overwrite, undo=undo)
    except (ValueError, IndexError) as exc:
        return CommandResult("/rewind", str(exc) if str(exc) else "usage: /rewind N both|conversation|code",
                             ok=False)
    return CommandResult("/rewind", rewind_text(ev), ev)


def rewind_text(ev: dict) -> str:
    from .checkpoints import describe_rewind
    return describe_rewind(ev)


PLAN_ON_TEXT = "plan mode: the agent reads and plans; it will ask before changing anything"


@command("/plan", "control", "plan mode; with a task, send it to be planned", "[task]")
async def _plan(s, args):
    """M18 (CMD-2, walkthrough section 08). The same setter Shift+Tab and
    stream-json's permission_mode use, so mode_changed is recorded the same
    way; the next message then carries the plan-mode note."""
    p = s.permissions
    was = p.mode
    if was != "plan":
        try:
            p.set_mode("plan", s.trace if s.started else None, why="user")
        except (ValueError, PermissionError) as exc:
            return CommandResult("/plan", str(exc), ok=False)
    text = PLAN_ON_TEXT if was != "plan" else "already in plan mode"
    if args:
        return CommandResult("/plan", text, {"mode": "plan", "was": was}, then="send",
                             message=args)
    return CommandResult("/plan", text, {"mode": "plan", "was": was})


@command("/rename", "control", "name this session (hx -r NAME resumes it)", "NAME")
async def _rename(s, args):
    from .store import BadName
    if not args:
        return CommandResult("/rename", f"this session is {s.name or 'unnamed'}: /rename NAME",
                             {"name": s.name})
    try:
        r = s.rename(args)
    except BadName as exc:
        return CommandResult("/rename", str(exc), ok=False)
    return CommandResult("/rename", f"named {r['name']}" + (f" (was {r['old']})" if r["old"] else ""), r)


# ---------- session ---------------------------------------------------------------

@command("/clear", "session", "close this session and open a fresh one here")
async def _clear(s, args):
    return CommandResult("/clear", "a new session", then="clear")


@command("/resume", "session", "list this project's sessions, or switch to one", "[id]")
async def _resume(s, args):
    from . import store
    if args:
        return CommandResult("/resume", f"resuming {args}", then="resume", message=args)
    rows = sessions(s.workspace)
    lines = [f"  {r['id']}  {(r['name'] or '')[:16]:<16} {r['age']:<5} {r['exchanges']:>3} exch  "
             f"{r['first'][:50]}" for r in rows[:20]] or ["  no sessions in this project yet"]
    return CommandResult("/resume", "\n".join(["sessions here, newest first (/resume ID)"] + lines),
                         {"sessions": rows})


@command("/branch", "session", "fork this session into a new one, and switch to it", "[name]")
async def _branch(s, args):
    """SES-7. The front end closes this session, forks its file (store.fork)
    and resumes the fork; the original is never written again by the fork."""
    from .store import BadName, check_name
    if args:
        try:
            check_name(args)
        except BadName as exc:
            return CommandResult("/branch", str(exc), ok=False)
    if not s.started:
        return CommandResult("/branch", "nothing to fork yet: send a message first", ok=False)
    return CommandResult("/branch", "forking this session" + (f" as {args}" if args else ""),
                         {"name": args or None}, then="fork", message=args or None)


@command("/exit", "session", "close the session")
async def _exit(s, args):
    return CommandResult("/exit", "bye", then="exit")


# ---------- project ---------------------------------------------------------------

INIT_PROMPT = ("Read this repository and write HX.md at its root: the commands to build, "
               "test and lint; the conventions a contributor must follow; the layout, one "
               "line per important directory; anything surprising. Under 4,000 characters, "
               "pointers rather than content. If HX.md exists, read it first and improve it "
               "instead of replacing what is still true.")


@command("/init", "project", "ask the agent to draft HX.md from the codebase")
async def _init(s, args):
    return CommandResult("/init", "asking the agent to draft HX.md (an ordinary exchange; "
                         "the write goes through the gate)", then="send", message=INIT_PROMPT)


# ---------- helpers ---------------------------------------------------------------

def session_events(s) -> list[dict]:
    events = getattr(s.trace, "events", None)
    if events is not None:
        return list(events)
    from .trace import read
    return read(s.trace.path, torn_tail_ok=True).events


def _git(ws: str, *a) -> str | None:
    r = subprocess.run(["git", "-C", ws, *a], capture_output=True, text=True, timeout=10,
                       stdin=subprocess.DEVNULL)
    return r.stdout if r.returncode == 0 else None


def local_not_ignored(ws) -> str | None:
    p = Path(ws) / "HX.local.md"
    if not p.exists():
        return None
    try:
        r = subprocess.run(["git", "-C", str(ws), "check-ignore", "-q", "HX.local.md"],
                           capture_output=True, timeout=5, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode == 1:
        return "HX.local.md is not ignored by git: add it to .git/info/exclude"
    return None


def sessions(ws) -> list[dict]:
    """This project's sessions, newest first: M17's store.listing(), the one
    list /resume, hx sessions and -r NAME all read (SES-8)."""
    from . import store
    return store.listing(Path(ws))
