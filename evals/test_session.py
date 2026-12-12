"""M11: sessions -- many exchanges, interrupt, persistence, resume. Free.

Every test here holds one of the walkthrough's six invariants:
  I1 pairing      before any model call, every tool call has exactly one answer
  I2 trace=truth  a session's state is a function of its trace and the code
  I3 prefix       system, tools, memory and env are fixed at open
  I4 one writer   one process appends to a session's trace at a time
  I5 recorded     replay and resume use what session_start recorded
  I6 interrupts   are recorded where they landed, and replay lands them there

No key, no network: FakeModel answers, HX_HOME is a temp dir, and the only real
processes are the sandboxed `python3 slow_*.py` the interrupt tests stop.
"""
import asyncio
import contextlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import loop, store                                     # noqa: E402
from core.compact import Budget                                  # noqa: E402
from core.context import Env                                     # noqa: E402
from core.model import ModelError                                # noqa: E402
from core.protocol import (AssistantStep, CompactedStep, ToolStep,  # noqa: E402
                           UserStep, step_json, turn_index)
from core.replay import replay                                   # noqa: E402
from core.session import (INTERRUPTED_CALL, INTERRUPTED_REPLY, NOT_RUN,  # noqa: E402
                          CannotResume, Session, SessionBusy, unanswered)
from core.trace import MemoryTrace, Trace, read                  # noqa: E402
from evals.fake_model import FakeModel, call, says               # noqa: E402
from ext.hooks import HookSpec                                   # noqa: E402

ENV = Env(date="2026-11-29", platform="darwin", sandbox="host")
QUIET = dict(env=ENV, project_memory="", budget=Budget(tokens=None), security=None)


# ---------- helpers ---------------------------------------------------------

@contextlib.contextmanager
def temp_home():
    old = os.environ.get("HX_HOME")
    with tempfile.TemporaryDirectory() as td:
        os.environ["HX_HOME"] = td
        try:
            yield Path(td)
        finally:
            if old is None:
                os.environ.pop("HX_HOME", None)
            else:
                os.environ["HX_HOME"] = old


def workspace(files: dict | None = None) -> Path:
    ws = Path(tempfile.mkdtemp()) / "ws"
    ws.mkdir()
    for rel, text in (files or {}).items():
        (ws / rel).write_text(text)
    return ws


def store_trace(ws: Path, model_name: str = "fake") -> Trace:
    return Trace(root=store.project_dir(ws), lock=True, provider="fake", model=model_name)


def slow(tag: str, seconds: float = 30) -> dict:
    """A workspace program that sleeps. `sleep` itself is not on M3's escape
    hatch; `python3 <file>` is."""
    return {f"slow_{tag}.py": f"import time\ntime.sleep({seconds})\n"}


def survivors(tag: str) -> list[str]:
    out = subprocess.run(["pgrep", "-f", f"slow_{tag}.py"], capture_output=True, text=True)
    return [p for p in out.stdout.split() if p]


def cleanup(tag: str) -> None:
    subprocess.run(["pkill", "-f", f"slow_{tag}.py"], capture_output=True)


def events(tr, kind):
    evs = tr.events if hasattr(tr, "events") else read(tr.path).events
    return [e for e in evs if e["type"] == kind]


class Capturing(FakeModel):
    """FakeModel that also keeps every request it was sent, as neutral steps."""

    def __init__(self, script):
        super().__init__(script)
        self.requests = []

    async def complete(self, system, history, tools, *, cache=None):
        self.requests.append((system, [step_json(s) for s in history],
                              [asdict(t) for t in tools]))
        return await super().complete(system, history, tools, cache=cache)


class PairingChecker(FakeModel):
    """Asserts I1 on every request it is sent: no tool call left unanswered."""

    async def complete(self, system, history, tools, *, cache=None):
        assert unanswered(history) == [], f"I1 broken: {unanswered(history)}"
        return await super().complete(system, history, tools, cache=cache)


class Parking(FakeModel):
    """Parks inside the model call whenever the newest user message is 'park'."""

    async def complete(self, system, history, tools, *, cache=None):
        users = [s for s in history if isinstance(s, UserStep)]
        if users and users[-1].text.endswith("park"):
            await asyncio.sleep(30)
        return await super().complete(system, history, tools, cache=cache)


