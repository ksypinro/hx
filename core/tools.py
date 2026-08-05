"""M0 tool layer: exactly one tool.

`run_bash` is both the escape hatch and, at M0, the entire interface. The agent
reads with `cat` and edits with heredocs. That is bad ACI on purpose: M2
measures how bad, then replaces it with read/edit/grep/list.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from .protocol import ToolCall, ToolSpec

TIMEOUT_S = 60
MAX_OUTPUT = 4000

# M0 built this phrase inline inside _truncate. Naming it makes truncation
# detectable by something other than the model reading it, which is what
# tool_call_end.truncated needs. Sniffing output for a marker is as fragile
# as it looks; M2 returns a structured result and this goes away.
TRUNCATION_MARK = "chars truncated"

# Declared in neutral terms; each provider adapter renders this into its own
# dialect. The description is read by the model on every single call, so it is
# prompt text, not a doc comment.
SPECS = [
    ToolSpec(
        name="run_bash",
        description=(
            "Run a bash command inside the task workspace and return its "
            "combined stdout and stderr, prefixed with the exit code. Use it "
            "to inspect files (cat, ls, grep), to edit them (heredoc, sed), "
            "and to run checks. The working directory is the workspace root "
            "and persists across calls."
        ),
        parameters={
            "type": "object",
            "properties": {
                "cmd": {
                    "type": "string",
                    "description": 'The bash command to run, e.g. "cat calc.py".',
                }
            },
            "required": ["cmd"],
        },
    )
]


def _truncate(text: str) -> str:
    """Head + tail, never head alone: a traceback's useful half is at the end."""
    if len(text) <= MAX_OUTPUT:
        return text
    half = MAX_OUTPUT // 2
    dropped = len(text) - MAX_OUTPUT
    return (f"{text[:half]}\n\n... [{dropped} {TRUNCATION_MARK}] ...\n\n"
            f"{text[-half:]}")


async def run(call: ToolCall, cwd: Path) -> str:
    """Execute one tool call.

    Takes the whole ToolCall rather than (name, args): M3's policy gate
    matches on the parsed call, so giving it the call object now means the
    gate slots in without changing this signature a second time.
    """
    if call.name != "run_bash":
        return f"Error: unknown tool {call.name!r}. The only tool is run_bash."
    cmd = (call.args or {}).get("cmd")
    if not cmd:
        return "Error: run_bash needs a non-empty 'cmd' string."

    proc = await asyncio.create_subprocess_shell(
        cmd,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=TIMEOUT_S)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return f"Error: command exceeded {TIMEOUT_S}s and was killed."

    body = out.decode("utf-8", errors="replace").rstrip()
    return _truncate(f"exit={proc.returncode}\n{body or '(no output)'}")
