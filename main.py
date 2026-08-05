"""Run one task in one workspace.

    python main.py --task gym/g1_single/task.txt --workspace /tmp/ws
"""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from core import config
from core.loop import run_session
from core.model import build
from core.trace import Trace


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", required=True, type=Path)
    ap.add_argument("--workspace", required=True, type=Path)
    ap.add_argument("--provider", default=config.PROVIDER,
                    choices=["openrouter", "openai", "anthropic"])
    ap.add_argument("--model", default=config.MODEL,
                    help="model id; defaults to HX_MODEL in .env")
    ap.add_argument("--traces", default="traces")
    args = ap.parse_args()

    task = args.task.read_text(encoding="utf-8").strip()
    model = build(args.provider, args.model)
    trace = Trace(root=args.traces, provider=args.provider, model=model.name,
                  task_id=args.task.parent.name)
    result = await run_session(task, args.workspace, model, trace)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
