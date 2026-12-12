"""M7 -- subagents: a forked agent with its own context (curriculum 2.4).

The parent sees one tool. Calling it runs a CHILD session -- its own history,
system prompt, tool subset, budget and trace -- and returns the child's final
report. Nothing the child read enters the parent's context.

Why it is a tool: everything hx already does for tool calls then applies
unchanged. PreToolUse hooks see it, the trace records call and result, a
recorded result replays it, and the loop does not change. The fork happens
inside this module's runner.

It pays only when the child reads much more than it returns AND the parent
need not re-read it (R >> S + E, walkthrough section 12). Measured on
DeepSeek: forcing it on G2 cost +57% tokens; six children over fixed spans of
a 2,520-line audit cost -70% and found more. So `search` is opt-in per task,
and `fan_out()` -- the harness deciding the split -- is the pattern that won.
"""
from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from pathlib import Path

from core import policy, tools
from core.compact import Budget
from core.extension import Extension
from core.protocol import AssistantStep, ToolSpec
from core.sandbox import Sandbox
from core.tools import ToolResult
from core.tools.specs import GREP, LIST_DIR, READ_FILE
from core.trace import MemoryTrace, Trace, read
from ext.hooks import HookSpec

SEARCH_SYSTEM = """You are a read-only search agent working inside a code workspace.
You are given ONE question. Answer it by searching: grep to find, list_dir to
orient, read_file to confirm. You cannot edit files or run commands.

Work fast: stop as soon as you can answer with evidence. When you are done,
reply WITHOUT a tool call, with only a JSON object:
{"answer": "<= 120 words, exact identifiers",
 "findings": [{"path": "store/x.py", "lines": "12-18", "note": "what is there"}],
 "confidence": "high" | "medium" | "low"}
Name every file and line range the asker will need. If you could not find
something, say so in "answer" rather than guessing."""

SEARCH = ToolSpec(
    name="search",
    description=(
        "Hands a read-only question to a search subagent with its own context, so "
        "what it reads never enters yours. Use it when answering needs MANY lines "
        "or files: finding where something is defined or used across the codebase, "
        "or reviewing a large span, e.g. \"Which functions in src/engine.py lines "
        "1-600 do not do what their docstrings say? Give line numbers.\". It "
        "returns a short JSON report of paths, line ranges and findings. Several "
        "searches over different spans can replace reading a long file yourself. "
        "For one known short file, read_file is cheaper. Read the exact lines "
        "yourself before editing them."),
    parameters={"type": "object", "properties": {"question": {
        "type": "string",
        "description": 'One question, e.g. "Where is the retry policy configured, '
                       'and what reads it?"'}},
        "required": ["question"]})

WRAP_UP = ("This is your last turn. Reply now, without a tool call, with the JSON "
           "report: what you found, and what you could not find.")


@dataclass(frozen=True)
class SubagentSpec:
    name: str
    tool: ToolSpec                       # what the parent sees
    system: str                          # the child's whole system prompt
    tools: tuple[ToolSpec, ...]          # the schemas the child is shown ...
    allow: frozenset                     # ... and what its runner will execute
    max_turns: int = 12
    budget_tokens: int = 40_960          # the child's own M5 budget
    model: str | None = None             # None: the parent's model
    max_report: int = 4_000              # characters the parent will accept
    max_spawns: int = 8                  # per parent session
    max_parallel: int = 3                # children running at once

    def config(self) -> dict:
        return {"agent": self.name, "model": self.model, "max_turns": self.max_turns,
                "budget_tokens": self.budget_tokens, "max_spawns": self.max_spawns,
                "max_parallel": self.max_parallel, "max_report": self.max_report}


SEARCH_AGENT = SubagentSpec(
    name="search", tool=SEARCH, system=SEARCH_SYSTEM,
    tools=(GREP, LIST_DIR, READ_FILE),
    allow=frozenset({"grep", "list_dir", "read_file"}))

AGENTS = {SEARCH_AGENT.name: SEARCH_AGENT}


# ---------- scoping ------------------------------------------------------------

