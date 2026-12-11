"""M15 -- the permission dialog: the approver a person reads (spec TUI-5,
PRM-6; walkthrough section 11).

M13 left an interface, approve(call, decision) -> Answer, and the gate does
not change: it decides WHETHER to ask, and an approver only answers. The
dialog may not widen a rule, choose a scope, or allow what the gate did not
ask about. It shows exactly what will run and exactly what option 2 would
save (H5), and three rules keep it from being answered by keys meant for
something else:

  answers are digits (and arrows + Enter), never letters
  it ARMS only after ARM_S without a keystroke; until then keys go to the input
  armed, every other key is swallowed

Esc is No, at once (H4). The network dialog (SBX-2, section 16) is the same
machinery with host:port in place of a command.

Book: none -- a terminal front end; it renders what the session records and implements no chapter.
"""
from __future__ import annotations

import asyncio
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from ..policy import Answer, Reply

ARM_S = 0.4


@dataclass
class Ask:
    kind: str                       # "tool" | "network" | "choice" | M18: "plan" | "question"
    title: str
    what: str                       # the exact command, path, or host:port
    why: str
    options: list[str]
    remember: list[str] = field(default_factory=list)    # what option 2 saves, verbatim
    future: asyncio.Future | None = None
    shown_at: float = field(default_factory=time.monotonic)
    selected: int = 0
    feedback: bool = False          # option 3 chosen: the note line is open


def exact(call) -> str:
    """Never shortened: an approval of a command you did not read is not one."""
    a = call.args or {}
    if call.name == "bash":
        return str(a.get("cmd", ""))
    if call.name in ("edit_file", "write_file", "read_file", "list_dir"):
        return str(a.get("path", ""))
    return ", ".join(f"{k}={v}" for k, v in a.items())


class Dialogs:
    """One dialog at a time, in the order asked. An approver awaits its Ask's
    future; a key binding resolves it. Nothing here decides anything."""

    def __init__(self, invalidate=lambda: None):
        self.queue: deque[Ask] = deque()
        self.invalidate = invalidate
        self.last_key = 0.0

    @property
    def current(self) -> Ask | None:
        return self.queue[0] if self.queue else None

    def armed(self) -> bool:
        a = self.current
        return a is not None and time.monotonic() - max(a.shown_at, self.last_key) >= ARM_S

    async def ask(self, a: Ask) -> Answer:
        a.future = asyncio.get_running_loop().create_future()
        if not self.queue:
            a.shown_at = time.monotonic()
        self.queue.append(a)
        self.invalidate()
        loop = asyncio.get_running_loop()
        loop.call_later(ARM_S + 0.02, self.invalidate)        # draw it armed
        try:
            return await a.future
        finally:
            if a in self.queue:
                self.queue.remove(a)          # answered, or cancelled by an interrupt
            if self.queue:
                self.queue[0].shown_at = time.monotonic()
                loop.call_later(ARM_S + 0.02, self.invalidate)
            self.invalidate()

    def answer(self, ans) -> None:
        a = self.current
        if a is not None and not a.future.done():
            a.future.set_result(ans)

    def refuse(self) -> None:
        """Esc and Ctrl+C: the safe answer for this kind of dialog (H4). No to
        a tool, keep planning to a plan, dismissed to a question."""
        a = self.current
        if a is None:
            return
        self.answer(Reply(None, "") if a.kind in ("plan", "question") else Answer(False))

    def with_text(self, text: str) -> None:
        """The feedback line's Enter: No-and-why to a tool, keep-planning-and-why
        to a plan, the person's own words to a question."""
        a = self.current
        if a is None:
            return
        if a.kind == "plan":
            self.answer(Reply(3, text))
        elif a.kind == "question":
            self.answer(Reply(None, text))
        else:
            self.answer(Answer(False, feedback=text))

    def choose(self, i: int, feedback: str = "") -> None:
        """Option i (1-based) of the current dialog."""
        a = self.current
        if a is None or not (1 <= i <= len(a.options)):
            return
        if a.kind == "choice":                          # M17: the rewind menu -- an index
            if not a.future.done():
                a.future.set_result(i)
            return
        if a.kind in ("plan", "question"):              # M18: the option's number
            self.answer(Reply(i))
            return
        label = a.options[i - 1]
        if label.startswith("No"):
            self.answer(Answer(False, feedback=feedback))
        elif "don't ask again" in label or label.startswith("Always"):
            self.answer(Answer(True, remember=True))
        else:
            self.answer(Answer(True))

    def cancel_all(self) -> None:
        for a in list(self.queue):
            if a.future is not None and not a.future.done():
                a.future.cancel()


def tool_ask(call, d, workspace) -> Ask:
    from ..output import tilde
    from ..permissions import LocalFile
    rules = [s.rule for s in d.suggest]
    opts = ["Yes"]
    if rules:
        scopes = {s.scope for s in d.suggest}
        where = (f"this project · {tilde(LocalFile(Path(workspace)).path)}"
                 if scopes == {"project"} else "this session only")
        opts.append(f"Yes, and don't ask again for {', '.join(rules)} · {where}")
    opts.append("No, and tell hx what to do instead")
    why = f"rule {d.rule} · source {d.source}" + (f" · {d.file}" if d.file else "") \
        + f" · mode {d.mode}"
    return Ask("tool", f"{call.name} needs your approval", exact(call), why, opts, rules)


