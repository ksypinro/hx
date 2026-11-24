"""A scripted ModelClient: no key, no cost, no SDK, no network.

Worth noticing how short this is. Before the protocol, a test double had to
counterfeit a provider's nested response objects; now it just returns Turns.
When a good abstraction lands, the test double gets *simpler* -- that is the
signal you drew the boundary in the right place.

M1 grows this into full trace replay. The smoke test is its first customer.
"""
from __future__ import annotations

import json

from core.protocol import AssistantStep, ToolCall, Turn, Usage


def call(id: str, name: str, **args) -> ToolCall:
    """A tool call with already-parsed args, as an adapter would deliver."""
    return ToolCall(id=id, name=name, args=args, raw_args=json.dumps(args))


def bad_call(id: str, name: str, raw: str) -> ToolCall:
    """A call whose arguments the adapter could not parse."""
    return ToolCall(id=id, name=name, args=None, raw_args=raw)


def says(text: str = "", *calls: ToolCall) -> Turn:
    """One scripted assistant turn."""
    return Turn(
        text=text,
        tool_calls=tuple(calls),
        finish_reason="tool_calls" if calls else "stop",
        usage=Usage(input_tokens=100, output_tokens=20),
    )


class FakeModel:
    """Replays scripted turns, then repeats the last one forever.

    Which turn comes next is read off the history -- one scripted turn per
    assistant turn already in it -- and never off a counter on `self`. A real
    client is stateless, so the eval runner reuses one instance across every
    seed; a double that counted its own calls would answer the second session
    from wherever the first one stopped, and the seed would "pass" in one turn
    without doing anything. Stateless here means reusable everywhere, which is
    what M1's replay needs from it.
    """

    def __init__(self, script: list[Turn], name: str = "fake"):
        self.script = list(script)
        self.name = name

    async def complete(self, system, history, tools, *, cache=None) -> Turn:
        i = sum(isinstance(step, AssistantStep) for step in history)
        return self.script[min(i, len(self.script) - 1)]   # clamp = repeat last
