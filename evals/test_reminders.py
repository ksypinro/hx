"""M18 -- the file-changed reminder (spec CTX-7; walkthrough section 14).

    between       a file the agent read, edited by someone else between two
                  messages, is named on the next message -- exactly that line,
                  recorded as exchange_start.notes
    during        a file the agent's own bash rewrote during an exchange is not
                  named (measurement 9: the baseline is the exchange's END)
    once          the reminder is said once; a touch that changes no byte is
                  not a change
    replay        the note comes back from the record, byte for byte
    resume        a resumed session has read nothing yet (M11): nothing to say

The scripted provider and real files. Free.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.trace import read                                      # noqa: E402


def c(tool, /, **args):
    return {"name": tool, "args": args}


async def _open(td: Path, turns, files):
    from core.model import build
    from core.permissions import Permissions
    from core.session import Session
    from core.trace import Trace
    ws = td / "ws"
    ws.mkdir(exist_ok=True)
    for k, v in files.items():
        (ws / k).parent.mkdir(parents=True, exist_ok=True)
        (ws / k).write_text(v)
    sp = td / "s.json"
    sp.write_text(json.dumps({"turns": turns}))
    m = build("script", str(sp))
    tr = Trace(root=str(td / "traces"), model=m.name)
    s = await Session.open(ws, m, tr, env=None, permissions=Permissions.builtin("bypass"))
    return s, tr, ws


def _users(s) -> list[str]:
    from core.protocol import UserStep
    return [x.text for x in s.history if isinstance(x, UserStep)]


def test_an_edit_between_messages_is_named_once():
    from core.replay import replay
    from core.session import FILES_CHANGED
    td = Path(tempfile.mkdtemp(prefix="hx-rem-"))

    async def go():
        s, tr, ws = await _open(td, [
            {"calls": [c("read_file", path="src/report.py"), c("read_file", path="b.py")]},
            {"text": "read them"}, {"text": "two"}, {"text": "three"}],
            {"src/report.py": "x = 1\n", "b.py": "y = 1\n"})
        await s.send("read")
        (ws / "src" / "report.py").write_text("x = 2\n")       # the person's editor
        os.utime(ws / "b.py")                                   # a touch: no byte changed
        await s.send("tidy it")
        await s.send("and again")
        users = _users(s)
        await s.close()
        return users, tr
    users, tr = asyncio.run(go())
    line = FILES_CHANGED.format(paths="src/report.py")
    assert users == ["read", f"{line}\n\ntidy it", "and again"], users
    notes = [e.get("notes") for e in read(tr.path).of("exchange_start")]
    assert notes == [None, [{"kind": "files_changed", "paths": ["src/report.py"]}], None]
    res = asyncio.run(replay(tr.path))                       # the note, from the record
    assert res.ok, res.report()


def test_a_deleted_file_is_named():
    td = Path(tempfile.mkdtemp(prefix="hx-rem-"))

    async def go():
        s, tr, ws = await _open(td, [{"calls": [c("read_file", path="a.py")]},
                                     {"text": "ok"}, {"text": "two"}], {"a.py": "x\n"})
        await s.send("read")
        (ws / "a.py").unlink()
        await s.send("next")
        await s.close()
        return tr
    tr = asyncio.run(go())
    assert read(tr.path).of("exchange_start")[1]["notes"] == \
        [{"kind": "files_changed", "paths": ["a.py"]}]


def test_the_agents_own_command_is_not_someone_else():
    td = Path(tempfile.mkdtemp(prefix="hx-rem-"))

    async def go():
        s, tr, ws = await _open(td, [
            {"calls": [c("read_file", path="a.txt")]},
            {"calls": [c("bash", cmd="echo changed > a.txt")]},
            {"text": "done"}, {"text": "two"}], {"a.txt": "one\n"})
        await s.send("read, then rewrite it")
        assert (ws / "a.txt").read_text() == "changed\n"
        await s.send("next")
        users = _users(s)
        await s.close()
        return users, tr
    users, tr = asyncio.run(go())
    assert users == ["read, then rewrite it", "next"], users
    assert all("notes" not in e for e in read(tr.path).of("exchange_start"))


def test_a_resumed_session_reminds_of_nothing():
    from core.model import build
    from core.permissions import Permissions
    from core.session import Session
    td = Path(tempfile.mkdtemp(prefix="hx-rem-"))

    async def go():
        s, tr, ws = await _open(td, [{"calls": [c("read_file", path="a.py")]},
                                     {"text": "ok"}, {"text": "two"}], {"a.py": "x\n"})
        await s.send("read")
        await s.close()
        r = await Session.resume(tr.path, build("script", str(td / "s.json")), workspace=ws,
                                 permissions=Permissions.builtin("bypass"))
        (ws / "a.py").write_text("y\n")
        await r.send("next")
        users = _users(r)
        await r.close()
        return users
    users = asyncio.run(go())
    assert users[-1] == "next", users


def test_the_check_is_cheap():
    """Measurement 10: a stat per file read, a hash only when stat moved."""
    from core.session import Notes
    td = Path(tempfile.mkdtemp(prefix="hx-rem-"))
    paths = []
    for i in range(50):
        p = td / f"f{i}.py"
        p.write_text("x = 1\n" * 200)
        paths.append(p)

    class _Layer:
        read_at = {p: "" for p in paths}

        def _rel(self, p):
            return p.name

    class _S:
        layer, mode_told = _Layer(), None
        permissions = type("P", (), {"mode": "default"})()
    n = Notes(_S())
    n.settle()
    t0 = time.perf_counter()
    assert n.mode_and_files() == []        # M19: take() is async (hooks); this is its stat part
    assert time.perf_counter() - t0 < 0.05


if __name__ == "__main__":
    t_all = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        print(f"  ok  {name}")
    print(f"reminders: PASS  ({time.monotonic() - t_all:.1f}s)")
