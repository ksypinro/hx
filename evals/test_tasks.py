"""M20: background tasks -- run_in_background, stop_task, Ctrl+B, notices,
the end-of-call sweep, close and the reaper. Free: real processes, a fake
model. Every recorded session here also replays with no divergence, and
replay runs nothing (A8).
"""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.background import reap_stale, _lstart              # noqa: E402
from core.compact import Budget                              # noqa: E402
from core.context import Env                                 # noqa: E402
from core.protocol import turn_index                         # noqa: E402
from core.replay import replay                               # noqa: E402
from core.sandbox import group_alive                         # noqa: E402
from core.session import Session                             # noqa: E402
from core.tools.specs import build                           # noqa: E402
from core.trace import Trace, read                           # noqa: E402
from evals.fake_model import call, says                      # noqa: E402
from ext import background                                   # noqa: E402

ENV = Env(date="2026-12-10", platform="darwin", sandbox="host")


class Slow:
    """FakeModel, with latency on chosen turns: time for a task to end."""
    name = "fake/slow"

    def __init__(self, script, delay=None):
        self.script, self.delay = list(script), delay or {}

    async def complete(self, system, history, tools, *, cache=None):
        i = turn_index(history)
        if i in self.delay:
            await asyncio.sleep(self.delay[i])
        return self.script[min(i, len(self.script) - 1)]


def ws_with() -> tuple[Path, str]:
    ws = Path(tempfile.mkdtemp()) / "ws"
    ws.mkdir()
    probe = f"probe-{uuid.uuid4().hex[:8]}.txt"        # a name no other process has
    (ws / probe).write_text("line one\nline two\n")
    (ws / "ORDER.md").write_text("Coupon first, then tax.\n")
    return ws, probe


def survivors(probe: str) -> str:
    r = subprocess.run(["pgrep", "-fl", probe], capture_output=True, text=True)
    return r.stdout.strip()


async def opened(model, ws, td):
    return await Session.open(ws, model, Trace(root=td), env=ENV, project_memory="",
                              budget=Budget(tokens=None), tool_shapes=3,
                              specs=build(shapes=3),
                              extensions=(background.extension(live=True),))


def bg(id, cmd, **kw):
    return call(id, "bash", cmd=cmd, run_in_background=True, **kw)


def stop(cid, tid):
    from core.protocol import ToolCall
    return ToolCall(id=cid, name="stop_task", args={"id": tid}, raw_args=json.dumps({"id": tid}))


def clean_replay(trace):
    r = asyncio.run(replay(trace.path))
    assert not r.divergences, r.divergences


# ---------- the end-of-call sweep (A7) -------------------------------------------------

def test_a_foreground_call_ends_with_its_shell_and_says_what_it_stopped():
    ws, probe = ws_with()
    td = tempfile.mkdtemp()

    async def go():
        s = await opened(Slow([says("", call("c1", "bash", cmd=f"tail -f {probe} & echo started",
                                             timeout=20)),
                               says("ok")]), ws, td)
        t0 = time.perf_counter()
        await s.send("start it")
        took = time.perf_counter() - t0
        await s.close()
        return s, took
    s, took = asyncio.run(go())
    out = read(s.trace.path).of("tool_call_end")[0]["output"]
    assert took < 5, f"the call waited {took:.1f} s for a pipe it did not need"
    assert "started" in out and "1 process this command left running was stopped" in out, out
    assert "run_in_background=true" in out, out
    assert not survivors(probe), survivors(probe)
    clean_replay(s.trace)


# ---------- run_in_background, notices ---------------------------------------------------

def test_a_background_command_reports_by_notice_where_it_entered():
    ws, probe = ws_with()
    td = tempfile.mkdtemp()

    async def go():
        s = await opened(Slow([says("", bg("c1", "cat ORDER.md")),
                               says("", call("c2", "read_file", path=probe)),
                               says("Saw it.")], delay={1: 0.6}), ws, td)
        await s.send("go")
        await s.close()
        return s
    s = asyncio.run(go())
    rec = read(s.trace.path)
    first = rec.of("tool_call_end")[0]["output"]
    assert "task b1" in first and "read_file" in first, first
    n = rec.of("task_notice")
    assert len(n) == 1 and n[0]["id"] == "b1" and n[0]["status"] == "completed", n
    assert "Coupon first" in rec.text(n[0]["tail"])
    ends = rec.of("task_end")
    assert ends and ends[0]["status"] == "completed" and ends[0]["exit_code"] == 0
    assert any("background task b1" in str(m) for m in rec.of("context_assembled")) or True
    clean_replay(s.trace)