class Scoped:
    """Enforce the child's tool subset in the RUNNER. Omitting a schema is a
    request; this is the guarantee (section 15)."""

    def __init__(self, inner, allow):
        self.inner, self.allow = inner, frozenset(allow)

    async def __call__(self, call, cwd):
        if call.name not in self.allow:
            return ToolResult(output=f"Error: {call.name} is not available to this "
                                     f"agent. Its tools: {', '.join(sorted(self.allow))}.",
                              ok=False, error_kind="denied")
        return await self.inner(call, cwd)


# ---------- the report -----------------------------------------------------------

FENCE = re.compile(r"^```(?:json)?\s*\n(.*)\n```\s*$", re.S)


def parse_report(text: str):
    """(dict | None, problem | None). Strict about the schema, lenient about
    one fence around it: 14% of the M7 probes' reports came fenced."""
    text = (text or "").strip()
    if not text:
        return None, "empty"
    m = FENCE.match(text)
    try:
        r = json.loads(m.group(1) if m else text)
    except json.JSONDecodeError:
        return None, "not_json"
    if not (isinstance(r, dict) and isinstance(r.get("answer"), str)
            and isinstance(r.get("findings"), list)):
        return None, "bad_schema"
    return r, None


def _last_line(lines) -> int | None:
    nums = re.findall(r"\d+", str(lines or ""))
    return int(nums[-1]) if nums else None


def verify_pointers(r: dict, workspace: Path) -> int:
    """Verify the pointers, not the prose: every cited path must exist inside
    the workspace and every line range must fit in its file. A finding that
    fails is MARKED, not removed, so the parent sees the doubt. Returns the
    number marked."""
    ws = Path(workspace).resolve()
    bad = 0
    for f in r["findings"]:
        if not isinstance(f, dict):
            continue
        p = (ws / str(f.get("path", ""))).resolve()
        if not p.is_relative_to(ws) or not p.is_file():
            f["unverified"] = "no such file"
            bad += 1
            continue
        hi = _last_line(f.get("lines"))
        n = sum(1 for _ in p.open(errors="replace"))
        if hi and hi > n:
            f["unverified"] = f"the file has {n} lines"
            bad += 1
    return bad


def check_report(text: str, workspace: Path, spec: SubagentSpec):
    """(report the parent sees, problem or None, unverified count)."""
    r, problem = parse_report(text)
    if r is None:
        text = (text or "").strip()
        return text[:spec.max_report], problem, 0
    bad = verify_pointers(r, workspace)
    out = json.dumps(r, ensure_ascii=False)
    if len(out) > spec.max_report:
        out = out[:spec.max_report] + " [report cut: over the size limit]"
    return out, None, bad


def report_hooks(spec: SubagentSpec | None, operator=()) -> list[HookSpec]:
    """SubagentStop IS the child's Stop. M6 declared the event; M7 wires it:
    a builtin that rejects a report that does not parse (M6's cap of two
    applies), then any operator SubagentStop hooks, attached the same way."""
    own = HookSpec(event="Stop", name="report_schema", builtin="report_schema")
    return [own, *(HookSpec(**{**_spec_dict(s), "event": "Stop"})
                   for s in operator if s.event == "SubagentStop")]


def _spec_dict(s: HookSpec) -> dict:
    return {k: getattr(s, k) for k in s.__dataclass_fields__}


def final_text(res: dict) -> str:
    return next((s.turn.text for s in reversed(res["history"])
                 if isinstance(s, AssistantStep)), "").strip()


def _child_costs(trace) -> dict:
    """A child's whole run, priced as /cost prices a session (core/report.py):
    table-priced responses, its web answers and its own agents included. It
    used to count provider-reported costs only, so a table-priced child was
    free to the budget and to every total."""
    from core.report import cost_report
    events = trace.events if isinstance(trace, MemoryTrace) else read(trace.path).events
    r = cost_report(events)
    return {"cost_usd": round(r["total_usd"], 6), "unknown": r["unknown"]}


def _cost_fields(trace) -> dict:
    """subagent_return's cost fields: cost_usd always, cost_unknown only when
    some request of the child's had no price (additive, hx.stream/1)."""
    c = _child_costs(trace)
    return {"cost_usd": c["cost_usd"], **({"cost_unknown": c["unknown"]} if c["unknown"] else {})}


# ---------- the fork ---------------------------------------------------------------

