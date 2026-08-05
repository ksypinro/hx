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
