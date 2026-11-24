"""M0 agentic loop -- the spine every later milestone deepens.

    assemble -> call model -> partition content -> run tools
             -> append tool messages -> repeat

Stop conditions at M0: `end_turn` (the model emitted no tool calls) and
`max_turns`. Curriculum 1.1 lists six more -- cost ceiling, wall clock,
no-progress detection, explicit stop, user interrupt, token ceiling. Each
arrives with the milestone that needs it.
"""
from __future__ import annotations

import datetime
import time
from dataclasses import asdict
from pathlib import Path
from typing import Awaitable, Callable

from . import config, memory, policy, sandbox, tools
from .context import ContextConfig, Env, assemble
from .model import ModelError
from .protocol import (AssistantStep, ModelClient, ToolCall, ToolStep,
                       UserStep, call_json, step_json)
from .tools import ToolResult
from .trace import digest

_AUTO = object()   # "capture it yourself" -- distinct from env=None

# The seam replay needs. Replay passes a stub; M3 will pass a policy-wrapped
# runner that can return error_kind="denied" without this signature changing
# again -- which was the reason for handing the whole ToolCall across it.
ToolRunner = Callable[[ToolCall, Path], Awaitable[ToolResult]]

# NB: no import of .model or .providers here -- only the protocol. The loop
# cannot name a provider, which is the point, and it keeps this module free of
# every SDK. That is what lets the smoke test run with no packages, no .env,
# and no API key.

MAX_TURNS = 25

SYSTEM = """You are a coding agent working inside a task workspace.

Your tools are read_file, edit_file, write_file, grep, list_dir, and bash.
The working directory is the workspace root.

How to work:
- Find code with grep before reading. A bug's cause is often in a different
  file from its symptom.
- Read with read_file, not `bash cat`: it gives line numbers and does not
  flood your context with a whole file.
- Change code with edit_file, not by rewriting the file. You must read a file
  before you may edit it.
- Use bash for running tests and commands -- not for reading, editing, or
  searching.
- After an edit, re-run whatever check proves the change is correct.
- When the task is complete and verified, reply with a short summary and stop
  calling tools.
- Do not create or modify test files. The graders live outside your
  workspace, so there is nothing to find and no need to look for them.

A policy gate checks every tool call before it runs:
- Reads and writes inside the workspace run without asking.
- Network access, writes outside the workspace, and anything irreversible
  (push, publish, install, delete) require approval, and are refused when no
  human is present -- which is the case here.
- Credential files (.env, .ssh, *.pem) are never readable. Do not try.
- bash cannot run eval, sh -c, xargs, find -exec, or `python -c`: write a
  file and run the file instead.
Plan around this. A refusal names the rule and says what to do instead."""


