"""One adapter per API dialect. Each satisfies protocol.ModelClient.

OpenRouter is a gateway, not a dialect -- it speaks OpenAI chat-completions,
so it reuses the same adapter with a different base_url and key.
"""
from __future__ import annotations

import json

from .protocol import (AssistantStep, Step, ToolCall, ToolSpec, ToolStep,
                       Turn, Usage, UserStep)


REQUEST_TIMEOUT_S = 120


def _parse(raw: str) -> dict | None:
    try:
        return json.loads(raw or "{}")
    except json.JSONDecodeError:
        return None


class OpenAIChatClient:
    """OpenAI chat-completions: OpenAI itself, OpenRouter, most gateways."""

    def __init__(self, *, model: str, api_key: str, base_url: str | None = None,
                 max_tokens: int = 4096, headers: dict | None = None):
        try:
            from openai import AsyncOpenAI
        except ImportError:  # pragma: no cover
            raise SystemExit("This provider needs the SDK: pip install openai")
        self.name = model
        self.max_tokens = max_tokens
        # An explicit timeout, because the SDK default is 600s and a socket
        # that died while the laptop slept should not hold a Gym run hostage
        # for ten minutes before failing. This is a ceiling, not a retry
        # policy -- the error taxonomy and backoff arrive at M4.
        self.client = AsyncOpenAI(api_key=api_key, base_url=base_url,
                                  timeout=REQUEST_TIMEOUT_S,
                                  default_headers=headers or {})

    @staticmethod
    def _tools(specs) -> list[dict]:
        return [{"type": "function",
                 "function": {"name": s.name,
                              "description": s.description,
                              "parameters": s.parameters}} for s in specs]

    @staticmethod
    def _messages(system: str, history) -> list[dict]:
        out: list[dict] = [{"role": "system", "content": system}]
        for step in history:
            if isinstance(step, UserStep):
                out.append({"role": "user", "content": step.text})
            elif isinstance(step, AssistantStep):
                msg = {"role": "assistant", "content": step.turn.text}
                if step.turn.tool_calls:
                    msg["tool_calls"] = [
                        {"id": c.id, "type": "function",
                         "function": {"name": c.name,
                                      "arguments": c.raw_args or json.dumps(c.args or {})}}
                        for c in step.turn.tool_calls
                    ]
                out.append(msg)
            elif isinstance(step, ToolStep):
                # This dialect wants one message per result.
                out.append({"role": "tool", "tool_call_id": step.call_id,
                            "content": step.output})
        return out

    async def complete(self, system: str, history, tools) -> Turn:
        resp = await self.client.chat.completions.create(
            model=self.name,
            max_tokens=self.max_tokens,
            messages=self._messages(system, history),
            tools=self._tools(tools),
            tool_choice="auto",
        )
        choice = resp.choices[0]
        msg = choice.message
        calls = tuple(
            ToolCall(id=c.id, name=c.function.name,
                     args=_parse(c.function.arguments),
                     raw_args=c.function.arguments or "")
            for c in (msg.tool_calls or [])
        )
        return Turn(
            text=msg.content or "",
            tool_calls=calls,
            finish_reason=choice.finish_reason or "stop",
            usage=Usage(resp.usage.prompt_tokens, resp.usage.completion_tokens),
        )


class AnthropicMessagesClient:
    """Anthropic's native Messages API."""

    def __init__(self, *, model: str, api_key: str, max_tokens: int = 4096):
        try:
            from anthropic import AsyncAnthropic
        except ImportError:  # pragma: no cover
            raise SystemExit("This provider needs the SDK: pip install anthropic")
        self.name = model
        self.max_tokens = max_tokens
        self.client = AsyncAnthropic(api_key=api_key,
                                     timeout=REQUEST_TIMEOUT_S)

    @staticmethod
    def _tools(specs) -> list[dict]:
        return [{"name": s.name, "description": s.description,
                 "input_schema": s.parameters} for s in specs]

    @staticmethod
    def _messages(history) -> list[dict]:
        out: list[dict] = []
        for step in history:
            if isinstance(step, UserStep):
                out.append({"role": "user", "content": step.text})
            elif isinstance(step, AssistantStep):
                blocks: list[dict] = []
                if step.turn.text:
                    blocks.append({"type": "text", "text": step.turn.text})
                for c in step.turn.tool_calls:
                    blocks.append({"type": "tool_use", "id": c.id,
                                   "name": c.name, "input": c.args or {}})
                out.append({"role": "assistant", "content": blocks})
            elif isinstance(step, ToolStep):
                # This dialect wants results as blocks inside ONE user message,
                # so consecutive results merge. The loop never has to know.
                block = {"type": "tool_result", "tool_use_id": step.call_id,
                         "content": step.output}
                if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):
                    out[-1]["content"].append(block)
                else:
                    out.append({"role": "user", "content": [block]})
        return out

    async def complete(self, system: str, history, tools) -> Turn:
        resp = await self.client.messages.create(
            model=self.name,
            max_tokens=self.max_tokens,
            system=system,                       # top-level, not a message
            messages=self._messages(history),
            tools=self._tools(tools),
        )
        text = "".join(b.text for b in resp.content if b.type == "text")
        calls = tuple(
            # Already an object here -- nothing to parse, so never None.
            ToolCall(id=b.id, name=b.name, args=b.input,
                     raw_args=json.dumps(b.input))
            for b in resp.content if b.type == "tool_use"
        )
        return Turn(
            text=text,
            tool_calls=calls,
            finish_reason=resp.stop_reason or "stop",
            usage=Usage(resp.usage.input_tokens, resp.usage.output_tokens),
        )