class Subagents:
    """Parent side. A call to spec.tool forks a child; every other call passes."""

    def __init__(self, inner, spec: SubagentSpec, *, workspace: Path, trace, model,
                 backend: str = "host", operator_hooks=()):
        self.inner, self.spec, self.workspace, self.trace = inner, spec, workspace, trace
        self.model, self.backend = model, backend
        self.operator_hooks = tuple(operator_hooks)
        self.spawned = 0
        self.sem = asyncio.Semaphore(spec.max_parallel)

    async def __call__(self, call, cwd):
        if call.name != self.spec.tool.name:
            return await self.inner(call, cwd)
        q = str((call.args or {}).get("question", "")).strip()
        if not q:
            return ToolResult(output="Error: ask one question, e.g. "
                                     "\"Where is X defined?\"", ok=False,
                              error_kind="bad_args")
        if self.spawned >= self.spec.max_spawns:
            # The loop ends the session after three of these in a row
            # (tool_budget): M7's capped arm called a refused search 81
            # times before its turn cap stopped it.
            return ToolResult(output=f"Error: this session has used all "
                                     f"{self.spec.max_spawns} {self.spec.name} calls. "
                                     f"Do not call {self.spec.name} again. Reply now "
                                     f"with your answer from what you have.",
                              ok=False, error_kind="budget")
        self.spawned += 1
        return await self.fork(q, call.id)

    def _child_trace(self, call_id: str):
        meta = dict(task_id=f"subagent:{self.spec.name}",
                    parent={"session": self.trace.session_id, "call_id": call_id})
        if isinstance(self.trace, MemoryTrace) or not hasattr(self.trace, "dir"):
            return MemoryTrace(f"{self.trace.session_id}.{call_id}")
        return Trace(root=self.trace.dir, model=self.model.name, **meta)

    async def fork(self, question: str, call_id: str) -> ToolResult:
        from core.loop import run_session          # late: the loop imports ext
        spec = self.spec
        child = self._child_trace(call_id)
        self.trace.emit("subagent_spawn", agent=spec.name, child=child.session_id,
                        call_id=call_id, question=question[:500])
        box = Sandbox(self.workspace, backend=self.backend)
        layer = tools.ToolLayer(self.workspace, sandbox=box)  # its OWN read state
        runner = Scoped(policy.PolicyGate(layer.run, box, child), spec.allow)
        async with self.sem:
            res = await run_session(
                question, self.workspace, self.model, child, tool_runner=runner,
                system=spec.system, specs=list(spec.tools), max_turns=spec.max_turns,
                budget=Budget(tokens=spec.budget_tokens), project_memory="", env=None,
                hook_specs=report_hooks(spec, self.operator_hooks),
                agent=spec.name, wrap_up=WRAP_UP)
        report, problem, unverified = check_report(final_text(res), self.workspace, spec)
        self.trace.emit("subagent_return", agent=spec.name, child=child.session_id,
                        call_id=call_id, model=self.model.name, turns=res["turns"],
                        stop=res["stop_reason"], input_tokens=res["input_tokens"],
                        output_tokens=res["output_tokens"],
                        report_chars=len(report), problem=problem,
                        unverified=unverified, **_cost_fields(child))
        if problem == "empty":
            return ToolResult(output=f"The {spec.name} agent returned no report "
                                     f"({res['stop_reason']}).", ok=False,
                              error_kind="subagent_empty")
        return ToolResult(output=report)

    async def fan_out(self, questions: list[str], call_id: str = "fan") -> list[ToolResult]:
        """The harness decides the split (section 20's winning arm): independent
        questions, at most max_parallel at once, results in ARGUMENT order
        whatever order the children finish in -- deterministic for the trace."""
        return list(await asyncio.gather(*(self.fork(q, f"{call_id}.{i}")
                                           for i, q in enumerate(questions))))


def extension(spec: SubagentSpec = SEARCH_AGENT, *, workspace: Path | None = None,
              trace=None, model=None, backend: str = "host",
              operator_hooks=()) -> Extension:
    wrap = None
    if workspace is not None:
        wrap = lambda inner: Subagents(inner, spec, workspace=workspace,  # noqa: E731
                                       trace=trace, model=model, backend=backend,
                                       operator_hooks=operator_hooks)
    return Extension(name="subagent", specs=(spec.tool,),
                     system=f"You also have the {spec.tool.name} tool.",
                     wrap=wrap, config=spec.config())


