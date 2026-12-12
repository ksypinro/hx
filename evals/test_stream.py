"""M14 -- the folds (spec MOD-2; walkthrough sections 07, 08, 12).

    fixtures      every stream fixture folds to its expected Turn, or raises
                  the StreamError it should, with the right retry class
    one fold      the non-streaming feed (as_chunk / as_events) and the
                  streaming feed give the same Turn for the same message
    property      every model response in the committed fixtures, re-chunked
                  under three seeds in both dialects, folds back identically
    deltas        the previews add up to the record
    captured      live captures (if any) agree with the SDK's own accumulator

No network, no key, about a second.
"""
from __future__ import annotations

import glob
import json
import random
import sys
import time
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import stream as S                                   # noqa: E402
from core.model import classify                                # noqa: E402
from core.protocol import ToolCall, Turn                       # noqa: E402
from core.replay import RecordedModel                          # noqa: E402
from core.trace import read                                    # noqa: E402
from evals import streams as E                                 # noqa: E402

FIX = ROOT / "evals" / "stream_fixtures"


def fold_of(dialect: str):
    return S.OpenAIFold() if dialect == "openai" else S.AnthropicFold()


def as_dict(t: Turn) -> dict:
    return {"text": t.text, "finish_reason": t.finish_reason,
            "calls": [{"id": c.id, "name": c.name, "raw_args": c.raw_args, "args": c.args}
                      for c in t.tool_calls],
            "usage": {"input_tokens": t.usage.input_tokens, "output_tokens": t.usage.output_tokens,
                      "cached_tokens": t.usage.cached_tokens,
                      "cache_write_tokens": t.usage.cache_write_tokens,
                      "cost_usd": t.usage.cost_usd},
            "meta": {k: (t.meta or {}).get(k) for k in ("served_by", "resolved_model")}}


def recorded_turns() -> list[Turn]:
    """Every model response in the committed recordings, as the Turn it was."""
    out = []
    for f in sorted(glob.glob(str(ROOT / "evals" / "fixtures" / "*.jsonl"))):
        rec = read(f, torn_tail_ok=True)
        for e in rec.of("model_response"):
            t = RecordedModel._turn(rec, e)
            out.append(replace(t, meta={"served_by": e.get("served_by"),
                                        "resolved_model": e.get("resolved_model")}))
    return out


def test_fixtures_fold_to_expected():
    n = 0
    for f in sorted(FIX.rglob("*.json")):
        fx = json.loads(f.read_text())
        if "chunks" not in fx:
            continue
        n += 1
        fold = fold_of(fx["dialect"])
        if "raises" in fx:
            try:
                S.fold_all(fold, fx["chunks"])
            except S.StreamError as exc:
                assert exc.status_code == fx["raises"]["status"], (f.name, exc.status_code)
                assert classify(exc) == fx["raises"]["kind"], (f.name, classify(exc))
            else:
                raise AssertionError(f"{f}: folded without the error it carries")
            continue
        turn, deltas = S.fold_all(fold, fx["chunks"])
        got, want = as_dict(turn), fx["expect"]
        for c in want["calls"]:
            if "args" not in c:
                c["args"] = json.loads(c["raw_args"])
        for k in ("text", "finish_reason", "calls", "usage", "meta"):
            assert got[k] == want[k], f"{f.relative_to(FIX)}: {k}\n got  {got[k]}\n want {want[k]}"
        if "call_starts" in want:
            assert sum(isinstance(d, S.CallStart) for d in deltas) == want["call_starts"], f
    assert n >= 14, n