def network_ask(host: str, port: int, calling: str | None) -> Ask:
    key = f"{host}:{port}"
    return Ask("network", f"a command wants to reach {key}", key,
               f"not on the egress allowlist · asked by: {calling or 'a running command'}",
               [f"Yes, for this session", f"Always allow {key} (local settings)", "No"],
               [key])


OWN_ANSWER = "Type your own answer"


def plan_ask(payload: dict) -> Ask:
    """M18 (section 17): the plan itself is in the scrollback already (the
    renderer drew it from exit_plan's tool_call_start); the dialog only asks."""
    opts = list(payload.get("options") or ())
    opts[-1:] = [f"{opts[-1]} (say what to change)"] if opts else []
    return Ask("plan", "approve this plan", "the plan is above",
               "approving changes the permission mode for everything that follows", opts)


def question_ask(payload: dict) -> Ask:
    return Ask("question", str(payload.get("question") or ""), "",
               "the agent is waiting for your answer",
               [*map(str, payload.get("options") or ()), OWN_ANSWER])


def opens_text(a: Ask, i: int) -> bool:
    """Does option i open the one-line text input instead of answering?"""
    if a.kind == "tool":
        return a.options[i - 1].startswith("No")
    if a.kind == "plan":
        return i == len(a.options)
    return a.kind == "question" and i == len(a.options)


def render(a: Ask, armed: bool) -> list[tuple[str, str]]:
    """prompt_toolkit formatted text for the dialog window."""
    out = [("class:ask", f"? {a.title}\n")]
    if a.what:
        out.append(("class:what", f"  {a.what}\n"))
    out.append(("class:dim", f"  {a.why}\n"))
    for i, o in enumerate(a.options, 1):
        sel = i - 1 == a.selected
        style = ("class:sel" if sel else "") if armed else "class:dim"
        out.append((style, f"  {'❯' if sel else ' '} {i}. {o}\n"))
    hint = ("  1-%d or ↑↓ Enter · Esc = No" % len(a.options)) if armed \
        else "  (waiting for typing to stop)"
    if a.kind == "choice" and armed:
        hint = "  ↑↓ Enter (or 1-%d) · Esc closes" % min(len(a.options), 9)
    if a.kind == "plan" and armed:
        hint = "  1-%d or ↑↓ Enter · Esc = keep planning" % len(a.options)
    if a.kind == "question" and armed:
        hint = "  1-%d or ↑↓ Enter · Esc dismisses" % len(a.options)
    if a.feedback:
        hint = {"plan": "  what should change? Enter sends · Esc = keep planning",
                "question": "  your answer: Enter sends · Esc dismisses"}.get(
            a.kind, "  what should hx do instead? Enter sends · Esc = plain No")
    out.append(("class:dim", hint))
    return out


# ---------- M21: an MCP server's two-step approval (walkthrough section 07) --------

def mcp_text(step: str, p: dict) -> tuple[str, list[str]]:
    """(what to show, the options). Every definition as the model will see it,
    the flagged ones first; the variables by name, never their values."""
    gets = ", ".join(p.get("gets") or ()) or "no variables"
    head = [f"MCP server {p['name']} · {p['source']} · {p.get('path', '')}",
            f"  runs     {p.get('runs', '')}",
            f"  gets     {gets}",
            f"  sandbox  {p.get('sandbox', '')}"]
    if step == "start":
        return ("\n".join(head), ["Yes, start it to see its tools",
                                  "No, not in this session",
                                  "Never (until its configuration changes)"])
    tools = sorted(p.get("tools") or (), key=lambda t: (not t.get("flags"), t["name"]))
    for t in tools:
        mark = " [new]" if t.get("new") else ""
        head.append(f"  - {t['name']}{mark} · ~{t.get('tokens', 0):,} tokens")
        for f in t.get("flags") or ():
            head.append(f"      ! {f}")
        d = " ".join(str(t.get("description") or "").split())
        head.append(f"      {d[:300]}{'…' if len(d) > 300 else ''}")
    n = len(tools)
    if step == "changed":
        return ("\n".join([*head, "  these definitions changed or are new since you approved"]),
                [f"Give the changed {n} to the model", "No, leave them out (ask next session)"])
    return ("\n".join(head), [f"Give these {n} tools to the model",
                              "No, none of them (ask next session)"])


def mcp_answer(step: str, n) -> object:
    """A 1-based option number (or anything else, a no) as ext/mcp reads it."""
    if not isinstance(n, int) or isinstance(n, bool):
        return None
    if step == "start":
        return {1: "yes", 3: "never"}.get(n)
    return "all" if n == 1 else None


def mcp_ask(step: str, p: dict) -> Ask:
    text, opts = mcp_text(step, p)
    title = ("start this MCP server?" if step == "start"
             else "give these MCP tools to the model?")
    return Ask("choice", title, p["name"], "the server's description is above", opts)
