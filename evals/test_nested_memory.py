"""M19 -- memory below the workspace, on demand, and AGENTS.md (spec CTX-2,
CTX-3; walkthrough sections 20-21).

    once       the first file tool that works in a subtree brings its HX.md,
               appended to that result as <project-memory>, outside the data
               wrapper; never twice; shallowest first; a shell command does not
               count; a path outside the workspace does not count
    cut        a file over the cap is cut and says so, and the session goes on
    agents     a directory with no HX.md offers its AGENTS.md, at the root and
               below; HX.md wins when both exist; agentsMd: false turns it off
    prefix     a delivery never moves the prefix: prefix_sha is unchanged
    replay     memory_loaded serves the same text; the repository is not read
    resume     a resumed session does not deliver again; after a compaction
               the next touch does
    first      M22: a write into a subtree whose memory was never shown is
               refused once (memory_first, nothing written) and the memory
               comes with the refusal; the call sent again runs; replay agrees

The scripted provider and real files. Free.
"""
from __future__ import annotations

import asyncio
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.replay import replay                                # noqa: E402
from core.trace import read                                   # noqa: E402
from evals.bed import Bed                                     # noqa: E402


def c(tool, /, **args):
    return {"name": tool, "args": args}


def calls(*x):
    return {"calls": list(x)}


def says(text):
    return {"text": text}


TREE = {"HX.md": "Root rules.\n",
        "api/HX.md": "API: every handler returns JSON.\n",
        "api/v2/HX.md": "v2: pagination is cursor based.\n",
        "api/v2/users.py": "def users(): ...\n",
        "api/handlers.py": "def h(): ...\n",
        "web/AGENTS.md": "Web: use the design tokens.\n",
        "web/app.ts": "export {}\n",
        "docs/HX.md": "Docs: British spelling.\n",
        "docs/AGENTS.md": "Docs: American spelling.\n",
        "docs/a.md": "# A\n"}


async def _open(td: Path, turns, files, **kw):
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
    s = await Session.open(ws, m, tr, env=None, permissions=Permissions.builtin("bypass"),
                           nested=True, agents_md=kw.pop("agents_md", True), **kw)
    return s, tr, ws


def tool_texts(s) -> list[str]:
    from core.protocol import ToolStep
    return [x.content if hasattr(x, "content") else x.output for x in s.history
            if isinstance(x, ToolStep)]


def run(turns, files=TREE, **kw):
    async def go():
        td = Path(tempfile.mkdtemp(prefix="hx-nest-"))
        s, tr, ws = await _open(td, turns, files, **kw)
        await s.send("work")
        await s.close()
        return s, tr
    return asyncio.run(go())


def test_a_subtree_is_delivered_once_shallowest_first():
    s, tr = run([calls(c("read_file", path="api/v2/users.py")),
                 calls(c("read_file", path="api/handlers.py"), c("bash", cmd="cat web/app.ts")),
                 says("done")])
    got = [(e["path"], e["why"], e["turn"]) for e in read(tr.path).of("memory_loaded")]
    assert got == [("api/HX.md", "api/v2/users.py", 1), ("api/v2/HX.md", "api/v2/users.py", 1)], got
    first, second, shell = tool_texts(s)
    assert first.index('<project-memory path="api/HX.md"') < \
        first.index('<project-memory path="api/v2/HX.md"')
    assert 'loaded="you worked in api/v2/users.py"' in first
    assert "<project-memory" not in second and "<project-memory" not in shell
    # outside the data wrapper: the block follows the closing tag
    assert first.rindex("</data-") < first.index("<project-memory")


def test_agents_md_below_and_hx_md_wins():
    s, tr = run([calls(c("read_file", path="web/app.ts"), c("read_file", path="docs/a.md")),
                 says("done")])
    got = {e["path"]: e["text"] for e in read(tr.path).of("memory_loaded")}
    assert got == {"web/AGENTS.md": "Web: use the design tokens.",
                   "docs/HX.md": "Docs: British spelling."}, got
    s, tr = run([calls(c("read_file", path="web/app.ts")), says("done")], agents_md=False)
    assert read(tr.path).of("memory_loaded") == []


def test_agents_md_at_the_root():
    from core import memory
    ws = Path(tempfile.mkdtemp())
    (ws / "AGENTS.md").write_text("Use tabs.\n")
    assert memory.memory_file(ws, True) == ws / "AGENTS.md"
    assert memory.memory_file(ws, False) is None
    (ws / "HX.md").write_text("Use spaces.\n")
    assert memory.memory_file(ws, True) == ws / "HX.md"
    bed = Bed(files={"AGENTS.md": "Use tabs.\n"}, script=[says("ok")])
    r = bed.run("-p", "hi", "--output-format", "json")
    st = read(r.trace).of("session_start")[0]
    assert any(m["path"].endswith("AGENTS.md") for m in st["memory_files"]), st["memory_files"]
    (bed.home / "settings.json").write_text('{"agentsMd": false}')
    r = bed.run("-p", "hi", "--output-format", "json")
    st = read(r.trace).of("session_start")[0]
    assert not any(m["path"].endswith("AGENTS.md") for m in st.get("memory_files") or ())


def test_outside_the_workspace_and_failed_calls_do_not_count():
    s, tr = run([calls(c("read_file", path="../elsewhere/x.py"), c("read_file", path="api/nope.py")),
                 says("done")])
    assert read(tr.path).of("memory_loaded") == []


