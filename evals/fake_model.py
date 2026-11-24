"""A scripted ModelClient: no key, no cost, no SDK, no network.

Worth noticing how short this is. Before the protocol, a test double had to
counterfeit a provider's nested response objects; now it just returns Turns.
When a good abstraction lands, the test double gets *simpler* -- that is the
signal you drew the boundary in the right place.

M1 grows this into full trace replay. The smoke test is its first customer.
"""
from __future__ import annotations

import json

from core.protocol import ToolCall, Turn, Usage, turn_index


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
        # M5: by turn, not by AssistantStep count -- a compaction folds
        # turns away, and counting would rewind the script.
        i = turn_index(history)
        return self.script[min(i, len(self.script) - 1)]   # clamp = repeat last


class SizedFake(FakeModel):
    """M5. A FakeModel whose usage looks like a provider's.

    FakeModel reports 100 input tokens on every turn, which is fine until the
    harness starts making decisions on the number: compaction anchors its
    projection on usage.input_tokens. This double reports the estimated size
    of what it was actually sent, and answers a compaction request with a
    valid four-section summary, so the whole summary path runs for free.
    Still stateless: the turn is read off the history.
    """

    SUMMARY = ("## State\nworking through the files.\n## Facts\nnone.\n"
               "## Failed approaches\nnone.\n## Next step\ncontinue.")

    def __init__(self, script: list[Turn], name: str = "fake/sized",
                 summary: Turn | None = None):
        super().__init__(script, name)
        self.summary = summary or Turn(text=self.SUMMARY, finish_reason="stop",
                                       usage=Usage(0, 40))

    @staticmethod
    def size(system, history, tools) -> int:
        from dataclasses import asdict
        from core.compact import estimate, step_text
        return (estimate(system)
                + estimate(json.dumps([asdict(t) for t in tools]))
                + sum(estimate(step_text(s)) for s in history))

    async def complete(self, system, history, tools, *, cache=None) -> Turn:
        from dataclasses import replace
        from core.compact import SUMMARY_ASK
        from core.protocol import UserStep
        last = history[-1] if history else None
        if isinstance(last, UserStep) and last.text.startswith(SUMMARY_ASK[:20]):
            t = self.summary
        else:
            t = self.script[min(turn_index(history), len(self.script) - 1)]
        return replace(t, usage=Usage(input_tokens=self.size(system, history, tools),
                                      output_tokens=t.usage.output_tokens))
