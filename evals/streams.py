"""M14 -- encoders: a Turn written as a stream, in each dialect (walkthrough section 12).

The inverse of core/stream.py's folds, for the property test and the stream
replay: encode a recorded Turn as a stream, cut text and arguments into
random fragments, interleave the fragments of parallel calls, fold it back.

A warning that belongs at the top of this file: the encoder and the fold were
written by the same hand from the same reading of the documentation. A round
trip through them proves SELF-CONSISTENCY. It cannot catch a misreading both
share -- that is what the captured streams (stream_fixtures/, captured/) are for.
"""
from __future__ import annotations

import json
import random

from core.protocol import Turn


def pieces(s: str, rng: random.Random, maxlen: int = 6) -> list[str]:
    out, i = [], 0
    while i < len(s):
        n = rng.randint(1, maxlen)
        out.append(s[i:i + n])
        i += n
    return out


def openai_chunks(t: Turn, rng: random.Random) -> list[dict]:
    meta = t.meta or {}
    chunks: list[dict] = [{"model": meta.get("resolved_model"), "provider": meta.get("served_by"),
                           "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}}]}]
    for p in pieces(t.text, rng):
        chunks.append({"choices": [{"index": 0, "delta": {"content": p}}]})
    for i, c in enumerate(t.tool_calls):
        chunks.append({"choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": i, "id": c.id, "type": "function",
             "function": {"name": c.name, "arguments": ""}}]}}]})
    queues = {i: pieces(c.raw_args or "", rng) for i, c in enumerate(t.tool_calls)}
    while any(queues.values()):
        i = rng.choice([k for k, v in queues.items() if v])
        chunks.append({"choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": i, "function": {"arguments": queues[i].pop(0)}}]}}]})
    chunks.append({"choices": [{"index": 0, "delta": {}, "finish_reason": t.finish_reason}]})
    u = t.usage
    usage = {"prompt_tokens": u.input_tokens, "completion_tokens": u.output_tokens,
             "prompt_tokens_details": {"cached_tokens": u.cached_tokens}}
    if u.cost_usd is not None:
        usage["cost"] = u.cost_usd
    chunks.append({"choices": [], "usage": usage})
    return chunks


# Each dialect has its own words for why it stopped; a recorded (OpenAI-dialect)
# Turn says them in OpenAI's.
STOP = {"tool_calls": "tool_use", "stop": "end_turn", "length": "max_tokens"}


def anthropic_events(t: Turn, rng: random.Random) -> list[dict]:
    u = t.usage
    evs: list[dict] = [{"type": "message_start", "message": {
        "model": (t.meta or {}).get("resolved_model"),
        "usage": {"input_tokens": u.input_tokens - u.cached_tokens - u.cache_write_tokens,
                  "cache_read_input_tokens": u.cached_tokens,
                  "cache_creation_input_tokens": u.cache_write_tokens, "output_tokens": 1}}}]
    idx = 0
    if t.text:
        evs.append({"type": "content_block_start", "index": idx,
                    "content_block": {"type": "text", "text": ""}})
        for p in pieces(t.text, rng):
            evs.append({"type": "content_block_delta", "index": idx,
                        "delta": {"type": "text_delta", "text": p}})
        evs.append({"type": "content_block_stop", "index": idx})
        idx += 1
    for c in t.tool_calls:
        evs.append({"type": "content_block_start", "index": idx, "content_block":
                    {"type": "tool_use", "id": c.id, "name": c.name, "input": {}}})
        # Models stream compact JSON; the fold must re-encode it the way the
        # non-streaming adapter does.
        compact = json.dumps(json.loads(c.raw_args or "{}"), separators=(",", ":"),
                             ensure_ascii=False)
        for p in pieces(compact, rng):
            evs.append({"type": "content_block_delta", "index": idx,
                        "delta": {"type": "input_json_delta", "partial_json": p}})
            if rng.random() < 0.05:
                evs.append({"type": "ping"})
        evs.append({"type": "content_block_stop", "index": idx})
        idx += 1
    evs.append({"type": "message_delta", "delta": {"stop_reason": STOP.get(t.finish_reason, t.finish_reason)},
                "usage": {"output_tokens": u.output_tokens}})
    evs.append({"type": "message_stop"})
    return evs


def anthropic_expected(t: Turn) -> Turn:
    """What the Anthropic dialect makes of a recorded Turn: arguments are an
    object there, so raw_args is json.dumps(input) -- the non-streaming rule."""
    from dataclasses import replace
    from core.protocol import ToolCall
    calls = tuple(ToolCall(c.id, c.name, json.loads(c.raw_args or "{}"),
                           json.dumps(json.loads(c.raw_args or "{}"))) for c in t.tool_calls)
    # ...and Anthropic's API reports no cost (M12: COST_REPORTING has no anthropic).
    return replace(t, tool_calls=calls, usage=replace(t.usage, cost_usd=None),
                   finish_reason=STOP.get(t.finish_reason, t.finish_reason))