async def wait_for(pred, timeout=10.0):
    t0 = time.monotonic()
    while not pred():
        if time.monotonic() - t0 > timeout:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.02)


# ---------- the move (step 1) -------------------------------------------------

def test_move_is_event_identical():
    """Six scripted one-exchange sessions recorded from the M10 code
    (evals/golden/m10_events.json) write the same events today -- M11's
    exchange_start/exchange_end aside, and one deliberate change: a model
    error now writes session_end before run_session re-raises."""
    from evals import m11_scenarios as m
    gold = json.loads(m.GOLDEN.read_text())
    for name, scenario in m.SCENARIOS.items():
        new = [e for e in m.normalize(scenario()) if e["type"] not in m.NEW_KINDS]
        if name == "model_error":
            new = [e for e in new if e["type"] != "session_end"]
        old = gold[name]
        for e in (*new, *old):
            if e["type"] == "session_start":
                e["components"] = {k: v for k, v in e["components"].items()
                                   if k not in m.CHANGED_SINCE_M10}
        assert new == old, f"{name}: the move changed what a session writes"


# ---------- I2: many exchanges, one history ---------------------------------

SCRIPT3 = [says("", call("l1", "list_dir", path=".")), says("Listed."),
           says("", call("r1", "read_file", path="a.txt")), says("It says a."),
           says("Third answer.")]


def test_three_exchanges_one_history():
    with temp_home():
        ws = workspace({"a.txt": "a\n"})
        model = Capturing(SCRIPT3)

        async def go():
            s = await Session.open(ws, model, MemoryTrace("s"), **QUIET)
            r = [await s.send("list"), await s.send("read a.txt"), await s.send("thanks")]
            await s.close()
            return s, r
        s, r = asyncio.run(go())
        assert [x.stop_reason for x in r] == ["end_turn"] * 3
        assert [x.rounds for x in r] == [2, 2, 1]                  # rounds per exchange
        assert turn_index(s.history) == 5                          # turns are global
        # exchange 2's first request carries exchange 1, then its own message
        first_of_2 = model.requests[2][1]
        assert first_of_2[0]["text"].endswith("list")
        assert first_of_2[-1] == {"role": "user", "text": "read a.txt", "exchange": 2}
        assert r[2].reply == "Third answer."


def test_conversation_replays_identically():
    with temp_home():
        ws = workspace({"a.txt": "a\n"})

        async def go():
            s = await Session.open(ws, FakeModel(SCRIPT3), store_trace(ws), **QUIET)
            for m in ("list", "read a.txt", "thanks"):
                await s.send(m)
            await s.close()
            return s.trace.path
        path = asyncio.run(go())
        res = asyncio.run(replay(path))
        assert res.ok, res.report()
        assert len(read(path).of("exchange_end")) == 3


def test_requests_survive_compaction():
    # The cut keeps up to six complete rounds (M5's keep_max), so the forced
    # compaction at turn 9 needs eight rounds behind it to drop anything.
    ls = lambda i: says("", call(f"l{i}", "list_dir", path="."))   # noqa: E731
    script = [ls(1), ls(2), ls(3), says("one done"),
              ls(5), ls(6), says("two done"),
              ls(8), says("three done")]
    with temp_home():
        ws = workspace({"a.txt": "a\n"})

        async def go():
            s = await Session.open(ws, FakeModel(script), MemoryTrace("s"), env=ENV,
                                   project_memory="", security=None,
                                   budget=Budget(tokens=200_000, force_turns=(9,)))
            for m in ("first request", "second request", "third request"):
                await s.send(m)
            return s
        s = asyncio.run(go())
        blocks = [x for x in s.history if isinstance(x, CompactedStep)]
        assert blocks, "expected the forced compaction at turn 6"
        text = blocks[-1].text
        for n, m in ((1, "first request"), (2, "second request"), (3, "third request")):
            assert f"[{n}] {m}" in text, text[:600]


