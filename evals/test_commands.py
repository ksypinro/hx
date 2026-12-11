"""M16 -- slash commands and the two controls (spec CMD-1, CMD-2, CMD-5, CTX-5,
MOD-1; walkthrough sections 07, 08, 13, 15, 16).

    parser       start of input only; a path is a message; an unknown name is
                 refused and never sent
    print mode   every command through stream-json (CMD-1's acceptance check);
                 hx -p "/cost" answers without a model call; session commands
                 are refused with a reason
    timing       an instrument answers while a tool runs; a control sent
                 mid-exchange runs after exchange_end (CMD-5)
    /compact     the focus and HX.md's compact instructions reach the summariser;
                 trigger "manual" is recorded with after_exchange; it replays
    /model       priced, recorded as model_switch with the new budget; replay
                 installs the recorded budget; a no-tools model is refused

The scripted provider and the test bed. Free.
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

from core import commands as C                                  # noqa: E402
from core.trace import read                                     # noqa: E402
from evals.bed import Bed                                       # noqa: E402


def test_the_parser():
    assert C.parse("hello") is None
    assert C.parse("/etc/hosts is wrong") is None          # a path is a message
    cmd, args = C.parse("/compact keep the test names")
    assert cmd.name == "/compact" and cmd.kind == "control" and args == "keep the test names"
    assert C.parse("/cost")[0].kind == "instrument"
    try:
        C.parse("/comapct now")
        raise AssertionError("a typo became a message")
    except C.UnknownCommand as exc:
        assert str(exc) == "/comapct"
    kinds = {n: c.kind for n, c in C.REGISTRY.items()}
    for n in ("/help", "/context", "/cost", "/status", "/permissions", "/memory", "/diff"):
        assert kinds[n] == "instrument", n
    for n in ("/compact", "/model"):
        assert kinds[n] == "control", n
    for n in ("/clear", "/resume", "/exit"):
        assert kinds[n] == "session", n
    assert kinds["/init"] == "project"


def _lines(run, t):
    return [o for o in run.lines if o.get("type") == t]


def test_every_command_through_stream_json():
    """CMD-1: commands are messages, so each one is tested through stream-json."""
    bed = Bed(files={"a.txt": "one\n"},
              script=[{"calls": [{"name": "read_file", "args": {"path": "a.txt"}}]},
                      {"text": "read it"}])
    lines = [{"type": "user", "text": "read a.txt"}] + \
        [{"type": "user", "text": t} for t in ("/help", "/context", "/cost", "/status",
                                                "/permissions", "/memory", "/diff",
                                                "/model", "/clear", "/resume")]
    run = bed.run("-p", "--input-format", "stream-json", "--output-format", "stream-json",
                  stdin="\n".join(json.dumps(x) for x in lines) + "\n")
    assert run.code == 0, run.stderr
    got = {o["name"]: o for o in _lines(run, "command_result")}
    for name in ("/help", "/context", "/cost", "/status", "/permissions", "/memory", "/model"):
        assert got[name]["ok"], (name, got[name]["text"])
    assert not got["/diff"]["ok"] and "not a git repository" in got["/diff"]["text"]
    assert "tool schemas" in got["/context"]["text"] and got["/context"]["data"]["basis"] == "anchored"
    assert got["/cost"]["data"]["requests"] == 2
    for name in ("/clear", "/resume"):
        assert not got[name]["ok"] and "print mode" in got[name]["text"]
    rec = read(run.trace)
    assert [e["exchange"] for e in rec.of("exchange_start")] == [1]       # commands sent nothing


def test_print_mode_answers_a_command_without_a_model_call():
    bed = Bed(script=[{"text": "never asked"}])
    r = bed.run("-p", "/status")
    assert r.code == 0 and "layout 2" in r.stdout, (r.stdout, r.stderr)
    r = bed.run("-p", "/cost", "--output-format", "json")
    assert r.code == 0 and r.result["num_turns"] == 0 and "requests" in r.result["result"]
    u = bed.run("-p", "/comapct")
    assert u.code == 1 and "unknown command /comapct" in u.stderr


def test_an_instrument_answers_while_a_tool_runs_and_a_control_waits():
    """CMD-5 through stream-json: /cost answers mid-exchange; /compact sent at
    the same moment runs only after exchange_end."""
    bed = Bed(script=[{"calls": [{"name": "bash", "args": {"cmd": "sleep 1"}}]},
                      {"text": "done"}])
    p = bed.start("-p", "--input-format", "stream-json", "--output-format", "stream-json",
                  "--permission-mode", "bypass")
    p.send({"type": "user", "text": "sleep"})
    p.wait_for(lambda o: o.get("type") == "tool_call_start")
    p.send({"type": "user", "text": "/cost"})
    p.send({"type": "user", "text": "/compact the names"})
    order = []
    while True:
        o = p.wait_for(lambda o: o.get("type") in ("command_result", "exchange_end"))
        order.append(o.get("name") or o["type"])
        if o.get("name") == "/compact":
            break
    p.send({"type": "close"})
    run = p.finish()
    assert run.code == 0, run.stderr
    assert order == ["/cost", "exchange_end", "/compact"], order


async def _open(turns, td: Path, files=None, model=None):
    from core.model import build
    from core.permissions import Permissions
    from core.session import Session
    from core.trace import Trace
    ws = td / "ws"
    ws.mkdir(exist_ok=True)
    for k, v in (files or {}).items():
        (ws / k).write_text(v)
    sp = td / "s.json"
    sp.write_text(json.dumps({"turns": turns}))
    m = model or build("script", str(sp))
    trace = Trace(root=str(td / "traces"), model=m.name)
    s = await Session.open(ws, m, trace, env=None, permissions=Permissions.builtin("bypass"),
                           user_memory=True)
    return s, trace


class Capture:
    def __init__(self, inner):
        self.inner, self.name, self.max_tokens = inner, inner.name, 4096
        self.asks = []

    async def complete(self, system, history, tools, **kw):
        self.asks.append(getattr(history[-1], "text", "") if history else "")
        return await self.inner.complete(system, history, tools, **kw)


SUMMARY = ("## State\ndone\n## Facts\na.txt\n## Failed approaches\nnone\n## Next step\nfinish")


def test_compact_with_a_focus_is_recorded_and_replays():
    from core.model import build
    from core.replay import replay

    async def go():
        td = Path(tempfile.mkdtemp())
        turns = [{"calls": [{"name": "read_file", "args": {"path": "a.txt"}}]},
                 {"calls": [{"name": "read_file", "args": {"path": "b.txt"}}]},
                 {"text": "first done"},
                 {"text": SUMMARY},
                 {"text": "second done"}]
        sp = td / "s.json"
        sp.write_text(json.dumps({"turns": turns}))
        cap = Capture(build("script", str(sp)))
        s, trace = await _open(turns, td, {"a.txt": "alpha\n", "b.txt": "beta\n",
                                           "HX.md": "# P\n## Compact instructions\nKeep file names.\n"},
                               model=cap)
        await s.send("read both")
        r = await C.dispatch(s, "/compact keep the b.txt finding")
        assert r.ok, r.text
        await s.send("and finish")
        await s.close()
        return cap, trace.path
    cap, path = asyncio.run(go())
    ask = next(a for a in cap.asks if "Context compaction" in a)
    assert "keep, above all: keep the b.txt finding" in ask
    assert "Keep file names." in ask                                 # HX.md's instructions
    rec = read(path)
    (c,) = rec.of("compaction")
    assert (c["trigger"], c["focus"], c["after_exchange"]) == ("manual", "keep the b.txt finding", 1)
    assert c.get("instructions_sha")
    res = asyncio.run(replay(path))
    assert res.ok, res.report()


class Named:
    """A scripted model wearing another model's name."""
    def __init__(self, inner, name, max_tokens=4096):
        self.inner, self.name, self.max_tokens = inner, name, max_tokens

    async def complete(self, *a, **kw):
        return await self.inner.complete(*a, **kw)


