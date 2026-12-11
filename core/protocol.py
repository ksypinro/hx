"""M0 -- the neutral vocabulary between the loop and any model provider.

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
    """Normalised across dialects. The dialects DISAGREE about input_tokens:
    OpenRouter's prompt_tokens is the total with cached_tokens a subset of
    it; Anthropic's native input_tokens counts only what came after the last
    cache hit. Adapters must normalise to the first meaning, or cache_hit
    over a native run is meaningless and tokens/solved appears to collapse.
    """
    input_tokens: int = 0          # ALL prompt tokens, cached or not
    output_tokens: int = 0
    cached_tokens: int = 0         # read from cache -- a SUBSET of input_tokens
    cache_write_tokens: int = 0    # written this call (Anthropic reports it)
    cost_usd: float | None = None  # as billed, when the provider says


@dataclass(frozen=True)
class Turn:
    """One assistant response, normalised across providers.

    `meta` carries facts about how the response was obtained rather than what
    it says: which provider served it, which model an alias resolved to, the
    rendered-wire prefix hash, and any retries it took. The loop records all
    of it and acts on none of it.
    """
    text: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    finish_reason: str = "stop"
    usage: Usage = field(default_factory=Usage)
    meta: dict = field(default_factory=dict)


@dataclass(frozen=True)
class CacheLayer:
    name: str
    text: str
    breakpoint: bool       # cache everything up to and including this layer


@dataclass(frozen=True)
class CachePlan:
    """Where the cache boundaries sit, in neutral terms.

    The system prompt as ordered layers, plus whether a rolling breakpoint
    goes on the newest message. Adapters for explicit-cache dialects render
    it as cache_control markers; implicit-cache models ignore it. Passing it
    explicitly, rather than smuggling layers inside the system string, keeps
    the decision visible at the one call site that makes it.
    """
    layers: tuple[CacheLayer, ...] = ()
    rolling: bool = True


# --- conversation history, in neutral terms -------------------------------
# Each adapter renders these into its own message format. The loop only ever
# appends; it never knows what the wire looks like.

@dataclass(frozen=True)
class UserStep:
    text: str
    exchange: int | None = None     # M11: set on the message that opens exchange 2, 3 ...


@dataclass(frozen=True)
class AssistantStep:
    turn: Turn


@dataclass(frozen=True)
class ToolStep:
    call_id: str
    name: str
    output: str


@dataclass(frozen=True)
class CompactedStep:
    """M5. The block that replaced a span of history; rendered as a user
    message by every adapter.

    `turns` is how many assistant turns the history represents up to and
    including this block -- the count that counting AssistantSteps can no
    longer give you once history can shrink. RecordedModel and FakeModel
    both pick their next answer by turn, and without this field both would
    rewind after a compaction and serve answers from turns ago.
    """
    text: str
    turns: int


Step = UserStep | AssistantStep | ToolStep | CompactedStep


def turn_index(history) -> int:
    """Assistant turns this history represents, including folded-away ones.

    Replaces sum(isinstance(s, AssistantStep) ...) everywhere it was used.
    Only the newest block counts: an older block inside it was itself folded
    into the newer one, and its `turns` is already included.
    """
    base, after = 0, 0
    for s in reversed(history):
        if isinstance(s, CompactedStep):
            base = s.turns
            break
        after += isinstance(s, AssistantStep)
    return base + after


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
        d = {"role": "user", "text": step.text}
        if step.exchange is not None:
            # M11. Absent from every pre-M11 step, so no fixture's context_sha
            # moves; present from exchange 2 on, so the hash sees where
            # requests begin (M16 counts them, M17 rewinds to them).
            d["exchange"] = step.exchange
        return d
    if isinstance(step, CompactedStep):
        # Its own role in the canonical form, so context_sha covers the block
        # and a compacted history can never hash like an uncompacted one.
        return {"role": "compacted", "turns": step.turns, "text": step.text}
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

    M14: a client MAY also accept `on_delta`, a callback that receives
    core.stream deltas (previews) while the reply is generated. The session
    passes it only to clients whose complete() declares it, so a client that
    never streams -- a recording, a fake -- is still correct (rule S2). The
    returned Turn is the same either way (rule S3).
    """

    name: str

    async def complete(
        self,
        system: str,
        history: Sequence[Step],
        tools: Sequence[ToolSpec],
        *,
        cache: CachePlan | None = None,
    ) -> Turn: ...
