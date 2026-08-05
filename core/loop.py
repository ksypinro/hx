"""M0 agentic loop -- the spine every later milestone deepens.

    assemble -> call model -> partition content -> run tools
             -> append tool messages -> repeat

Stop conditions at M0: `end_turn` (the model emitted no tool calls) and
`max_turns`. Curriculum 1.1 lists six more -- cost ceiling, wall clock,
no-progress detection, explicit stop, user interrupt, token ceiling. Each
arrives with the milestone that needs it.
"""
from __future__ import annotations

from pathlib import Path

from . import tools
from .protocol import AssistantStep, ModelClient, ToolStep, UserStep
from .trace import Trace

# NB: no import of .model or .providers here -- only the protocol. The loop
# cannot name a provider, which is the point, and it keeps this module free of
# every SDK. That is what lets the smoke test run with no packages, no .env,
# and no API key.

MAX_TURNS = 25

SYSTEM = """You are a coding agent working inside a task workspace.

You have exactly one tool: run_bash. Use it to inspect the workspace, edit
files, and verify your work. The working directory is the workspace root.

Rules:
- Read a file before you change it.
- After an edit, re-run whatever check proves the change is correct.
- When the task is complete and verified, reply with a short summary and stop
  calling tools.
- Never create or modify test files."""


def assemble(state: dict) -> tuple[str, list]:
    """M0: the system prompt is a constant and history is the whole list.

    M4 turns this into a pure function with ordered layers and a cache
    breakpoint. Keeping it as a named function today means that change is
    local to one place tomorrow.
    """
    return SYSTEM, state["history"]


async def run_session(task: str, workspace: Path, model: ModelClient,
                      trace: Trace) -> dict:
    state = {"history": [UserStep(task)]}
    trace.emit("session_start", task=task, workspace=str(workspace),
               model=model.name)

    stop_reason = "max_turns"
    turn = 0
    tok_in = tok_out = 0

    for turn in range(1, MAX_TURNS + 1):
        system, history = assemble(state)
        trace.emit("context_assembled", turn=turn, n_steps=len(history))

        # One call, one normalised Turn. Whatever the provider actually sent
        # over the wire was translated by the adapter, not by us.
        reply = await model.complete(system, history, tools.SPECS)
        tok_in += reply.usage.input_tokens
        tok_out += reply.usage.output_tokens
        trace.emit(
            "model_response",
            turn=turn,
            finish_reason=reply.finish_reason,
            input_tokens=reply.usage.input_tokens,
            output_tokens=reply.usage.output_tokens,
            text=reply.text,
        )

        state["history"].append(AssistantStep(reply))

        if not reply.tool_calls:
            stop_reason = "end_turn"
            break

        for call in reply.tool_calls:
            trace.emit("tool_call_start", turn=turn, id=call.id,
                       tool=call.name, args=call.args, raw_args=call.raw_args)
            if call.args is None:
                # The adapter could not parse the arguments. Hand the failure
                # back as tool output so the model can retry, rather than
                # killing the turn.
                output = ("Error: arguments were not valid JSON. Re-issue the "
                          f"call with a valid JSON object. Got: {call.raw_args[:200]}")
            else:
                output = await tools.run(call.name, call.args, workspace)
            trace.emit("tool_call_end", turn=turn, id=call.id,
                       output_chars=len(output), output=output)
            state["history"].append(ToolStep(call.id, call.name, output))

    trace.emit("session_end", stop_reason=stop_reason, turns=turn,
               input_tokens=tok_in, output_tokens=tok_out)
    return {
        "stop_reason": stop_reason,
        "turns": turn,
        "input_tokens": tok_in,
        "output_tokens": tok_out,
        "trace": str(trace.path),
    }