def test_the_non_streaming_feed_is_a_stream_of_one():
    """S3 at its root: a message delivered whole and the same message streamed
    give the same Turn, through the same fold."""
    for t in recorded_turns()[:200]:
        resp = {"model": t.meta.get("resolved_model"), "provider": t.meta.get("served_by"),
                "choices": [{"index": 0, "finish_reason": t.finish_reason, "message": {
                    "role": "assistant", "content": t.text or None,
                    "tool_calls": [{"id": c.id, "type": "function",
                                    "function": {"name": c.name, "arguments": c.raw_args}}
                                   for c in t.tool_calls] or None}}],
                "usage": {"prompt_tokens": t.usage.input_tokens,
                          "completion_tokens": t.usage.output_tokens,
                          "prompt_tokens_details": {"cached_tokens": t.usage.cached_tokens},
                          **({"cost": t.usage.cost_usd} if t.usage.cost_usd is not None else {})}}
        whole, _ = S.fold_all(S.OpenAIFold(), [S.as_chunk(resp)])
        streamed, _ = S.fold_all(S.OpenAIFold(), E.openai_chunks(t, random.Random(1)))
        assert as_dict(whole) == as_dict(streamed)
        msg = {"model": "m", "stop_reason": E.STOP.get(t.finish_reason, t.finish_reason),
               "usage": {"input_tokens": t.usage.input_tokens - t.usage.cached_tokens
                         - t.usage.cache_write_tokens, "output_tokens": t.usage.output_tokens,
                         "cache_read_input_tokens": t.usage.cached_tokens,
                         "cache_creation_input_tokens": t.usage.cache_write_tokens},
               "content": ([{"type": "text", "text": t.text}] if t.text else [])
               + [{"type": "tool_use", "id": c.id, "name": c.name,
                   "input": json.loads(c.raw_args or "{}")} for c in t.tool_calls]}
        whole, _ = S.fold_all(S.AnthropicFold(), S.as_events(msg))
        streamed, _ = S.fold_all(S.AnthropicFold(), E.anthropic_events(
            replace(t, meta={"resolved_model": "m"}), random.Random(1)))
        assert as_dict(whole) == as_dict(streamed)


def test_every_recorded_response_round_trips():
    turns = recorded_turns()
    assert len(turns) > 100, len(turns)
    for seed in (1, 2, 3):
        rng = random.Random(seed)
        for t in turns:
            got, deltas = S.fold_all(S.OpenAIFold(), E.openai_chunks(t, rng))
            assert as_dict(got) == as_dict(t), (seed, t.tool_calls[:1])
            text = "".join(d.text for d in deltas if isinstance(d, S.TextDelta))
            assert text == t.text
            for i, c in enumerate(t.tool_calls):
                assert "".join(d.text for d in deltas
                               if isinstance(d, S.ArgsDelta) and d.index == i) == c.raw_args
            want = E.anthropic_expected(t)
            got, _ = S.fold_all(S.AnthropicFold(), E.anthropic_events(t, rng))
            a, b = as_dict(got), as_dict(want)
            a.pop("meta"), b.pop("meta")
            assert a == b, (seed, a["calls"][:1], b["calls"][:1])
    print(f"    {len(turns)} recorded responses x 3 seeds x 2 dialects identical")


def test_sdk_errors_from_a_stream_classify():
    class APIError(Exception):                 # what the openai SDK raises on an error chunk
        def __init__(self, body):
            super().__init__(body.get("message"))
            self.body = body
    assert classify(APIError({"code": 502, "message": "Provider returned error"})) == "overloaded"
    assert classify(APIError({"code": 429, "message": "slow down"})) == "rate_limit"
    assert classify(S.StreamError(None, "x")) == "bad_request"


def test_captured_streams_agree_with_the_sdk():
    """Level 3 (walkthrough section 12): a live stream folded by hx, and the
    SDK's own accumulated message fed whole, must give the same Turn."""
    caps = sorted((FIX / "captured").glob("*.json")) if (FIX / "captured").exists() else []
    for f in caps:
        fx = json.loads(f.read_text())
        fold = fold_of(fx["dialect"])
        streamed, _ = S.fold_all(fold, fx["raw"])
        whole_items = ([S.as_chunk(fx["sdk_final"])] if fx["dialect"] == "openai"
                       else S.as_events(fx["sdk_final"]))
        whole, _ = S.fold_all(fold_of(fx["dialect"]), whole_items)
        assert as_dict(streamed) == as_dict(whole), f.name
        assert streamed.usage.input_tokens > 0, f"{f.name}: no usage -- include_usage?"
    print(f"    {len(caps)} captured stream(s)" + ("" if caps else
          " -- none yet: the dialects are verified against the documentation only"))