def test_a_long_file_is_cut_and_the_session_goes_on():
    from core.memory import MAX_CHARS_PER_FILE
    files = {**TREE, "api/HX.md": "x" * (MAX_CHARS_PER_FILE + 500)}
    s, tr = run([calls(c("read_file", path="api/handlers.py")), says("done")], files=files)
    t = read(tr.path)
    (m,) = t.of("memory_loaded")
    assert m["cut"] == MAX_CHARS_PER_FILE + 500
    assert t.text(m["text"]).endswith(f"[hx: api/HX.md is {MAX_CHARS_PER_FILE + 500} chars; "
                                      f"cut at {MAX_CHARS_PER_FILE}]")


def test_the_prefix_never_moves():
    async def go(files):
        td = Path(tempfile.mkdtemp(prefix="hx-nest-"))
        s, tr, ws = await _open(td, [calls(c("read_file", path="api/handlers.py")), says("done")],
                                files)
        await s.send("work")
        await s.close()
        return {e["prefix_sha"] for e in read(tr.path).of("context_assembled")}
    plain = {k: v for k, v in TREE.items() if k.count("/") == 0 or not k.endswith(".md")}
    assert asyncio.run(go(TREE)) == asyncio.run(go(plain))


def test_replay_and_resume():
    bed = Bed(files=TREE, script=[calls(c("read_file", path="api/handlers.py")), says("done"),
                                  calls(c("read_file", path="api/handlers.py")), says("again")])
    r = bed.run("-p", "work", "--output-format", "json", "--permission-mode", "acceptEdits")
    assert r.code == 0, r.stderr
    assert [e["path"] for e in read(r.trace).of("memory_loaded")] == ["api/HX.md"]
    shutil.rmtree(bed.ws / "api")                       # replay never reads the repository (E8)
    res = asyncio.run(replay(r.trace))
    assert res.ok, res.report()
    for k, v in TREE.items():
        (bed.ws / k).parent.mkdir(parents=True, exist_ok=True)
        (bed.ws / k).write_text(v)
    sid = r.result["session_id"]
    r2 = bed.run("-p", "more", "--resume", sid, "--output-format", "json")
    assert r2.code == 0, r2.stderr
    t = read(r2.trace)
    assert [e["path"] for e in t.of("memory_loaded")] == ["api/HX.md"]   # still only the first


def test_after_a_compaction_the_next_touch_delivers_again():
    from core.protocol import ToolCall

    async def go():
        td = Path(tempfile.mkdtemp(prefix="hx-nest-"))
        s, tr, ws = await _open(td, [calls(c("read_file", path="api/handlers.py")), says("done")],
                                TREE)
        await s.send("work")
        before = set(s.nested.settled)
        await s.compact_now()
        after = set(s.nested.settled)
        again = s.nested.take(9, ToolCall("x", "read_file", {"path": "api/handlers.py"}, "{}"))
        await s.close()
        return before, after, again
    before, after, again = asyncio.run(go())
    assert before == {"api"} and after == set(), (before, after)
    assert [m["path"] for m in again] == ["api/HX.md"]



def test_a_write_waits_for_the_memory_of_its_directory():
    """Review 5.4: the write landed first and web/AGENTS.md came with its
    result -- after the edit it was meant to shape."""
    script = [calls(c("write_file", path="web/new.ts", content="export const a = 1\n")),
              calls(c("write_file", path="web/new.ts", content="export const a = 1\n")),
              calls(c("edit_file", path="web/new.ts", old_text="1", new_text="2")),
              calls(c("write_file", path="docs/b.md", content="# B\n")),
              says("done")]
    bed = Bed(files=TREE, script=script)
    r = bed.run("-p", "work", "--output-format", "json", "--permission-mode", "acceptEdits")
    assert r.code == 0, r.stderr
    t = read(r.trace)
    ends = [(e["ok"], e.get("error_kind")) for e in t.of("tool_call_end")]
    assert ends == [(False, "memory_first"), (True, None), (True, None),
                    (False, "memory_first")], ends
    held = t.text(t.of("tool_call_end")[0]["output"])
    assert "Not written: web/AGENTS.md applies to web/new.ts" in held, held
    (m1, m2) = t.of("memory_loaded")
    assert (m1["path"], m1["call_id"]) == ("web/AGENTS.md", t.of("tool_call_end")[0]["id"])
    assert m2["path"] == "docs/HX.md"
    assert (bed.ws / "web/new.ts").read_text() == "export const a = 2\n"
    assert not (bed.ws / "docs/b.md").exists()        # held, and never sent again
    shutil.rmtree(bed.ws / "web")                       # replay never reads the repository
    res = asyncio.run(replay(r.trace))
    assert res.ok, res.report()


def test_a_read_first_means_no_write_is_held():
    s, tr = run([calls(c("read_file", path="api/handlers.py")),
                 calls(c("write_file", path="api/new.py", content="x = 1\n")), says("done")])
    t = read(tr.path)
    assert all(e["ok"] for e in t.of("tool_call_end"))
    assert [e["path"] for e in t.of("memory_loaded")] == ["api/HX.md"]

if __name__ == "__main__":
    t_all = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        t0 = time.monotonic()
        fn()
        print(f"  ok  {name}  ({time.monotonic() - t0:.1f}s)")
    print(f"nested memory: PASS  ({time.monotonic() - t_all:.0f}s)")
