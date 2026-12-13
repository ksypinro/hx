"""M12 -- a provider whose replies come from a file.

    hx -p "fix it" --provider script --model path/to/script.json

The CLI's own test bed (evals/bed.py) runs real `hx -p` processes against it:
everything but the model is real -- the session, the gate, the sandbox, the
trace. It also suits demos and documentation transcripts. It is never the
default, and its traces name it `script:<file>`, so a scripted session can
never be mistaken for a measured one.

It lives in core/, not evals/: the core may not import the test tree, and
core/model.build() dispatches to it BEFORE the API-key check and before any
SDK import -- the SDKs cost about 0.74 s each to import (M12 walkthrough,
section 05), and a test-bed run must not pay that.

The file:
    {"turns": [
      {"calls": [{"name": "read_file", "args": {"path": "calc.py"}}]},
      {"text": "Fixed.", "usage": {"input_tokens": 1800, "output_tokens": 40},
       "cost_usd": 0.002},
      {"sleep": 30, "text": "parks first, for signal and interrupt tests"}
    ]}

Reply i answers the history's i-th round (turn_index), the last repeating --
M0's FakeModel rule, so one script serves a session that is resumed, and a
compaction summary request simply gets the next reply (an invalid summary,
which M5 answers with its deterministic fallback).

Subagents share the parent's model, and a child's history starts empty, so
by that rule a child would replay the parent's opening. A script that starts
children routes them by their system prompt, the first match winning:

    {"turns": [...parent...],
     "routes": [{"system_contains": "read-only search agent", "turns": [...]}]}

Book: 3.6 (harness evals: a model from a file).
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from .protocol import ToolCall, Turn, Usage, turn_index


class ScriptModel:
    def __init__(self, path: str | Path):
        path = Path(path)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise SystemExit(f"hx: cannot read the script {path}: {exc}")
        self.turns = data["turns"] if isinstance(data, dict) else data
        self.routes = [(r["system_contains"], r["turns"])
                       for r in (data.get("routes", []) if isinstance(data, dict) else [])]
        if not self.turns or any(not turns for _, turns in self.routes):
            raise SystemExit(f"hx: the script {path} has no turns")
        self.name = f"script:{path.name}"
        self.max_tokens = None

    async def complete(self, system, history, tools, *, cache=None, on_delta=None) -> Turn:
        i = turn_index(history)
        turns = next((ts for needle, ts in self.routes if needle in (system or "")), self.turns)
        t = turns[min(i, len(turns) - 1)]
        if t.get("sleep"):
            await asyncio.sleep(float(t["sleep"]))
        calls = tuple(
            ToolCall(id=c.get("id") or f"call_{i + 1}_{k}", name=c["name"],
                     args=c.get("args", {}), raw_args=json.dumps(c.get("args", {})))
            for k, c in enumerate(t.get("calls", [])))
        u = t.get("usage", {})
        turn = Turn(text=t.get("text", ""), tool_calls=calls,
                    finish_reason=t.get("finish", "tool_calls" if calls else "stop"),
                    usage=Usage(u.get("input_tokens", 100), u.get("output_tokens", 20),
                                u.get("cached_tokens", 0), u.get("cache_write_tokens", 0),
                                cost_usd=t.get("cost_usd")))
        if on_delta is not None:
            await self._stream(turn, t.get("stream") or {}, on_delta, i)
        return turn

    _failed: set = set()            # (script, turn) pairs whose injected fault has fired

    async def _stream(self, turn: Turn, how: dict, on_delta, i: int) -> None:
        """M14: preview the Turn with known timing -- the TTFV test needs a
        model whose first token comes at a set time. The script turn's
        `stream`: {"first_ms", "every_ms", "size", "fail_after"}. fail_after N:
        after N characters of text, fail ONCE for this turn the way a dropped
        connection does, so Retrying retries and the screen must reset."""
        from .stream import ArgsDelta, CallStart, TextDelta
        size = max(1, int(how.get("size", 4)))
        every = float(how.get("every_ms", 0)) / 1000
        await asyncio.sleep(float(how.get("first_ms", 0)) / 1000)
        fail_after = how.get("fail_after")
        key = (self.name, i)
        shown = 0
        for k in range(0, len(turn.text), size):
            piece = turn.text[k:k + size]
            on_delta(TextDelta(piece))
            shown += len(piece)
            if fail_after is not None and shown >= fail_after and key not in self._failed:
                self._failed.add(key)
                raise ScriptedDisconnect("connection dropped mid-stream (scripted)")
            if every:
                await asyncio.sleep(every)
        for j, c in enumerate(turn.tool_calls):
            on_delta(CallStart(j, c.id, c.name))
            for k in range(0, len(c.raw_args), size * 4):
                on_delta(ArgsDelta(j, c.raw_args[k:k + size * 4]))
                if every:
                    await asyncio.sleep(every)


class ScriptedDisconnect(Exception):
    """Classified as transient by core/model.classify() (by status 503), with
    a Retry-After of 0 so the test does not wait out a backoff."""
    status_code = 503
    response = type("R", (), {"headers": {"retry-after": "0"}})()