def sdk_final(dialect: str, chunks: list[dict]) -> dict:
    """The SDK's OWN accumulator over the same chunks -- code hx did not write,
    from the providers' side of the documentation (walkthrough section 12,
    level 3). Offline: the accumulators take parsed events, no network."""
    if dialect == "openai":
        from openai.lib.streaming.chat import ChatCompletionStreamState
        from openai.types.chat import ChatCompletionChunk
        st = ChatCompletionStreamState()
        for c in chunks:
            c = {"id": "x", "object": "chat.completion.chunk", "created": 1,
                 **json.loads(json.dumps(c))}
            c["model"] = c.get("model") or "m"
            if c.get("usage"):                 # the real API always sends the total
                u = c["usage"]
                u.setdefault("total_tokens", (u.get("prompt_tokens") or 0)
                             + (u.get("completion_tokens") or 0))
            st.handle_chunk(ChatCompletionChunk.model_validate(c))
        return st.get_final_completion().model_dump()
    from anthropic.types import RawMessageStreamEvent
    from pydantic import TypeAdapter
    accumulate_event, extra = sdk_accumulator()
    ta, snap = TypeAdapter(RawMessageStreamEvent), None
    for ev in chunks:
        ev = json.loads(json.dumps(ev))
        if ev["type"] == "ping":
            continue
        if ev["type"] == "message_start":
            m = ev["message"]
            for k, v in (("id", "msg"), ("type", "message"), ("role", "assistant"),
                         ("content", []), ("stop_reason", None), ("stop_sequence", None)):
                m.setdefault(k, v)
            m["model"] = m.get("model") or "m"
        if ev["type"] == "content_block_start" and ev["content_block"]["type"] == "text":
            ev["content_block"].setdefault("text", "")
        if ev["type"] == "message_delta":
            ev["delta"].setdefault("stop_sequence", None)
        snap = accumulate_event(event=ta.validate_python(ev), current_snapshot=snap, **extra)
    return snap.model_dump()


def sdk_accumulator():
    """(accumulate_event, the extra arguments this SDK version needs). It is a
    private helper (anthropic.lib.streaming._messages), and the dependency is
    open-ended: an outside review's newer SDK made `output_format` required, and
    the test failed on hx's side, not the SDK's. Arguments added since are
    passed as "not given" when the SDK says how; any other new requirement
    is a SkipSdk, named, rather than a failure of hx's fold."""
    import inspect
    try:
        from anthropic.lib.streaming._messages import accumulate_event
    except ImportError as exc:
        raise SkipSdk(f"anthropic {_sdk_version()} has no accumulate_event: {exc}")
    import anthropic
    extra = {}
    for name, prm in inspect.signature(accumulate_event).parameters.items():
        if name in ("event", "current_snapshot") or prm.default is not inspect.Parameter.empty:
            continue
        if prm.kind in (prm.VAR_KEYWORD, prm.VAR_POSITIONAL):
            continue
        if name == "output_format" and hasattr(anthropic, "NOT_GIVEN"):
            extra[name] = anthropic.NOT_GIVEN
        else:
            raise SkipSdk(f"anthropic {_sdk_version()}: accumulate_event now needs {name!r}")
    return accumulate_event, extra


class SkipSdk(Exception):
    pass


def _sdk_version() -> str:
    import anthropic
    return getattr(anthropic, "__version__", "?")


