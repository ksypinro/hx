"""M17 -- rewind (spec CKP-2, CKP-3, CKP-4, CKP-5, CMD-1; walkthrough sections
09-13, 19).

    stream-json   every action through the CLI's own test bed (CMD-1: commands
                  are messages): /rewind lists, then each mode acts; the files
                  on disk and the next request move as the mode says
    CKP-3         `bash: echo x > f` is in the "changed outside" list
    CKP-4         an edit made outside hx is skipped headless, overwritten with
                  --overwrite; a deleted scratch file asks nothing
    replay        random sessions with random rewinds replay identically; a
                  truncation one step short is caught (context_sha, section 10)
    state         read_at moves with the conversation; the note rides on the
                  next message; a rewind before quitting survives resume, and so
                  does the menu (CKP-5)

The scripted provider (replies by position) and the test bed. Free.
"""
from __future__ import annotations

import asyncio
import json
import random
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.trace import read                                     # noqa: E402
from evals.bed import Bed                                       # noqa: E402

THREE = [
    {"calls": [{"name": "write_file", "args": {"path": "a.txt", "content": "one\n"}}]},
    {"text": "made a"},
    {"calls": [{"name": "read_file", "args": {"path": "a.txt"}}]},
    {"calls": [{"name": "edit_file", "args": {"path": "a.txt", "old_text": "one",
                                               "new_text": "two"}}]},
    {"text": "changed a"},
    {"calls": [{"name": "write_file", "args": {"path": "sub/b.txt", "content": "bee\n"}}]},
    {"calls": [{"name": "bash", "args": {"cmd": "echo x > f"}}]},
    {"text": "made b"},
]


def _stream(*texts) -> str:
    return "\n".join(json.dumps({"type": "user", "text": t}) for t in texts) + "\n"


def _results(run, name="/rewind"):
    return [o for o in run.lines if o.get("type") == "command_result" and o["name"] == name]


def test_each_action_through_stream_json():
    bed = Bed(script=THREE)
    run = bed.run("-p", "--input-format", "stream-json", "--output-format", "stream-json",
                  "--permission-mode", "bypass",
                  stdin=_stream("make a", "change a", "make b", "/rewind", "/rewind 2 code",
                                "/rewind 3 conversation", "/rewind 2 both", "change a again"))
    assert run.code == 0, run.stderr
    lst, code, conv, both = _results(run)
    rows = lst["data"]["checkpoints"]
    assert [r["exchange"] for r in rows] == [3, 2, 1], rows
    assert rows[1]["files"] == ["a.txt", "sub/b.txt"] and rows[1]["outside"] == ["f"]
    # code: files back to #2; the conversation keeps all three exchanges
    assert code["ok"] and code["data"]["mode"] == "code" and "branch" not in code["data"]
    assert {r["path"] for r in code["data"]["restored"]} == {"a.txt", "sub/b.txt"}
    assert code["data"]["outside"] == ["f"]                     # CKP-3, through the CLI
    # conversation: back to before #3; the files stay
    assert conv["data"]["branch"] == 1 and conv["data"]["turn_after"] == 5
    # both: back to before #2 (a branch again); a.txt is "one" again
    assert both["data"]["branch"] == 2 and both["data"]["turn_after"] == 2
    assert (bed.ws / "a.txt").read_text() == "two\n"            # #4 changed it again
    rec = read(run.trace)
    assert [e["mode"] for e in rec.of("rewind")] == ["code", "conversation", "both"]
    assert [e["turn"] for e in rec.of("model_response")][-3:] == [3, 4, 5]   # positions repeat
    from core.replay import replay
    res = asyncio.run(replay(run.trace))
    assert res.ok, res.report()


def test_print_mode_refuses_branch_and_explains():
    bed = Bed(script=[{"text": "hi"}])
    run = bed.run("-p", "--input-format", "stream-json", "--output-format", "stream-json",
                  stdin=_stream("hello", "/branch try"))
    (r,) = _results(run, "/branch")
    assert not r["ok"] and "print mode" in r["text"]


