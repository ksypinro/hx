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
    then: str | None = None            # "send" | "clear" | "resume" | "exit" -- the front end's part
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
    lines = [f"  {r['id']}  {r['age']:<8} {r['exchanges']:>3} exch  {r['first'][:60]}"
             for r in rows[:20]] or ["  no sessions in this project yet"]
    return CommandResult("/resume", "\n".join(["sessions here, newest first (/resume ID)"] + lines),
                         {"sessions": rows})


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
    """This project's sessions, newest first -- headers and first events only."""
    import json
    import time
    from . import store
    out = []
    for p in sorted(store.project_dir(Path(ws)).glob("*.jsonl"), reverse=True):
        first, exch = "", 0
        try:
            with open(p, encoding="utf-8", errors="replace") as fh:
                for i, line in enumerate(fh):
                    if '"session_start"' in line and not first:
                        t = json.loads(line).get("task")
                        first = t if isinstance(t, str) else (t or {}).get("preview", "")
                    if '"exchange_start"' in line:
                        exch += 1
        except OSError:
            continue
        age = time.time() - p.stat().st_mtime
        out.append({"id": p.stem, "first": first.replace("\n", " "), "exchanges": exch,
                    "age": f"{int(age // 3600)}h" if age >= 3600 else f"{int(age // 60)}m"})
    return out
