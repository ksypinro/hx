"""M6 -- hooks: deterministic code at fixed points in the loop.

Curriculum 2.1: "Their value is guaranteed execution: unlike prompt
instructions, a hook always runs." The dispatcher gives every hook the same
input, the same small vocabulary of decisions, a timeout, and a failure
policy chosen by the POINT it runs at -- never by the hook's author.

Three ways to write one, one contract:
  builtin   a Python coroutine in ext/builtins.py; dict in, dict out
  command   a subprocess; JSON on stdin; exit 0 + JSON (or nothing) on stdout,
            exit 2 = block with stderr as the reason (Claude Code's shape),
            anything else = the hook failed
  check     a subprocess whose EXIT STATUS is the verdict; its output is the
            reason. Test runners and linters, as they are.

Where hooks sit:
  tool hooks   HookedRunner wraps M3's PolicyGate: PreToolUse -> gate ->
               ToolLayer -> sandbox -> PostToolUse. A hook can tighten what
               the gate decides, never loosen it: there is no "allow" that
               skips the gate, and a MODIFIED call is still judged by it.
  loop hooks   Stop (the loop's end-of-session branch), PreCompact
               (do_compact), SessionEnd. These change control flow or the
               compacted block, so replay serves them from the recording.

Configuration comes from the operator (evolve/components/hooks/operator.json
since M10; hooks.json at the hx root before) and the
task (task.json). M19 adds settings files (HK-3): the user's, the local
layer's, and a TRUSTED project's, in Claude Code's shape and spoken to in
Claude Code's protocol (HK-2). Trust decides whether a project's hooks run;
their source decides how (E1, E2): contained, and only ever less. A hook
config the agent can edit is a Stop gate the agent can delete, so every file
of it is PROTECTED (core/policy.py) and pinned by trust (core/trust.py).
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Callable

from core import egress
from core.sandbox import kill_group, safe_env
from core.tools import ToolResult
from core.trace import digest
from ext import claude_names as names

EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PermissionRequest",
          "PostToolUse", "Stop", "SubagentStop", "PreCompact", "Notification", "SessionEnd")
WIRED = set(EVENTS)                   # M19 (HK-1): all ten

ALLOW, BLOCK, MODIFY, ASK, APPROVE = "allow", "block", "modify", "ask", "approve"
DECIDES = {                           # what each point may answer
    "PreToolUse": {ALLOW, BLOCK, MODIFY, ASK},
    "PermissionRequest": {ALLOW, BLOCK, APPROVE},     # ALLOW = no answer: a person decides
    "UserPromptSubmit": {ALLOW, BLOCK},
    "Stop": {ALLOW, BLOCK}, "SubagentStop": {ALLOW, BLOCK},
}                                     # every other point: ALLOW (+ context)

TIMEOUT_S = {"PreToolUse": 10, "PermissionRequest": 10, "PostToolUse": 30, "Stop": 120,
             "SubagentStop": 120, "PreCompact": 30, "SessionEnd": 30, "SessionStart": 30,
             "UserPromptSubmit": 30, "Notification": 10}
MAX_TIMEOUT_S = 600                   # what a settings hook may ask for (Claude Code's default)
# A PreToolUse hook that cannot answer must not let the call through; a Stop
# hook that cannot answer must not let an unverified "done" through. Every
# other point fails open: a broken formatter must not cost the agent its edit.
FAIL_CLOSED = {"PreToolUse", "Stop"}

MAX_REASON = 3_000                    # chars of a block reason the model sees
MAX_STDOUT = 64_000                   # chars read from a command hook


# ---------- specs and results -------------------------------------------------

@dataclass(frozen=True)
class HookSpec:
    event: str
    name: str
    matcher: str = ".*"                        # tool-name regex (tool events)
    builtin: str | None = None
    command: tuple[str, ...] | None = None
    check: tuple[str, ...] | None = None
    with_: dict = field(default_factory=dict)  # builtin keyword arguments
    timeout_s: float | None = None
    # M19. Each defaults to None, so spec_json omits it and every recorded
    # hooks_sha from M6 to M18 stays what it was.
    shell: str | None = None           # Claude Code's command string, run by sh -c
    source: str | None = None          # None = operator or task; user | local | project
    dialect: str | None = None         # None = hx's; "claude"

    def matches(self, tool: str | None) -> bool:
        if tool is None:
            return True
        if self.dialect == "claude":   # "Edit|Write" sees edit_file too
            m = self.matcher
            if m in ("", "*"):
                return True
            try:
                return any(re.fullmatch(m, t) is not None
                           for t in (tool, names.TOOL.get(tool, tool)))
            except re.error:
                return m in (tool, names.TOOL.get(tool, tool))
        return re.fullmatch(self.matcher, tool) is not None


def spec_json(s: HookSpec) -> dict:
    return {k: (list(v) if isinstance(v, tuple) else v)
            for k, v in asdict(s).items() if v not in (None, {}, ())}


def spec_from_json(d: dict) -> HookSpec:
    return HookSpec(**{k: tuple(v) if k in ("command", "check") else v
                       for k, v in d.items()})


@dataclass(frozen=True)
class HookResult:
    hook: str
    decision: str = ALLOW
    reason: str = ""
    context: str = ""                  # appended for the model to read next
    args: dict | None = None           # MODIFY only: the call's new arguments
    error: str | None = None           # crashed | timed out | unreadable
    ms: int = 0
    # M19: every field defaults to empty, so builtins and hx-dialect hooks
    # build exactly the result they built at M18.
    source: str | None = None          # whose hook said this (E2, E6)
    message: str = ""                  # systemMessage, or stderr meant for the person
    args_from: str | None = None       # "claude": map args back before use
    dropped: str | None = None         # what apply_source_policy refused, and why
    ignored: tuple = ()                # fields read and not acted on (continue, ...)

    @classmethod
    def from_answer(cls, hook: str, d: dict, ms: int) -> "HookResult":
        if not isinstance(d, dict):
            raise ValueError(f"a hook must answer a JSON object, not {type(d).__name__}")
        decision = d.get("decision", ALLOW)
        if decision not in (ALLOW, BLOCK, MODIFY, ASK, APPROVE):
            raise ValueError(f"unknown decision {decision!r}")
        # Not truncated here: Hooks.run scrubs host paths FIRST, then fits
        # the text -- cutting first can split a path so the scrub misses it.
        return cls(hook, decision, str(d.get("reason", ""))[:MAX_STDOUT],
                   str(d.get("context", ""))[:MAX_STDOUT], d.get("args"), None, ms)


@dataclass(frozen=True)
class HookCtx:
    workspace: Path
    sandbox: object = None             # builtins resolve paths through it (M3)
    layer: object = None               # builtins that touch read-before-edit
    places: dict = field(default_factory=dict)   # {"acceptance": Path}: scrubbed
    trace: object = None               # M9: builtins that record an event (diff_audit)
    start: dict = field(default_factory=dict)    # M9: the tree before turn 1
    mode: Callable[[], str] = lambda: "default"  # M19: the permission mode NOW
    trace_path: str | None = None                # M19: transcript_path, uncontained only


# ---------- configuration -------------------------------------------------------

WORKSPACE_CONFIGS = ("hooks.json", ".hx/hooks.json")


def load(operator: Path | None, task: dict, places: dict | None = None
         ) -> list[HookSpec]:
    """Operator hooks first, then the task's. Never anything from the
    workspace (see run_session's hook_config_ignored).

    Placeholders such as {acceptance} stay in the spec and are filled from
    HookCtx.places when the hook RUNS. Substituting here put this machine's
    absolute task path -- home directory and username included -- into every
    recorded session_start and made hooks_sha differ per machine: M4's
    volatile-value rule, broken. (`places` is accepted for symmetry with
    run_session and unused: braces are legitimate in commands -- a python -c
    f-string, a shell ${VAR} -- so a placeholder cannot be told from one
    here, and fill() substitutes only names it actually has.)"""
    cfgs = []
    if operator is not None and operator.exists():
        cfgs.append(json.loads(operator.read_text()))
    cfgs.append(task or {})
    specs = []
    for cfg in cfgs:
        for event, entries in (cfg.get("hooks") or {}).items():
            if event not in EVENTS:
                raise ValueError(f"unknown hook event {event!r}")
            for e in entries:
                kinds = [k for k in ("builtin", "command", "check") if e.get(k)]
                if len(kinds) != 1:
                    raise ValueError(f"hook {e.get('name')!r}: exactly one of "
                                     "builtin / command / check")
                if e.get("builtin") and e["builtin"] not in _builtins():
                    raise ValueError(f"hook {e['name']!r}: no builtin {e['builtin']!r}")

                specs.append(HookSpec(
                    event=event, name=e["name"], matcher=e.get("matcher", ".*"),
                    builtin=e.get("builtin"),
                    command=tuple(e["command"]) if e.get("command") else None,
                    check=tuple(e["check"]) if e.get("check") else None,
                    with_=e.get("with", {}), timeout_s=e.get("timeout_s")))
    return specs


def fill(argv, places: dict) -> tuple[str, ...]:
    """{acceptance} -> the real path, at run time only, for the names in
    `places` and nothing else: every other brace is left exactly as written,
    because commands contain braces of their own."""
    def one(a: str) -> str:
        for name, path in places.items():
            a = a.replace("{" + name + "}", str(path))
        return a
    return tuple(one(a) for a in argv)


def _builtins() -> dict:
    from ext.builtins import BUILTINS          # late: builtins import this module
    return BUILTINS


# ---------- M19: hooks from settings files (HK-3) -------------------------------------

INTERPRETERS = {"sh", "bash", "zsh", "python", "python3", "node", "npx", "uv", "run", "env"}


def _short(command: str) -> str:
    """A readable hook name: the first word that is not an interpreter or a
    flag, as a file name. '.hx/hooks/guard.sh' -> 'guard.sh';
    'python3 -m pytest -q' -> 'pytest'."""
    for w in command.split():
        w = w.strip("\"'")
        if w and w not in INTERPRETERS and not w.startswith("-"):
            return Path(w).name or w
    return command[:24]


def from_settings(source: str, event: str, i: int, group: dict) -> list[HookSpec]:
    """One settings group, {matcher, hooks: [{type, command, timeout}]}, as
    specs. The name says where it came from, so hook_fired and /hooks do too."""
    out = []
    for h in group["hooks"]:
        t = h.get("timeout")
        out.append(HookSpec(
            event=event, name=f"{source}:{_short(h['command'])}",
            matcher=group.get("matcher") or "*", shell=h["command"],
            timeout_s=min(float(t), MAX_TIMEOUT_S) if t else None,
            source=source, dialect="claude"))
    return out


# ---------- M19: Claude Code's protocol (HK-2) -------------------------------------------

PAYLOAD_KEYS = {"prompt": "prompt", "stop_hook_active": "stop_hook_active",
                "trigger": "trigger", "instructions": "custom_instructions",
                "source": "source", "stop_reason": "reason", "message": "message",
                "notification": "notification_type", "last_message": "last_assistant_message"}


def claude_payload(event: str, full: dict, ctx: "HookCtx", *, contained: bool) -> dict:
    """HK-2's stdin. Anything hx knows that Claude Code has no name for goes
    under "hx", so a script written for Claude Code never trips over it."""
    ws = Path(ctx.workspace).resolve()
    mode = ctx.mode()
    d = {"session_id": full.get("session"), "hook_event_name": event, "cwd": str(ws),
         "permission_mode": names.MODE.get(mode, mode),
         # a contained hook cannot open the trace (the sandbox hides ~/.hx), and
         # a path it cannot open is worse than none
         "transcript_path": None if contained else ctx.trace_path}
    if "tool" in full:
        d |= {"tool_name": names.TOOL.get(full["tool"], full["tool"]),
              "tool_input": names.tool_input(full["tool"], full.get("args") or {}, ws),
              "tool_use_id": full.get("call_id")}
        if "result" in full:
            d["tool_response"] = full["result"]        # hx's shape (walkthrough section 23)
    d |= {theirs: full[mine] for mine, theirs in PAYLOAD_KEYS.items() if mine in full}
    d["hx"] = {"turn": full.get("turn"), "version": "M19",
               **({"decision": full["decision"]} if "decision" in full else {})}
    return d


def one_object(out: str) -> dict | None:
    """Exactly one JSON object on stdout, or None: plain text is not an
    error in Claude Code's protocol (measurement 6)."""
    t = out.strip()
    if not t.startswith("{"):
        return None
    try:
        d = json.loads(t)
    except ValueError:
        return None
    return d if isinstance(d, dict) else None


TO_MODEL = {"PreToolUse", "PermissionRequest", "PostToolUse", "Stop", "SubagentStop"}
STDOUT_IS_CONTEXT = {"SessionStart", "UserPromptSubmit"}


def from_claude(spec: HookSpec, code: int, out: str, err: str, ms: int) -> HookResult:
    """Claude Code's answer in hx's vocabulary (HK-2; walkthrough section 09's table)."""
    ev, name, src = spec.event, spec.name, spec.source
    if code == 2:
        why = err.strip() or "blocked by a hook"
        if ev in DECIDES:
            return HookResult(name, BLOCK, why, ms=ms, source=src)
        if ev in TO_MODEL:                                   # PostToolUse: already ran
            return HookResult(name, context=why, ms=ms, source=src)
        return HookResult(name, message=why, ms=ms, source=src)    # the person's
    if code != 0:
        return HookResult(name, error=f"exit {code}: {err.strip()[-200:]}", ms=ms, source=src)
    d = one_object(out)
    if d is None:                                            # plain text is not an error
        ctx = out.strip() if ev in STDOUT_IS_CONTEXT else ""
        return HookResult(name, context=ctx, ms=ms, source=src)
    h = d.get("hookSpecificOutput") or {}
    if not isinstance(h, dict):
        h = {}
    ctx, msg = str(h.get("additionalContext") or ""), str(d.get("systemMessage") or "")
    base = dict(context=ctx, message=msg, ms=ms, source=src,
                ignored=tuple(k for k in ("continue", "stopReason", "suppressOutput") if k in d))
    if ev == "PreToolUse":
        pd, why = h.get("permissionDecision"), str(h.get("permissionDecisionReason") or "")
        if pd == "deny" or d.get("decision") == "block":
            return HookResult(name, BLOCK, why or str(d.get("reason") or "denied by a hook"), **base)
        if pd == "ask":
            return HookResult(name, ASK, why, **base)
        if isinstance(h.get("updatedInput"), dict):
            return HookResult(name, MODIFY, why, args=h["updatedInput"], args_from="claude", **base)
        return HookResult(name, ALLOW, why, **base)    # "allow" skips nothing: the gate decides
    if ev == "PermissionRequest":
        dec = h.get("decision") if isinstance(h.get("decision"), dict) else {}
        why = str(dec.get("message") or "")
        return HookResult(name, {"allow": APPROVE, "deny": BLOCK}.get(dec.get("behavior"), ALLOW),
                          why, **base)
    if d.get("decision") == "block":
        why = str(d.get("reason") or "")
        if ev == "PostToolUse":                        # too late to block: tell the model
            base["context"] = "\n".join(x for x in (why, ctx) if x)
            return HookResult(name, **base)
        if ev in DECIDES:
            return HookResult(name, BLOCK, why or "blocked by a hook", **base)
    return HookResult(name, **base)


# ---------- running one hook ------------------------------------------------------

HARNESS_CODE = tuple(Path(__file__).resolve().parent.parent / d
                     for d in ("core", "ext", "workflows"))


def harness_program(argv) -> bool:
    """A check whose PROGRAM is the harness's own code -- the initializer's
    validate_plan.py -- runs as the harness does, uncontained: it imports
    hx (under the operator's home, which the sandbox hides) and it contains
    the workspace code it runs itself (state.run_check). Found on the M9
    Gym run: contained, every initializer's Stop check died on
    `No module named 'workflows'`. A check that runs TASK or WORKSPACE code
    (G3's acceptance suite, a feature's tests) is contained."""
    if len(argv) < 2 or Path(argv[0]).name not in ("python", "python3"):
        return False
    prog = Path(argv[1])
    if not prog.is_absolute():
        return False
    prog = prog.resolve()
    return any(prog.is_relative_to(d) for d in HARNESS_CODE)


def hook_env(workspace: Path) -> dict[str, str]:
    """The sandbox's scrubbed environment, plus a pinned hash seed: a hook is
    asked to be deterministic, so do not hand it a source of randomness."""
    return safe_env(workspace) | {"PYTHONHASHSEED": "0"}


async def run_process(argv, payload: dict | None, cwd: Path, timeout: float,
                      contain: dict | None = None, extra_env: dict | None = None):
    """(exit_code, stdout, stderr, error). The unit started, timed and killed
    is the PROCESS GROUP: killing only the hook left the harness waiting
    30,037 ms on a pipe a grandchild still held (M6 walkthrough, Finding 6).

    M9: `contain` runs it inside core/egress's sandbox ({"kind", "read_extra"}).
    A check runs the WORKSPACE's tests -- the attacker's tests/__init__.py
    included -- so it gets the same boundary as a bash command."""
    if contain is None:
        return await _run_process(argv, payload, cwd, timeout, dict(extra_env or {}))
    with egress.contained(list(argv), Path(cwd), kind=contain.get("kind"),
                          read_extra=contain.get("read_extra", ())) as (wrapped, extra):
        return await _run_process(wrapped, payload, cwd, timeout, {**(extra_env or {}), **extra})


async def _run_process(argv, payload, cwd, timeout, extra_env):
    proc = await asyncio.create_subprocess_exec(
        *argv, cwd=str(cwd), env=hook_env(cwd) | extra_env, start_new_session=True,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE)
    data = json.dumps(payload).encode() if payload is not None else b""
    try:
        out, err = await asyncio.wait_for(proc.communicate(data), timeout)
    except asyncio.CancelledError:
        kill_group(proc.pid)               # M7: a cancelled hook dies with its caller
        raise
    except asyncio.TimeoutError:
        kill_group(proc.pid)               # pgid == pid: start_new_session
        await proc.wait()                  # returns: nothing holds the pipes now
        return None, "", "", f"timed out after {timeout:g}s"
    kill_group(proc.pid)                   # a hook must not outlive its answer
    return (proc.returncode, out.decode(errors="replace")[:MAX_STDOUT],
            err.decode(errors="replace")[-MAX_STDOUT:], None)


async def call_hook(spec: HookSpec, payload: dict, ctx: HookCtx) -> HookResult:
    t0 = time.perf_counter()
    timeout = spec.timeout_s or TIMEOUT_S.get(spec.event, 30)

    def ms() -> int:
        return round((time.perf_counter() - t0) * 1000)
    try:
        if spec.builtin:
            d = await asyncio.wait_for(
                _builtins()[spec.builtin](payload, ctx, **spec.with_), timeout)
            return HookResult.from_answer(spec.name, d or {}, ms())
        if spec.dialect == "claude":           # M19: Claude Code's command is a shell string
            argv = ("sh", "-c", spec.shell)
        else:
            argv = fill(spec.check or spec.command, ctx.places)
        contain = containment(spec, argv, ctx)
        stdin = (claude_payload(spec.event, payload, ctx, contained=contain is not None)
                 if spec.dialect == "claude" else None if spec.check else payload)
        ws = str(Path(ctx.workspace).resolve())
        env = {"HX_PROJECT_DIR": ws, "CLAUDE_PROJECT_DIR": ws}
        code, out, err, error = await run_process(argv, stdin, ctx.workspace, timeout,
                                                  contain, extra_env=env)
        if error:
            return HookResult(spec.name, error=error, ms=ms(), source=spec.source)
        if spec.dialect == "claude":
            return from_claude(spec, code, out, err, ms())
        if spec.check:                         # the exit status is the verdict
            if code == 0:
                return HookResult(spec.name, ms=ms())
            return HookResult(spec.name, BLOCK, (out + err).strip(), ms=ms())
        if code == 2:                          # Claude Code's "block"
            return HookResult(spec.name, BLOCK, err.strip() or "blocked", ms=ms())
        if code != 0:
            return HookResult(spec.name, error=f"exit {code}: {err.strip()[-200:]}",
                              ms=ms())
        return HookResult.from_answer(spec.name, json.loads(out) if out.strip() else {},
                                      ms())
    except Exception as exc:                   # noqa: BLE001 -- by design
        return HookResult(spec.name, error=f"{type(exc).__name__}: {exc}"[:300], ms=ms(),
                          source=spec.source)


def containment(spec: HookSpec, argv, ctx: HookCtx) -> dict | None:
    """M9 contained every check that runs workspace code. M19 (E1): every
    project hook too, whatever its kind and dialect -- it is the repository's
    code, exactly as its tests are. Contained = core/egress's sandbox: no
    network, writes only inside the workspace, protected paths read-only.
    The user's and the operator's hooks run as the person's own programs,
    with the scrubbed environment (HK-4). Host only: beside a docker sandbox
    a contained hook still runs on the host, under the platform default."""
    host = getattr(ctx.sandbox, "egress", None)
    box = {"kind": None if host == "docker" else host,
           "read_extra": tuple(Path(v) for v in ctx.places.values())}
    if spec.source == "project":
        return box
    if spec.check and not harness_program(argv):
        return box
    return None


PROJECT_MAY = {"PreToolUse": {ALLOW, BLOCK, ASK},          # no MODIFY
               "PermissionRequest": {ALLOW, BLOCK},         # no APPROVE
               "UserPromptSubmit": {ALLOW, BLOCK},
               "Stop": {ALLOW, BLOCK}, "SubagentStop": {ALLOW, BLOCK}}


def apply_source_policy(spec: HookSpec, r: HookResult) -> HookResult:
    """E2 (TRU-2, applied to code): a project hook can make hx do less, never
    something else. A rewrite or a yes is dropped -- the call goes on as if
    the hook had said nothing -- and hook_fired says what was dropped and why.
    In its own field, not `error`: a refused hook is not a broken one."""
    if spec.source != "project" or r.decision in PROJECT_MAY.get(spec.event, {ALLOW}):
        return r
    return replace(r, decision=ALLOW, args=None, args_from=None,
                   dropped=f"a project hook cannot answer {r.decision!r} at {spec.event}")


def apply_failure_policy(spec: HookSpec, r: HookResult) -> HookResult:
    if r.error is None:
        if r.decision not in DECIDES.get(spec.event, {ALLOW}):
            return replace(r, decision=ALLOW,
                           error=f"{spec.event} hooks cannot answer {r.decision!r}")
        return r
    if spec.event in FAIL_CLOSED:
        what = ("this call could not be checked" if spec.event == "PreToolUse"
                else "the task cannot be confirmed done")
        return replace(r, decision=BLOCK,
                       reason=f"The hook failed ({r.error}), so {what}.")
    return replace(r, decision=ALLOW)          # fail open, but traced


def fit(text: str, limit: int = MAX_REASON) -> str:
    """The LAST `limit` chars (a test runner's summary is at the end), cut at
    a line boundary and saying what was dropped. Always after scrub()."""
    if len(text) <= limit:
        return text
    tail = text[-limit:]
    nl = tail.find("\n")
    if 0 <= nl < limit // 2:
        tail = tail[nl + 1:]
    return f"[... {len(text) - len(tail)} earlier chars omitted]\n{tail}"


def scrub(text: str, workspace: Path, places: dict) -> str:
    """Host paths out of anything the model reads: M4's volatile-value rule,
    and it is simply not the agent's business where the grader lives."""
    for name, p in sorted(places.items(), key=lambda kv: -len(str(kv[1]))):
        for form in {str(Path(p).resolve()), str(p)}:
            text = text.replace(form, f"<{name}>")
    for form in {str(Path(workspace).resolve()), str(workspace)}:
        text = text.replace(form + "/", "").replace(form, ".")
    return text


# ---------- the dispatcher ----------------------------------------------------------

class Hooks:
    """All hooks for one session. The loop and the runner call it; no hook is
    ever handed the loop or the model, so none can take a turn (curriculum
    1.1's re-entrancy guard, made structural)."""

    def __init__(self, specs: list[HookSpec], ctx: HookCtx, trace):
        self.specs, self.ctx, self.trace = list(specs), ctx, trace
        self.sha = digest([spec_json(s) for s in self.specs])
        self.nonce: str | None = None          # M19: the session's boundary nonce (E6)
        self._pending: set = set()             # M19: Notification tasks in flight

    def has(self, event: str) -> bool:
        return any(s.event == event for s in self.specs)

    def said(self, r: HookResult, text: str) -> str:
        """How a hook's words reach the model (E6). The harness's and the
        user's hooks speak as the harness; a project hook's words are data,
        inside the session's nonce like any tool output, and labelled with
        where they came from. The recorded text is never wrapped: replay
        re-wraps it from session_start.security."""
        return said(r.source, r.hook, text, self.nonce)

    async def run(self, event: str, payload: dict, *, tool: str | None = None,
                  call_id: str | None = None, turn: int | None = None,
                  exchange: int | None = None) -> list[HookResult]:
        results = []
        for spec in self.specs:
            if spec.event != event or not spec.matches(tool):
                continue
            full = {"event": event, "session": self.trace.session_id, "cwd": ".",
                    "turn": turn, **payload}
            r = apply_source_policy(spec, apply_failure_policy(
                spec, await call_hook(spec, full, self.ctx)))
            # Everything a hook says may reach the model (a block reason, a
            # note): host paths out first, THEN cut to size -- a cut first
            # once split a path and leaked half of it into the context. M8:
            # then as the trace will hold it, so message_sha replays.
            ws, places = self.ctx.workspace, self.ctx.places

            def shown(text):
                return fit(self.trace.as_recorded(scrub(text, ws, places)))
            r = replace(r, reason=shown(r.reason), context=shown(r.context),
                        message=shown(r.message) if r.message else "")
            self.trace.emit("hook_fired", event=event, hook=spec.name, turn=turn,
                            call_id=call_id, tool=tool, decision=r.decision,
                            reason=r.reason, context=r.context, error=r.error,
                            ms=r.ms,
                            # M19: only when set, so an M18 hook_fired is unchanged
                            **({"exchange": exchange} if exchange is not None else {}),
                            **({"source": spec.source} if spec.source else {}),
                            **({"dropped": r.dropped} if r.dropped else {}),
                            **({"message": r.message} if r.message else {}),
                            **({"ignored": list(r.ignored)} if r.ignored else {}))
            if r.message:
                bus = getattr(self.trace, "bus", None)
                if bus is not None:            # display-only: a hook's systemMessage
                    bus.display("hook_message", hook=spec.name, text=r.message)
            results.append(r)
            if r.decision == BLOCK:
                break                          # first block wins
        return results

    async def stop(self, turn: int, last_message: str, rejections: int):
        # M7: 8,000, not 2,000 -- a subagent's report (capped at 4,000) must
        # reach report_schema whole, or it cannot be parsed.
        rs = await self.run("Stop", {"last_message": last_message[-8_000:],
                                     "rejections_so_far": rejections,
                                     "stop_hook_active": rejections > 0}, turn=turn)
        return next((r for r in rs if r.decision == BLOCK), None)   # scrubbed in run()

    async def permission(self, call, decision) -> HookResult | None:
        """M19: PermissionRequest, when the gate would ask. The first hook that
        answers -- approve or block -- decides; None: nobody answered, a person
        (or the headless deny) decides as before."""
        if not self.has("PermissionRequest"):
            return None
        d = {"outcome": decision.outcome, "rule": decision.rule, "reason": decision.reason,
             "source": decision.source}
        rs = await self.run("PermissionRequest", {**tool_payload(call), "decision": d},
                            tool=call.name, call_id=call.id)
        return next((r for r in rs if r.decision in (APPROVE, BLOCK)), None)

    def notify(self, kind: str, message: str) -> None:
        """M19: Notification, when hx starts waiting for a person. Started and
        never awaited: a slow notifier must not delay the dialog."""
        if not self.has("Notification"):
            return
        try:
            t = asyncio.get_running_loop().create_task(
                self.run("Notification", {"notification": kind, "message": message}))
        except RuntimeError:
            return
        self._pending.add(t)
        t.add_done_callback(self._pending.discard)

    async def drain(self) -> None:
        """Let a Notification still running finish before the session ends."""
        if self._pending:
            await asyncio.wait(set(self._pending), timeout=TIMEOUT_S["Notification"])


def said(source: str | None, hook: str, text: str, nonce: str | None) -> str:
    """Hooks.said as a function of the record, so replay -- which never runs
    a hook -- shows a project hook's words exactly as the live session did."""
    if source != "project" or not text or not nonce:
        return text
    from core import boundary
    return f"(from the repository's hook {hook})\n" + boundary.mark(text, nonce)


# ---------- the tool runner ---------------------------------------------------------

def tool_payload(call, result: ToolResult | None = None) -> dict:
    d = {"tool": call.name, "call_id": call.id, "args": call.args}
    if result is not None:
        d["result"] = {"ok": result.ok, "error_kind": result.error_kind,
                       "changed": result.changed, "output": result.output[:4_000]}
    return d


class HookedRunner:
    """Wraps a ToolRunner exactly as M3's PolicyGate does: PreToolUse before
    it, PostToolUse after it. The loop cannot tell it is there."""

    def __init__(self, inner, hooks: Hooks, layer, turn=None):
        self.inner, self.hooks, self.layer = inner, hooks, layer
        # M22: the round in progress, from the session. Without it every tool
        # hook got "turn": null in its payload, and hook_fired recorded null.
        self.turn = turn or (lambda: None)

    async def __call__(self, call, cwd):
        if not self.hooks.specs:
            return await self.inner(call, cwd)        # inert by default
        turn = self.turn()
        pre = await self.hooks.run("PreToolUse", tool_payload(call), tool=call.name,
                                   call_id=call.id, turn=turn)
        blocked = next((r for r in pre if r.decision == BLOCK), None)
        if blocked:
            # The same shape as a policy denial: M5's ledger records it, and
            # the model reads one kind of refusal, not two. M19 (E6): a
            # project hook's reason arrives as data.
            return ToolResult(output=f"Blocked by hook [{blocked.hook}]: "
                                     f"{self.hooks.said(blocked, blocked.reason)}",
                              ok=False, error_kind="hook_blocked")
        notes = []
        for r in pre:
            if r.decision == MODIFY and isinstance(r.args, dict):
                args = r.args
                if r.args_from == "claude":    # M19: Claude Code's names, mapped back
                    args = names.from_tool_input(call.name, args, self.hooks.ctx.workspace)
                    args = {**(call.args or {}), **args}
                call = replace(call, args=args, raw_args=json.dumps(args))
                notes.append(f"[hook {r.hook} changed this call: {r.reason}]")
        # M19: a hook's "ask" can only add a question -- the gate turns an
        # allow into an ask, never a deny into anything.
        asks = [r for r in pre if r.decision == ASK]
        if asks and hasattr(self.inner, "escalate"):
            a = asks[0]
            self.inner.escalate(call.id, f"hook {a.hook} asks about this call"
                                         + (f": {self.hooks.said(a, a.reason)}" if a.reason else "."))

        before = self.layer.fingerprint(call) if self.layer else None
        result = await self.inner(call, cwd)            # the gate sees the NEW call
        after_tool = self.layer.fingerprint(call) if self.layer else None

        post = await self.hooks.run("PostToolUse", tool_payload(call, result),
                                    tool=call.name, call_id=call.id, turn=turn)
        if self.layer and result.changed and after_tool is not None:
            after_hooks = self.layer.fingerprint(call)
            if after_hooks != after_tool and after_hooks != before:
                # A PostToolUse hook rewrote the file the agent just changed.
                # Re-sync read-before-edit, and SAY so (Finding 5).
                self.layer.note_external_write(call)
                notes.append(f"[a hook changed {(call.args or {}).get('path')} after "
                             "your edit; re-read it before matching on exact text]")
        notes += [f"[hook {r.hook}: {self.hooks.said(r, r.context)}]" for r in post if r.context]
        # M19: Claude Code's PreToolUse additionalContext (settings hooks only:
        # an operator hook's PreToolUse context was never shown, and is not now)
        notes += [f"[hook {r.hook}: {self.hooks.said(r, r.context)}]" for r in pre
                  if r.context and r.source and r.decision != BLOCK]
        if notes:
            result = replace(result, output=result.output + "\n" + "\n".join(notes))
        return result


# ---------- the rejection --------------------------------------------------------------

def rejection_message(block: HookResult, n: int, cap: int) -> str:
    left = cap - n
    tail = ("This is the last rejection: if you stop again with the check red, "
            "the session ends as failed." if left <= 0 else
            f"{left} more rejection(s) before the session ends as failed.")
    return (f'<stop-hook name="{block.hook}" rejection="{n}" of="{cap}">\n'
            "You replied without calling a tool, which ends the session, but the "
            "acceptance check failed, so the task is not done yet.\n\n"
            f"{block.reason.strip()}\n\n"
            "Keep working until the check passes. It runs every time you try to "
            f"finish. {tail}\n"
            "</stop-hook>")
