"""M22 -- TOOL-1's contracts, each pinned once (spec TOOL-1; walkthrough M22
section 07, the audit's finding).

The M2 contracts were tested where they were built (evals/test_smoke.py), but
the audit found four of TOOL-1's clauses with no test of their own: read_file's
offset and limit and its long-line cap, edit_file's unique match and
replace_all, and write_file's "must read before overwriting an existing file",
which hx never enforced. M22 adds that rule to CLI sessions only: the Gym's
tools do not move (D1), so the default layer, and so the Gym, keep M2's write.
"""
from __future__ import annotations

import asyncio
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.tools import ToolLayer  # noqa: E402
from core.tools.layer import MAX_LINE  # noqa: E402
from evals.fake_model import call  # noqa: E402


def go(fn):
    with tempfile.TemporaryDirectory() as td:
        return asyncio.run(fn(Path(td)))


def test_read_file_numbers_offsets_limits_and_cuts_long_lines():
    async def body(ws):
        layer = ToolLayer(ws)
        (ws / "f.txt").write_text("\n".join(f"line {i}" for i in range(1, 11)) + "\n"
                                  + "x" * (MAX_LINE + 50) + "\n")
        r = await layer.run(call("c", "read_file", path="f.txt", offset=3, limit=2))
        assert r.ok and r.truncated
        assert r.output.splitlines()[:2] == ["     4| line 4", "     5| line 5"], r.output
        assert "offset=5" in r.output                  # the next call, with the arithmetic done
        r = await layer.run(call("c", "read_file", path="f.txt", offset=10))
        assert "[long line cut]" in r.output and len(r.output.splitlines()[0]) < MAX_LINE + 40
        r = await layer.run(call("c", "read_file", path="f.txt", offset=99))
        assert not r.ok and r.error_kind == "bad_offset"
    go(body)


def test_edit_file_needs_one_match_unless_replace_all():
    async def body(ws):
        layer = ToolLayer(ws)
        (ws / "a.py").write_text("x = 1\nx = 1\ny = 2\n")
        await layer.run(call("c", "read_file", path="a.py"))
        r = await layer.run(call("c", "edit_file", path="a.py", old_text="x = 1", new_text="x = 2"))
        assert not r.ok and (ws / "a.py").read_text() == "x = 1\nx = 1\ny = 2\n", r
        r = await layer.run(call("c", "edit_file", path="a.py", old_text="z = 0", new_text="z"))
        assert not r.ok
        r = await layer.run(call("c", "edit_file", path="a.py", old_text="x = 1",
                                 new_text="x = 2", replace_all=True))
        assert r.ok and (ws / "a.py").read_text() == "x = 2\nx = 2\ny = 2\n", r
    go(body)


def test_write_file_over_an_existing_file_needs_a_current_read_in_the_cli():
    async def body(ws):
        layer = ToolLayer(ws)
        layer.overwrite_needs_read = True              # what Session.open sets for a profile
        (ws / "a.txt").write_text("theirs\n")
        r = await layer.run(call("c", "write_file", path="a.txt", content="mine\n"))
        assert not r.ok and r.error_kind == "unread" and (ws / "a.txt").read_text() == "theirs\n"
        await layer.run(call("c", "read_file", path="a.txt"))
        (ws / "a.txt").write_text("changed under it\n")
        r = await layer.run(call("c", "write_file", path="a.txt", content="mine\n"))
        assert not r.ok and r.error_kind == "stale"
        await layer.run(call("c", "read_file", path="a.txt"))
        r = await layer.run(call("c", "write_file", path="a.txt", content="mine\n"))
        assert r.ok and (ws / "a.txt").read_text() == "mine\n"
        r = await layer.run(call("c", "write_file", path="a.txt", content="again\n"))
        assert r.ok, "its own write must count as a read"
        r = await layer.run(call("c", "write_file", path="new/b.txt", content="b\n"))
        assert r.ok, "a new file needs no read"
    go(body)


def test_the_gym_keeps_m2s_write():
    async def body(ws):
        layer = ToolLayer(ws)                          # the default: the Gym's layer
        (ws / "a.txt").write_text("theirs\n")
        r = await layer.run(call("c", "write_file", path="a.txt", content="mine\n"))
        assert r.ok and (ws / "a.txt").read_text() == "mine\n"
    go(body)


def test_a_cli_session_turns_the_rule_on_and_the_gym_does_not():
    import json
    from core.model import build
    from core.permissions import Permissions
    from core.profile import Profile
    from core.session import Session
    from core.trace import Trace

    async def body(ws):
        sp = ws.parent / f"{ws.name}-s.json"
        sp.write_text(json.dumps({"turns": [{"text": "ok"}]}))
        out = []
        for profile in (None, Profile(bare=True, mode="bypassPermissions")):
            m = build("script", str(sp))
            s = await Session.open(ws, m, Trace(root=str(ws.parent / f"{ws.name}-t"), model=m.name),
                                   env=None, permissions=Permissions.builtin("bypass"),
                                   profile=profile)
            out.append(s.layer.overwrite_needs_read)
            await s.close()
        return out
    assert go(body) == [False, True]