def _anchored(inp: int, text: str = "", *calls):
    from core.protocol import Turn, Usage
    return Turn(text=text, tool_calls=tuple(calls),
                finish_reason="tool_calls" if calls else "stop",
                usage=Usage(input_tokens=inp, output_tokens=20))


def test_manual_compaction_reanchors_the_budget():
    """After /compact the last count describes a history that no longer
    exists. Projecting from it stopped the next message on context_budget
    although the compacted history plus the message fit easily (review 5.2).
    Anchor 1 keeps that behaviour for the traces recorded with it."""
    from core.compact import estimate
    ls = lambda i: _anchored(7800, "", call(f"l{i}", "list_dir", path="."))   # noqa: E731
    script = [ls(1), ls(2), ls(3), _anchored(7800, "one done"), _anchored(500, "two done")]
    msg = "word " * 2200

    async def go(anchor):
        s = await Session.open(workspace({"a.txt": "a\n"}), FakeModel(script), MemoryTrace("s"),
                               env=ENV, project_memory="", security=None,
                               budget=Budget(tokens=10_000), anchor=anchor)
        await s.send("start")
        ev = await s.compact_now()
        return ev["after_tokens"], await s.send(msg), s

    with temp_home():
        after, r, _ = asyncio.run(go(None))
        assert after + estimate(msg) < 10_000
        assert r.stop_reason == "end_turn", r.stop_reason
        _, old, _ = asyncio.run(go(1))
        assert old.stop_reason == "context_budget", old.stop_reason


def test_first_request_is_held_to_the_budget():
    """No response has been counted yet, so there is nothing to anchor on --
    and the first request used to go out unchecked (review 5.3). Now a cold
    estimate is held to the ceiling, and the model is never called."""
    calls = []

    class Counting(FakeModel):
        async def complete(self, *a, **k):
            calls.append(1)
            return await super().complete(*a, **k)

    async def go(anchor):
        tr = MemoryTrace("s")
        s = await Session.open(workspace({"a.txt": "a\n"}), Counting([says("done")]), tr,
                               env=ENV, project_memory="", security=None,
                               budget=Budget(tokens=8192), anchor=anchor)
        return await s.send("word " * 20_000), tr

    with temp_home():
        r, tr = asyncio.run(go(None))
        assert r.stop_reason == "context_budget" and not calls, (r.stop_reason, calls)
        stop = [e for e in tr.events if e["type"] == "budget_stop"]
        assert stop and stop[0]["projected"] > 8192
        start = next(e for e in tr.events if e["type"] == "session_start")
        assert start["anchor"] == 2 and start["facts"] == 2 and start["compaction"] == 3
        r, _ = asyncio.run(go(1))                  # anchor 1: sent, as recorded
        assert calls and r.stop_reason == "end_turn"


def test_a_trace_without_versions_replays_as_version_1():
    from core.replay import recorded_config
    from core.trace import read as read_trace
    cfg = recorded_config(read_trace(ROOT / "evals" / "fixtures" / "g3_session.jsonl"))
    assert cfg["anchor"] == 1 and cfg["facts"] == 1 and cfg["compaction"] == 1


def test_exchange_state_resets():
    """Stop rejections are per exchange; the ledger and totals are not."""
    always = HookSpec(event="Stop", name="always", check=("python3", "-c", "raise SystemExit(1)"))
    with temp_home():
        ws = workspace()

        async def go():
            tr = MemoryTrace("s")
            s = await Session.open(ws, FakeModel([says("Done.")]), tr, env=ENV,
                                   project_memory="", budget=Budget(tokens=None),
                                   security=None, hook_specs=[always], max_turns=12)
            a = await s.send("one")
            b = await s.send("two")
            await s.close()
            return tr, a, b
        tr, a, b = asyncio.run(go())
        assert (a.stop_reason, b.stop_reason) == ("stop_rejected", "stop_rejected")
        assert [e["n"] for e in events(tr, "stop_rejection")] == [1, 2, 1, 2]
        end = events(tr, "session_end")[0]
        assert end["stop_rejections"] == 4                      # session totals keep counting