def test_an_external_edit_is_skipped_headless_and_overwritten_on_request():
    """CKP-4's fixture, through a live stream-json process: the test edits a
    file behind hx's back between two commands."""
    bed = Bed(script=[
        {"calls": [{"name": "write_file", "args": {"path": "scratch.py", "content": "1\n"}},
                   {"name": "write_file", "args": {"path": "keep.txt", "content": "hx\n"}}]},
        {"text": "made"}])
    p = bed.start("-p", "--input-format", "stream-json", "--output-format", "stream-json",
                  "--permission-mode", "bypass")
    p.send({"type": "user", "text": "make files"})
    p.wait_for(lambda o: o.get("type") == "exchange_end")
    (bed.ws / "scratch.py").unlink()                     # bash rm: target is "absent" anyway
    (bed.ws / "keep.txt").write_text("the person's edit\n")
    p.send({"type": "user", "text": "/rewind 1 code"})
    first = p.wait_for(lambda o: o.get("type") == "command_result")
    p.send({"type": "user", "text": "/rewind 1 code --overwrite"})
    second = p.wait_for(lambda o: o.get("type") == "command_result" and o is not first)
    p.send({"type": "close"})
    run = p.finish()
    assert run.code == 0, run.stderr
    d = first["data"]
    assert d["skipped"] == ["keep.txt"] and d["unchanged"] == ["scratch.py"], d
    assert "skipped" in first["text"]
    assert second["data"]["restored"] == [{"path": "keep.txt", "blob": None}], second["data"]
    assert not (bed.ws / "keep.txt").exists()


# ---------- the engine, directly --------------------------------------------------

def _script(td: Path, turns) -> str:
    sp = td / "s.json"
    sp.write_text(json.dumps({"turns": turns}))
    return str(sp)


async def _open(td: Path, turns, files=None):
    from core.model import build
    from core.permissions import Permissions
    from core.session import Session
    from core.trace import Trace
    ws = td / "ws"
    ws.mkdir(exist_ok=True)
    for k, v in (files or {}).items():
        (ws / k).write_text(v)
    m = build("script", _script(td, turns))
    trace = Trace(root=str(td / "traces"), model=m.name)
    s = await Session.open(ws, m, trace, env=None, permissions=Permissions.builtin("bypass"),
                           checkpoints=True)
    return s, trace, m, ws


def cycle(n: int = 60) -> list[dict]:
    """Replies by position: two calls, then an answer, over and over. The
    calls touch a few files, read before edit, and run bash now and then."""
    out = []
    for i in range(n):
        f = f"f{i % 4}.txt"
        if i % 3 == 0:
            out.append({"calls": [{"name": "write_file", "args": {"path": f, "content": f"v{i}\n"}}]})
        elif i % 3 == 1:
            out.append({"calls": [
                {"name": "read_file", "args": {"path": f"f{(i - 1) % 4}.txt"}},
                {"name": "edit_file", "args": {"path": f"f{(i - 1) % 4}.txt",
                                               "old_text": f"v{i - 1}", "new_text": f"w{i}"}},
                {"name": "bash", "args": {"cmd": f"echo {i} > out{i % 2}.log"}}]})
        else:
            out.append({"text": f"done {i}"})
    return out


def test_random_rewinds_replay_identically():
    from core.replay import replay
    from core.session import REWIND_MODES

    async def one(seed: int):
        rnd = random.Random(seed)
        td = Path(tempfile.mkdtemp(prefix="hx-rw-"))
        s, trace, _, ws = await _open(td, cycle())
        ops = []
        for k in range(rnd.randint(4, 9)):
            if s.exchange and rnd.random() < 0.35:
                to = rnd.choice(s.path) if s.path else None
                if to is None:
                    continue
                mode = rnd.choice(REWIND_MODES)
                await s.rewind(to, mode)
                ops.append(f"rewind {to} {mode}")
            else:
                await s.send(f"message {k}")
                ops.append("send")
        if rnd.random() < 0.3 and s.path:
            await s.rewind(rnd.choice(s.path), "both")           # a rewind, then quit
            ops.append("rewind+quit")
        history = [repr(x) for x in s.history]
        await s.close()
        res = await replay(trace.path)
        assert res.ok, (seed, ops, res.report())
        return trace.path, history
    for seed in range(int(__import__("os").environ.get("HX_RW_SEEDS", "25"))):
        asyncio.run(one(seed))


def _mutated_replay(mutate) -> "object":
    """Record a session whose live conversation state is captured wrongly by
    `mutate`, then replay it with the right code."""
    from core import session as S
    from core.replay import replay
    real = S.Session._state_now

    def wrong(self, n, text):
        st = real(self, n, text)
        return S.ConversationState(st.exchange, st.prompt, mutate(st.history), st.read_at,
                                   st.anchor, st.ledger, st.facts, st.requests)

    async def go():
        td = Path(tempfile.mkdtemp(prefix="hx-rw-"))
        S.Session._state_now = wrong
        try:
            s, trace, _, _ = await _open(td, cycle())
            for k in range(3):
                await s.send(f"message {k}")
            await s.rewind(3, "both")
            await s.send("again")
            await s.close()
        finally:
            S.Session._state_now = real
        return await replay(trace.path)
    return asyncio.run(go())


