"""M16 -- memory as a message, and the git snapshot (spec CTX-1, CTX-4, GIT-1;
walkthrough sections 09, 10).

    hierarchy    ~/.hx/HX.md (through HX_HOME), every HX.md from the repository
                 root down to the workspace, then HX.local.md -- in that order;
                 the Gym's discovery never reads the user file (K8)
    layout v2    memory and the snapshot are in the OPENING message; the system
                 prompt is the same with or without them
    unchanged    a session without memory or a snapshot is byte-identical in
                 layouts 1 and 2 -- layers, history and prefix_sha
    replay       a layout-1 trace with memory replays as layout 1
    snapshot     in session_start.git and in request 1, inside the boundary;
                 capped at 20 lines; no repository, no block
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import memory                                         # noqa: E402
from core.context import ContextConfig, Env, assemble           # noqa: E402
from core.protocol import UserStep                              # noqa: E402
from core.trace import digest, read                             # noqa: E402

ENV = Env(date="2026-12-06", platform="darwin", sandbox="host")


def _repo(td: Path) -> Path:
    root = td / "repo"
    (root / "pkg" / "sub").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / "HX.md").write_text("root rules\n")
    (root / "pkg" / "HX.md").write_text("pkg rules\n## Compact instructions\nKeep the API names.\n")
    (root / "pkg" / "sub" / "HX.md").write_text("sub rules\n")
    (root / "pkg" / "sub" / "HX.local.md").write_text("my notes\n")
    return root / "pkg" / "sub"


def test_the_hierarchy_in_order():
    td = Path(tempfile.mkdtemp())
    ws = _repo(td)
    os.environ["HX_HOME"] = str(td / "home")
    (td / "home").mkdir()
    (td / "home" / "HX.md").write_text("user rules\n")
    try:
        mem = memory.load_memory(memory.hierarchy(ws, user=True))
        order = [mem.text.index(x) for x in ("user rules", "root rules", "pkg rules",
                                              "sub rules", "my notes")]
        assert order == sorted(order), mem.text
        assert len(mem.files) == 5
        assert mem.compact_instructions == "Keep the API names."
        gym = memory.load(memory.discover(ws))           # M4's discovery: the Gym (K8)
        assert "user rules" not in gym and "root rules" not in gym and gym.strip() == "sub rules"
    finally:
        os.environ.pop("HX_HOME", None)


def test_layout_2_puts_memory_and_the_snapshot_in_the_opening():
    h = {"history": [UserStep("TASK-XYZ")]}
    v1 = assemble(h, ENV, ContextConfig(system="SYS", memory="MEM", layout=1))
    v2 = assemble(h, ENV, ContextConfig(system="SYS", memory="MEM", git="<git>x</git>", layout=2))
    assert "MEM" in v1.system and "MEM" not in v1.history[0].text
    assert v2.system == "SYS" and "MEM" not in v2.system
    op = v2.history[0].text
    assert op.index("<environment>") < op.index("<git>") < op.index("<project-memory>") \
        < op.index("TASK-XYZ")


def test_without_memory_both_layouts_are_byte_identical():
    h = {"history": [UserStep("the task"), UserStep("more")]}
    a = assemble(h, ENV, ContextConfig(system="SYS", layout=1))
    b = assemble(h, ENV, ContextConfig(system="SYS", layout=2))
    assert a.layers == b.layers and a.history == b.history
    assert digest({"system": a.system}) == digest({"system": b.system})


def test_a_layout_1_trace_with_memory_replays_as_layout_1():
    from core.model import build
    from core.permissions import Permissions
    from core.replay import replay
    from core.session import Session
    from core.trace import Trace

    async def go(layout):
        td = Path(tempfile.mkdtemp())
        (td / "ws").mkdir()
        (td / "ws" / "HX.md").write_text("use tabs\n")
        sp = td / "s.json"
        sp.write_text(json.dumps({"turns": [{"text": "ok"}]}))
        m = build("script", str(sp))
        s = await Session.open(td / "ws", m, Trace(root=str(td / "t"), model=m.name), env=ENV,
                               permissions=Permissions.builtin("bypass"), context_layout=layout)
        await s.send("hi")
        await s.close()
        return s.trace.path
    for layout in (1, 2):
        path = go_path = asyncio.run(go(layout))
        rec = read(path)
        assert rec.of("session_start")[0]["context_layout"] == layout
        res = asyncio.run(replay(go_path))
        assert res.ok, (layout, res.report())
    # and an old trace, with no context_layout at all, is layout 1
    from core.replay import recorded_config
    assert recorded_config(read(ROOT / "evals" / "fixtures" / "g3_session.jsonl"))["context_layout"] == 1


def test_the_git_snapshot_is_recorded_and_in_request_1():
    from core.gitsnap import MAX_STATUS, GitSnapshot
    from core.model import build
    from core.permissions import Permissions
    from core.session import Session
    from core.trace import Trace
    td = Path(tempfile.mkdtemp())
    ws = td / "ws"
    ws.mkdir()
    g = lambda *a: subprocess.run(["git", "-C", str(ws), *a], check=True, capture_output=True)  # noqa: E731
    g("init", "-q")
    (ws / "a.txt").write_text("1\n")
    g("add", "a.txt")
    g("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "add a")
    (ws / "a.txt").write_text("2\n")
    for i in range(30):
        (ws / f"n{i}.txt").write_text("x")
    snap = GitSnapshot.capture(ws)
    assert len(snap.status) == MAX_STATUS and snap.more == 11 and snap.log[0].endswith("add a")
    assert GitSnapshot.capture(td) is None                         # not a repository

    class Recorder:
        def __init__(self, inner):
            self.inner, self.name, self.max_tokens, self.first = inner, inner.name, 4096, None

        async def complete(self, system, history, tools, **kw):
            self.first = self.first or history[0].text
            return await self.inner.complete(system, history, tools, **kw)

    async def go():
        sp = td / "s.json"
        sp.write_text(json.dumps({"turns": [{"text": "ok"}]}))
        m = Recorder(build("script", str(sp)))
        s = await Session.open(ws, m, Trace(root=str(td / "t"), model=m.name), env=ENV,
                               permissions=Permissions.builtin("bypass"), git=True)
        await s.send("hi")
        await s.close()
        return m.first, s.trace.path, s.security
    first, path, sec = asyncio.run(go())
    start = read(path).of("session_start")[0]
    assert start["git"]["more"] == 11 and start["git"]["log"][0].endswith("add a")
    assert "<git>" in first and "add a" in first
    if sec is not None and sec.nonce:
        assert f"data-{sec.nonce}" in first.split("<git>")[1]       # marked as data (M9)



def test_memory_reads_only_what_read_file_may():
    """Security review, finding 1: an HX.md that imports @leak.md -- a
    symlink to ~/.ssh/config -- put the key in the opening message, before
    any tool call, though read_file refused the same path."""
    from evals.bed import Bed
    from core.trace import read
    td = Path(tempfile.mkdtemp()).resolve()
    home = td / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".aws").mkdir()
    (home / ".ssh" / "config").write_text("SSH-SECRET-1\n")
    (home / ".aws" / "credentials").write_text("AWS-SECRET-2\n")
    (td / "outside.md").write_text("OUTSIDE-SECRET-5\n")
    bed = Bed(files={"HX.md": f"Rules.\n@leak.md\n@env.md\n@{td / 'outside.md'}\n@ok.md\n",
                     "ok.md": "Fine import.\n", ".env": "ENV-SECRET-3\n", "api/h.py": "x\n"},
              script=[{"calls": [{"name": "read_file", "args": {"path": "api/h.py"}}]},
                      {"text": "done"}])
    (bed.ws / "leak.md").symlink_to(home / ".ssh" / "config")
    (bed.ws / "env.md").symlink_to(bed.ws / ".env")
    (bed.ws / "api" / "HX.md").symlink_to(home / ".aws" / "credentials")
    r = bed.run("-p", "go", "--output-format", "json", "--permission-mode", "acceptEdits")
    assert r.code == 0, r.stderr
    t = read(r.trace)
    mem = t.text(t.of("session_start")[0].get("memory"))
    assert "Rules." in mem and "Fine import." in mem, mem
    assert "[hx: @leak.md not loaded: it is a credential file]" in mem, mem
    assert "[hx: @env.md not loaded: it is a credential file]" in mem
    assert "outside.md not loaded: it is outside the repository]" in mem
    (m,) = t.of("memory_loaded")
    assert t.text(m["text"]) == "[hx: api/HX.md not loaded: it is a credential file]"
    whole = json.dumps(t.events) + mem
    for s in ("SSH-SECRET-1", "AWS-SECRET-2", "ENV-SECRET-3", "OUTSIDE-SECRET-5"):
        assert s not in whole, s


def test_memory_follows_the_read_deny_rules():
    ws = Path(tempfile.mkdtemp()).resolve()
    (ws / "private").mkdir()
    (ws / "private" / "notes.md").write_text("PRIVATE-NOTES\n")
    (ws / "HX.md").write_text("Top.\n@private/notes.md\n")
    g = memory.Guard(ws, read_denied=lambda p: Path(p).name == "notes.md")
    text = memory.load([ws / "HX.md"], g)
    assert "PRIVATE-NOTES" not in text and "[hx: @private/notes.md not loaded: a deny rule" in text
    assert "PRIVATE-NOTES" in memory.load([ws / "HX.md"])     # no guard: the Gym's load, as before

if __name__ == "__main__":
    t_all = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        print(f"  ok  {name}")
    print(f"memory: PASS  ({time.monotonic() - t_all:.1f}s)")