def test_model_error_ends_only_the_exchange():
    class FailsOnce(FakeModel):
        failed = False

        async def complete(self, *a, **k):
            if not FailsOnce.failed:
                FailsOnce.failed = True
                raise ModelError("server", RuntimeError("upstream 503"), [])
            return await super().complete(*a, **k)
    with temp_home():
        ws = workspace()

        async def go():
            tr = MemoryTrace("s")
            s = await Session.open(ws, FailsOnce([says("hello")]), tr, **QUIET)
            a = await s.send("hi")
            b = await s.send("hi again")
            await s.close()
            return tr, a, b, s
        tr, a, b, s = asyncio.run(go())
        assert a.stop_reason == "model_error" and isinstance(a.error, ModelError)
        assert b.stop_reason == "end_turn" and b.reply == "hello"
        assert len(events(tr, "model_error")) == 1
        # run_session still raises, after session_end this time
        FailsOnce.failed = False
        tr2 = MemoryTrace("t")
        try:
            asyncio.run(loop.run_session("x", ws, FailsOnce([says("hi")]), tr2, **QUIET))
            raise AssertionError("run_session should raise")
        except ModelError:
            pass
        assert events(tr2, "session_end")[0]["stop_reason"] == "model_error"


def test_round_cap_is_per_exchange():
    long = [says("", call(f"l{i}", "list_dir", path=".")) for i in range(60)] + [says("done")]

    class StopsOnRequest(FakeModel):
        async def complete(self, system, history, tools, *, cache=None):
            users = [s for s in history if isinstance(s, UserStep)]
            if users[-1].text == "now stop":
                return says("stopped")
            return await super().complete(system, history, tools, cache=cache)
    with temp_home():
        ws = workspace()

        async def go():
            s = await Session.open(ws, FakeModel(long), MemoryTrace("s"), max_turns=200,
                                   **QUIET)
            a = await s.send("list sixty times")
            s2 = await Session.open(ws, StopsOnRequest([says("", call("x", "list_dir",
                                                                       path="."))]),
                                    MemoryTrace("t"), max_turns=5, **QUIET)
            b = await s2.send("loop forever")
            c = await s2.send("now stop")
            return a, b, c
        a, b, c = asyncio.run(go())
        assert (a.stop_reason, a.rounds) == ("end_turn", 61)
        assert (b.stop_reason, b.rounds) == ("max_turns", 5)
        assert c.stop_reason == "end_turn"                      # still usable


def test_send_while_busy_raises():
    with temp_home():
        ws = workspace()

        async def go():
            s = await Session.open(ws, Parking([says("ok")]), MemoryTrace("s"), **QUIET)
            t = asyncio.create_task(s.send("park"))
            await wait_for(lambda: s.busy)
            try:
                await s.send("again")
                raise AssertionError("expected SessionBusy")
            except SessionBusy:
                pass
            s.interrupt()
            await t
        asyncio.run(go())


# ---------- I1, I6: interrupt -----------------------------------------------

def _interrupt_at_tools(tag: str):
    script = [says("", call("t1", "read_file", path="a.txt"),
                   call("t2", "bash", cmd=f"python3 slow_{tag}.py"),
                   call("t3", "read_file", path="a.txt")),
              says("resumed fine")]

    async def go(ws):
        s = await Session.open(ws, PairingChecker(script), store_trace(ws), **QUIET)
        task = asyncio.create_task(s.send("run it"))
        await wait_for(lambda: s._phase.at == "tools" and s._phase.call_id == "t2")
        await asyncio.sleep(0.3)                     # the program is really running
        t0 = time.perf_counter()
        s.interrupt()
        r = await task
        ms = (time.perf_counter() - t0) * 1000
        after = await s.send("go on")
        await s.close()
        return s, r, ms, after
    return go


