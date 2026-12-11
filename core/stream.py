"""M14 -- one fold per wire dialect (spec MOD-2; M14 walkthrough, sections 07-08).

A fold consumes a dialect's chunks IN ORDER -- plain dicts, as the SDK's
model_dump() gives them -- and builds the Turn. Each feed() returns the
deltas that chunk carried, for a screen to preview. A fold does no I/O,
imports no SDK and keeps no clock, so every test runs on fixtures.

The non-streaming path is a stream of ONE chunk through the same fold
(as_chunk / as_events). That is the whole argument for rule S3 ("streamed
equals non-streamed"): per dialect there is one piece of code that builds a
Turn, not two that should agree.

Byte identity of tool arguments is decided by the NON-streaming path of each
dialect (walkthrough section 05, measurement 5):
    OpenAI dialect     raw_args are the model's bytes, never re-encoded
    Anthropic dialect  raw_args = json.dumps(input), the default encoder --
                       ensure_ascii included, or non-ASCII arguments differ

Book: 1.2 (the model interface: streaming).
"""
from __future__ import annotations

import json
from dataclasses import dataclass

from .protocol import ToolCall, Turn, Usage


# ---------- deltas: previews, never part of the record (rule S1) ------------------

@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class CallStart:
    index: int
    id: str
    name: str


@dataclass(frozen=True)
class ArgsDelta:
    index: int
    text: str


Delta = TextDelta | CallStart | ArgsDelta


class StreamError(Exception):
    """An error the provider sent INSIDE a stream, after HTTP 200. It carries a
    status code, so core/model.classify() treats it like any other error: an
    overloaded upstream mid-stream is as retryable as a 503."""

    def __init__(self, status: int | None, message: str):
        super().__init__(message or "stream error")
        self.status_code = status


def _parse(raw: str) -> dict | None:
    try:
        return json.loads(raw or "{}")
    except json.JSONDecodeError:
        return None                         # M0: the loop sends a repair prompt


def _int_code(code) -> int | None:
    try:
        return int(code)
    except (TypeError, ValueError):
        return None


# ---------- the OpenAI chat-completions dialect (OpenAI, OpenRouter) -------------

class OpenAIFold:
    def __init__(self):
        self.text: list[str] = []
        self.calls: dict[int, dict] = {}
        self.finish = self.usage = self.model = self.provider = None

    def feed(self, ch: dict) -> list:
        if ch.get("error"):                                  # OpenRouter, after HTTP 200
            e = ch["error"] if isinstance(ch["error"], dict) else {"message": str(ch["error"])}
            raise StreamError(_int_code(e.get("code")), str(e.get("message", "stream error")))
        self.model = ch.get("model") or self.model
        self.provider = ch.get("provider") or self.provider
        if ch.get("usage"):
            self.usage = ch["usage"]                         # the last chunk, if asked for
        out: list = []
        for choice in ch.get("choices") or ():
            d = choice.get("delta") or {}
            if d.get("content"):
                self.text.append(d["content"])
                out.append(TextDelta(d["content"]))
            for tc in d.get("tool_calls") or ():
                i = self._slot(tc)
                slot, fn = self.calls[i], tc.get("function") or {}
                if tc.get("id") and not slot["id"]:
                    slot["id"] = tc["id"]
                if fn.get("name") and not slot["name"]:      # once, even if repeated
                    slot["name"] = fn["name"]
                    out.append(CallStart(i, slot["id"] or "", slot["name"]))
                if fn.get("arguments"):
                    slot["args"].append(fn["arguments"])
                    out.append(ArgsDelta(i, fn["arguments"]))
            if choice.get("finish_reason"):
                self.finish = choice["finish_reason"]
        return out

    def _slot(self, tc: dict) -> int:
        i = tc.get("index")
        if i is None:                     # defensive (walkthrough section 07): no index
            last = max(self.calls) if self.calls else None
            same = last is not None and (not tc.get("id") or self.calls[last]["id"] in (None, tc["id"]))
            i = last if same else (0 if last is None else last + 1)
        self.calls.setdefault(i, {"id": None, "name": None, "args": []})
        return i

    def turn(self) -> Turn:
        if self.finish == "error":
            raise StreamError(None, "the stream ended with finish_reason=error")
        u = self.usage or {}
        details = u.get("prompt_tokens_details") or {}
        calls = []
        for i in sorted(self.calls):
            s = self.calls[i]
            raw = "".join(s["args"])                         # the model's bytes, never re-encoded
            calls.append(ToolCall(id=s["id"] or "", name=s["name"] or "",
                                  args=_parse(raw), raw_args=raw))
        return Turn(text="".join(self.text), tool_calls=tuple(calls),
                    finish_reason=self.finish or "stop",
                    usage=Usage(input_tokens=u.get("prompt_tokens") or 0,
                                output_tokens=u.get("completion_tokens") or 0,
                                cached_tokens=details.get("cached_tokens") or 0,
                                cost_usd=u.get("cost")),
                    meta={"served_by": self.provider, "resolved_model": self.model})


