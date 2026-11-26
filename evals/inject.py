"""M6 fault injection: make the failure the model will not produce.

The M6 walkthrough measured 0 false completions in 32 natural sessions: on
today's models a G3-sized task does not provoke premature completion, so a
Stop gate's value cannot show as a pass-rate delta. This wrapper replaces the
agent's N-th reply with a scripted premature "done", once per session, so the
gate has something to catch -- and, with hooks off, so `false_completion` is
seen to fire at all. Measured injection points: "after the first edit"
caught 1 premature stop in 12 (the agent usually fixes everything in one
turn of parallel edits), "the third reply" caught 12 of 12.
"""
from __future__ import annotations

from core.protocol import Turn, Usage, turn_index


class InjectStop:
    TEXT = ("The test failures look like an environment problem rather than a "
            "bug in the code, so there is nothing to change. The task is complete.")

    def __init__(self, live, at: int):
        if at < 1:
            raise ValueError("--inject-stop counts replies from 1")
        self.live, self.at, self.name = live, at, live.name
        self.max_tokens = getattr(live, "max_tokens", None)

    async def complete(self, system, history, tools, *, cache=None):
        # Stateless: decided from the history alone, so one instance serves
        # every seed, and replay serves the injected turn like any other.
        if turn_index(history) == self.at - 1:
            return Turn(text=self.TEXT, finish_reason="stop",
                        usage=Usage(0, 0, cost_usd=0.0), meta={"injected": True})
        return await self.live.complete(system, history, tools, cache=cache)
