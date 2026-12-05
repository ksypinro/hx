"""M16 -- rebuild recorded requests exactly as they were sent (walkthrough section 05).

Replay drives a fresh Session through a recording with recorded doubles; the
recorded model is wrapped so it keeps every request the session assembled --
the view (system layers, history) and the tools -- beside the provider's own
input_tokens for that request. Shared by evals/test_context.py (the committed
fixtures, free suite) and evals/fit_context.py (the local corpus, by hand).
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import replay as R                                    # noqa: E402
from core.context import Assembled                              # noqa: E402
from core.trace import read                                     # noqa: E402

CALIBRATED = ("~deepseek/deepseek-flash-latest",)             # the model the factors were fitted on


def rebuilt_requests(path) -> list[tuple]:
    """[(view, tools, reported_input_tokens)] for each request of a recording."""
    rec = read(path, torn_tail_ok=True)
    captured = []
    orig = R.RecordedModel.complete

    async def capturing(self, system, history, tools, *, cache=None, on_delta=None):
        t = await orig(self, system, history, tools, cache=cache, on_delta=on_delta)
        layers = cache.layers if cache is not None else ()
        captured.append((Assembled(layers=tuple(layers), history=tuple(history)), list(tools),
                         t.usage.input_tokens))
        return t
    R.RecordedModel.complete = capturing
    try:
        asyncio.run(R.rebuild(rec))
    finally:
        R.RecordedModel.complete = orig
    return [c for c in captured if c[2]]


def calibrated_model(path) -> bool:
    with open(path) as fh:
        import json
        return json.loads(fh.readline()).get("model") in CALIBRATED
