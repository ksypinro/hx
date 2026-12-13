"""Run M0's loop on G1 with a real model's decisions, at no cost.

    python3 tutorial/play.py --task gym/g1_single/task.txt --workspace /tmp/g1

This is main.py with one line changed. main.py builds a client for a
provider; this hands the loop M0's own FakeModel, loaded with the answers
Claude Sonnet 4.5 gave when hx solved G1 for real. (M1 committed that
session as its replay fixture; g1_moves.jsonl is a copy of it.) Only the
model's answers are replayed: every command runs, for real, in the workspace.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # the M0 checkout

from core.loop import run_session                                  # noqa: E402
from core.protocol import ToolCall, Turn, Usage                    # noqa: E402
from core.trace import Trace                                       # noqa: E402
from evals.fake_model import FakeModel                             # noqa: E402


def recorded(path: Path) -> tuple[str, list[Turn]]:
    """The model a session was recorded with, and its answers as M0's Turns."""
    model, turns = "?", []
    for line in path.read_text(encoding="utf-8").splitlines():
        e = json.loads(line)
        if e.get("type") == "header":
            model = e.get("model", "?")
        if e.get("type") == "model_response":
            calls = tuple(ToolCall(c["id"], c["name"], c["args"], c["raw_args"])
                          for c in e["tool_calls"])
            turns.append(Turn(text=e["text"], tool_calls=calls, finish_reason=e["finish_reason"],
                              usage=Usage(e["input_tokens"], e["output_tokens"])))
    return model, turns


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", required=True, type=Path)
    ap.add_argument("--workspace", required=True, type=Path)
    ap.add_argument("--moves", type=Path, default=Path(__file__).with_name("g1_moves.jsonl"))
    ap.add_argument("--traces", default="traces")
    args = ap.parse_args()

    task = args.task.read_text(encoding="utf-8").strip()
    trace = Trace(root=args.traces)
    name, turns = recorded(args.moves)
    model = FakeModel(turns, name=f"recorded {name}")      # main.py: build(provider, model)
    result = await run_session(task, args.workspace, model, trace)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