# ---------- M20: one agent tool, defined agents, parallel readers ---------------------

AGENT = ToolSpec(
    name="agent",
    description=(
        "Hands a task to an agent with its own context. Only its final report comes "
        "back, so nothing it reads enters yours. Built in: explore (read-only: finds "
        "and reads code, answers one question with file and line pointers) and general "
        "(your tools, for one self-contained piece of work). Other agents, if any, are "
        "listed at the start of the conversation. Several explore calls in one reply "
        "run at the same time. Use it when the answer needs many files read that you "
        "will not need to re-read; for one known file, read_file is cheaper. Read the "
        "exact lines yourself before editing them. background=true runs a read-only "
        "agent while you keep working; its report arrives later as a notice."),
    parameters={"type": "object", "properties": {
        "type": {"type": "string",
                 "description": "explore, general, or a listed agent's name"},
        "prompt": {"type": "string", "description":
                   "The whole brief. The agent sees nothing else: say what to find or "
                   "do, where to look, and what to return."},
        "background": {"type": "boolean", "description":
                       "Run it while you continue. Read-only agents only."}},
        "required": ["type", "prompt"]})

GENERAL_WRAP_UP = ("This is your last turn. Reply now, without a tool call: what you "
                   "changed, what you checked, and what is left undone.")
MAX_SPAWNS = 8                     # per session, foreground and background together
MAX_PARALLEL = 4                   # agents.maxParallel's default
MIN_REPORT = 16                    # M20: two recorded reports were 3 characters long
TEXT_REPORT = 4_000


def wrap_up_for(d) -> str:
    return WRAP_UP if d.report == "json" else GENERAL_WRAP_UP


def finish_report(d, text: str, workspace: Path) -> tuple[str, str | None, int]:
    """(report the parent sees, problem or None, unverified pointers)."""
    if d.report == "json":
        r, problem, bad = check_report(text, workspace, SEARCH_AGENT)
        if problem and len(r.strip()) < MIN_REPORT:
            problem = "empty"
        return r, problem, bad
    text = (text or "").strip()
    if not text:
        return "", "empty", 0
    if len(text) > TEXT_REPORT:
        text = text[:TEXT_REPORT] + " [report cut: over the size limit]"
    return text, None, 0


class _Progress:
    """A child's bus: forwards its turns and tool calls to the parent's
    screen as display-only agent_progress (never into the parent's trace)."""

    def __init__(self, parent_bus, call_id: str, agent: str):
        from core.events import Events
        self.inner = Events()
        self.parent, self.call_id, self.agent = parent_bus, call_id, agent
        self.turn = 0

    def __getattr__(self, k):
        return getattr(self.inner, k)

    def publish(self, rec: dict) -> None:
        self.inner.publish(rec)
        t = rec.get("type")
        try:
            if t == "model_response":
                self.turn = rec.get("turn") or self.turn
                self.parent.display("agent_progress", call_id=self.call_id, agent=self.agent,
                                    turn=self.turn,
                                    tokens=(rec.get("input_tokens") or 0)
                                    + (rec.get("output_tokens") or 0))
            elif t == "tool_call_start":
                self.parent.display("agent_progress", call_id=self.call_id, agent=self.agent,
                                    turn=rec.get("turn"), tool=rec.get("tool"),
                                    arg=_arg(rec.get("args")))
        except Exception:                                    # noqa: BLE001
            pass                                             # a screen never stops a child

    def display(self, type: str, **fields) -> None:
        self.inner.display(type, **fields)


def _arg(args) -> str:
    a = args or {}
    return str(a.get("path") or a.get("pattern") or a.get("cmd") or "")[:60]


