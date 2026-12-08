"""M17 -- fork (spec SES-7; walkthrough section 14).

    parent      unchanged by hash: before the fork, after it, and after the
                fork has run more exchanges (SES-7's acceptance check)
    reference   the fork's trace names its parent, and its prefix IS the
                parent's bytes (events_sha256)
    alone       a fork replays with its parent deleted (self-contained, R8)
    code        a fork can rewind its files to a checkpoint from before the fork
    usage       --fork-session alone is exit 2; a fork never inherits a name

The test bed and the scripted provider. Free.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.trace import read                                     # noqa: E402
from evals.bed import Bed                                       # noqa: E402

SCRIPT = [
    {"calls": [{"name": "write_file", "args": {"path": "a.txt", "content": "one\n"}}]},
    {"text": "made a"},
    {"calls": [{"name": "read_file", "args": {"path": "a.txt"}}]},
    {"calls": [{"name": "edit_file", "args": {"path": "a.txt", "old_text": "one",
                                               "new_text": "two"}}]},
    {"text": "changed a"},
    {"text": "more"},
]


def sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def _stream(*texts) -> str:
    return "\n".join(json.dumps({"type": "user", "text": t}) for t in texts) + "\n"


def test_the_parent_is_unchanged_by_hash_and_the_fork_names_it():
    bed = Bed(script=SCRIPT)
    first = bed.run("-p", "--output-format", "json", "--permission-mode", "bypass",
                    "--name", "main", "make a")
    assert first.code == 0, first.stderr
    parent = first.trace
    before = sha(parent)
    fork = bed.run("-p", "--input-format", "stream-json", "--output-format", "stream-json",
                   "--permission-mode", "bypass", "-r", parent.stem, "--fork-session",
                   "--name", "try", stdin=_stream("change a", "and more", "/rename try-2"))
    assert fork.code == 0, fork.stderr
    assert sha(parent) == before                         # after the fork ran three exchanges
    assert fork.trace != parent and fork.trace.parent == parent.parent
    head = json.loads(fork.trace.read_text().splitlines()[0])
    raw = parent.read_bytes()
    events = raw.partition(b"\n")[2]
    assert head["fork_of"]["session"] == parent.stem
    assert head["fork_of"]["parent_sha256"] == before
    assert head["fork_of"]["events_sha256"] == hashlib.sha256(events).hexdigest()
    n = head["fork_of"]["events"]
    copied = fork.trace.read_bytes().partition(b"\n")[2].splitlines(keepends=True)[:n]
    assert b"".join(copied) == events                    # byte for byte
    rec = read(fork.trace)
    (forked,) = rec.of("session_forked")
    assert forked["name"] == "try" and forked["session"] == parent.stem
    from core import store
    rows = {r["id"]: r for r in store_listing(bed)}
    assert rows[fork.trace.stem]["name"] == "try-2" and rows[parent.stem]["name"] == "main"
    assert rows[fork.trace.stem]["fork_of"]["session"] == parent.stem


def store_listing(bed: Bed) -> list[dict]:
    import os
    saved = os.environ.get("HX_HOME")
    os.environ["HX_HOME"] = str(bed.home)
    try:
        from core import store
        return store.listing(bed.ws)
    finally:
        if saved is None:
            os.environ.pop("HX_HOME", None)
        else:
            os.environ["HX_HOME"] = saved


def test_a_fork_replays_with_its_parent_deleted():
    from core.replay import replay
    bed = Bed(script=SCRIPT)
    first = bed.run("-p", "--output-format", "json", "--permission-mode", "bypass", "make a")
    fork = bed.run("-p", "--output-format", "json", "--permission-mode", "bypass",
                   "-r", first.trace.stem, "--fork-session", "change a")
    assert fork.code == 0, fork.stderr
    first.trace.unlink()
    res = asyncio.run(replay(fork.trace))
    assert res.ok, res.report()


def test_a_fork_can_restore_code_from_before_the_fork():
    from core import store
    from core.model import build
    from core.permissions import Permissions
    from core.session import Session
    from core.trace import Trace

    async def go():
        td = Path(tempfile.mkdtemp(prefix="hx-fork-"))
        import os
        os.environ["HX_HOME"] = str(td / "home")
        ws = td / "ws"
        ws.mkdir()
        sp = td / "s.json"
        sp.write_text(json.dumps({"turns": SCRIPT}))
        trace = Trace(root=store.project_dir(ws), lock=True, model="script")
        s = await Session.open(ws, build("script", str(sp)), trace, env=None,
                               permissions=Permissions.builtin("bypass"), checkpoints=True)
        await s.send("make a")
        await s.send("change a")
        await s.close()
        before = sha(trace.path)
        path = store.fork(trace.path, ws, name="experiment")
        f = await Session.resume(path, build("script", str(sp)), workspace=ws,
                                 permissions=Permissions.builtin("bypass"))
        assert f.name == "experiment" and f.checkpoints is not None
        ev = await f.rewind(2, "code")
        assert (ws / "a.txt").read_text() == "one\n", ev
        await f.close()
        assert sha(trace.path) == before
    import os
    saved = os.environ.get("HX_HOME")
    try:
        asyncio.run(go())
    finally:
        if saved is None:
            os.environ.pop("HX_HOME", None)
        else:
            os.environ["HX_HOME"] = saved


def test_fork_session_needs_a_session_and_names_are_checked():
    bed = Bed(script=[{"text": "hi"}])
    r = bed.run("-p", "--fork-session", "hello")
    assert r.code == 2 and "nothing to fork" in r.stderr, r.stderr
    r = bed.run("-p", "--name", "1796012209-a41c3e", "hello")
    assert r.code == 2 and "looks like a session id" in r.stderr, r.stderr


if __name__ == "__main__":
    t_all = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        print(f"  ok  {name}")
    print(f"fork: PASS  ({time.monotonic() - t_all:.1f}s)")
