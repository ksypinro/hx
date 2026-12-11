"""M21 (TOOL-8, X8): an output over its cap goes to a file, not away.
Free: real bash, a scripted model.
"""
import asyncio
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.compact import Budget                                  # noqa: E402
from core.context import Env                                     # noqa: E402
from core.outputs import MCP_CAP, Outputs, cap_for               # noqa: E402
from core.permissions import Permissions                         # noqa: E402
from core.replay import replay                                   # noqa: E402
from core.session import Session                                 # noqa: E402
from core.tools import ToolLayer                                 # noqa: E402
from core.tools.layer import MAX_OUTPUT, TRUNCATION_MARK         # noqa: E402
from core.trace import Trace, read                               # noqa: E402
from evals.fake_model import call, says, FakeModel               # noqa: E402

ENV = Env(date="2026-12-10", platform="darwin", sandbox="host")


def test_the_path_the_model_is_told_to_read_can_be_read():
    """The note names the file as ~/... -- and read_file took "~" as a folder
    in the workspace: the exact recovery instruction returned not_found. The
    earlier test read an absolute path it built itself, so it passed."""
    import re
    old_home = os.environ.get("HOME")
    home = Path(tempfile.mkdtemp()).resolve()
    os.environ["HOME"] = str(home)
    try:
        ws = home / "ws"
        ws.mkdir()
        box_layer = ToolLayer(ws)
        o = Outputs((home / ".hx" / "outputs" / "s").resolve(), box_layer.sandbox)
        (home / ".hx" / "outputs" / "s").mkdir(parents=True, exist_ok=True)
        shown, _ = o.spill("c1", "bash", "HEAD" + "x" * 20_000 + "TAIL", cap=1000)
        path = re.search(r" is in (\S+): read_file", shown).group(1)
        assert path.startswith("~/"), path
        r = asyncio.run(box_layer.run(call("c", "read_file", path=path)))
        assert r.ok and "HEAD" in r.output, r.output
        short = Outputs((home / ".hx" / "outputs" / "s").resolve(), limit_bytes=500)
        shown, _ = short.spill("c2", "bash", "x" * 5000 + "TAIL", cap=1000)
        assert "The first 500 of 5,004 bytes" in shown and "whole" not in shown
    finally:
        os.environ["HOME"] = old_home or ""
        if old_home is None:
            del os.environ["HOME"]

def test_caps_by_tool():
    assert cap_for("mcp__gh__get_issue") == MCP_CAP == 16_000
    assert cap_for("web_fetch") == 4_000 and cap_for("bash") == MAX_OUTPUT
    assert cap_for("read_file") is None


def test_spill_keeps_the_whole_and_shows_head_tail_and_path():
    d = Path(tempfile.mkdtemp())
    o = Outputs(d)
    text = "HEAD" + "x" * 30_000 + "TAIL"
    shown, s = o.spill("call/../1", "mcp__a__b", text)
    assert shown.startswith("HEAD") and shown.endswith("TAIL") and len(shown) < 16_500
    assert "read_file it with offset and limit" in shown
    f = d / "call_.._1.txt"                                      # the id cannot leave the folder
    assert f.exists() and f.read_text() == text and s["bytes"] == len(text)
    same, none = o.spill("c2", "mcp__a__b", "short")
    assert same == "short" and none is None


def test_a_long_bash_output_spills_and_the_file_is_read_only_to_the_agent():
    td = Path(tempfile.mkdtemp())
    os.environ["HX_HOME"] = str(td / "home")
    ws = td / "ws"
    ws.mkdir()
    m = FakeModel([says("", call("c1", "bash", cmd="seq 1 20000")), says("done")])

    async def go():
        s = await Session.open(ws, m, Trace(root=td / "t"), env=ENV, project_memory="",
                               budget=Budget(tokens=None),
                               permissions=Permissions.builtin("bypass"))
        await s.send("count")
        f = s.outputs.root / "c1.txt"
        w = await s.layer.bash(f"echo planted >> {f}")
        r = await s.layer.read_file(str(f), offset=10_000, limit=3)
        await s.close()
        return s.trace.path, f, w, r
    path, f, w, r = asyncio.run(go())
    end = read(path).of("tool_call_end")[0]
    assert end["truncated"] and end["spilled"]["bytes"] > 100_000
    out = end["output"] if isinstance(end["output"], str) else end["output"]["preview"]
    assert out.startswith("exit=0\n1\n2\n")
    assert "planted" not in f.read_text() and f.read_text().rstrip().endswith("20000")
    assert not w.ok or "Operation not permitted" in w.output, w.output
    assert r.ok and "10001" in r.output, r.output
    rr = asyncio.run(replay(path))
    assert not rr.divergences, rr.divergences


def test_a_layer_on_its_own_still_cuts_as_before():
    ws = Path(tempfile.mkdtemp())
    layer = ToolLayer(ws)
    r = asyncio.run(layer.bash("seq 1 20000"))
    assert r.truncated and TRUNCATION_MARK in r.output and r.spilled is None


if __name__ == "__main__":
    t0 = time.perf_counter()
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print(f"  ok  {name}")
    print(f"outputs: PASS  ({time.perf_counter() - t0:.1f}s)")
