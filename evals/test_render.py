"""M14 -- the renderer (spec TUI-2, 3, 4, 10; walkthrough sections 13-17, 20).

    convergence   the live screen of every scripted streaming session ends where
                  `hx trace show` draws the trace -- with 0 redraws (rule S5)
    wrap          a partial line of exactly the width is one row, one more is two;
                  redrawing never eats a committed line
    plain         a pipe and TERM=dumb get zero escape bytes; NO_COLOR, no SGR
    folding       bash keeps its last three lines, other tools their first three
    diffs         an edit's diff whole up to 40 lines; a new file its first 8
    states        retry discards, interrupts, asks

Screens are compared through evals/vt.py, never as raw bytes. In-process.
"""
from __future__ import annotations

import asyncio
import io
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.events import KINDS                                   # noqa: E402
from core.render import LiveRenderer, Style, render             # noqa: E402
from core.render import diff as D                               # noqa: E402
from core.render.live import Tail                               # noqa: E402
from core.render.tools import fold_output                       # noqa: E402
from evals import vt                                            # noqa: E402

FAST = {"first_ms": 5, "every_ms": 1, "size": 3}


def run_scripted(turns: list[dict], files: dict | None = None, stream: bool = True) -> list[dict]:
    """A real Session on the scripted model, every bus event collected --
    display-only previews included."""
    from core.model import build
    from core.session import Session
    from core.trace import Trace

    async def go():
        td = Path(tempfile.mkdtemp())
        ws = td / "ws"
        ws.mkdir()
        for rel, text in (files or {}).items():
            (ws / rel).write_text(text)
        script = td / "s.json"
        script.write_text(json.dumps({"turns": turns}))
        model = build("script", str(script))
        trace = Trace(root=str(td / "traces"), model=model.name)
        s = await Session.open(ws, model, trace, env=None, project_memory="", stream=stream)
        sub = s.bus.subscribe()
        await s.send("go")
        await s.close()
        out = []
        async for ev in sub:
            out.append(ev)
        return out
    return asyncio.run(go())


def screen(events, *, width=80, styled=True):
    out = io.StringIO()
    r = LiveRenderer(out, Style(color=styled, live=styled, width=width), clock=None)
    for ev in events:
        r.event(ev)
    r.close()
    return vt.Screen(width).feed(out.getvalue()).text(), r.redraws, out.getvalue()


def recorded(events):
    return [e for e in events if KINDS[e["type"]].recorded]


SCRIPTS = {
    "text": [{"text": "Hello there. This reply streams in small pieces.\nSecond line.",
              "stream": FAST}],
    "markdown": [{"text": "## Plan\n\n- read `calc.py`\n- **fix** it\n\n```python\n"
                          "def add(a, b):\n    return a + b\n```\n" + "word " * 40 + "end",
                  "stream": FAST}],
    "tools": [{"text": "Reading both files.", "stream": FAST,
               "calls": [{"name": "read_file", "args": {"path": "a.txt"}},
                         {"name": "bash", "args": {"cmd": "ls"}}]},
              {"text": "Done.", "stream": FAST}],
    "edit": [{"calls": [{"name": "read_file", "args": {"path": "a.txt"}}], "stream": FAST},
             {"calls": [{"name": "edit_file", "args": {"path": "a.txt", "old_text": "one",
                                                       "new_text": "uno"}}], "stream": FAST},
             {"text": "Edited.", "stream": FAST}],
}
FILES = {"a.txt": "one\ntwo\nthree\n"}


def test_live_screen_converges_to_the_trace():
    for name, script in SCRIPTS.items():
        for width in (80, 37):
            live = run_scripted(script, FILES)
            assert any(e["type"] == "assistant_delta" for e in live) or name == "edit", name
            got, redraws, _ = screen(live, width=width)
            want, _, _ = screen(recorded(live), width=width)
            assert got == want, f"{name} @ {width}:\n--- live\n{got}\n--- trace\n{want}"
            assert redraws == 0, f"{name}: the screen had to redraw from the record"


def test_no_display_kind_is_recorded_and_previews_precede_the_record():
    live = run_scripted(SCRIPTS["tools"], FILES)
    seen_response = set()
    for e in live:
        if e["type"] == "model_response":
            seen_response.add(e["turn"])
        if e["type"] in ("assistant_delta", "tool_progress"):
            assert e["turn"] not in seen_response, "a preview after its record (S6)"
            assert "seq" not in e and e.get("display") is True
    text = "".join(e["text"] for e in live if e["type"] == "assistant_delta" and e["turn"] == 1)
    resp = next(e for e in live if e["type"] == "model_response")
    assert text == resp["text"]
    assert resp["ttft_ms"] is not None and resp["ttft_ms"] >= 5


def test_a_session_that_does_not_stream_publishes_no_previews():
    live = run_scripted(SCRIPTS["text"], stream=False)
    assert not [e for e in live if e.get("display")]
    assert next(e for e in live if e["type"] == "model_response")["ttft_ms"] is None


