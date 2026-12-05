"""M14 -- capture live streams as fixtures (walkthrough section 12, level 3). LIVE: COSTS MONEY.

    HX_ROUTE_PROVIDER=Wafer python evals/capture_stream.py      # about $0.002 a capture

Never in the free suite (the hx-live-tests rule). Run once, by hand, by a
decision to spend; the fixtures it writes are committed, and every later check
(evals/test_stream.py::test_captured_streams_agree_with_the_sdk) runs on the
committed bytes. For each prompt it records every raw chunk dict as the SDK
delivered it AND the SDK's own accumulated message -- code hx did not write --
so the test can make hx's fold and the SDK's accumulator disagree, if either
misread the wire format.

OpenRouter only (OpenAI dialect): hx has no direct OpenAI or Anthropic key.
Until those captures exist, the README says those dialects are verified
against the documentation and the SDKs' accumulators only, never a real stream.
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

OUT = ROOT / "evals" / "stream_fixtures" / "captured"
TOOLS = [{"type": "function", "function": {"name": "read_file", "description": "Read a file.",
          "parameters": {"type": "object", "properties": {"path": {"type": "string"}},
                         "required": ["path"]}}},
         {"type": "function", "function": {"name": "bash", "description": "Run a command.",
          "parameters": {"type": "object", "properties": {"cmd": {"type": "string"}},
                         "required": ["cmd"]}}}]
PROMPTS = {
    "text": "In two sentences, why do coding agents stream their replies?",
    "parallel": "Call read_file on calc.py and, in the same reply, call bash with "
                "the command `python3 -m pytest -q`. Do both at once.",
    "unicode": "Call bash with exactly this command: echo «hello — world»",
}


async def capture(name: str, prompt: str) -> dict:
    from openai import AsyncOpenAI
    from openai.lib.streaming.chat import ChatCompletionStreamState
    from core import config
    client = AsyncOpenAI(api_key=config.require_key("openrouter"),
                         base_url=config.OPENROUTER_BASE_URL, max_retries=0)
    extra = {"usage": {"include": True}}
    if config.ROUTE_PROVIDER:
        extra["provider"] = {"order": [config.ROUTE_PROVIDER], "allow_fallbacks": False}
    stream = await client.chat.completions.create(
        model=config.MODEL, max_tokens=512, messages=[{"role": "user", "content": prompt}],
        tools=TOOLS, tool_choice="auto", extra_body=extra, stream=True,
        stream_options={"include_usage": True})
    raw, state = [], ChatCompletionStreamState()
    async with stream:
        async for chunk in stream:
            raw.append(chunk.model_dump())
            state.handle_chunk(chunk)
    return {"dialect": "openai", "source": f"LIVE capture, OpenRouter, {config.MODEL}",
            "prompt": prompt, "raw": raw,
            "sdk_final": state.get_final_completion().model_dump()}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for name, prompt in PROMPTS.items():
        fx = asyncio.run(capture(name, prompt))
        (OUT / f"openrouter_{name}.json").write_text(json.dumps(fx, indent=1, ensure_ascii=False) + "\n")
        print(f"captured {name}: {len(fx['raw'])} chunks")


if __name__ == "__main__":
    main()