def test_interrupt_during_tools():
    tag = "m11tools"
    with temp_home():
        ws = workspace({"a.txt": "a\n", **slow(tag)})
        try:
            s, r, ms, after = asyncio.run(_interrupt_at_tools(tag)(ws))
            time.sleep(0.2)
            assert survivors(tag) == [], survivors(tag)
        finally:
            cleanup(tag)
        assert r.stop_reason == "interrupted"
        assert ms < 500, f"interrupt took {ms:.0f} ms"
        steps = {x.call_id: x.output for x in s.history if isinstance(x, ToolStep)}
        assert steps["t2"] == INTERRUPTED_CALL and steps["t3"] == NOT_RUN
        assert "a" in steps["t1"]                                  # finished work kept
        assert after.stop_reason == "end_turn" and after.reply == "resumed fine"
        ev = read(s.trace.path).of("interrupted")[0]
        assert (ev["at"], ev["in_flight"], ev["repaired"], ev["why"]) == (
            "tools", "t2", ["t2", "t3"], "user")
        assert asyncio.run(replay(s.trace.path)).ok


def test_interrupt_during_model():
    with temp_home():
        ws = workspace()

        async def go():
            s = await Session.open(ws, Parking([says("first"), says("second")]),
                                   store_trace(ws), **QUIET)
            await s.send("hello")
            task = asyncio.create_task(s.send("please park"))
            await wait_for(lambda: s._phase.at == "model")
            t0 = time.perf_counter()
            s.interrupt()
            r = await task
            ms = (time.perf_counter() - t0) * 1000
            after = await s.send("never mind")
            await s.close()
            return s, r, ms, after
        s, r, ms, after = asyncio.run(go())
        assert r.stop_reason == "interrupted" and ms < 500
        users = [x.text for x in s.history if isinstance(x, UserStep)]
        assert users[-2:] == [INTERRUPTED_REPLY, "never mind"]
        assert after.reply == "second"                 # same turn number, new exchange
        assert asyncio.run(replay(s.trace.path)).ok


def test_interrupt_during_compaction():
    class ParkingSummary:
        async def __call__(self, *a, keep):
            await asyncio.sleep(30)
    script = [says("", call(f"l{i}", "list_dir", path=".")) for i in range(1, 8)] + [
        says("done")]
    with temp_home():
        ws = workspace()

        async def go():
            s = await Session.open(ws, FakeModel(script), store_trace(ws), env=ENV,
                                   project_memory="", security=None,
                                   summarize=ParkingSummary(),
                                   budget=Budget(tokens=200_000, force_turns=(8,)))
            task = asyncio.create_task(s.send("work"))
            await wait_for(lambda: s._phase.at == "compaction")
            s.interrupt()
            r = await task
            return s, r
        s, r = asyncio.run(go())
        assert r.stop_reason == "interrupted"
        assert not [x for x in s.history if isinstance(x, CompactedStep)]
        assert read(s.trace.path).of("interrupted")[0]["at"] == "compaction"


def test_interrupt_during_stop_hook():
    tag = "m11stop"
    hook = HookSpec(event="Stop", name="slowcheck",
                    check=("python3", "-c", "import time; time.sleep(30) # slow_" + tag + ".py"))
    with temp_home():
        ws = workspace()

        async def go():
            s = await Session.open(ws, FakeModel([says("Done.")]), store_trace(ws),
                                   env=ENV, project_memory="", budget=Budget(tokens=None),
                                   security=None, hook_specs=[hook])
            task = asyncio.create_task(s.send("finish"))
            await wait_for(lambda: s._phase.at == "stop")
            await asyncio.sleep(0.3)
            s.interrupt()
            r = await task
            await s.close()
            return s, r
        try:
            s, r = asyncio.run(go())
            time.sleep(0.2)
            assert survivors(tag) == [], survivors(tag)
        finally:
            cleanup(tag)
        assert r.stop_reason == "interrupted"
        assert read(s.trace.path).of("interrupted")[0]["at"] == "stop"
        assert asyncio.run(replay(s.trace.path)).ok


def test_foreign_cancel_propagates():
    with temp_home():
        ws = workspace()

        async def go():
            tr = MemoryTrace("s")
            s = await Session.open(ws, Parking([says("x")]), tr, **QUIET)
            t = asyncio.create_task(s.send("park"))
            await wait_for(lambda: s._phase.at == "model")
            t.cancel()                                    # NOT s.interrupt()
            try:
                await t
                raise AssertionError("expected CancelledError")
            except asyncio.CancelledError:
                pass
            return tr
        tr = asyncio.run(go())
        assert events(tr, "session_end")[0]["stop_reason"] == "cancelled"
        assert not events(tr, "interrupted")


