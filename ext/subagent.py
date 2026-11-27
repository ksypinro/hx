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


def report_hooks(spec: SubagentSpec, operator=()) -> list[HookSpec]:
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


def _child_cost(trace) -> float:
    events = trace.events if isinstance(trace, MemoryTrace) else read(trace.path).events
    c = 0.0
    for e in events:
        if e["type"] == "model_response":
            c += e.get("cost_usd") or 0.0
        elif e["type"] == "compaction":
            c += e.get("summary_cost_usd") or 0.0
    return round(c, 6)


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
                        output_tokens=res["output_tokens"], cost_usd=_child_cost(child),
                        report_chars=len(report), problem=problem,
                        unverified=unverified)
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