def test_the_sdk_helper_adapts_to_a_required_argument():
    """The review's failure, simulated: an accumulate_event whose output_format
    has no default still runs, given NOT_GIVEN; a requirement nobody knows is
    a named skip, never a wrong verdict on hx."""
    import anthropic.lib.streaming._messages as m
    real = m.accumulate_event

    def strict(*, event, current_snapshot, output_format):
        return real(event=event, current_snapshot=current_snapshot)

    def stranger(*, event, current_snapshot, brand_new):
        raise AssertionError("never called")

    try:
        m.accumulate_event = strict
        fn, extra = sdk_accumulator()
        assert fn is strict and set(extra) == {"output_format"}, extra
        m.accumulate_event = stranger
        try:
            sdk_accumulator()
            raise AssertionError("an unknown requirement was not reported")
        except SkipSdk as exc:
            assert "brand_new" in str(exc)
    finally:
        m.accumulate_event = real


def test_the_sdks_own_accumulators_agree():
    """Level 3, offline: hx's fold over a stream, and the SDK's accumulator over
    the SAME stream fed whole through the non-streaming feed, give the same
    Turn -- on every hand-built fixture and every re-chunked recorded reply.
    The quirks are left out: they are defensive cases beyond the documented
    format, where the SDK is not a reference."""
    cases = []
    for f in sorted(FIX.glob("*/*.json")):
        fx = json.loads(f.read_text())
        if f.parent.name in ("openai", "anthropic") and "expect" in fx:
            cases.append((f.relative_to(FIX).as_posix(), fx["dialect"], fx["chunks"]))
    rng = random.Random(7)
    for t in recorded_turns():
        cases.append(("recorded", "openai", E.openai_chunks(t, rng)))
        cases.append(("recorded", "anthropic", E.anthropic_events(t, rng)))
    differs, skipped, n_skipped = [], set(), 0
    for name, dialect, chunks in cases:
        ours, _ = S.fold_all(fold_of(dialect), chunks)
        try:
            final = sdk_final(dialect, chunks)
        except SkipSdk as exc:                       # the SDK moved, not hx
            skipped.add(str(exc))
            n_skipped += 1
            continue
        except Exception as exc:                     # noqa: BLE001
            differs.append((name, f"the SDK refused it: {type(exc).__name__}"))
            continue
        items = [S.as_chunk(final)] if dialect == "openai" else S.as_events(final)
        theirs, _ = S.fold_all(fold_of(dialect), items)
        a, b = as_dict(ours), as_dict(theirs)
        if dialect == "anthropic" or a["meta"]["resolved_model"] is None:
            a.pop("meta"), b.pop("meta")          # the SDK needs a model name; "m" stood in
        if a != b:
            differs.append((name, {k: (a[k], b[k]) for k in a if a[k] != b[k]}))
    cut = [d for d in differs if "cut_tool" in d[0]]
    other = [d for d in differs if "cut_tool" not in d[0]]
    assert not other, other[:3]
    for why in sorted(skipped):
        print(f"    skipped the Anthropic SDK's half: {why}")
    print(f"    {len(cases) - len(differs) - n_skipped} of {len(cases) - n_skipped} streams agree "
          "with the SDK's accumulator;"
          f" cut-off tool calls: {[c[1] if isinstance(c[1], str) else 'differ' for c in cut]}")
    test_the_sdks_own_accumulators_agree.cut = cut


class FakeStream:
    """What the SDKs' create(stream=True) returns: an async iterator of objects
    with model_dump(), usable as an async context manager that closes it."""

    def __init__(self, items, delay=0.0):
        self.items, self.delay, self.closed = items, delay, False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.closed = True

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        import asyncio
        for it in self.items:
            if self.delay:
                await asyncio.sleep(self.delay)
            yield type("Obj", (), {"model_dump": lambda self, it=it: it})()