def test_the_gym_does_not_stream():
    """The Gym opens sessions through core/loop.run_session, which never asks to
    stream: its numbers stay comparable with M0-M13's, and the non-streaming
    feed stays exercised (walkthrough section 06)."""
    import inspect
    from core import loop
    from core.session import Session
    assert inspect.signature(Session.open).parameters["stream"].default is False
    assert "stream" not in inspect.getsource(loop.run_session)


def test_wrap_boundary():
    for n, rows in ((80, 1), (81, 2), (160, 2), (161, 3)):
        out = io.StringIO()
        t = Tail(out, Style(color=False, live=True, width=80))
        out.write("history\n")
        t.draw(["x" * n])
        assert t.rows == rows, (n, t.rows)
        t.commit(["done"])
        assert vt.Screen(80).feed(out.getvalue()).text().splitlines() == ["history", "done"], n


def test_plain_output_has_no_escape_bytes():
    live = run_scripted(SCRIPTS["markdown"])
    for s in (Style.detect(io.StringIO()),                         # a pipe
              Style.detect(FakeTTY(), env={"TERM": "dumb"})):
        out = io.StringIO()
        r = LiveRenderer(out, s, clock=None)
        for ev in live:
            r.event(ev)
        r.close()
        assert "\x1b" not in out.getvalue() and "\r" not in out.getvalue()
    s = Style.detect(FakeTTY(), env={"NO_COLOR": "1"})
    assert (s.color, s.live) == (False, True)
    _, _, raw = screen(live, styled=False)
    assert "\x1b[" not in raw.replace("\x1b[2K", "").replace("\x1b[1A", "")


class FakeTTY(io.StringIO):
    def isatty(self):
        return True


def test_folding():
    s = Style.plain()
    ten = "\n".join(f"line {i}" for i in range(1, 11))
    assert [x.split("│ ")[1] for x in fold_output("bash", ten, s)] == \
        ["line 8", "line 9", "line 10", "… +7 lines above"]
    assert [x.split("│ ")[1] for x in fold_output("read_file", ten, s)] == \
        ["line 1", "line 2", "line 3", "… +7 lines below"]
    four = "a\nb\nc\nd"
    assert len(fold_output("bash", four, s)) == 4          # hiding one line saves nothing


def test_diffs():
    from core.tools.layer import unified
    s = Style.plain()
    d, add, rem = unified("calc.py", "def add(a, b):\n    return a - b\n",
                          "def add(a, b):\n    return a + b\n")
    assert (add, rem) == (1, 1)
    body = [x.split("│ ", 1)[1] for x in D.render(d, s)]
    assert "-    return a - b" in body and "+    return a + b" in body
    new, add, _ = unified("n.py", None, "".join(f"x{i}\n" for i in range(30)))
    shown = D.render(new, s)
    assert add == 30 and len(shown) == D.NEW_FILE_LINES + 1 and "+22 lines" in shown[-1]


def test_retry_discards_and_interrupt_says_so():
    from core.render.live import LiveRenderer
    evs = [{"type": "context_assembled", "turn": 1},
           {"type": "assistant_delta", "display": True, "turn": 1, "text": "Half a sen"},
           {"type": "model_retrying", "display": True, "turn": 1, "attempt": 2,
            "kind": "overloaded", "delay_s": 0.0, "discarded_chars": 10},
           {"type": "assistant_delta", "display": True, "turn": 1, "text": "A whole sentence."},
           {"type": "model_response", "turn": 1, "text": "A whole sentence."}]
    got, redraws, _ = screen(evs, styled=False)
    assert got.splitlines() == ["Half a sen", "↻ overloaded · retrying in 0.0 s (attempt 2)",
                                "— discarded by the retry —", "A whole sentence."], got
    assert redraws == 0
    evs = [{"type": "assistant_delta", "display": True, "turn": 1, "text": "I will now"},
           {"type": "interrupted", "turn": 1, "at": "model", "why": "user", "shown_chars": 10}]
    got, _, _ = screen(evs)
    assert got.splitlines()[-1] == "⎋ interrupted · the model will not see this partial reply"


def test_a_wrong_preview_is_redrawn_and_counted():
    evs = [{"type": "assistant_delta", "display": True, "turn": 1, "text": "Wrong"},
           {"type": "model_response", "turn": 1, "text": "Right"}]
    got, redraws, _ = screen(evs)
    assert redraws == 1 and got.splitlines()[-1] == "Right"


def test_the_emulator_refuses_a_fourth_code():
    try:
        vt.Screen().feed("\x1b[H")
    except vt.Unsupported:
        return
    raise AssertionError("vt accepted a cursor-home")


def test_trace_show_renders_the_golden_fixture():
    from core.trace import read
    rec = read(ROOT / "evals" / "fixtures" / "g1_session.jsonl")
    text = render(rec.events, text=rec.text)
    assert "✗ bash  rm test_calc.py  · denied · shell.destructive.rm" in text
    assert "All tests passed." in text


if __name__ == "__main__":
    t_all = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        print(f"  ok  {name}")
    print(f"render: PASS  ({time.monotonic() - t_all:.1f}s)")