async def run_session(task: str, workspace: Path, model: ModelClient,
                      trace, *, tool_runner: ToolRunner | None = None,
                      max_turns: int = MAX_TURNS, env=_AUTO,
                      project_memory: str | None = None) -> dict:
    # max_turns is a parameter, not just the constant, because it is
    # configuration and the trace records it. Replay re-runs a session under
    # the cap it was recorded with, so raising the default does not
    # spuriously invalidate every fixture you own.
    #
    # A fresh ToolLayer per session unless one is supplied. Its
    # read-before-edit state must not outlive the session: a read from a
    # session that ended an hour ago cannot be allowed to authorise an edit
    # now.
    if tool_runner is None:
        # The default stack, outermost first: policy gate -> tool layer ->
        # sandbox. The gate is a runner wrapping a runner, which is why
        # nothing else in this function changed when M3 landed.
        box = sandbox.Sandbox(workspace, backend=config.SANDBOX)
        layer = tools.ToolLayer(workspace, sandbox=box)
        tool_runner = policy.PolicyGate(layer.run, box, trace)
    # Captured ONCE, here -- the caller's job, never assemble()'s -- and
    # recorded, so replay rebuilds the identical opening message. Replay
    # passes the recorded env explicitly, which is None for pre-M4 traces:
    # they never had an environment block, and must not grow one.
    if env is _AUTO:
        env = Env.capture(config.SANDBOX)
    if project_memory is None:
        project_memory = memory.load(memory.discover(workspace))
    state = {"history": [UserStep(task)]}
    trace.emit("session_start", task=task, workspace=str(workspace),
               model=model.name, max_turns=max_turns,
               env=env.to_json() if env else None,
               memory=project_memory or None,     # text, so replay can rebuild it
               route_provider=config.ROUTE_PROVIDER or None,
               unsafe_prefix_experiment=config.UNSAFE_PREFIX_EXPERIMENT or None)

    stop_reason = "max_turns"
    turn = 0
    tok_in = tok_out = 0
    spec_json = [asdict(t) for t in tools.SPECS]

    for turn in range(1, max_turns + 1):
        system_text = SYSTEM
        if config.UNSAFE_PREFIX_EXPERIMENT:
            # The plan's deliberate experiment: a fresh timestamp ahead of
            # everything, every turn. It is injected HERE, by the caller --
            # assemble() stays pure even while being fed poison.
            system_text = (f"Current time: {datetime.datetime.now().isoformat()}"
                           f"\n\n{SYSTEM}")
        assembled = assemble(state, env,
                             ContextConfig(system=system_text,
                                           memory=project_memory))
        system, history = assembled.system, list(assembled.history)
        trace.emit(
            "context_assembled", turn=turn, n_steps=len(history),
            # The stable head of the context: identical every turn until a
            # prompt or a tool description changes. M4 adds the rendered-wire
            # hash beside it, for cache breakpoints, and keeps this one --
            # hashing the neutral form is what lets a trace recorded against
            # one provider replay against another.
            prefix_sha=digest({"system": system, "tools": spec_json}),
            context_sha=digest([step_json(s) for s in history]),
        )

        # One call, one normalised Turn. Whatever the provider actually sent
        # over the wire was translated by the adapter, not by us.
        t0 = time.perf_counter()
        try:
            reply = await model.complete(system, history, tools.SPECS,
                                         cache=assembled.plan)
        except ModelError as exc:
            # Record every attempt before the error leaves the session, so a
            # failed seed's trace says WHY -- the eval runner only sees the
            # exception.
            for a in exc.attempts:
                trace.emit("model_retry", turn=turn, **a)
            trace.emit("model_error", turn=turn, kind=exc.kind,
                       error=str(exc.cause)[:300])
            raise
        latency_ms = round((time.perf_counter() - t0) * 1000)
        for a in reply.meta.get("retries", []):
            trace.emit("model_retry", turn=turn, **a)

        tok_in += reply.usage.input_tokens
        tok_out += reply.usage.output_tokens
        trace.emit(
            "model_response",
            turn=turn,
            finish_reason=reply.finish_reason,
            input_tokens=reply.usage.input_tokens,
            output_tokens=reply.usage.output_tokens,
            # M4. All additive, so by M2's rule there is no schema bump.
            cached_tokens=reply.usage.cached_tokens,
            cache_write_tokens=reply.usage.cache_write_tokens,
            cost_usd=reply.usage.cost_usd,
            served_by=reply.meta.get("served_by"),
            resolved_model=reply.meta.get("resolved_model"),
            wire_prefix_sha=reply.meta.get("wire_prefix_sha"),
            latency_ms=latency_ms,
            text=reply.text,
            # The calls belong to the response, not only to their execution.
            # A call that is never executed -- M3 denies it -- still happened.
            tool_calls=[call_json(c) for c in reply.tool_calls],
        )

        state["history"].append(AssistantStep(reply))

        if not reply.tool_calls:
            stop_reason = "end_turn"
            break

        for call in reply.tool_calls:
            trace.emit("tool_call_start", turn=turn, id=call.id,
                       tool=call.name, args=call.args, raw_args=call.raw_args)
            t1 = time.perf_counter()
            if call.args is None:
                # The adapter could not parse the arguments. Hand the failure
                # back as tool output so the model can retry, rather than
                # killing the turn.
                result = ToolResult(
                    output=("Error: arguments were not valid JSON. Re-issue "
                            "the call with a valid JSON object. Got: "
                            f"{call.raw_args[:200]}"),
                    ok=False, error_kind="bad_args")
            else:
                result = await tool_runner(call, workspace)
            trace.emit("tool_call_end", turn=turn, id=call.id,
                       output_chars=len(result.output), output=result.output,
                       ok=result.ok, error_kind=result.error_kind,
                       exit_code=result.exit_code,
                       # Records that the MODEL saw a shortened result. The
                       # trace itself is never lossy -- the full text goes to
                       # a blob. Conflating those two is how you lose the
                       # ability to explain what the agent reacted to.
                       truncated=result.truncated, changed=result.changed,
                       output_sha=digest(result.output),
                       ms=round((time.perf_counter() - t1) * 1000))
            state["history"].append(ToolStep(call.id, call.name, result.output))

    trace.emit("session_end", stop_reason=stop_reason, turns=turn,
               input_tokens=tok_in, output_tokens=tok_out)
    return {
        "stop_reason": stop_reason,
        "turns": turn,
        "input_tokens": tok_in,
        "output_tokens": tok_out,
        "session": trace.session_id,
        "trace": str(trace.path),
    }
