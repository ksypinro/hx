"""M0 -- one adapter per API dialect. Each satisfies protocol.ModelClient.

OpenRouter is a gateway, not a dialect -- it speaks OpenAI chat-completions,
so it reuses the same adapter with a different base_url and key.
"""
from __future__ import annotations

import json
from dataclasses import replace

from .protocol import (AssistantStep, CachePlan, Step, ToolCall, ToolSpec,
                       ToolStep, Turn, Usage, UserStep, CompactedStep)
from .stream import AnthropicFold, OpenAIFold, as_chunk, as_events
from .trace import digest


REQUEST_TIMEOUT_S = 120


def _part(text: str, breakpoint: bool) -> dict:
    p = {"type": "text", "text": text}
    if breakpoint:
        p["cache_control"] = {"type": "ephemeral"}
    return p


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

    def _extra(self) -> dict:
        extra: dict = {}
        if self.openrouter:
            extra["usage"] = {"include": True}       # billed cost per call
            if self.route_provider:
                extra["provider"] = {"order": [self.route_provider],
                                     "allow_fallbacks": False}
        return extra

    async def complete(self, system: str, history, tools, *,
                       cache: CachePlan | None = None, on_delta=None) -> Turn:
        """M14: both branches end in the same fold (core/stream.py). Without
        on_delta the whole response is fed as ONE chunk; with it, the stream
        is folded chunk by chunk and each delta is handed to on_delta."""
        messages = self.render(system, history, cache, self.explicit_cache)
        tool_json = self._tools(tools)
        kw = dict(model=self.name, max_tokens=self.max_tokens, messages=messages,
                  tools=tool_json, tool_choice="auto", extra_body=self._extra() or None)
        fold = OpenAIFold()
        if on_delta is None:
            resp = await self.client.chat.completions.create(**kw)
            fold.feed(as_chunk(resp.model_dump()))
        else:
            stream = await self.client.chat.completions.create(
                **kw, stream=True,
                # Without this the usage chunk never comes, and every streamed
                # Turn reports zero tokens: M4, M5 and M12 degrade quietly.
                stream_options={"include_usage": True})
            async with stream:    # an interrupt closes the connection: billing stops too
                async for chunk in stream:
                    for d in fold.feed(chunk.model_dump()):
                        on_delta(d)
        turn = fold.turn()
        return replace(turn, meta={
            **turn.meta,
            # The RENDERED prefix, markers included: caching keys on literal
            # bytes, which the neutral prefix_sha cannot see.
            "wire_prefix_sha": digest({"tools": tool_json, "system": messages[0]})})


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
                if (out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list)
                        and out[-1]["content"]
                        and out[-1]["content"][-1].get("type") == "tool_result"):
                    # M15: a message right after tool results (a steer, M7's
                    # wrap_up) is a trailing text block of THAT message -- where
                    # this dialect wants text after results -- so the request
                    # only grows and never relies on a server-side merge.
                    out[-1]["content"].append({"type": "text", "text": step.text})
                else:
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
                       cache: CachePlan | None = None, on_delta=None) -> Turn:
        """M14: as OpenAIChatClient -- one fold, two feeds. UNVERIFIED LIVE,
        like the rest of this client: no key has run it (the walkthrough's
        section 12 says which dialect paths are checked against what)."""
        sys_payload, messages = self.render(system, history, cache)
        tool_json = self._tools(tools)
        kw = dict(model=self.name, max_tokens=self.max_tokens, system=sys_payload,
                  messages=messages, tools=tool_json)
        fold = AnthropicFold()
        if on_delta is None:
            resp = await self.client.messages.create(**kw)
            for ev in as_events(resp.model_dump()):
                fold.feed(ev)
        else:
            stream = await self.client.messages.create(**kw, stream=True)
            async with stream:
                async for ev in stream:
                    for d in fold.feed(ev.model_dump()):
                        on_delta(d)
        turn = fold.turn()
        return replace(turn, meta={**turn.meta, "wire_prefix_sha":
                                   digest({"tools": tool_json, "system": sys_payload})})