class FakeTransport:
    def __init__(self, whole, chunks, delay=0.0):
        self.whole, self.chunks, self.delay, self.calls, self.streams = whole, chunks, delay, [], []

    async def create(self, **kw):
        self.calls.append(kw)
        if kw.get("stream"):
            s = FakeStream(self.chunks, self.delay)
            self.streams.append(s)
            return s
        return type("Resp", (), {"model_dump": lambda self, w=self.whole: w})()


def test_adapters_on_a_fake_transport():
    """Both adapters, both branches, no network: the same Turn, deltas only
    when asked for, include_usage sent, and the stream closed after use."""
    import asyncio
    from core.providers import AnthropicMessagesClient, OpenAIChatClient
    fx = json.loads((FIX / "openai" / "parallel.json").read_text())
    want = S.fold_all(S.OpenAIFold(), fx["chunks"])[0]
    whole = {"model": want.meta["resolved_model"], "provider": "Wafer",
             "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
                 "role": "assistant", "content": want.text, "tool_calls": [
                     {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": c.raw_args}}
                     for c in want.tool_calls]}}],
             "usage": fx["chunks"][-1]["usage"]}
    oai = OpenAIChatClient.__new__(OpenAIChatClient)
    oai.name, oai.max_tokens, oai.explicit_cache, oai.openrouter, oai.route_provider = "m", 64, False, True, ""
    t = FakeTransport(whole, fx["chunks"])
    oai.client = type("C", (), {"chat": type("Ch", (), {"completions": t})()})()
    plain = asyncio.run(oai.complete("sys", [], []))
    seen = []
    streamed = asyncio.run(oai.complete("sys", [], [], on_delta=seen.append))
    assert as_dict(plain) == as_dict(streamed) == as_dict(want)
    assert t.calls[1]["stream_options"] == {"include_usage": True} and t.streams[0].closed
    assert "stream" not in t.calls[0] and seen and plain.meta["wire_prefix_sha"]

    afx = json.loads((FIX / "anthropic" / "text_and_tool.json").read_text())
    awant = S.fold_all(S.AnthropicFold(), afx["chunks"])[0]
    msg = {"model": "claude-sonnet-4-5", "stop_reason": "tool_use",
           "usage": {"input_tokens": 242, "output_tokens": 38, "cache_read_input_tokens": 3968,
                     "cache_creation_input_tokens": 0},
           "content": [{"type": "text", "text": awant.text},
                       {"type": "tool_use", "id": "toolu_a", "name": "bash", "input": {"cmd": "pytest -q"}}]}
    an = AnthropicMessagesClient.__new__(AnthropicMessagesClient)
    an.name, an.max_tokens = "c", 64
    at = FakeTransport(msg, afx["chunks"])
    an.client = type("C", (), {"messages": at})()
    a1 = asyncio.run(an.complete("sys", [], []))
    a2 = asyncio.run(an.complete("sys", [], [], on_delta=lambda d: None))
    assert as_dict(a1) == as_dict(a2) == as_dict(awant) and at.streams[0].closed


def test_an_interrupt_closes_the_stream():
    """SES-3 under streaming: cancelling the call closes the connection."""
    import asyncio
    from core.providers import OpenAIChatClient
    fx = json.loads((FIX / "openai" / "text.json").read_text())
    oai = OpenAIChatClient.__new__(OpenAIChatClient)
    oai.name, oai.max_tokens, oai.explicit_cache, oai.openrouter, oai.route_provider = "m", 64, False, False, ""
    t = FakeTransport({}, fx["chunks"] * 50, delay=0.01)
    oai.client = type("C", (), {"chat": type("Ch", (), {"completions": t})()})()

    async def go():
        task = asyncio.ensure_future(oai.complete("s", [], [], on_delta=lambda d: None))
        await asyncio.sleep(0.05)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    asyncio.run(go())
    assert t.streams[0].closed


if __name__ == "__main__":
    t_all = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        print(f"  ok  {name}")
    print(f"stream: PASS  ({time.monotonic() - t_all:.1f}s)")