def test_a_wrong_truncation_is_caught():
    """Section 10's two mutations. One step short changes the turn count, and
    replay's turn keys notice. A dropped user message changes no position at
    all: only the per-request context_sha comparison sees it."""
    from core.protocol import UserStep
    short = _mutated_replay(lambda h: h[:-1] if len(h) > 1 else h)
    assert not short.ok, "one step short replayed as identical"

    def drop_message(h):
        i = next((k for k, x in enumerate(h) if k > 0 and isinstance(x, UserStep)), None)
        return h if i is None else h[:i] + h[i + 1:]
    dropped = _mutated_replay(drop_message)
    assert not dropped.ok, "a dropped message replayed as identical"
    assert dropped.divergences[0].kind == "context", dropped.report()


def test_read_at_moves_with_the_conversation():
    """Section 09's table: the precondition stays true after all three."""
    turns = [{"calls": [{"name": "read_file", "args": {"path": "a.txt"}}]}, {"text": "read"},
             {"calls": [{"name": "edit_file", "args": {"path": "a.txt", "old_text": "one",
                                                        "new_text": "two"}}]}, {"text": "edited"}]

    async def go(mode: str):
        td = Path(tempfile.mkdtemp(prefix="hx-rw-"))
        s, trace, _, ws = await _open(td, turns, {"a.txt": "one\n"})
        await s.send("read a")
        await s.send("edit a")
        await s.rewind(2, mode)
        r = await s.layer.edit_file("a.txt", "o", "0")
        await s.close()
        return r
    both, conv, code = (asyncio.run(go(m)) for m in ("both", "conversation", "code"))
    assert both.ok, both                          # files and memory both at #2: allowed
    assert conv.error_kind == "stale", conv       # remembers "one", disk says "two"
    assert code.error_kind == "stale", code       # remembers "two", disk says "one"


def test_the_note_rides_on_the_next_message_and_replays():
    from core.protocol import UserStep
    from core.replay import replay

    async def go():
        td = Path(tempfile.mkdtemp(prefix="hx-rw-"))
        s, trace, _, ws = await _open(td, THREE)
        for t in ("make a", "change a", "make b"):
            await s.send(t)
        ev = await s.rewind(2, "code")
        assert s.pending_note and "a.txt" in s.pending_note and "f" in s.pending_note
        await s.send("look again")
        last = [x for x in s.history if isinstance(x, UserStep)][-1]
        await s.close()
        return trace.path, last.text
    path, text = asyncio.run(go())
    assert text.startswith("[hx: the user restored files to how they were at checkpoint #2")
    assert text.endswith("look again")
    rec = read(path)
    x = [e for e in rec.of("exchange_start") if e["exchange"] == 4][0]
    assert x["text"] == "look again" and x["attached"][0]["kind"] == "rewind_note"
    assert asyncio.run(replay(path)).ok


def test_controls_wait_and_bad_targets_are_refused():
    async def go():
        td = Path(tempfile.mkdtemp(prefix="hx-rw-"))
        s, trace, _, ws = await _open(td, THREE)
        await s.send("make a")
        for bad in ((7, "both"), (1, "sideways")):
            try:
                await s.rewind(*bad)
                raise AssertionError(f"{bad} was accepted")
            except ValueError:
                pass
        await s.rewind(1, "both")
        try:
            await s.rewind(1, "both")                   # #1 left the path with the rewind
            raise AssertionError("rewound to a checkpoint no longer on the path")
        except ValueError:
            pass
        await s.close()
    asyncio.run(go())


def test_checkpoints_survive_resume():
    """CKP-5: the same menu after a restart -- the conversation half rebuilt by
    replay, the file half loaded from disk -- and a rewind made just before
    quitting comes back."""
    from core.model import build
    from core.permissions import Permissions
    from core.session import Session

    async def go():
        td = Path(tempfile.mkdtemp(prefix="hx-rw-"))
        s, trace, m, ws = await _open(td, THREE)
        for t in ("make a", "change a", "make b"):
            await s.send(t)
        await s.rewind(3, "conversation")              # then quit
        before = [(r["exchange"], r["prompt"], r["files"], r["outside"]) for r in s.checkpoint_list()]
        hist = [repr(x) for x in s.history]
        await s.close()
        r = await Session.resume(trace.path, build("script", _script(td, THREE)), workspace=ws,
                                 permissions=Permissions.builtin("bypass"))
        after = [(x["exchange"], x["prompt"], x["files"], x["outside"]) for x in r.checkpoint_list()]
        assert [repr(x) for x in r.history] == hist
        assert r.checkpoints is not None and r.branch == 1
        ev = await r.rewind(2, "both")                 # code from disk, after the restart
        assert (ws / "a.txt").read_text() == "one\n" and ev["outside"] == ["f"], ev
        await r.close()
        return before, after
    before, after = asyncio.run(go())
    assert before == after, (before, after)


if __name__ == "__main__":
    t_all = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        print(f"  ok  {name}")
    print(f"rewind: PASS  ({time.monotonic() - t_all:.1f}s)")