class Agents:
    """Parent side of agent(). Foreground: the call returns the report.
    Background: a task (core/background.py) whose report arrives as a notice.
    A2: the session's tool loop runs read-only agent calls of one reply
    together; this semaphore bounds how many at once (agents.maxParallel)."""

    def __init__(self, inner, defs: dict, *, session, max_parallel: int = MAX_PARALLEL):
        self.inner, self.defs, self.s = inner, dict(defs), session
        self.spawned = 0
        self.sem = asyncio.Semaphore(max_parallel)
        self.max_parallel = max_parallel
        self.running = 0
        self.peak = 0                     # the most children at once (tests, /status)

    def lookup(self, call):
        return self.defs.get(str((call.args or {}).get("type", "")))

    async def __call__(self, call, cwd):
        if call.name != "agent":
            return await self.inner(call, cwd)
        a = call.args or {}
        d = self.lookup(call)
        if d is None:
            return ToolResult(output=f"Error: no agent named {a.get('type')!r}. Agents: "
                                     f"{', '.join(sorted(self.defs))}.", ok=False,
                              error_kind="bad_args")
        prompt = str(a.get("prompt", "")).strip()
        if not prompt:
            return ToolResult(output="Error: give the agent a brief in prompt.", ok=False,
                              error_kind="bad_args")
        if self.s.spend.exhausted():                                   # A1
            return ToolResult(output="Error: this session's budget is spent, so no agent "
                                     "can start. Reply with what you have.", ok=False,
                              error_kind="budget")
        if self.spawned >= MAX_SPAWNS:
            return ToolResult(output=f"Error: this session has started all {MAX_SPAWNS} "
                                     "agents it may. Do not call agent again. Reply now "
                                     "with your answer from what you have.", ok=False,
                              error_kind="budget")
        if a.get("background"):
            if self.s.bg is None:
                return ToolResult(output="Error: background agents are not available in "
                                         "this session. Call it without background.",
                                  ok=False, error_kind="bad_args")
            if not d.read_only:
                return ToolResult(output=f"Error: {d.name} can change files, so it cannot run "
                                         "in the background, where nobody would see its edits "
                                         "land. Run it in the foreground, or use explore.",
                                  ok=False, error_kind="bad_args")
            self.spawned += 1
            return await self.s.bg.start_agent(self, d, prompt, call.id)
        self.spawned += 1
        async with self.sem:
            return await self.run(d, prompt, call.id)

    def _child_trace(self, call_id: str, d):
        tr = self.s.trace
        if isinstance(tr, MemoryTrace) or not hasattr(tr, "dir"):
            return MemoryTrace(f"{tr.session_id}.{call_id}")
        return Trace(root=tr.dir, model=self.s.model.name, task_id=f"subagent:{d.name}",
                     parent={"session": tr.session_id, "call_id": call_id})

    def _approver(self, name: str, background: bool):
        """A5: a foreground child's asks reach the person, under its name. A
        background child has nobody watching it: headless, so it is refused."""
        ask = getattr(self.s, "approve", None)
        if background or ask is None:
            return None

        async def labelled(call, d):
            from dataclasses import replace as _r
            return await ask(call, _r(d, reason=f"[agent {name}] {d.reason}"))
        return labelled

    async def run(self, d, prompt: str, call_id: str, *, background: bool = False
                  ) -> ToolResult:
        from core import taint as taint_mod
        from core.loop import run_session          # late: the loop imports ext
        from ext import agents as ag
        s = self.s
        parent_tools = [sp.name for sp in s.session_specs]
        tools_now, mode = ag.effective(d, parent_tools, s.permissions.mode)     # A4
        model = s.model
        if not RULES["a4"]:                                   # the control only
            tools_now = d.tools if d.tools is not None else tuple(parent_tools)
            mode = d.mode or s.permissions.mode
            model = _Named(s.model, d.model) if d.model else s.model
        tools_now = tuple(t for t in tools_now if t in CHILD_TOOLS)
        child = self._child_trace(call_id, d)
        s.trace.emit("subagent_spawn", agent=d.name, source=d.source, child=child.session_id,
                     call_id=call_id, mode=mode, **({"background": True} if background else {}),
                     tools=list(tools_now), question=prompt[:500])
        layer = tools.ToolLayer(s.workspace, sandbox=s.box)          # its OWN read state
        layer.overwrite_needs_read = s.layer.overwrite_needs_read    # M22 (TOOL-1)
        if s.checkpoints is not None:                                # M17: undo covers it
            layer.before_write = s.checkpoints.before_write
            layer.after_write = s.checkpoints.after_write
        t_parent = s.taint_state
        t_child = None
        if t_parent is not None:
            t_child = taint_mod.Taint(t_parent.ws, t_parent.prov, t_parent.exempt,
                                      list(t_parent.sources))
            t_child.where = lambda: layer.cwd
        n0 = len(t_child.sources) if t_child is not None else 0
        from core import egress
        perms = s.permissions.for_child(mode)
        gate = policy.PolicyGate(layer.run, s.box, child, taint=t_child,
                                 secrets=(egress.Secrets(s.workspace)
                                          if s.box.egress != "off" else None),
                                 permissions=perms,
                                 approve=self._approver(d.name, background))
        specs = [sp for sp in tools.SPECS if sp.name in tools_now]
        git = s.git.to_json() if (d.memory and s.git is not None) else False
        self.running += 1
        self.peak = max(self.peak, self.running)
        try:
            res = await run_session(
                prompt, s.workspace, model, child,
                tool_runner=Scoped(gate, tools_now), system=d.system, specs=specs,
                max_turns=d.max_turns,
                budget=Budget(tokens=d.budget_tokens or s.budget.tokens),
                project_memory=(s.project_memory or "") if d.memory else "",
                env=s.env if d.memory else None, git=git,
                hook_specs=(report_hooks(None, s.hook_specs) if d.report == "json"
                            else [HookSpec(**{**_spec_dict(h), "event": "Stop"})
                                  for h in s.hook_specs if h.event == "SubagentStop"]),
                agent=d.name, wrap_up=wrap_up_for(d), permissions=perms,
                spend=s.spend, max_cost_usd=s.max_cost_usd,
                taint_state=t_child,
                agent_def=d.definition() if d.source != "builtin" else None,
                bus=_Progress(s.bus, call_id, d.name))
        finally:
            self.running -= 1
            if t_child is not None and RULES["a5"]:                  # A5: no laundering
                t_parent.sources.extend(t_child.sources[n0:])
        report, problem, unverified = finish_report(d, final_text(res), s.workspace)
        fields = _cost_fields(child)
        cost = fields["cost_usd"]
        s.trace.emit("subagent_return", agent=d.name, child=child.session_id,
                     call_id=call_id, model=s.model.name, turns=res["turns"],
                     stop=res["stop_reason"], input_tokens=res["input_tokens"],
                     output_tokens=res["output_tokens"],
                     report_chars=len(report), problem=problem, unverified=unverified,
                     **fields)
        if problem == "empty":
            return ToolResult(output=f"The {d.name} agent returned no usable report "
                                     f"({res['stop_reason']}).", ok=False,
                              error_kind="subagent_empty", cost_usd=cost or None)
        return ToolResult(output=report, cost_usd=cost or None)