# ---------- I2, I3, I5: resume ------------------------------------------------

SCRIPT_R = [says("", call("r1", "read_file", path="a.txt")), says("It says a."),
            says("Second."), says("Third.")]


def _two_exchanges(ws, model):
    async def go():
        s = await Session.open(ws, model, store_trace(ws), **QUIET)
        await s.send("read a.txt")
        await s.send("and again")
        await s.close()
        return s
    return asyncio.run(go())


def test_resume_rebuilds_history():
    with temp_home():
        ws = workspace({"a.txt": "a\n"})
        before = _two_exchanges(ws, FakeModel(SCRIPT_R))

        async def go():
            s = await Session.resume(before.trace.path, FakeModel(SCRIPT_R), workspace=ws)
            hist = [step_json(x) for x in s.history]
            r = await s.send("third")
            await s.close()
            return hist, r, s
        hist, r, s = asyncio.run(go())
        assert hist == [step_json(x) for x in before.history]
        assert r.exchange == 3 and r.reply == "Third."
        rec = read(before.trace.path)
        assert len(rec.of("session_resumed")) == 1 and len(rec.of("session_end")) == 2
        assert asyncio.run(replay(before.trace.path)).ok        # one file, two segments


def test_resume_request_is_byte_identical():
    with temp_home():
        ws = workspace({"a.txt": "a\n"})
        first = Capturing(SCRIPT_R)
        before = _two_exchanges(ws, first)
        after = Capturing(SCRIPT_R)

        async def go():
            s = await Session.resume(before.trace.path, after, workspace=ws)
            await s.send("and add a test")
            await s.close()
        asyncio.run(go())
        sys0, hist0, tools0 = first.requests[-1]           # the last request before close
        sys1, hist1, tools1 = after.requests[0]            # the first one after resume
        assert sys1 == sys0 and tools1 == tools0
        assert hist1[:len(hist0)] == hist0
        assert hist1[len(hist0)]["role"] == "assistant"    # + the reply that answered it
        assert hist1[-1] == {"role": "user", "text": "and add a test", "exchange": 3}


def test_resume_refuses():
    with temp_home():
        ws = workspace({"a.txt": "a\n"})
        empty = Trace(root=store.project_dir(ws))         # a header and nothing else
        try:
            asyncio.run(Session.resume(empty.path, FakeModel(SCRIPT_R), workspace=ws))
            raise AssertionError("expected CannotResume")
        except CannotResume as exc:
            assert "holds no session" in str(exc)
        before = _two_exchanges(ws, FakeModel(SCRIPT_R))
        real = loop.SYSTEM
        loop.SYSTEM = real + "\nAlways be concise."          # today's code differs
        try:
            asyncio.run(Session.resume(before.trace.path, FakeModel(SCRIPT_R), workspace=ws))
            raise AssertionError("expected CannotResume")
        except CannotResume as exc:
            assert "prefix" in str(exc), exc
        finally:
            loop.SYSTEM = real


# ---------- crash: kill -9, then resume -----------------------------------------

CHILD_SCRIPT = {
    "tools": [says("", call("c1", "bash", cmd="python3 slow_m11crash.py")), says("after")],
    "model": [says("first"), says("after")],
}


def child_main(ws: str, mode: str) -> None:
    """Run in a subprocess by test_kill9_then_resume: a session that parks."""
    async def go():
        model = Parking(CHILD_SCRIPT[mode])
        s = await Session.open(Path(ws), model, store_trace(Path(ws)), **QUIET)
        if mode == "model":
            await s.send("hello")
            await s.send("please park")
        else:
            await s.send("run the slow thing")
    asyncio.run(go())


