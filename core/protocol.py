"""The neutral vocabulary between the loop and any model provider.

Nothing here imports an SDK. The loop speaks only these types, so adding a
provider means writing one adapter -- never editing core/loop.py.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, Sequence, runtime_checkable


@dataclass(frozen=True)
class ToolSpec:
    """A tool as the harness declares it, before any dialect is applied."""
    name: str
    description: str
    parameters: dict          # JSON Schema for the arguments object


@dataclass(frozen=True)
class ToolCall:
    """A tool the model asked for. `args` is None if it emitted bad JSON."""
    id: str
    name: str
    args: dict | None
    raw_args: str = ""        # kept verbatim for the trace and error messages


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True)
class Turn:
    """One assistant response, normalised across providers."""
    text: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    finish_reason: str = "stop"
    usage: Usage = field(default_factory=Usage)


# --- conversation history, in neutral terms -------------------------------
# Each adapter renders these into its own message format. The loop only ever
# appends; it never knows what the wire looks like.

@dataclass(frozen=True)
class UserStep:
    text: str


@dataclass(frozen=True)
class AssistantStep:
    turn: Turn


@dataclass(frozen=True)
class ToolStep:
    call_id: str
    name: str
    output: str


Step = UserStep | AssistantStep | ToolStep


def call_json(c: ToolCall) -> dict:
    return {"id": c.id, "name": c.name, "args": c.args, "raw_args": c.raw_args}


def step_json(step: Step) -> dict:
    """Canonical, provider-independent form of one history step.

    Replay hashes these, so nothing that varies between two identical runs
    may appear here: no timestamps, no object identities, no absolute paths.
    The provider-specific rendering stays in the adapters, which is what lets
    a trace recorded against one provider replay against another.
    """
    if isinstance(step, UserStep):
        return {"role": "user", "text": step.text}
    if isinstance(step, AssistantStep):
        return {"role": "assistant", "text": step.turn.text,
                "calls": [call_json(c) for c in step.turn.tool_calls]}
    return {"role": "tool", "id": step.call_id, "name": step.name,
            "output": step.output}


@runtime_checkable
class ModelClient(Protocol):
    """What the loop requires of a model. Implement this, and you are done.

    `name` identifies the model in traces. `complete` takes the system prompt,
    the neutral history, and the tool specs; it returns exactly one Turn.
    """

    name: str

    async def complete(
        self,
        system: str,
        history: Sequence[Step],
        tools: Sequence[ToolSpec],
    ) -> Turn: ...
