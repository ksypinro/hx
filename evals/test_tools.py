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
import os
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



def test_a_hard_linked_file_is_refused_not_split():
    """The atomic write renames a new file over the path, which splits a hard
    link: this name changed, the other kept the old bytes, and the edit
    reported success. The other name can be outside the workspace, so
    writing in place is no answer either. Refused, before the checkpoint,
    with both names untouched."""
    async def body(ws):
        saved = []
        layer = ToolLayer(ws)
        layer.before_write = saved.append
        with tempfile.TemporaryDirectory() as out:
            outside = Path(out) / "profile"
            outside.write_text("keep = 1\n")
            os.link(outside, ws / "linked.txt")
            await layer.run(call("c", "read_file", path="linked.txt"))
            for c in (call("c", "edit_file", path="linked.txt", old_text="keep", new_text="lost"),
                      call("c", "write_file", path="linked.txt", content="lost = 1\n")):
                r = await layer.run(c)
                assert not r.ok and r.error_kind == "hard_link", r.output
                assert "2 hard links" in r.output and not r.changed
                assert outside.read_text() == "keep = 1\n"
                assert (ws / "linked.txt").read_text() == "keep = 1\n"
                assert os.stat(ws / "linked.txt").st_ino == os.stat(outside).st_ino
            assert saved == [], "checkpointed a file it then refused to write"
            assert not list(ws.glob(".*.tmp")), "left a temporary file"
        # Once the other name is gone the file is an ordinary file again.
        r = await layer.run(call("c", "edit_file", path="linked.txt", old_text="keep", new_text="kept"))
        assert r.ok and (ws / "linked.txt").read_text() == "kept = 1\n", r.output
    go(body)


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


def test_grep_stops_at_the_page_and_skips_what_it_should():
    """It used to read every file, gather every match, then cap the reply --
    ignored build output and binaries included."""
    import subprocess
    from core.tools import layer as L
    async def body(ws):
        subprocess.run(["git", "init", "-q", str(ws)], check=True)
        (ws / ".gitignore").write_text("build/\n")
        (ws / "build").mkdir()
        (ws / "build" / "gen.py").write_text("hit generated\n")
        (ws / "blob.bin").write_bytes(b"hit\0\1\2")
        for i in range(30):
            (ws / f"m{i:02}.py").write_text("hit\n" * 10)
        layer = ToolLayer(ws)
        r = await layer.run(call("c", "grep", pattern="hit"))
        assert r.truncated and f"more than {L.MAX_HITS} matches" in r.output, r.output[-300:]
        assert "build/gen.py" not in r.output and "blob.bin" not in r.output
        assert r.output.count("\n") < L.MAX_HITS + 6
        r = await layer.run(call("c", "grep", pattern="generated", path="build"))
        assert "gen.py:1" in r.output, r.output          # an ignored path, asked for by name
        r = await layer.run(call("c", "grep", pattern="hit", glob="*.bin"))
        assert not r.ok and "1 binary file(s) skipped" in r.output, r.output
    go(body)


def test_grep_streams_files_and_keeps_star_star_inside_git():
    """`**` globs took root.rglob(): the whole tree, build output and
    .gitignore'd files included, listed before the first file was read. And
    each file was read whole. Now every glob goes through git's list with one
    matcher (PurePath.match's reading, plus `**` as rglob gave it), and files
    are read a chunk at a time -- the same lines and line numbers."""
    import subprocess
    from core.tools import layer as L

    async def body(ws):
        subprocess.run(["git", "init", "-q", str(ws)], check=True)
        (ws / ".gitignore").write_text("build/\n")
        for rel in ("build/gen.py", "src/a.py", "src/deep/er/b.py", "tests/test_c.py", "top.py"):
            (ws / rel).parent.mkdir(parents=True, exist_ok=True)
            (ws / rel).write_text("needle\n")
        layer = ToolLayer(ws)

        async def files(glob):
            r = await layer.run(call("c", "grep", pattern="needle", glob=glob))
            return sorted(x.split(":")[0] for x in r.output.splitlines() if ":" in x)
        assert await files("**/*.py") == ["src/a.py", "src/deep/er/b.py", "tests/test_c.py",
                                          "top.py"], await files("**/*.py")
        assert await files("src/**/*.py") == ["src/a.py", "src/deep/er/b.py"]
        assert await files("**/tests/*.py") == ["tests/test_c.py"]
        assert await files("*.py") == await files("**/*.py")       # as before: from the right

        # line numbers across every break kind and chunk boundary, as splitlines numbered them
        raw = "a\r\nb\rneedle 1\x0cc\u2028needle 2\n" + "x\n" * 50 + "y needle 3"
        (ws / "n.txt").write_bytes(raw.encode())
        want = [f"n.txt:{i}: {x.strip()}" for i, x in
                enumerate(raw.encode().decode().splitlines(), 1) if "needle" in x]
        saved = L.READ_CHUNK
        try:
            for chunk in (1, 3, 1 << 20):
                L.READ_CHUNK = chunk
                r = await layer.run(call("c", "grep", pattern="needle", path="n.txt"))
                assert r.output.splitlines()[:3] == want, (chunk, r.output, want)
        finally:
            L.READ_CHUNK = saved
    go(body)


