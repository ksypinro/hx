"""M15 -- steering: a message for the running exchange (spec SES-4; walkthrough
sections 09, 10, 13, 20).

    batch boundary   a steer typed during a tool enters the NEXT request of the
                     SAME exchange, after every tool result, and that request
                     extends the previous one byte for byte (H2, H3)
    replay           a steered session replays identically: RecordedSteers
                     hands each one back at the round it entered (I6)
    leftovers        a steer that arrives during the final reply starts the next
                     exchange; an interrupt gives the queue back unsent (H4)
    print mode       {"type": "user", "steer": true} and {"type": "permission_mode"}
                     reach the same engine methods (H1)
    the mode ring    set_mode() is recorded, effective at the next decision, and
                     never reaches bypass or dontAsk unless the session began there

In-process with the scripted model, plus the test bed for print mode. Free.
"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.events import KINDS                                   # noqa: E402
from core.trace import read                                     # noqa: E402
from evals.bed import Bed                                       # noqa: E402

TEXT = "use pytest, not unittest"


class Recorder:
    """Wraps a model; keeps a copy of every history it was asked to answer."""

    def __init__(self, inner):
        self.inner, self.name = inner, inner.name
        self.max_tokens = getattr(inner, "max_tokens", None)
        self.calls: list[tuple[str, list]] = []

    async def complete(self, system, history, tools, **kw):
        self.calls.append((system, list(history)))
        return await self.inner.complete(system, history, tools, **kw)


async def _open(turns, td: Path, stream=False):
    from core.model import build
    from core.session import Session
    from core.trace import Trace
    ws = td / "ws"
    ws.mkdir(exist_ok=True)
    script = td / "s.json"
    script.write_text(json.dumps({"turns": turns}))
    model = Recorder(build("script", str(script)))
    trace = Trace(root=str(td / "traces"), model=model.name)
    # bypass: `sleep` is an unlisted command, and these tests are about steering,
    # not the gate. The sandbox still contains it.
    from core.permissions import Permissions
    s = await Session.open(ws, model, trace, env=None, project_memory="", stream=stream,
                           permissions=Permissions.builtin("bypass"))
    return s, model, trace


async def _when(pred, timeout=10.0):
    end = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > end:
            raise AssertionError("timed out")
        await asyncio.sleep(0.01)


def _tool_running(trace):
    return lambda: any(e["type"] == "tool_call_start" for e in getattr(trace, "events", [])) \
        or _in_file(trace, "tool_call_start")


def _in_file(trace, kind):
    try:
        return any(e["type"] == kind for e in read(trace.path, torn_tail_ok=True).events)
    except Exception:                                    # noqa: BLE001
        return False


def test_a_steer_enters_after_the_batch_and_only_extends_the_request():
    from core.providers import AnthropicMessagesClient, OpenAIChatClient
    from core.session import STEER_HEAD

    async def go():
        td = Path(tempfile.mkdtemp())
        s, model, trace = await _open([
            {"calls": [{"name": "bash", "args": {"cmd": "sleep 0.4; echo done"}}]},
            {"text": "Switched to pytest."}], td)
        sub = s.bus.subscribe()
        task = asyncio.create_task(s.send("run the tests"))
        await _when(lambda: _in_file(trace, "tool_call_start"))
        s.steer(TEXT)
        r = await task
        await s.close()
        bus = [e async for e in sub]
        return r, model, trace, bus

    r, model, trace, bus = asyncio.run(go())
    assert r.stop_reason == "end_turn" and r.exchange == 1, r
    rec = read(trace.path)
    (st,) = rec.of("user_steer")
    assert (st["exchange"], st["turn"], st["text"]) == (1, 2, TEXT), st
    assert st["queued_ms"] >= 0
    # the steer precedes round 2's request and follows round 1's last result
    seq = [e["type"] for e in rec.events]
    i = seq.index("user_steer")
    assert seq[i + 1] == "context_assembled" and "tool_call_end" in seq[:i]
    assert any(e["type"] == "steer_queued" and e["text"] == TEXT for e in bus)
    # the request grew: request 2 = request 1 + assistant + tool result + steer
    (sys0, h0), (sys1, h1) = model.calls
    a, b = OpenAIChatClient._messages(sys0, h0), OpenAIChatClient._messages(sys1, h1)
    assert b[:len(a)] == a, "the prefix moved"
    assert [m["role"] for m in b[len(a):]] == ["assistant", "tool", "user"]
    assert b[-1]["content"] == f"{STEER_HEAD}\n{TEXT}"
    # Anthropic: the steer is a trailing text block of the tool_result message
    am = AnthropicMessagesClient._messages(h1)
    last = am[-1]
    assert last["role"] == "user" and [x["type"] for x in last["content"]] == ["tool_result", "text"]
    assert AnthropicMessagesClient._messages(h0) == am[:len(AnthropicMessagesClient._messages(h0))]


def test_a_steered_session_replays_identically():
    from core.replay import replay

    async def go():
        td = Path(tempfile.mkdtemp())
        s, _, trace = await _open([
            {"calls": [{"name": "bash", "args": {"cmd": "sleep 0.3; echo one"}}]},
            {"calls": [{"name": "bash", "args": {"cmd": "sleep 0.3; echo two"}}]},
            {"text": "done"}], td)
        task = asyncio.create_task(s.send("go"))
        await _when(lambda: _in_file(trace, "tool_call_start"))
        s.steer("first correction")
        await _when(lambda: len(read(trace.path, torn_tail_ok=True).of("tool_call_start")) == 2)
        s.steer("second correction")
        s.steer("and a third")
        await task
        await s.close()
        return trace.path

    path = asyncio.run(go())
    rec = read(path)
    assert [(e["turn"], e["text"]) for e in rec.of("user_steer")] == \
        [(2, "first correction"), (3, "second correction"), (3, "and a third")]
    res = asyncio.run(replay(path))
    assert res.ok, res.report()


def test_a_steer_during_the_last_reply_starts_the_next_exchange():
    from core.cli import send_all

    async def go():
        td = Path(tempfile.mkdtemp())
        s, _, trace = await _open([{"text": "All done here. " * 5,
                                    "stream": {"first_ms": 300, "every_ms": 5, "size": 4}},
                                   {"text": "Added the test."}], td, stream=True)
        task = asyncio.create_task(send_all(s, "fix it"))
        await _when(lambda: s.busy)
        await asyncio.sleep(0.05)
        s.steer("also add a test")
        results = await task
        await s.close()
        return results, trace.path

    results, path = asyncio.run(go())
    assert [r.stop_reason for r in results] == ["end_turn", "end_turn"]
    rec = read(path)
    assert not rec.of("user_steer")                       # never inside the exchange
    assert rec.text(rec.of("exchange_start")[1]["text"]) == "also add a test"


def test_an_interrupt_gives_the_queue_back():
    async def go():
        td = Path(tempfile.mkdtemp())
        s, _, trace = await _open([{"calls": [{"name": "bash", "args": {"cmd": "sleep 20"}}]},
                                   {"text": "ok"}], td)
        sub = s.bus.subscribe()
        task = asyncio.create_task(s.send("long"))
        await _when(lambda: _in_file(trace, "tool_call_start"))
        s.steer("one")
        s.steer("two")
        s.interrupt()
        r = await task
        assert s.queued == []
        r2 = await s.send("next")                          # the session still works
        await s.close()
        return r, r2, trace.path, [e async for e in sub]

    r, r2, path, bus = asyncio.run(go())
    assert r.stop_reason == "interrupted" and r2.stop_reason == "end_turn"
    assert not read(path).of("user_steer")
    (back,) = [e for e in bus if e["type"] == "steer_returned"]
    assert back["texts"] == ["one", "two"]
    assert not KINDS["steer_returned"].recorded


def test_steer_needs_a_running_exchange():
    async def go():
        td = Path(tempfile.mkdtemp())
        s, _, _ = await _open([{"text": "ok"}], td)
        try:
            s.steer("x")
        except RuntimeError:
            return True
        finally:
            await s.close()
        return False
    assert asyncio.run(go())


def test_print_mode_steers_through_stream_json():
    bed = Bed(script=[{"calls": [{"name": "bash", "args": {"cmd": "sleep 0.5; echo done"}}]},
                      {"text": "Switched."}])
    p = bed.start("-p", "run the tests", "--input-format", "stream-json",
                  "--output-format", "stream-json", "--permission-mode", "bypass")
    p.wait_for(lambda o: o.get("type") == "tool_call_start")
    p.send({"type": "user", "text": TEXT, "steer": True})
    ack = p.wait_for(lambda o: o.get("type") == "steer_queued")
    assert ack["text"] == TEXT and ack["display"] is True and "seq" not in ack
    p.wait_for(lambda o: o.get("type") == "exchange_end")
    p.send({"type": "close"})
    run = p.finish()
    assert run.code == 0, run.stderr
    rec = read(run.trace)
    assert [e["exchange"] for e in rec.of("exchange_start")] == [1]
    assert [(e["turn"], e["text"]) for e in rec.of("user_steer")] == [(2, TEXT)]


def test_print_mode_sets_the_mode_through_stream_json():
    bed = Bed(files={"a.txt": "one\n"},
              script=[{"calls": [{"name": "read_file", "args": {"path": "a.txt"}}]},
                      {"calls": [{"name": "edit_file", "args": {"path": "a.txt", "old_text": "one",
                                                                "new_text": "uno"}}]},
                      {"text": "done"}])
    p = bed.start("--input-format", "stream-json", "--output-format", "stream-json", "-p",
                  "--permission-mode", "acceptEdits")
    p.send({"type": "permission_mode", "mode": "plan"})
    p.send({"type": "user", "text": "edit it"})
    p.send({"type": "close"})
    run = p.finish()
    assert run.code == 0, run.stderr
    rec = read(run.trace)
    (m,) = rec.of("mode_changed")
    assert (m["old"], m["new"], m["why"]) == ("acceptEdits", "plan", "input")
    edit = [e for e in rec.of("policy_decision") if e["tool"] == "edit_file"]
    assert edit and edit[0]["outcome"] == "deny" and edit[0]["rule"] == "mode.plan"
    assert (bed.ws / "a.txt").read_text() == "one\n"
    bad = Bed().start("--input-format", "stream-json", "--output-format", "stream-json", "-p")
    bad.send({"type": "permission_mode", "mode": "bypass"})
    r = bad.finish()
    assert r.code == 1 and "bad input" in r.stderr


def test_the_mode_ring():
    from core.permissions import Permissions
    from core.settings import Effective
    p = Permissions.builtin("default")
    seen = [p.mode]
    for _ in range(3):
        p.set_mode(p.next_mode())
        seen.append(p.mode)
    assert seen == ["default", "acceptEdits", "plan", "default"]
    for bad in ("bypass", "dontAsk", "nonsense"):
        try:
            p.set_mode(bad)
            raise AssertionError(f"reached {bad}")
        except (PermissionError, ValueError):
            pass
    b = Permissions(Effective(mode="bypass", mode_from="argv"))
    assert b.ring() == ("default", "acceptEdits", "plan", "bypass")
    b.set_mode("plan")
    b.set_mode("bypass")                                   # back to where it began
    off = Permissions(Effective(mode="bypass", mode_from="argv", disable_bypass=True))
    try:
        off.set_mode("bypass")
        raise AssertionError("disableBypassMode ignored")
    except PermissionError:
        pass


if __name__ == "__main__":
    t_all = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        print(f"  ok  {name}")
    print(f"steer: PASS  ({time.monotonic() - t_all:.1f}s)")
