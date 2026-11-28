"""M8 -- the initializer: decompose the spec into a durable feature list, once.

Curriculum 3.2: decomposition "should happen once so the feature list acts
as a stable anchor. Re-decomposing every window is how agents drift." The
initializer plans and only plans: its prompt and tools are its own, and its
runner refuses every write but .hx/features.json.
"""
from __future__ import annotations

import os
from pathlib import Path

from core import config, policy, sandbox, tools
from core.compact import Budget
from core.loop import run_session
from core.tools import ToolResult
from core.tools.specs import GREP, LIST_DIR, READ_FILE, WRITE_FILE
from core.trace import Trace
from ext.hooks import HookSpec

from .plan import validate

HERE = Path(__file__).resolve().parent

INIT_SYSTEM = """You are the INITIALIZER of a build that will run over several shifts.
You plan; you do not build. Your tools are read_file, list_dir, grep and
write_file, and write_file may only write .hx/features.json.

Read the specification (and the tests under tests/) and write
.hx/features.json -- a JSON list with one object per feature, in build order:
  {"id": "F1", "title": "...", "acceptance": ["checkable criterion", ...],
   "check": "python3 -m unittest tests.test_...", "depends_on": ["F0"],
   "status": "todo"}
Use the ids the specification uses. Copy every acceptance criterion it states
for that feature, as checkable statements. "check" is the command that runs
that feature's tests. Do not add, merge or drop features. Then reply with one
line: how many features you wrote."""

INIT_TOOLS = [READ_FILE, LIST_DIR, GREP, WRITE_FILE]          # no edit, no bash
PLAN = ".hx/features.json"

VALIDATE_HOOK = HookSpec(event="Stop", name="feature-list-valid", timeout_s=120,
                         check=("python3", "{workflows}/validate_plan.py"))


class PlanOnly:
    """The initializer writes the plan and nothing else -- in the runner (M7:
    omitting a schema is a request; refusing the call is the guarantee)."""

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, call, cwd):
        if call.name == "write_file":
            # normpath, NOT lstrip("./"): lstrip removes a SET of characters
            # and turns ".hx/features.json" into "hx/features.json" -- in the
            # prototype it refused every write, 3 runs of 3 (walkthrough 25).
            p = os.path.normpath(str((call.args or {}).get("path", "")))
            if p != PLAN:
                return ToolResult(output=f"Error: the initializer writes only {PLAN} "
                                         f"({p!r} refused). Plan the build; the coder "
                                         "shifts write the code.",
                                  ok=False, error_kind="denied")
        elif call.name not in ("read_file", "list_dir", "grep"):
            return ToolResult(output=f"Error: {call.name} is not an initializer tool.",
                              ok=False, error_kind="denied")
        return await self.inner(call, cwd)


async def run_initializer(ws: Path, task: str, *, model, trace_root: Path, max_turns: int,
                          run_id: str, attempt: int = 1, previous_errors=()) -> dict:
    trace = Trace(root=str(trace_root), model=model.name, task_id="init",
                  run={"id": run_id, "shift": 0, "role": "initializer", "attempt": attempt})
    box = sandbox.Sandbox(ws, backend=config.SANDBOX)
    layer = tools.ToolLayer(ws, sandbox=box)
    runner = PlanOnly(policy.PolicyGate(layer.run, box, trace))
    opening = task
    if previous_errors:
        opening += ("\n\nA first attempt at the plan was not valid:\n- "
                    + "\n- ".join(previous_errors) + "\nFix .hx/features.json.")
    res = await run_session(opening, ws, model, trace, tool_runner=runner,
                            max_turns=max_turns, budget=Budget(tokens=config.CONTEXT_BUDGET),
                            hook_specs=[VALIDATE_HOOK], places={"workflows": HERE},
                            project_memory="", system=INIT_SYSTEM, specs=list(INIT_TOOLS),
                            agent="initializer")
    from .coder import session_cost
    return {"session": trace.session_id, "trace": str(trace.path), "stop": res["stop_reason"],
            "turns": res["turns"], "cost": session_cost(trace.path),
            "errors": validate(ws)}            # after the window, whatever its ending