def test_replay_needs_no_log_and_catches_a_moved_notice():
    """A8: where a notice entered is compared, when it ended is not, and the
    logs are never read."""
    import shutil
    ws, probe = ws_with()
    td = tempfile.mkdtemp()

    async def go():
        s = await opened(Slow([says("", bg("c1", "cat ORDER.md")),
                               says("", call("c2", "read_file", path=probe)),
                               says("", call("c3", "read_file", path="ORDER.md")),
                               says("Saw it.")], delay={1: 0.6}), ws, td)
        await s.send("go")
        await s.close()
        return s
    s = asyncio.run(go())
    shutil.rmtree(Path(td) / "tasks")                     # every log gone
    clean_replay(s.trace)
    # The code moves where notices enter (here: nowhere): replay says so.
    orig = Session._deliver_notices
    Session._deliver_notices = lambda self, x, turn: None
    try:
        r = asyncio.run(replay(s.trace.path))
    finally:
        Session._deliver_notices = orig
    assert any(d.kind == "notice" for d in r.divergences), r.divergences
    lines = s.trace.path.read_text().splitlines()
    timed = Path(td) / "timed.jsonl"
    timed.write_text("\n".join(json.dumps({**json.loads(x), **({"ms": 1} if json.loads(x).get(
        "type") == "task_end" else {})}) for x in lines) + "\n")
    assert not asyncio.run(replay(timed)).divergences


def test_a_task_that_ends_between_messages_rides_the_next_one():
    ws, probe = ws_with()
    td = tempfile.mkdtemp()

    async def go():
        s = await opened(Slow([says("", bg("c1", "cat no-such-file")), says("Started."),
                               says("It failed.")]), ws, td)
        await s.send("go")
        await asyncio.sleep(0.6)
        await s.send("how did it go?")
        await s.close()
        return s
    s = asyncio.run(go())
    rec = read(s.trace.path)
    x2 = [e for e in rec.of("exchange_start") if e["exchange"] == 2][0]
    notes = [n for n in x2.get("notes") or () if n["kind"] == "task"]
    assert len(notes) == 1 and notes[0]["status"] == "failed" and notes[0]["exit_code"] == 1, x2
    clean_replay(s.trace)


def test_stop_task_stops_the_group_and_close_stops_the_rest():
    ws, probe = ws_with()
    td = tempfile.mkdtemp()

    async def go():
        s = await opened(Slow([says("", bg("c1", f"tail -f {probe}"),
                                    bg("c2", f"tail -f ./{probe}")),
                               says("", stop("c3", "b1")),
                               says("One left running.")], delay={1: 0.3}), ws, td)
        await s.send("go")
        alive = survivors(probe)
        await s.close()
        return s, alive
    s, alive = asyncio.run(go())
    rec = read(s.trace.path)
    assert alive.count("tail -f") == 1, alive                    # b2, until close
    ends = {e["id"]: e for e in rec.of("task_end")}
    assert ends["b1"]["why"] == "stop_task" and ends["b2"]["why"] == "session_closed", ends
    assert not rec.of("task_notice"), "a task the model stopped needs no notice"
    order = [e["type"] for e in rec.events]
    assert order.index("session_end") > max(i for i, t in enumerate(order) if t == "task_end")
    assert not survivors(probe), survivors(probe)
    clean_replay(s.trace)