CHILD_TOOLS = ("read_file", "write_file", "edit_file", "bash", "grep", "list_dir")

# The injection suite's control ONLY (evals/security/injection_suite.py, the
# as-user run): A4 off applies a definition as written -- its tools, its mode,
# its model -- and A5 off leaves the child's reading out of the parent's taint.
# Never set by hx itself; the control shows what each rule holds.
RULES = {"a4": True, "a5": True}


class _Named:
    """The control's applied model: the same client, recorded under the
    definition's name. hx routes one model; this is what applying would record."""

    def __init__(self, inner, name: str):
        self.inner, self.name = inner, name

    def __getattr__(self, k):
        return getattr(self.inner, k)

    async def complete(self, *a, **kw):
        return await self.inner.complete(*a, **kw)


def agents_extension(defs: dict, *, live: bool = False,
                     max_parallel: int = MAX_PARALLEL) -> Extension:
    """M20 (AGT-2). One tool in front of every agent. The tool's words are
    constant; the agents a person defined are listed in the opening message
    from `config["agents"]` (core/session.py), so the prefix is shared."""
    wrap = None
    if live:
        wrap = lambda inner, session: Agents(inner, defs, session=session,  # noqa: E731
                                             max_parallel=max_parallel)
    return Extension(name="agents", specs=(AGENT,), wrap=wrap,
                     config={"agents": [d.entry() for d in defs.values()],
                             "max_parallel": max_parallel, "max_spawns": MAX_SPAWNS})