def test_an_edit_changes_only_the_bytes_it_replaces():
    """read_file shows CRLF as LF and a Latin-1 byte as U+FFFD; an edit used
    to write that decoded text back -- every line ending, and the byte, changed
    by a one-word edit that reported success."""
    async def body(ws):
        layer = ToolLayer(ws)
        (ws / "crlf.txt").write_bytes(b"one\r\ntwo\r\nthree\r\n")
        await layer.run(call("c", "read_file", path="crlf.txt"))
        r = await layer.run(call("c", "edit_file", path="crlf.txt", old_text="two", new_text="TWO"))
        assert r.ok and (ws / "crlf.txt").read_bytes() == b"one\r\nTWO\r\nthree\r\n"
        r = await layer.run(call("c", "edit_file", path="crlf.txt",          # spans a line: CRLF kept
                                 old_text="TWO\nthree", new_text="2\n3\n4"))
        assert r.ok and (ws / "crlf.txt").read_bytes() == b"one\r\n2\r\n3\r\n4\r\n", r.output
        (ws / "mixed.txt").write_bytes(b"a\r\nb\nc\n")
        await layer.run(call("c", "read_file", path="mixed.txt"))
        r = await layer.run(call("c", "edit_file", path="mixed.txt", old_text="b", new_text="B"))
        assert r.ok and (ws / "mixed.txt").read_bytes() == b"a\r\nB\nc\n"
        r = await layer.run(call("c", "edit_file", path="mixed.txt", old_text="a\nB", new_text="x"))
        assert r.error_kind == "mixed_newlines" and (ws / "mixed.txt").read_bytes() == b"a\r\nB\nc\n"
        (ws / "latin.txt").write_bytes(b"caf\xe9\nword\n")
        await layer.run(call("c", "read_file", path="latin.txt"))
        r = await layer.run(call("c", "edit_file", path="latin.txt", old_text="word", new_text="WORD"))
        assert r.error_kind == "encoding" and (ws / "latin.txt").read_bytes() == b"caf\xe9\nword\n"
        (ws / "same.txt").write_text("x = 1\n")
        await layer.run(call("c", "read_file", path="same.txt"))
        r = await layer.run(call("c", "edit_file", path="same.txt", old_text="x = 1", new_text="x = 1"))
        assert r.ok and not r.changed
    go(body)


def test_a_malformed_call_fails_and_changes_nothing():
    async def body(ws):
        layer = ToolLayer(ws)
        (ws / "a.py").write_text("x = 1\nx = 1\n")
        (ws / "sub").mkdir()
        await layer.run(call("c", "read_file", path="a.py"))
        r = await layer.run(call("c", "edit_file", path="a.py", old_text="x = 1",
                                 new_text="x = 2", replace_all="false"))
        assert r.error_kind == "bad_args" and (ws / "a.py").read_text() == "x = 1\nx = 1\n"
        r = await layer.run(call("c", "edit_file", path="a.py", old_text="", new_text="y"))
        assert r.error_kind == "bad_args"
        for kw in ({"limit": 0}, {"offset": -2}, {"offset": "3"}):
            r = await layer.run(call("c", "read_file", path="a.py", **kw))
            assert r.error_kind == "bad_args", (kw, r.output)
        fresh = ToolLayer(ws)
        await fresh.run(call("c", "read_file", path="a.py", limit=0))
        r = await fresh.run(call("c", "edit_file", path="a.py", old_text="x = 1\nx", new_text="y"))
        assert r.error_kind == "unread"                 # a refused read is not a read
        r = await layer.run(call("c", "edit_file", path="sub", old_text="x", new_text="y"))
        assert r.error_kind == "is_dir"
        r = await layer.run(call("c", "write_file", path="sub", content="y"))
        assert r.error_kind == "is_dir"
    go(body)


def test_grep_reads_only_what_read_file_may():
    """A directory that may be read says nothing about each file under it."""
    async def body(ws):
        with tempfile.TemporaryDirectory() as out:
            (Path(out) / "secret.txt").write_text("TOKEN=outside\n")
            (ws / "link.txt").symlink_to(Path(out) / "secret.txt")
            (ws / ".env").write_text("TOKEN=env\n")
            (ws / "a.py").write_text("TOKEN = None\n")
            layer = ToolLayer(ws)
            for f in (".env", "link.txt"):
                assert not (await layer.run(call("c", "read_file", path=f))).ok
            r = await layer.run(call("c", "grep", pattern="TOKEN"))
            assert "a.py:1" in r.output, r.output
            assert "TOKEN=outside" not in r.output and "TOKEN=env" not in r.output, r.output
            assert "2 file(s) not searched" in r.output, r.output
            # ~ now means the home directory: a credential there is still one.
            r = await layer.run(call("c", "read_file", path="~/.ssh/id_rsa"))
            assert r.error_kind == "credential", r.output
    go(body)

if __name__ == "__main__":
    t0 = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        print(f"  ok  {name}")
    print(f"tools: PASS  ({time.monotonic() - t0:.1f}s)")