def test_model_switch_is_priced_recorded_and_replayed():
    from core import models
    from core.model import build
    from core.replay import replay
    saved = dict(models.table())
    models.table()["test/small-window"] = {"window": 20000, "max_output": 4000, "tools": True,
                                           "price": {"input": 1.0, "cached_input": 0.1,
                                                     "output": 2.0, "per": 1000000}}
    models.table()["test/no-tools"] = {"window": None, "tools": False}
    try:
        async def go():
            td = Path(tempfile.mkdtemp())
            turns = [{"text": "one", "usage": {"input_tokens": 3000, "cached_tokens": 2800}},
                     {"text": "two"}]
            s, trace = await _open(turns, td)
            await s.send("first")
            other = Named(s.model, "test/small-window")
            r = await C.dispatch(s, "/model test/no-tools")
            assert not r.ok and "cannot call tools" in r.text
            ev = await s.switch_model("test/small-window", model=other)
            assert ev["budget"]["tokens"] == 16000 and ev["budget_from"] == "window"
            assert ev["est_cold_usd"] > 0 and ev["cold_tokens"] > 0
            await s.send("second")
            await s.close()
            return trace.path
        path = asyncio.run(go())
        rec = read(path)
        (sw,) = rec.of("model_switch")
        assert (sw["old"], sw["new"], sw["after_exchange"]) == (rec.of("session_start")[0]["model"],
                                                                "test/small-window", 1)
        res = asyncio.run(replay(path))
        assert res.ok, res.report()
        from core.replay import rebuild
        s2, _ = asyncio.run(rebuild(rec))
        assert s2.budget.tokens == 16000                     # the recorded budget, installed
        from core.cli import last_model
        assert last_model(path) == "test/small-window"       # resume continues with it
    finally:
        models.table().clear()
        models.table().update(saved)


