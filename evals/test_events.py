"""M11: one event stream for the trace and the screen (spec SES-2). Free.

  every emitted kind is registered    a scan of the code, against core.events.KINDS
  no dead kinds                       every recorded kind has an emitter
  required fields                     on every committed fixture, and a live session
  the bus sees what the file holds    same events, same order, same redaction
  a stable rendering                  g1_session through core/render.py == golden

Run with --record to rewrite evals/golden/render_g1.txt after a deliberate
change to the renderer.
"""
import asyncio
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import store                                          # noqa: E402
from core.compact import Budget                                 # noqa: E402
from core.context import Env                                    # noqa: E402
from core.events import KINDS                                   # noqa: E402
from core.render import render                                  # noqa: E402
from core.session import Session                                # noqa: E402
from core.trace import Trace, read                              # noqa: E402
from evals.fake_model import FakeModel, call, says              # noqa: E402

ENV = Env(date="2026-11-29", platform="darwin", sandbox="host")
GOLDEN = ROOT / "evals" / "golden" / "render_g1.txt"
FIXTURES = sorted((ROOT / "evals" / "fixtures").glob("g*_session.jsonl"))
EMIT = re.compile(r'\.emit\(\s*"([a-z_]+)"')
APPEND = re.compile(r'append_event\([^,]+,\s*"([a-z_]+)"')
# Kinds written by code outside the scanned directories, or only on paths a
# scan cannot see (an emit with a computed type).
SCANNED = ["core", "ext", "workflows", "evolve"]


def emitted_kinds() -> set[str]:
    found = set()
    files = [p for d in SCANNED for p in (ROOT / d).rglob("*.py")] + [ROOT / "evals" / "run.py"]
    for p in files:
        text = p.read_text(encoding="utf-8")
        found |= set(EMIT.findall(text)) | set(APPEND.findall(text))
    return found


def test_every_emitted_kind_is_registered():
    missing = emitted_kinds() - set(KINDS)
    assert not missing, f"emitted but not in core.events.KINDS: {sorted(missing)}"


def test_no_dead_kinds():
    reserved = {k for k, v in KINDS.items() if not v.recorded}      # M14's
    # session_resumed and the crash-repair copies are emitted through
    # trace.emit(ev["type"], ...) in Session._go_live, which a scan cannot read.
    # M17: session_forked is written as bytes by core/store.fork, which copies
    # the parent's lines verbatim and must not go through a Trace writer.
    dynamic = {"session_resumed", "session_forked"}
    dead = set(KINDS) - emitted_kinds() - reserved - dynamic
    assert not dead, f"registered but nothing emits them: {sorted(dead)}"


def _check_required(events, where):
    for e in events:
        kind = KINDS.get(e["type"])
        assert kind is not None, f"{where}: unknown kind {e['type']}"
        missing = [f for f in kind.required if f not in e]
        assert not missing, f"{where}: {e['type']} lacks {missing}"


def test_required_fields_on_fixtures():
    for p in FIXTURES:
        _check_required(read(p).events, p.name)


def _scripted_session(home: Path):
    os.environ["HX_HOME"] = str(home)
    ws = Path(tempfile.mkdtemp()) / "ws"
    ws.mkdir()
    (ws / "a.txt").write_text("hello\n" + "".join(f"line {i}\n" for i in range(600)))  # a blob
    script = [says("", call("r1", "read_file", path="a.txt")), says("It says hello."),
              says("", call("l1", "list_dir", path=".")), says("Listed.")]

    async def go():
        tr = Trace(root=store.project_dir(ws), lock=True, provider="fake", model="fake")
        s = await Session.open(ws, FakeModel(script), tr, env=ENV, project_memory="",
                               budget=Budget(tokens=None), security=None)
        sub = s.events()
        await s.send("what is in a.txt")
        await s.send("list the files")
        await s.close()
        seen = [e async for e in sub]
        return tr.path, seen
    return asyncio.run(go())


def test_bus_sees_what_the_file_holds():
    old = os.environ.get("HX_HOME")
    with tempfile.TemporaryDirectory() as td:
        try:
            path, seen = _scripted_session(Path(td))
        finally:
            if old is None:
                os.environ.pop("HX_HOME", None)
            else:
                os.environ["HX_HOME"] = old
        rec = read(path)
        _check_required(rec.events, "scripted session")
        assert [e["seq"] for e in seen] == [e["seq"] for e in rec.events]
        for a, b in zip(seen, rec.events):
            resolved = {k: rec.text(v) if isinstance(v, dict) and "ref" in v else v
                        for k, v in b.items()}
            assert a == resolved, (a["type"], a, resolved)
        assert any(isinstance(v, dict) and "ref" in v
                   for e in rec.events for v in e.values()), "expected one blobbed payload"


def test_render_golden():
    got = render(read(ROOT / "evals" / "fixtures" / "g1_session.jsonl").events)
    if "--record" in sys.argv:
        GOLDEN.write_text(got)
    want = GOLDEN.read_text()
    assert got == want, "rendering changed; inspect, then rerun with --record if deliberate"
    # M14's tool lines (core/render/tools.py): a mark, the tool, its key argument
    assert "✓ read_file  calc.py" in got and "✗ bash  rm test_calc.py" in got


if __name__ == "__main__":
    for fn in [v for k, v in sorted(globals().items()) if k.startswith("test_")]:
        fn()
        print(f"  ok  {fn.__name__}")
    print("events: PASS")
