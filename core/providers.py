"""One adapter per API dialect. Each satisfies protocol.ModelClient.

OpenRouter is a gateway, not a dialect -- it speaks OpenAI chat-completions,
so it reuses the same adapter with a different base_url and key.
"""
from __future__ import annotations

import json

from .protocol import (AssistantStep, CachePlan, Step, ToolCall, ToolSpec,
                       ToolStep, Turn, Usage, UserStep, CompactedStep)
from .trace import digest


REQUEST_TIMEOUT_S = 120


def _part(text: str, breakpoint: bool) -> dict:
    p = {"type": "text", "text": text}
    if breakpoint:
        p["cache_control"] = {"type": "ephemeral"}
    return p


def _parse(raw: str) -> dict | None:
    try:
        return json.loads(raw or "{}")
    except json.JSONDecodeError:
        return None


class OpenAIChatClient:
    """OpenAI chat-completions: OpenAI itself, OpenRouter, most gateways."""

    def __init__(self, *, model: str, api_key: str, base_url: str | None = None,
                 max_tokens: int = 4096, headers: dict | None = None,
                 explicit_cache: bool = False, route_provider: str = ""):
        try:
            from openai import AsyncOpenAI
        except ImportError:  # pragma: no cover
            raise SystemExit("This provider needs the SDK: pip install openai")
        self.name = model
        self.max_tokens = max_tokens
        # Anthropic models never cache without a cache_control marker --
        # measured: three identical calls, 0 cached tokens each. Implicit-
        # cache models (Gemma, DeepSeek) need no markers and get none.
        self.explicit_cache = explicit_cache
        self.openrouter = bool(base_url and "openrouter" in base_url)
        # Implicit caches live on the provider that served the last turn;
        # default routing moved conversations between providers mid-session
        # and missed. Pinning buys hits and costs failover -- record it.
        self.route_provider = route_provider
        # max_retries=0: the harness owns the ONLY retry policy (model.py).
        # The SDK retries twice by default, which silently turns one 120s
        # timeout into six minutes the trace never sees.
        self.client = AsyncOpenAI(api_key=api_key, base_url=base_url,
                                  timeout=REQUEST_TIMEOUT_S, max_retries=0,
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
            if isinstance(step, (UserStep, CompactedStep)):
                # M5: the compacted block is a user message. Two user
                # messages in a row (opening, block) are accepted as sent by
                # this dialect -- measured, probe X2 in the M5 walkthrough.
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

    @classmethod
    def render(cls, system: str, history, cache: CachePlan | None,
               explicit: bool) -> list[dict]:
        """The exact messages sent. Static so tests render without a key."""
        out = cls._messages(system, history)
        if not (explicit and cache):
            return out
        parts = [_part(l.text, l.breakpoint) for l in cache.layers if l.text]
        out[0] = {"role": "system", "content": parts or system}
        if cache.rolling and len(out) > 1:
            # The rolling breakpoint goes on the newest message, whatever its
            # role. Verified through OpenRouter on tool-role messages: the
            # next request read 3,930 of the previous request's 3,936 tokens.
            last = out[-1]
            if isinstance(last.get("content"), str) and last["content"]:
                last["content"] = [_part(last["content"], True)]
        return out

    async def complete(self, system: str, history, tools, *,
                       cache: CachePlan | None = None) -> Turn:
        messages = self.render(system, history, cache, self.explicit_cache)
        tool_json = self._tools(tools)
        extra: dict = {}
        if self.openrouter:
            extra["usage"] = {"include": True}       # billed cost per call
            if self.route_provider:
                extra["provider"] = {"order": [self.route_provider],
                                     "allow_fallbacks": False}
        resp = await self.client.chat.completions.create(
            model=self.name,
            max_tokens=self.max_tokens,
            messages=messages,
            tools=tool_json,
            tool_choice="auto",
            extra_body=extra or None,
        )
        choice = resp.choices[0]
        msg = choice.message
        calls = tuple(
            ToolCall(id=c.id, name=c.function.name,
                     args=_parse(c.function.arguments),
                     raw_args=c.function.arguments or "")
            for c in (msg.tool_calls or [])
        )
        u = resp.usage
        details = getattr(u, "prompt_tokens_details", None)
        return Turn(
            text=msg.content or "",
            tool_calls=calls,
            finish_reason=choice.finish_reason or "stop",
            usage=Usage(
                input_tokens=u.prompt_tokens,         # total, cached included
                output_tokens=u.completion_tokens,
                cached_tokens=(getattr(details, "cached_tokens", 0) or 0)
                if details is not None else 0,
                cost_usd=(u.model_extra or {}).get("cost")),
            meta={
                "served_by": (resp.model_extra or {}).get("provider"),
                # An alias like ~deepseek/deepseek-flash-latest moves when a
                # new release ships. The resolved id is what actually ran.
                "resolved_model": resp.model,
                # The RENDERED prefix, markers included: caching keys on
                # literal bytes, which the neutral prefix_sha cannot see.
                "wire_prefix_sha": digest({"tools": tool_json,
                                           "system": messages[0]}),
            },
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
                                     timeout=REQUEST_TIMEOUT_S, max_retries=0)

    @staticmethod
    def _tools(specs) -> list[dict]:
        return [{"name": s.name, "description": s.description,
                 "input_schema": s.parameters} for s in specs]

    @staticmethod
    def _messages(history) -> list[dict]:
        out: list[dict] = []
        for step in history:
            if isinstance(step, CompactedStep):
                # M5: merged into the preceding user message as a second
                # block, so the opening stays a block of its own -- the place
                # a fourth breakpoint can go. UNVERIFIED LIVE, like the rest
                # of this client.
                block = {"type": "text", "text": step.text}
                if out and out[-1]["role"] == "user":
                    prev = out[-1]["content"]
                    if isinstance(prev, str):
                        prev = [{"type": "text", "text": prev}]
                    out[-1]["content"] = [*prev, block]
                else:
                    out.append({"role": "user", "content": [block]})
            elif isinstance(step, UserStep):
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

    @classmethod
    def render(cls, system: str, history, cache: CachePlan | None):
        """(system, messages) as sent. Native Anthropic always caches
        explicitly, so a plan is rendered whenever one is given."""
        messages = cls._messages(history)
        if not cache:
            return system, messages
        sys_blocks = [_part(l.text, l.breakpoint) for l in cache.layers if l.text]
        if cache.rolling and messages:
            last = messages[-1]
            if isinstance(last["content"], str):
                last["content"] = [_part(last["content"], True)]
            elif last["content"]:
                last["content"][-1] = {**last["content"][-1],
                                       "cache_control": {"type": "ephemeral"}}
        return (sys_blocks or system), messages

    async def complete(self, system: str, history, tools, *,
                       cache: CachePlan | None = None) -> Turn:
        sys_payload, messages = self.render(system, history, cache)
        tool_json = self._tools(tools)
        resp = await self.client.messages.create(
            model=self.name,
            max_tokens=self.max_tokens,
            system=sys_payload,                  # top-level, not a message
            messages=messages,
            tools=tool_json,
        )
        text = "".join(b.text for b in resp.content if b.type == "text")
        calls = tuple(
            # Already an object here -- nothing to parse, so never None.
            ToolCall(id=b.id, name=b.name, args=b.input,
                     raw_args=json.dumps(b.input))
            for b in resp.content if b.type == "tool_use"
        )
        u = resp.usage
        read = getattr(u, "cache_read_input_tokens", 0) or 0
        write = getattr(u, "cache_creation_input_tokens", 0) or 0
        return Turn(
            text=text,
            tool_calls=calls,
            finish_reason=resp.stop_reason or "stop",
            # Native input_tokens counts only what came AFTER the last cache
            # hit. Normalise to the protocol's meaning -- all input -- or
            # cache_hit is meaningless and tokens/solved appears to collapse.
            # UNVERIFIED LIVE: this client has never run against the API.
            usage=Usage(input_tokens=u.input_tokens + read + write,
                        output_tokens=u.output_tokens,
                        cached_tokens=read, cache_write_tokens=write),
            meta={"served_by": "anthropic", "resolved_model": resp.model,
                  "wire_prefix_sha": digest({"tools": tool_json,
                                             "system": sys_payload})},
        )