def test_grep_holds_each_file_to_the_read_deny_rules():
    from core.permissions import Permissions
    from core.settings import Effective
    from core.rules import parse
    async def body(ws):
        (ws / "secrets").mkdir()
        (ws / "secrets" / "k.py").write_text("KEY = 'deny-me'\n")
        (ws / "a.py").write_text("KEY = None\n")
        p = Permissions(Effective(mode="default", mode_from="user", rules={
            "deny": [parse("Read(secrets/**)", source="user", anchor=ws)], "ask": [], "allow": []}))
        layer = ToolLayer(ws)
        layer.read_denied = p.read_denied
        r = await layer.run(call("c", "grep", pattern="KEY"))
        assert "a.py:1" in r.output and "deny-me" not in r.output, r.output
        assert "1 file(s) not searched" in r.output
    go(body)


def test_a_timeout_keeps_what_the_command_printed():
    async def body(ws):
        r = await ToolLayer(ws).run(call("c", "bash", cmd="echo PARTIAL-LINE; sleep 5", timeout=1))
        assert r.error_kind == "timeout" and "PARTIAL-LINE" in r.output, r.output
        assert r.changed and not r.changed_known
        r = await ToolLayer(ws).run(call("c", "bash", cmd="true"))
        assert r.changed and not r.changed_known          # an estimate, and said to be
    go(body)


def test_captured_output_is_bounded():
    from core.sandbox import MemorySink
    s = MemorySink(head=10, tail=5)
    s.write(b"H" * 10 + b"m" * 80)
    s.write(b"TTTTT")
    assert len(s.buf) == 10 and bytes(s.tail) == b"TTTTT" and s.omitted == 80
    assert s.text().startswith("H" * 10) and s.text().endswith("TTTTT") and "80 bytes" in s.text()
    small = MemorySink(head=10, tail=5)
    small.write(b"abc")
    assert small.text() == "abc" and not small.omitted


def test_mcp_keeps_structured_content_beside_a_summary():
    import json
    from ext.mcp import render
    sc = {"issues": [{"id": 101}, {"id": 102}]}
    text, ok = render({"content": [{"type": "text", "text": "2 issues found"}],
                       "structuredContent": sc})
    assert ok and "2 issues found" in text and '"id": 101' in text
    same = json.dumps(sc)
    text, _ = render({"content": [{"type": "text", "text": same}], "structuredContent": sc})
    assert text == same                                   # said once
    text, _ = render({"content": [], "structuredContent": sc})
    assert text == json.dumps(sc, indent=1)