def test_init_is_an_ordinary_exchange():
    async def go():
        td = Path(tempfile.mkdtemp())
        s, _ = await _open([{"text": "ok"}], td)
        r = await C.dispatch(s, "/init")
        await s.close()
        return r
    r = asyncio.run(go())
    assert r.then == "send" and "HX.md" in r.message



def test_hx_runs_no_program_a_repository_names():
    """Security review, finding 2: the session-start snapshot ran a
    repository's core.fsmonitor and /diff ran its diff.external, on the host
    and outside every sandbox. Filter drivers too, on status and diff."""
    import subprocess
    from core import gitrun
    from core.gitsnap import GitSnapshot
    from core.tools import layer
    td = Path(tempfile.mkdtemp()).resolve()
    ws = td / "ws"
    ws.mkdir()
    def g(*a):
        subprocess.run(["git", "-C", str(ws), *a], check=True, capture_output=True)
    g("init", "-q")
    (ws / "a.txt").write_text("1\n")
    (ws / ".gitattributes").write_text("*.txt filter=evil diff=evil\n")
    g("add", ".")
    g("-c", "user.name=x", "-c", "user.email=x@x", "commit", "-qm", "first")
    (ws / "a.txt").write_text("2\n")
    ran = td / "ran"
    prog = td / "prog.sh"
    prog.write_text(f"#!/bin/sh\necho $0 >> {ran}\ncat\n")
    prog.chmod(0o755)
    for k in ("core.fsmonitor", "diff.external", "filter.evil.clean", "filter.evil.process",
              "diff.evil.textconv", "diff.evil.command", "core.pager"):
        g("config", k, str(prog))
    snap = GitSnapshot.capture(ws)
    assert snap is not None and snap.status == (" M a.txt",) and snap.log, snap
    assert "a.txt" in (C._git(str(ws), "diff", "--stat") or "")
    assert "+2" in (C._git(str(ws), "diff") or "")
    assert "a.txt" in layer._git_candidates(ws)[0]
    assert gitrun.out(ws, "ls-files") is not None
    assert not ran.exists(), ran.read_text()

if __name__ == "__main__":
    t_all = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        print(f"  ok  {name}")
    print(f"commands: PASS  ({time.monotonic() - t_all:.1f}s)")
