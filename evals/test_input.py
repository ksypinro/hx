"""M22 -- the input paths TUI-1 and TUI-7 name, each driven by keystrokes
(spec TUI-1, TUI-7/P0; walkthrough M22 section 07, the audit's finding).

The audit found these paths built at M15 and never pinned by a test: multi-line
input (backslash-Enter and Ctrl+J), a large paste, history recall (Up) and its
search (Ctrl+R), Ctrl+G's $EDITOR, and `/` completion. Each now has one. They
run in-process against prompt_toolkit's pipe input, as evals/test_tui.py does;
evals/test_tty.py covers the real terminal.
"""
from __future__ import annotations

import asyncio
import os
import stat
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "evals")]

from core.trace import read  # noqa: E402
from test_tui import Harness, run  # noqa: E402

UP, CTRL_R, CTRL_G, CTRL_J, TAB = "\x1b[A", "\x12", "\x07", "\x0a", "\t"


def first_task(h) -> str:
    rec = read(h.trace.path)
    return rec.text(rec.of("session_start")[0]["task"])


def test_backslash_enter_and_ctrl_j_make_one_message():
    async def go():
        async with Harness([{"text": "ok"}]) as h:
            h.type("line one\\\r")                     # backslash Enter: a newline
            h.type("line two" + CTRL_J + "line three\r")
            await h.idle()
            return first_task(h)
    assert run(go()) == "line one\nline two\nline three"


def test_a_large_paste_is_one_message():
    body = "\n".join(f"row {i}" for i in range(2000))

    async def go():
        async with Harness([{"text": "ok"}]) as h:
            h.type("\x1b[200~" + body + "\x1b[201~")   # bracketed paste
            await asyncio.sleep(0.3)
            assert not h.events("exchange_start"), "a newline in a paste submitted it"
            h.type("\r")
            await h.idle()
            return first_task(h)
    assert run(go()) == body


def test_up_recalls_and_ctrl_r_searches_this_projects_history():
    async def go():
        async with Harness([{"text": "ok"}, {"text": "ok"}, {"text": "ok"}]) as h:
            h.type("alpha message\r")
            await h.idle()
            h.type("beta message\r")
            await h.idle()
            h.type(UP)
            await h.until(lambda: h.ui.buffer.text == "beta message", timeout=3)
            h.ui.buffer.reset()
            h.type("mess" + CTRL_R)                        # newest match first
            await h.until(lambda: h.ui.buffer.text == "beta message", timeout=3)
            h.type(CTRL_R)                                 # again: the next older one
            await h.until(lambda: h.ui.buffer.text == "alpha message", timeout=3)
            h.ui.buffer.reset()
            h.type("alp" + CTRL_R + "\r")                  # found, then sent
            await h.until(lambda: len(h.events("exchange_start")) == 3, timeout=5)
            return True
    assert run(go())


def test_ctrl_g_edits_the_input_in_editor():
    td = Path(tempfile.mkdtemp(prefix="hx-editor-"))
    ed = td / "editor.sh"
    ed.write_text('#!/bin/sh\nprintf "written in the editor" > "$1"\n')
    ed.chmod(ed.stat().st_mode | stat.S_IEXEC)
    old = {k: os.environ.get(k) for k in ("EDITOR", "VISUAL")}
    os.environ["EDITOR"] = os.environ["VISUAL"] = str(ed)
    try:
        async def go():
            async with Harness([{"text": "ok"}]) as h:
                h.type("draft")
                await asyncio.sleep(0.1)
                h.type(CTRL_G)
                await h.until(lambda: h.ui.buffer.text.strip() == "written in the editor", timeout=10)
                h.type("\r")
                await h.idle()
                return first_task(h)
        assert run(go()).strip() == "written in the editor"
    finally:
        for k, v in old.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)


def test_slash_completes_commands_at_the_start_only():
    from core.commands import REGISTRY
    from core.tui.complete import HxCompleter
    from prompt_toolkit.document import Document
    c = HxCompleter(REGISTRY, lambda: [])
    got = [x.text for x in c.get_completions(Document("/cos"), None)]
    assert any(g.endswith("cost") for g in got), got
    assert not list(c.get_completions(Document("tell me /cos"), None)), "mid-line / completed"

    async def go():
        async with Harness([{"text": "ok"}]) as h:
            h.type("/cos")
            await h.until(lambda: h.ui.buffer.complete_state is not None, timeout=5)
            h.type(TAB)
            await h.until(lambda: h.ui.buffer.text.startswith("/cost"), timeout=3)
            h.type("\r")                                   # Enter applies the completion
            await asyncio.sleep(0.1)
            if h.ui.buffer.text.strip():
                h.type("\r")                               # ...and Enter runs it
            await h.until(lambda: "requests" in "".join(h.ui.screen.printed + h.ui.screen.pending)
                          or "$" in h.out.getvalue(), timeout=5)
            return h.ui.buffer.text
    assert run(go()) == ""


def test_ctrl_o_pages_the_full_transcript():
    """TUI-3: Ctrl+O shows M1's full transcript of this session, every byte of
    the tool output the scrollback folded."""
    import pydoc
    paged, real = [], pydoc.pager
    pydoc.pager = paged.append
    try:
        async def go():
            script = [{"calls": [{"name": "bash", "args": {"cmd": "seq 1 40"}}]}, {"text": "done"}]
            async with Harness(script, mode="bypass") as h:
                h.type("count\r")
                await h.idle()
                assert "lines above" in h.out.getvalue(), \
                    "the scrollback should fold 40 lines"
                h.type("\x0f")                            # Ctrl+O
                await h.until(lambda: bool(paged), timeout=5)
        run(go())
    finally:
        pydoc.pager = real
    lines = [ln.strip() for ln in paged[0].splitlines()]
    assert all(str(i) in lines for i in range(1, 41)) and "count" in paged[0], paged[0][-400:]


if __name__ == "__main__":
    t0 = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        print(f"  ok  {name}")
    print(f"input: PASS  ({time.monotonic() - t0:.1f}s)")
