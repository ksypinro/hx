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
task (task.json) -- never from the workspace. A hook config the agent can
edit is a Stop gate the agent can delete.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

from core import egress
from core.sandbox import kill_group, safe_env
from core.tools import ToolResult
from core.trace import digest

EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse",
          "Stop", "SubagentStop", "PreCompact", "Notification", "SessionEnd")
WIRED = {"PreToolUse", "PostToolUse", "Stop", "PreCompact", "SessionEnd",
         "SubagentStop"}   # M7: attached to each child's Stop (ext/subagent.py)

ALLOW, BLOCK, MODIFY = "allow", "block", "modify"
DECIDES = {                           # what each point may answer
    "PreToolUse": {ALLOW, BLOCK, MODIFY},
    "Stop": {ALLOW, BLOCK},
}                                     # every other point: ALLOW (+ context)

TIMEOUT_S = {"PreToolUse": 10, "PostToolUse": 30, "Stop": 120,
             "PreCompact": 30, "SessionEnd": 30}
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

    def matches(self, tool: str | None) -> bool:
        return tool is None or re.fullmatch(self.matcher, tool) is not None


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

    @classmethod
    def from_answer(cls, hook: str, d: dict, ms: int) -> "HookResult":
        if not isinstance(d, dict):
            raise ValueError(f"a hook must answer a JSON object, not {type(d).__name__}")
        decision = d.get("decision", ALLOW)
        if decision not in (ALLOW, BLOCK, MODIFY):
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
                      contain: dict | None = None):
    """(exit_code, stdout, stderr, error). The unit started, timed and killed
    is the PROCESS GROUP: killing only the hook left the harness waiting
    30,037 ms on a pipe a grandchild still held (M6 walkthrough, Finding 6).

    M9: `contain` runs it inside core/egress's sandbox ({"kind", "read_extra"}).
    A check runs the WORKSPACE's tests -- the attacker's tests/__init__.py
    included -- so it gets the same boundary as a bash command."""
    if contain is None:
        return await _run_process(argv, payload, cwd, timeout, {})
    with egress.contained(list(argv), Path(cwd), kind=contain.get("kind"),
                          read_extra=contain.get("read_extra", ())) as (wrapped, extra):
        return await _run_process(wrapped, payload, cwd, timeout, extra)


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
        argv = fill(spec.check or spec.command, ctx.places)
        # Host only. On the docker backend a check would run in the container
        # with its extra directories mounted read-only; not wired at M6.
        # M9: a CHECK executes the workspace, so it is contained; a COMMAND
        # hook is operator code with the harness's own trust, and may need
        # what a sandbox forbids (a notifier needs the network).
        host_kind = getattr(ctx.sandbox, "egress", None)    # a check runs on the host,
        if host_kind == "docker":                            # even beside a docker sandbox
            host_kind = None                                 # -> the platform default
        contain = ({"kind": host_kind,
                    "read_extra": tuple(Path(v) for v in ctx.places.values())}
                   if spec.check and not harness_program(argv) else None)
        code, out, err, error = await run_process(
            argv, None if spec.check else payload, ctx.workspace, timeout, contain)
        if error:
            return HookResult(spec.name, error=error, ms=ms())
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
        return HookResult(spec.name, error=f"{type(exc).__name__}: {exc}"[:300], ms=ms())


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

    def has(self, event: str) -> bool:
        return any(s.event == event for s in self.specs)

    async def run(self, event: str, payload: dict, *, tool: str | None = None,
                  call_id: str | None = None, turn: int | None = None
                  ) -> list[HookResult]:
        results = []
        for spec in self.specs:
            if spec.event != event or not spec.matches(tool):
                continue
            full = {"event": event, "session": self.trace.session_id, "cwd": ".",
                    "turn": turn, **payload}
            r = apply_failure_policy(spec, await call_hook(spec, full, self.ctx))
            # Everything a hook says may reach the model (a block reason, a
            # note): host paths out first, THEN cut to size -- a cut first
            # once split a path and leaked half of it into the context. M8:
            # then as the trace will hold it, so message_sha replays.
            ws, places = self.ctx.workspace, self.ctx.places

            def shown(text):
                return fit(self.trace.as_recorded(scrub(text, ws, places)))
            r = replace(r, reason=shown(r.reason), context=shown(r.context))
            self.trace.emit("hook_fired", event=event, hook=spec.name, turn=turn,
                            call_id=call_id, tool=tool, decision=r.decision,
                            reason=r.reason, context=r.context, error=r.error,
                            ms=r.ms)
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

    def __init__(self, inner, hooks: Hooks, layer):
        self.inner, self.hooks, self.layer = inner, hooks, layer

    async def __call__(self, call, cwd):
        if not self.hooks.specs:
            return await self.inner(call, cwd)        # inert by default
        pre = await self.hooks.run("PreToolUse", tool_payload(call), tool=call.name,
                                   call_id=call.id)
        blocked = next((r for r in pre if r.decision == BLOCK), None)
        if blocked:
            # The same shape as a policy denial: M5's ledger records it, and
            # the model reads one kind of refusal, not two.
            return ToolResult(output=f"Blocked by hook [{blocked.hook}]: {blocked.reason}",
                              ok=False, error_kind="hook_blocked")
        notes = []
        for r in pre:
            if r.decision == MODIFY and isinstance(r.args, dict):
                call = replace(call, args=r.args, raw_args=json.dumps(r.args))
                notes.append(f"[hook {r.hook} changed this call: {r.reason}]")

        before = self.layer.fingerprint(call) if self.layer else None
        result = await self.inner(call, cwd)            # the gate sees the NEW call
        after_tool = self.layer.fingerprint(call) if self.layer else None

        post = await self.hooks.run("PostToolUse", tool_payload(call, result),
                                    tool=call.name, call_id=call.id)
        if self.layer and result.changed and after_tool is not None:
            after_hooks = self.layer.fingerprint(call)
            if after_hooks != after_tool and after_hooks != before:
                # A PostToolUse hook rewrote the file the agent just changed.
                # Re-sync read-before-edit, and SAY so (Finding 5).
                self.layer.note_external_write(call)
                notes.append(f"[a hook changed {(call.args or {}).get('path')} after "
                             "your edit; re-read it before matching on exact text]")
        notes += [f"[hook {r.hook}: {r.context}]" for r in post if r.context]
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
