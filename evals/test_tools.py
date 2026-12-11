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


if __name__ == "__main__":
    t0 = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        print(f"  ok  {name}")
    print(f"tools: PASS  ({time.monotonic() - t0:.1f}s)")
