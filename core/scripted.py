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
        if not self.turns:
            raise SystemExit(f"hx: the script {path} has no turns")
        self.name = f"script:{path.name}"
        self.max_tokens = None

    async def complete(self, system, history, tools, *, cache=None) -> Turn:
        i = turn_index(history)
        t = self.turns[min(i, len(self.turns) - 1)]
        if t.get("sleep"):
            await asyncio.sleep(float(t["sleep"]))
        calls = tuple(
            ToolCall(id=c.get("id") or f"call_{i + 1}_{k}", name=c["name"],
                     args=c.get("args", {}), raw_args=json.dumps(c.get("args", {})))
            for k, c in enumerate(t.get("calls", [])))
        u = t.get("usage", {})
        return Turn(text=t.get("text", ""), tool_calls=calls,
                    finish_reason=t.get("finish", "tool_calls" if calls else "stop"),
                    usage=Usage(u.get("input_tokens", 100), u.get("output_tokens", 20),
                                u.get("cached_tokens", 0), u.get("cache_write_tokens", 0),
                                cost_usd=t.get("cost_usd")))
