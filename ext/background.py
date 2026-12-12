"""M20 (TOOL-2) -- bash's run_in_background and stop_task.

Below the policy gate (M18's order): a background command is judged exactly
as the same command in the foreground would be -- the gate sees one bash call
with one more argument. Only where its output goes, and when it ends, differ.

Live only. In replay the wrapper is absent: StubTools serves the recorded
result of the call that started the task, and the notice comes from
task_notice (core/replay.RecordedNotices).

Book: 1.6 (the execution environment: background tasks).
"""
from __future__ import annotations

from pathlib import Path

from core.extension import Extension
from core.protocol import ToolSpec
from core.tools import ToolResult

STOP_TASK = ToolSpec(
    name="stop_task",
    description=(
        "Stops a background task you started (bash with run_in_background, or a "
        "background agent): the whole process group, or the agent. Use it when you no "
        "longer need a server or watcher, so nothing is left running. You get no notice "
        "for a task you stopped."),
    parameters={"type": "object", "properties": {
        "id": {"type": "string", "description": "The task id, e.g. \"b1\" or \"a1\"."}},
        "required": ["id"]})


class BgTools:
    def __init__(self, inner, *, session):
        self.inner, self.s = inner, session

    async def __call__(self, call, cwd):
        bg = self.s.bg
        if call.name == "stop_task":
            tid = str((call.args or {}).get("id", "")).strip()
            if bg is None or tid not in bg.items:
                known = bg.ids() if bg is not None else ""
                return ToolResult(output=f"Error: no task {tid!r}."
                                         + (f" Tasks: {known}." if known else " No tasks."),
                                  ok=False, error_kind="bad_args")
            t = bg.items[tid]
            if t.status != "running":
                return ToolResult(output=f"Task {tid} had already ended ({t.status}).")
            t.told = True                   # the model asked: no notice needed
            await bg.stop(tid, "stop_task")
            return ToolResult(output=f"Stopped task {tid}. Its output is in {_show(t.path)}.",
                              changed=True)
        if call.name == "bash" and (call.args or {}).get("run_in_background"):
            if bg is None:
                return ToolResult(output="Error: background commands are not available in "
                                         "this session. Run it without run_in_background.",
                                  ok=False, error_kind="bad_args")
            from core.background import NO_TIMEOUT, STARTED, TaskLimit
            layer = self.s.layer
            try:
                t = await bg.start_bash(call.args["cmd"], layer.root / layer.cwd, call.id)
            except TaskLimit as exc:
                return ToolResult(output=f"Error: {exc}. Running: {bg.ids()}.", ok=False,
                                  error_kind="budget")
            except RuntimeError as exc:
                return ToolResult(output=f"Error: {exc}.", ok=False, error_kind="bad_args")
            text = STARTED.format(id=t.id, path=_show(t.path))
            if (call.args or {}).get("timeout"):
                text += NO_TIMEOUT
            return ToolResult(output=text, changed=True, changed_known=False)
        return await self.inner(call, cwd)


def _show(p: Path) -> str:
    from core.background import _show as show
    return show(p)


def extension(*, live: bool = False) -> Extension:
    wrap = (lambda inner, session: BgTools(inner, session=session)) if live else None  # noqa: E731
    return Extension(name="background", specs=(STOP_TASK,), wrap=wrap, config={})