def test_kill9_then_resume():
    """The crash resume exists for, done for real: a child process parks mid-tool
    or mid-model; the test SIGKILLs it, resumes in this process, and checks the
    repair, the continuation and the replay."""
    for mode, at in (("tools", "tools"), ("model", "model")):
        with temp_home() as home:
            ws = workspace(slow("m11crash"))
            child = subprocess.Popen([sys.executable, "-I", __file__, "--child", str(ws), mode],
                                     env={**os.environ, "HX_HOME": str(home)})
            want = "tool_call_start" if mode == "tools" else "context_assembled"
            path = None
            t0 = time.monotonic()
            while time.monotonic() - t0 < 15:
                found = store.sessions(ws)
                if found:
                    text = found[0].read_text()
                    if want in text and (mode == "tools" or text.count("context_assembled") >= 2):
                        path = found[0]
                        break
                time.sleep(0.05)
            assert path is not None, "child never reached its parking point"
            time.sleep(0.3)
            os.kill(child.pid, signal.SIGKILL)
            child.wait()
            try:
                if mode == "tools":
                    # Section 19: the sandboxed tree OUTLIVES hx. Documented here,
                    # fixed at M20 -- when it is, this flips to == [].
                    assert survivors("m11crash") != []
            finally:
                cleanup("m11crash")

            async def go():
                s = await Session.resume(path, PairingChecker(CHILD_SCRIPT[mode]), workspace=ws)
                r = await s.send("continue")
                await s.close()
                return r
            r = asyncio.run(go())
            assert r.stop_reason == "end_turn" and r.reply == "after", (mode, r)
            rec = read(path)
            crash = [e for e in rec.of("interrupted") if e["why"] == "crash"]
            assert len(crash) == 1 and crash[0]["at"] == at, (mode, crash)
            assert len(rec.of("session_resumed")) == 1
            res = asyncio.run(replay(path))
            assert res.ok, (mode, res.report())        # the repaired file is ordinary


# ---------- I2, I4: the file itself ---------------------------------------------

def test_torn_tail_and_atomic_blobs():
    with temp_home():
        ws = workspace()

        async def go():
            s = await Session.open(ws, FakeModel([says("hi")]), store_trace(ws), **QUIET)
            await s.send("hello")
            await s.close()
            return s.trace.path
        path = asyncio.run(go())
        with path.open("a") as f:
            f.write('{"seq": 99, "type": "model_resp')           # the writer died here
        try:
            read(path)
            raise AssertionError("a torn line must still fail a strict read")
        except ValueError:
            pass
        assert read(path, torn_tail_ok=True).of("exchange_end")
        t = Trace.reopen(path)
        assert t.torn_tail_bytes > 0
        t.emit("session_end", stop_reason="closed", turns=1)
        t.release()
        assert read(path).of("session_end")                    # strict read passes again
        # a blob whose bytes do not match its name is refused, not served
        t2 = Trace(root=store.project_dir(ws))
        ref = t2.blobs.put("x" * 5000)
        (t2.blobs.dir / f"{ref}.txt").write_text("garbage")
        try:
            t2.blobs.get(ref)
            raise AssertionError("expected a corrupt-blob error")
        except ValueError:
            pass
        assert not list(t2.blobs.dir.glob("*.tmp-*"))         # no temp files left behind


def test_one_writer():
    with temp_home():
        ws = workspace()
        t = Trace(root=store.project_dir(ws), lock=True)
        try:
            Trace.reopen(t.path)
            raise AssertionError("a second writer must be refused")
        except store.Locked:
            pass
        t.release()
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        t.path.with_suffix(".lock").write_text(str(dead.pid))   # a stale lock
        t2 = Trace.reopen(t.path)                                # taken over
        t2.release()


def test_project_key_is_private():
    with temp_home():
        ws = workspace()
        key = store.project_key(ws)
        assert str(Path.home()) not in key and key.startswith("ws-")
        assert store.project_key(ws) == key                     # stable


if __name__ == "__main__":
    if "--child" in sys.argv:
        i = sys.argv.index("--child")
        child_main(sys.argv[i + 1], sys.argv[i + 2])
        sys.exit(0)
    for fn in [v for k, v in sorted(globals().items()) if k.startswith("test_")]:
        fn()
        print(f"  ok  {fn.__name__}")
    print("session: PASS")