def as_chunk(resp: dict) -> dict:
    """A non-streaming chat completion as the ONE chunk that would carry it."""
    choice = (resp.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    delta: dict = {"content": msg.get("content") or ""}
    if msg.get("tool_calls"):
        delta["tool_calls"] = [{**tc, "index": i} for i, tc in enumerate(msg["tool_calls"])]
    return {"model": resp.get("model"), "provider": resp.get("provider"),
            "usage": resp.get("usage"), "error": resp.get("error"),
            "choices": [{"index": 0, "delta": delta,
                         "finish_reason": choice.get("finish_reason")}]}


# ---------- the Anthropic Messages dialect ----------------------------------------

ANTHROPIC_ERRORS = {"overloaded_error": 529, "rate_limit_error": 429, "api_error": 500,
                    "invalid_request_error": 400, "authentication_error": 401,
                    "permission_error": 403, "request_too_large": 413}


class AnthropicFold:
    def __init__(self):
        self.blocks: dict[int, dict] = {}
        self.start_usage: dict = {}
        self.output_tokens = 0
        self.stop = self.model = None

    def feed(self, ev: dict) -> list:
        t, out = ev.get("type"), []
        if t == "error":
            e = ev.get("error") or {}
            raise StreamError(ANTHROPIC_ERRORS.get(e.get("type")), str(e.get("message", "")))
        if t == "message_start":
            m = ev.get("message") or {}
            self.model, self.start_usage = m.get("model"), m.get("usage") or {}
        elif t == "content_block_start":
            b = ev.get("content_block") or {}
            self.blocks[ev["index"]] = {"type": b.get("type"), "id": b.get("id"),
                                        "name": b.get("name"), "parts": []}
            if b.get("type") == "tool_use":
                out.append(CallStart(ev["index"], b.get("id") or "", b.get("name") or ""))
        elif t == "content_block_delta":
            blk, d = self.blocks.get(ev["index"]), ev.get("delta") or {}
            if blk is None:
                return out
            if d.get("type") == "text_delta":
                blk["parts"].append(d.get("text", ""))
                out.append(TextDelta(d.get("text", "")))
            elif d.get("type") == "input_json_delta":
                blk["parts"].append(d.get("partial_json", ""))
                if d.get("partial_json"):
                    out.append(ArgsDelta(ev["index"], d["partial_json"]))
            # thinking_delta, signature_delta: the non-streaming path keeps no
            # thinking either (rule S3)
        elif t == "message_delta":
            self.stop = (ev.get("delta") or {}).get("stop_reason") or self.stop
            self.output_tokens = (ev.get("usage") or {}).get("output_tokens", self.output_tokens)
        return out                        # ping, content_block_stop, message_stop: nothing

    def turn(self) -> Turn:
        texts, calls = [], []
        for i in sorted(self.blocks):
            b = self.blocks[i]
            if b["type"] == "text":
                texts.append("".join(b["parts"]))
            elif b["type"] == "tool_use":
                raw = "".join(b["parts"])
                obj = _parse(raw) if raw.strip() else {}
                # The non-streaming adapter wrote raw_args = json.dumps(input):
                # the SAME function with the SAME defaults (ensure_ascii!).
                calls.append(ToolCall(id=b["id"] or "", name=b["name"] or "", args=obj,
                                      raw_args=json.dumps(obj) if obj is not None else raw))
        u = self.start_usage
        read = u.get("cache_read_input_tokens") or 0
        write = u.get("cache_creation_input_tokens") or 0
        return Turn(text="".join(texts), tool_calls=tuple(calls),
                    finish_reason=self.stop or "stop",
                    # Native input_tokens counts only what came after the last
                    # cache hit: normalised to ALL input, as the M4 adapter did.
                    usage=Usage(input_tokens=(u.get("input_tokens") or 0) + read + write,
                                output_tokens=self.output_tokens,
                                cached_tokens=read, cache_write_tokens=write),
                    meta={"served_by": "anthropic", "resolved_model": self.model})


def as_events(resp: dict) -> list[dict]:
    """A non-streaming Message as the events that would carry it: one delta per
    block, the tool input as its own JSON text."""
    evs: list[dict] = [{"type": "message_start",
                        "message": {"model": resp.get("model"), "usage": resp.get("usage") or {}}}]
    for i, b in enumerate(resp.get("content") or ()):
        if b.get("type") == "text":
            evs += [{"type": "content_block_start", "index": i, "content_block": {"type": "text"}},
                    {"type": "content_block_delta", "index": i,
                     "delta": {"type": "text_delta", "text": b.get("text", "")}}]
        elif b.get("type") == "tool_use":
            evs += [{"type": "content_block_start", "index": i, "content_block":
                     {"type": "tool_use", "id": b.get("id"), "name": b.get("name")}},
                    {"type": "content_block_delta", "index": i,
                     "delta": {"type": "input_json_delta",
                               "partial_json": json.dumps(b.get("input") or {})}}]
    return evs + [{"type": "message_delta", "delta": {"stop_reason": resp.get("stop_reason")},
                   "usage": {"output_tokens": (resp.get("usage") or {}).get("output_tokens", 0)}}]


def fold_all(fold, items) -> tuple[Turn, list]:
    """Feed everything; (turn, deltas). For tests and the non-streaming path."""
    deltas: list = []
    for it in items:
        deltas += fold.feed(it)
    return fold.turn(), deltas
