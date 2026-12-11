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

M19 (CMD-3, SKL-2): custom commands -- Markdown templates from ~/.hx/commands
and a trusted project's .hx/commands, and every skill typed as /name. They
live in a PER-SESSION table that parse() consults AFTER the built-ins, so a
repository can never claim /help (E7). Running one is a "project" command:
its expansion is sent as the person's message.

Book: 2.2 (slash commands).
"""
from __future__ import annotations

import asyncio
import hashlib
import re
import shlex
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


def parse(text: str, custom: dict | None = None):
    """(Command, args) | None. Only the START of the input names a command, and
    a path is not one: "/etc/hosts is wrong" is a message (two slashes in the
    first word). An unknown name raises: a typo is never sent to the model.
    M19: `custom` is the session's table, consulted after the built-ins."""
    if not text.startswith("/"):
        return None
    name, _, rest = text.strip().partition(" ")
    if "/" in name[1:] or name == "/":
        return None
    cmd = REGISTRY.get(name)
    if cmd is None and custom and name in custom:
        cmd = as_command(custom[name])
    if cmd is None:
        raise UnknownCommand(name)
    return cmd, rest.strip()


def custom_of(session) -> dict | None:
    return getattr(session, "commands", None) if session is not None else None


def is_command(text: str, custom: dict | None = None) -> bool:
    try:
        return parse(text, custom) is not None
    except UnknownCommand:
        return True


async def dispatch(session, text: str, *, front: str = "tui") -> CommandResult:
    found = parse(text, custom_of(session))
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
    custom = custom_of(s) or {}
    if custom:                                 # M19: their own heading, each with its source
        lines.append("custom commands and skills (sent as your message)")
        for name, c in sorted(custom.items()):
            lines.append(f"  {(name + ' ' + c.argument_hint).strip():<20} {c.source:<11} "
                         f"{c.description or c.kind}")
    return CommandResult("/help", "\n".join(lines),
                         {"commands": [{"name": n, "kind": c.kind, "args": c.args, "help": c.help}
                                       for n, c in sorted(REGISTRY.items())],
                          "custom": [{"name": n, "source": c.source, "is": c.kind,
                                      "help": c.description} for n, c in sorted(custom.items())]})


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


@command("/config", "instrument", "settings with their origins; /config set KEY VALUE saves for new sessions",
         "[set|unset|add|remove KEY [VALUE] [--scope user|local]]")
async def _config(s, args):
    """M22 (CFG-4): hx config inside the session, through the same functions.
    A write changes the FILE, never the running session: model, agentsMd and
    the limits feed the cached prefix, and PR-3 forbids moving it silently.
    The project scope is not offered here -- a repository's file is edited
    with intent, from a shell (hx config ... --scope project)."""
    from . import config_cli as cc
    from .output import tilde
    words = shlex.split(args) if args else []
    scope = "user"
    if "--scope" in words:
        i = words.index("--scope")
        scope = words[i + 1] if i + 1 < len(words) else ""
        del words[i:i + 2]
    if scope not in ("user", "local"):
        return CommandResult("/config", "/config writes the user or local scope; "
                             "for the project: hx config ... --scope project", ok=False)
    if not words:
        rs = cc.rows(Path(s.workspace))
        w = max([len(r["key"]) for r in rs] + [3])
        lines = [f"{r['key']:<{w}}  {cc._show(r['value']):<32}  {r['scope']}"
                 + (f"  {r['path']}" if r["path"] else "") for r in rs]
        lines.append("/config set KEY VALUE saves for new sessions (--scope local: this project only)")
        return CommandResult("/config", "\n".join(lines), {"values": rs})
    action, rest = words[0], words[1:]
    need = {"set": 2, "add": 2, "remove": 2, "unset": 1}.get(action)
    if need is None or len(rest) != need:
        return CommandResult("/config", "usage: /config [set|add|remove KEY VALUE | unset KEY] "
                             "[--scope user|local]", ok=False)
    ws = Path(s.workspace)
    try:
        fn = {"set": cc.set_key, "add": cc.add_value, "remove": cc.remove_value,
              "unset": cc.unset_key}[action]
        got = fn(ws, scope, *rest)
    except cc.Refused as exc:
        return CommandResult("/config", f"refused. {exc}", ok=False)
    path = got if isinstance(got, Path) else got[0]
    text = f"saved to {tilde(str(path))}; applies to new sessions"
    if rest[0] == "model":
        text += " (/model switches this one)"
    return CommandResult("/config", text, {"action": action, "key": rest[0], "scope": scope,
                                           "path": tilde(str(path))})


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