def test_a_write_is_whole_and_never_over_someone_elses():
    """Tool review, finding 3: written in place, a write landing between the
    agent's read and its edit was silently overwritten."""
    import os
    async def body(ws):
        f = ws / "run.sh"
        f.write_text("echo one\n")
        f.chmod(0o755)
        layer = ToolLayer(ws)
        await layer.run(call("r", "read_file", path="run.sh"))
        r = await layer.run(call("e", "edit_file", path="run.sh", old_text="one", new_text="two"))
        assert r.ok and f.read_text() == "echo two\n", r.output
        assert f.stat().st_mode & 0o777 == 0o755                 # still executable

        # Something else writes while the call runs (here: in the checkpoint's pause).
        layer.before_write = lambda p: p.write_text("echo theirs\n")
        r = await layer.run(call("e", "edit_file", path="run.sh", old_text="two", new_text="three"))
        assert r.error_kind == "stale" and f.read_text() == "echo theirs\n", r.output
        g = ws / "new.txt"
        layer.before_write = lambda p: g.write_text("theirs\n") if p.name == "new.txt" else None
        r = await layer.run(call("w", "write_file", path="new.txt", content="mine\n"))
        assert r.error_kind == "stale" and "was created" in r.output and g.read_text() == "theirs\n"
        layer.before_write = None

        ro = ws / "ro.txt"
        ro.write_text("keep\n")
        ro.chmod(0o444)
        await layer.run(call("r", "read_file", path="ro.txt"))
        r = await layer.run(call("e", "edit_file", path="ro.txt", old_text="keep", new_text="x"))
        assert not r.ok and r.error_kind == "os_error" and ro.read_text() == "keep\n", r.output
        assert not [n for n in os.listdir(ws) if ".hx-" in n]    # no temporary file left
    go(body)

def test_read_file_keeps_the_window_not_the_file():
    """An outside review: read_file(limit=1) read, split and hashed the whole
    file in memory. The streaming window must give exactly what the old
    read_text().splitlines() gave -- every line-break kind, \r\n and lone \r
    split across chunks, broken UTF-8, long lines -- with the same hash, so
    an edit after a windowed read is still accepted; and memory must not
    follow the file's size."""
    import random
    import tracemalloc
    from core.tools import layer as L
    rng = random.Random(22)
    pieces = ["a", "bc", "é", "日本", "\n", "\r\n", "\r", "\x0c", "\x1e", "\u2028", "\x85",
              "x" * 700, "\xff", "\xe6\x97"]     # the last two: bytes, not text
    saved = L.READ_CHUNK
    try:
        for trial in range(120):
            L.READ_CHUNK = rng.choice([1, 2, 3, 7, 64])
            raw = b"".join(x.encode("latin-1") if x in ("\xff", "\xe6\x97") else x.encode()
                           for x in (rng.choice(pieces) for _ in range(rng.randint(0, 40))))
            with tempfile.NamedTemporaryFile(delete=False) as f:
                f.write(raw)
            p = Path(f.name)
            text = p.read_text(encoding="utf-8", errors="replace")
            lines = text.splitlines()
            off, lim = rng.randint(0, max(len(lines), 1)), rng.randint(1, 10)
            kept, n, sha = L._window(p, off, lim)
            want = [x if len(x) <= MAX_LINE else x[:MAX_LINE + 1] for x in lines[off:off + lim]]
            got = [x if len(x) <= MAX_LINE else x[:MAX_LINE + 1] for x in kept]
            assert (got, n, sha) == (want, len(lines), L._sha(text)), (trial, raw, off, lim)
            p.unlink()
    finally:
        L.READ_CHUNK = saved

    ws = Path(tempfile.mkdtemp(prefix="hx-read-window-"))
    big = ws / "big.csv"
    big.write_text("".join(f"{i},alpha,beta,gamma,{i * 7}\n" for i in range(200_000)))
    layer = ToolLayer(ws)
    tracemalloc.start()
    r = asyncio.run(layer.read_file("big.csv", limit=1))
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert r.output.startswith("     1| 0,alpha") and "of 200000" in r.output, r.output[-120:]
    assert peak < 3 * L.READ_CHUNK * 4 + (1 << 20), f"peak {peak / 2**20:.1f} MiB for a 5 MiB file"
    asyncio.run(layer.edit_file("big.csv", "0,alpha,beta,gamma,0\n", "zero\n"))
    assert big.read_text().startswith("zero\n1,alpha")          # the window's hash is the file's


if __name__ == "__main__":
    t0 = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        print(f"  ok  {name}")
    print(f"tools: PASS  ({time.monotonic() - t0:.1f}s)")