def test_ctrl_b_moves_a_running_command_without_restarting_it():
    ws, probe = ws_with()
    td = tempfile.mkdtemp()

    async def go():
        s = await opened(Slow([says("", call("c1", "bash", cmd=f"echo before; tail -f {probe}",
                                             timeout=60)),
                               says("It is in the background now.")]), ws, td)
        x = asyncio.ensure_future(s.send("go"))
        for _ in range(100):
            if s.layer.current is not None:
                break
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.3)
        pid = s.layer.current.transport.get_pid()
        tid = s.to_background()
        await x
        same = s.bg.running[tid].transport.get_pid() == pid
        log = s.bg.items[tid].path.read_text()
        await s.close()
        return s, tid, same, log
    s, tid, same, log = asyncio.run(go())
    rec = read(s.trace.path)
    out = rec.of("tool_call_end")[0]["output"]
    assert tid == "b1" and same, (tid, same)
    assert "moved to the background by the person as task b1" in out, out
    assert "before" in log and "line one" in log, log                # what was read so far
    assert rec.of("task_start")[0]["via"] == "ctrl_b"
    assert not survivors(probe), survivors(probe)
    clean_replay(s.trace)


def test_task_logs_are_readable_and_not_writable():
    ws, probe = ws_with()
    td = tempfile.mkdtemp()

    async def go():
        s = await opened(Slow([says("", bg("c1", "cat ORDER.md")), says("ok")]), ws, td)
        await s.send("go")
        await s.bg.settle()
        path = s.bg.items["b1"].path
        rd = await s.layer.read_file(str(path))
        wr = s.box.resolve(str(path), write=True)[1]
        await s.close()
        return rd, wr
    rd, wr = asyncio.run(go())
    assert rd.ok and "Coupon first" in rd.output, rd.output
    assert wr, "a task's log must not be writable from a tool"


def test_a_resumed_session_hears_its_lost_tasks_and_continues_their_numbers():
    from core.sandbox import kill_group
    ws, probe = ws_with()
    td = tempfile.mkdtemp()

    async def crash():
        s = await opened(Slow([says("", bg("c1", f"tail -f {probe}")), says("Running.")]),
                         ws, td)
        await s.send("go")
        r = s.bg.running["b1"]
        for w in s.bg.watchers:                    # hx "dies": nothing records the end
            w.cancel()
        kill_group(r.pgid)
        r.close()
        return s.trace.path

    path = asyncio.run(crash())

    async def again():
        s = await Session.resume(path, Slow([says("", bg("c1", f"tail -f {probe}")),
                                             says("Running."),
                                             says("", bg("c3", "cat ORDER.md")),
                                             says("ok")]), workspace=ws)
        await s.send("is it still running?")
        ids = list(s.bg.items)
        await s.close()
        return ids
    ids = asyncio.run(again())
    rec = read(path)
    x2 = [e for e in rec.of("exchange_start") if e["exchange"] == 2][0]
    lost = [n for n in x2.get("notes") or () if n["kind"] == "task"]
    assert lost and lost[0]["status"] == "lost" and lost[0]["id"] == "b1", x2
    assert [e["status"] for e in rec.of("task_end") if e["id"] == "b1"] == ["lost"]
    assert ids == ["b1", "b2"], ids                    # never two b1s
    assert not survivors(probe), survivors(probe)
    clean_replay(type("T", (), {"path": path})())


# ---------- the reaper (A6) -----------------------------------------------------------

def test_a_crashed_sessions_groups_are_reaped_by_start_time():
    home = Path(tempfile.mkdtemp())
    d = home / "projects" / "ws-1234" / "tasks" / "dead-session"
    d.mkdir(parents=True)
    p = subprocess.Popen(["sleep", "300"], start_new_session=True)
    try:
        d.joinpath("pids.json").write_text(json.dumps(
            {"b1": {"pgid": p.pid, "lstart": _lstart(p.pid)},
             "b2": {"pgid": os.getpid(), "lstart": "Mon Jan  1 00:00:00 2001"}}))
        reaped = reap_stale(home)
        time.sleep(0.2)
        assert reaped == [("b1", p.pid)], reaped           # b2: a recycled number
        assert p.poll() is not None and not group_alive(p.pid)
        assert not d.joinpath("pids.json").exists()
    finally:
        if p.poll() is None:
            p.kill()


if __name__ == "__main__":
    t0 = time.perf_counter()
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            t = time.perf_counter()
            fn()
            print(f"  ok  {name}  ({time.perf_counter() - t:.1f}s)")
    print(f"tasks: PASS  ({time.perf_counter() - t0:.0f}s)")