# ---------- M19: /hooks and /skills (CMD-2) --------------------------------------

DIFFERS = ("differs from Claude Code: allow skips nothing (the gate decides) · errors at "
           "PreToolUse and Stop block · timeouts per event (PreToolUse 10 s) unless the hook sets one")


@command("/hooks", "instrument", "every hook that runs, where it came from, and its timeout")
async def _hooks(s, args):
    from ext.hooks import EVENTS, TIMEOUT_S
    specs = list(getattr(s.hooks, "specs", ()))
    trust = s.permissions.eff.trust
    lines = [f"trust: {trust}"]
    rows = []
    for ev in EVENTS:
        here = [h for h in specs if h.event == ev]
        if not here:
            continue
        lines.append(ev)
        for h in here:
            what = (f"builtin {h.builtin}" if h.builtin else f'sh -c "{h.shell}"' if h.shell
                    else " ".join(h.check or h.command or ()))
            t = h.timeout_s or TIMEOUT_S.get(ev, 30)
            contained = h.source == "project" or bool(h.check)
            lines.append(f"  {h.name[:22]:<22} {what[:34]:<34} {h.source or 'operator':<9} "
                         f"{h.matcher:<12} {t:g} s" + ("  contained" if contained else ""))
            rows.append({"event": ev, "name": h.name, "source": h.source or "operator",
                         "dialect": h.dialect or "hx", "matcher": h.matcher, "timeout_s": t,
                         "contained": contained})
    if not rows:
        lines.append("no hooks")
    for i in getattr(s, "extensions_ignored", ()) or ():
        lines.append(f"not read: {i['path']} ({i['why']})")
    lines.append(DIFFERS)
    return CommandResult("/hooks", "\n".join(lines), {"trust": trust, "hooks": rows})


@command("/skills", "instrument", "every skill, its source, and whether the model sees it")
async def _skills(s, args):
    entries, shadowed = [], []
    for e in getattr(s, "extensions", ()):
        if e.name == "skills":
            entries = list(e.config.get("skills") or [])
            shadowed = list(e.config.get("shadowed") or [])
    listing = getattr(s, "skills_listing", None) or {}
    budget = max(1, s.budget.tokens // 100) if s.budget.tokens else None
    head = "skills"
    if listing.get("form") not in (None, "none"):
        head += (f"   listing {listing.get('tokens', 0):,}" + (f" of {budget:,} tokens (1%)" if budget else " tokens")
                 + f" · {listing['form']}")
    lines, rows = [head], []
    for e in entries:
        src = e.get("source", "operator")
        where = ("listed (system prompt)" if src == "operator" else
                 f"hidden: /{e['name']} only" if e.get("hidden") else f"listed   /{e['name']}")
        lines.append(f"  {e['name'][:22]:<22} {src:<9} {(e.get('description') or '')[:44]:<44} {where}")
        rows.append({**e, "source": src})
    for x in shadowed:
        lines.append(f"  {x['name'][:22]:<22} {x['source']:<9} shadowed by {x['by']}'s {x['name']}")
    if not entries:
        lines.append("  no skills")
    return CommandResult("/skills", "\n".join(lines), {"skills": rows, "shadowed": shadowed,
                                                       "listing": listing})


# ---------- M20: agents and background tasks ------------------------------------------

@command("/agents", "instrument", "the agents the model can start, and where each came from")
async def _agents(s, args):
    entries = []
    for e in getattr(s, "extensions", ()):
        if e.name == "agents":
            entries = list(e.config.get("agents") or [])
    from ext.agents import READ_ONLY
    lines, rows = ["agents"], []
    for x in entries:
        tools = x.get("tools")
        kind = ("read-only" if tools is not None and set(tools) <= READ_ONLY
                else "your tools" if tools is None else ", ".join(tools))
        lines.append(f"  {x['name'][:20]:<20} {x.get('source', 'builtin'):<8} {kind[:28]:<28} "
                     f"{(x.get('description') or '')[:60]}")
        for d in x.get("dropped") or ():
            lines.append(f"  {'':<20} {'':<8} not applied: {d}")
        rows.append(x)
    if not entries:
        lines.append("  no agent tool in this session")
    for i in getattr(s, "extensions_ignored", ()) or ():
        if i.get("kind") == "agent":
            lines.append(f"  not read: {i['path']} ({i['why']})")
    return CommandResult("/agents", "\n".join(lines), {"agents": rows})


@command("/mcp", "instrument", "MCP servers; /mcp show NAME prints its definitions", "[show NAME]")
async def _mcp(s, args):
    """M21 (MCP-5's report half): each server's status, scope, era, tools and
    share of the prefix. Nothing here starts or stops a server."""
    import json as _json
    from .compact import estimate
    m = getattr(s, "mcp", None)
    if m is None or not m.by_server:
        return CommandResult("/mcp", "no MCP servers in this session (hx mcp add NAME -- COMMAND)",
                             {"servers": []})
    words = (args or "").split()
    if words[:1] == ["show"]:
        name = words[1] if len(words) > 1 else ""
        c = m.by_server.get(name)
        if c is None:
            return CommandResult("/mcp", f"no server {name!r}", {"servers": []}, ok=False)
        lines = [f"{name} · {c.cfg.source} · {c.cfg.path} · {c.status}"]
        for q, tl in sorted(m.tools.items()):
            if tl["server"] != name:
                continue
            ro = " · read-only (your word)" if tl["read_only"] else ""
            lines.append(f"  {q}  pin {tl['pin']}{ro}"
                         + (f" · unavailable: {tl['unavailable']}" if tl.get("unavailable") else ""))
            lines.append("    " + _json.dumps(tl["spec"], ensure_ascii=False))
        for q in c.quarantined:
            lines.append(f"  quarantined {q['tool']}: {q['why']} (hx mcp approve {name})")
        for r in c.refused:
            lines.append(f"  left out {r['tool']}: {r['why']}")
        for k, why in c.cfg.dropped:
            lines.append(f"  ignored key {k}: {why}")
        return CommandResult("/mcp", "\n".join(lines), {"servers": [c.record()]})
    total = sum(estimate(_json.dumps({"name": sp.name, "description": sp.description,
                                      "parameters": sp.parameters}, ensure_ascii=False))
                for sp in s.session_specs) or 1
    budget = getattr(getattr(s, "budget", None), "tokens", None)
    from . import settings
    warn = settings.value(s, "mcp.warnShare")                 # 0.10 unless a person says
    lines, rows = ["mcp servers"], []
    all_tok = 0
    for name, c in sorted(m.by_server.items()):
        tools = [tl for tl in m.tools.values() if tl["server"] == name]
        tok = sum(estimate(_json.dumps(tl["spec"], ensure_ascii=False)) for tl in tools)
        era = f"{c.era} {c.version}" if c.era else ""
        line = (f"  {name:<16} {c.status:<14} {c.cfg.source:<7} {era:<20} {len(tools):>3} tools "
                f"~{tok:,} tokens ({tok / total:.0%} of tool definitions)")
        all_tok += tok
        if budget and warn and tok / budget > warn:
            line += f" · over {warn:.0%} of the budget"
        flagged = sum(1 for v in c.flags.values() if v)
        if flagged:
            line += f" · {flagged} flagged"
        if c.quarantined:
            line += f" · {len(c.quarantined)} quarantined"
        if c.error:
            line += f" · {c.error}"
        lines.append(line)
        rows.append({**c.record(), "tools": len(tools), "tokens": tok})
    if budget:
        share = all_tok / budget
        lines.append(f"  all servers: ~{all_tok:,} tokens, {share:.1%} of the {budget:,}-token budget"
                     + (f" -- over {warn:.0%}: each call pays for every definition "
                        "(hx mcp remove NAME, or fewer servers in this project)"
                        if warn and share > warn else ""))
    return CommandResult("/mcp", "\n".join(lines), {"servers": rows, "tokens": all_tok,
                                                     "budget": budget})


@command("/tasks", "instrument", "background tasks; /tasks stop ID stops one", "[stop ID]")
async def _tasks(s, args):
    bg = getattr(s, "bg", None)
    if bg is None:
        return CommandResult("/tasks", "no background tasks in this session", {"tasks": []})
    words = (args or "").split()
    if words[:1] == ["stop"]:
        tid = words[1] if len(words) > 1 else ""
        if tid not in bg.items:
            return CommandResult("/tasks", f"no task {tid!r}", {"tasks": []}, ok=False)
        t = await bg.stop(tid, "/tasks")
        return CommandResult("/tasks", f"{tid} {t.status}", {"tasks": [bg.facts(t)]})
    from .background import _show
    lines, rows = [], []
    for t in bg.items.values():
        what = t.what if len(t.what) <= 50 else t.what[:49] + "…"
        lines.append(f"  {t.id:<4} {t.status:<9} {t.elapsed_s():>5}s  {what:<50} {_show(t.path)}")
        rows.append({k: v for k, v in bg.facts(t).items() if k not in ("tail", "report")})
    return CommandResult("/tasks", "\n".join(["tasks"] + (lines or ["  none yet"])),
                         {"tasks": rows})


# ---------- M19: custom commands (CMD-3, SKL-2) --------------------------------------

PLACEHOLDER = re.compile(r"\$(ARGUMENTS|[1-9])")
WHERE = {"operator": "hx", "user": "your own commands", "project": "this repository"}
KIND_WORD = {"command": "command", "skill": "skill"}


@dataclass(frozen=True)
class Custom:
    name: str                       # "/review", "/db:migrate"
    source: str                     # operator | user | project
    kind: str                       # "command", or "skill": a skill a person invoked (SKL-2)
    sha: str
    description: str
    argument_hint: str
    allowed_tools: tuple
    model: str | None               # read and recorded; not applied (walkthrough section 23)
    body: str


def render(body: str, args: str) -> str:
    """CMD-3. One pass: a value is never scanned again, so "$2" typed as an
    argument stays "$2". Words are shell-split; an unbalanced quote falls back
    to spaces rather than refusing the command. A body with no placeholder
    gets the arguments appended, as Claude Code does: nothing typed is lost."""
    try:
        words = shlex.split(args)
    except ValueError:
        words = args.split()

    def value(m: re.Match) -> str:
        k = m.group(1)
        if k == "ARGUMENTS":
            return args
        i = int(k) - 1
        return words[i] if i < len(words) else ""

    out = PLACEHOLDER.sub(value, body)
    if args and not PLACEHOLDER.search(body):
        out += f"\n\nARGUMENTS: {args}"
    return out


def read_command(md: Path, base: Path, source: str) -> Custom:
    """.hx/commands/review.md -> /review; db/migrate.md -> /db:migrate."""
    from ext.skills import FRONTMATTER, frontmatter, tools_list
    raw = md.read_bytes()
    text = raw.decode("utf-8", errors="replace")
    m = FRONTMATTER.match(text)
    meta = frontmatter(m.group(1)) if m else {}
    body = text[m.end():].strip() if m else text.strip()
    rel = md.relative_to(base).with_suffix("").as_posix()
    model = str(meta.get("model") or "") or None
    return Custom("/" + rel.replace("/", ":"), source, "command",
                  hashlib.sha256(raw).hexdigest()[:16], str(meta.get("description") or ""),
                  str(meta.get("argument-hint") or ""), tools_list(meta.get("allowed-tools", "")),
                  model, body)


def discover(roots, *, skills) -> tuple[dict, list[dict]]:
    """The session's table: built-ins first, then each source in order of
    trust, skills before commands within one (E7). What lost is returned."""
    table: dict[str, Custom] = {}
    shadowed: list[dict] = []

    def claim(c: Custom):
        holder = "builtin" if c.name in REGISTRY else table.get(c.name)
        if holder is None:
            table[c.name] = c
        else:
            shadowed.append({"kind": c.kind, "name": c.name, "source": c.source,
                             "by": holder if isinstance(holder, str) else holder.source})

    by_source: dict[str, list] = {"operator": [], "user": [], "project": []}
    for sk in skills:                                  # SKL-2: every skill is a command too
        by_source[sk.source].append(Custom("/" + sk.name, sk.source, "skill", sk.sha,
                                           sk.description, sk.argument_hint,
                                           sk.allowed_tools, None, sk.body))
    for source, base in roots:
        base = Path(base)
        if base.is_dir():
            for md in sorted(base.rglob("*.md")):
                if md.is_file() and "__pycache__" not in md.parts:
                    by_source[source].append(read_command(md, base, source))
    for source in ("operator", "user", "project"):
        for c in by_source[source]:
            claim(c)
    return table, shadowed


def translate_rules(tools) -> tuple[list[str], list[str]]:
    """allowed-tools, Claude Code's syntax -> hx rules. A rule hx cannot
    express is listed as ignored, never guessed at."""
    from ext.claude_names import rule
    from . import rules as rules_mod
    ok, bad = [], []
    for t in tools:
        r = rule(str(t))
        if r is None:
            bad.append(str(t))
            continue
        try:
            rules_mod.parse(r)
        except rules_mod.RuleError:
            bad.append(str(t))
            continue
        ok.append(r)
    return ok, bad


async def run_custom(session, c: Custom, args: str) -> CommandResult:
    text = f"[hx: {c.name}, a {KIND_WORD[c.kind]} from {WHERE[c.source]}]\n" + render(c.body, args)
    rules_, ignored = [], []
    if c.allowed_tools and c.source == "project":
        ignored.append("allowed-tools")                # TRU-2: a project cannot grant itself
    elif c.allowed_tools and c.kind == "command":
        rules_, bad = translate_rules(c.allowed_tools)  # "Bash(git diff:*)" -> "bash(git diff *)"
        ignored += [f"allowed-tools: {b}" for b in bad]
    if c.model:
        ignored.append("model")                        # recorded, not applied (section 23)
    origin = {"kind": "command", "name": c.name, "source": c.source, "sha": c.sha,
              "is": c.kind, "args_chars": len(args),
              **({"allow": rules_} if rules_ else {}), **({"ignored": ignored} if ignored else {})}
    if session is not None:
        session.pending_attach = [origin]              # send() records it in exchange_start
    note = (f"{c.name}: {len(text)} chars from {WHERE[c.source]}"
            + (" (allowed-tools not applied: a project cannot grant itself)"
               if "allowed-tools" in ignored else "")
            + (f" (allowed for this message: {', '.join(rules_)})" if rules_ else ""))
    return CommandResult(c.name, note, then="send", message=text, data={"attached": [origin]})


def as_command(c: Custom) -> Command:
    async def run(session, args):
        return await run_custom(session, c, args)
    return Command(c.name, "project", c.description or f"a {c.kind} from {WHERE[c.source]}",
                   c.argument_hint, run)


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
