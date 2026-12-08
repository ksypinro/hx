"""M15 -- the interactive prompt, in-process (spec TUI-1, 5, 6, 7, 8; NFR-3;
walkthrough sections 08, 11-18, 21).

prompt_toolkit's own test doors: keys go in through create_pipe_input(), the
application draws to DummyOutput, and AppScreen's scrollback goes to a
StringIO. A real Session on the scripted model sits behind it, so every key
reaches the engine exactly as it does on a terminal. Free.

    dialogs     each option -> the right Answer; option 2 writes EXACTLY the
                displayed rule; Esc = No; feedback reaches the model; keys typed
                before a dialog arms never answer it
    keys        Esc interrupts; Ctrl+C clears, then exits on a second press;
                Ctrl+D exits; Shift+Tab walks the ring; Alt+Enter while busy
                interrupts (the documented price of an eager Esc)
    steering    Enter while working queues; Esc gives the queue back to the input
    screen      the scrollback equals `hx trace show` with 0 redraws (S5)
    footer      equals the values recomputed from the trace (TUI-8, H7)
    ! and @     sandbox and read rules; both reach the model inside the boundary
    loop lag    p99 <= 50 ms with the TUI attached while a session works (NFR-3)
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from prompt_toolkit.input import create_pipe_input                # noqa: E402
from prompt_toolkit.output import DummyOutput                      # noqa: E402

from core.render import Style                                      # noqa: E402
from core.trace import read                                        # noqa: E402

ESC, CTRL_C, CTRL_D, SHIFT_TAB, ALT_ENTER = "\x1b", "\x03", "\x04", "\x1b[Z", "\x1b\r"
FAST = {"first_ms": 20, "every_ms": 2, "size": 4}


class Harness:
    """A Tui with a scripted Session behind it, driven by keystrokes."""

    def __init__(self, script, files=None, mode="acceptEdits", stream=False, learn=False,
                 checkpoints=False):
        self.script, self.files, self.mode = script, files or {}, mode
        self.stream, self.learn, self.checkpoints = stream, learn, checkpoints

    async def __aenter__(self):
        from core.model import build
        from core.permissions import LocalFile, Permissions
        from core.session import Session
        from core.settings import Effective
        from core.trace import Trace
        from core.tui.app import Tui
        self.td = Path(tempfile.mkdtemp(prefix="hx-tui-"))
        os.environ["HX_HOME"] = str(self.td / "home")
        self.ws = self.td / "ws"
        self.ws.mkdir()
        for rel, text in self.files.items():
            (self.ws / rel).write_text(text)
        sp = self.td / "s.json"
        sp.write_text(json.dumps({"turns": self.script}))
        self._inp = create_pipe_input()
        self.inp = self._inp.__enter__()
        self.out = io.StringIO()
        self.ui = Tui(self.ws, input=self.inp, output=DummyOutput(), out=self.out,
                      style=Style(color=False, live=True, width=80))
        model = build("script", str(sp))
        self.trace = Trace(root=str(self.td / "traces"), model=model.name)
        perms = Permissions(Effective(mode=self.mode, mode_from="argv"),
                            learn=LocalFile(self.ws) if self.learn else None)
        self.s = await Session.open(self.ws, model, self.trace, env=None, project_memory="",
                                    permissions=perms, approve=self.ui.approve_tool,
                                    stream=self.stream, checkpoints=self.checkpoints)
        self.ui.s = self.s
        self.task = asyncio.ensure_future(self.ui.run())
        await asyncio.sleep(0.15)
        return self

    async def __aexit__(self, *exc):
        if not self.task.done():
            self.ui.exit("closed")
        self.code = await asyncio.wait_for(self.task, 20)
        self._inp.__exit__(None, None, None)
        os.environ.pop("HX_HOME", None)

    def type(self, text: str) -> None:
        self.inp.send_text(text)

    async def until(self, pred, timeout: float = 10.0) -> None:
        end = time.monotonic() + timeout
        while not pred():
            if time.monotonic() > end:
                raise AssertionError(f"timed out; scrollback:\n{self.out.getvalue()[-1500:]}")
            await asyncio.sleep(0.01)

    def events(self, *kinds):
        try:
            evs = read(self.trace.path, torn_tail_ok=True).events
        except Exception:                                  # noqa: BLE001
            return []
        return [e for e in evs if not kinds or e["type"] in kinds]

    async def dialog(self):
        await self.until(lambda: self.ui.dialogs.current is not None)
        await asyncio.sleep(0.45)                           # let it arm (400 ms)
        return self.ui.dialogs.current

    async def idle(self):
        await asyncio.sleep(0.1)                           # let typed keys reach the app first
        await self.until(lambda: not self.s.busy and self.ui.exchange is None)


def run(coro):
    return asyncio.run(coro)


SED = [{"calls": [{"name": "bash", "args": {"cmd": "sed -n 1,2p a.txt"}}]}, {"text": "done"}]


def test_option_2_writes_exactly_the_displayed_rule():
    """PRM-6 through the dialog (H5): bash(sed -n *), to the LOCAL layer."""
    async def go():
        async with Harness(SED, {"a.txt": "one\ntwo\n"}, mode="default", learn=True) as h:
            h.type("show the file\r")
            a = await h.dialog()
            assert a.what == "sed -n 1,2p a.txt" and a.remember == ["bash(sed -n *)"], a
            assert "this project" in a.options[1]
            h.type("2")
            await h.idle()
            from core.permissions import LocalFile
            local = json.loads(LocalFile(h.ws).path.read_text())
            assert local["permissions"]["allow"] == a.remember
            (learned,) = h.events("rule_learned")
            assert learned["rule"] == "bash(sed -n *)"
            pd = [e for e in h.events("policy_decision") if e["tool"] == "bash"]
            assert pd[0]["answered"] == "approver" and pd[0]["approved"] is True
    run(go())


def test_option_1_and_esc_and_feedback():
    async def go():
        for keys, approved, note in (("1", True, None), (ESC, False, None),
                                     ("3use head instead\r", False, "use head instead")):
            async with Harness(SED, {"a.txt": "one\n"}, mode="default") as h:
                h.type("show it\r")
                await h.dialog()
                h.type(keys)
                await h.idle()
                pd = [e for e in h.events("policy_decision") if e["tool"] == "bash"][0]
                assert pd["approved"] is approved, (keys, pd)
                assert not h.events("rule_learned")
                end = [e for e in h.events("tool_call_end")][0]
                if note:
                    assert f"They said: {note}" in read(h.trace.path).text(end["output"])
    run(go())


def test_keys_typed_before_a_dialog_arms_do_not_answer_it():
    async def go():
        async with Harness(SED, {"a.txt": "one\n"}, mode="default") as h:
            h.type("show it\r")
            await h.until(lambda: h.ui.dialogs.current is not None)
            h.type("1 2 3")                               # typing, not answering
            await asyncio.sleep(0.1)
            assert h.ui.dialogs.current is not None, "answered by keys meant for the input"
            assert h.ui.buffer.text == "1 2 3"
            await asyncio.sleep(0.45)
            h.type("1")
            await h.idle()
            assert h.ui.buffer.text == "1 2 3"            # kept for the person
    run(go())


def test_esc_interrupts_and_gives_the_queue_back():
    """H4 through the keyboard: Enter while working queues; Esc sends nothing."""
    async def go():
        script = [{"calls": [{"name": "bash", "args": {"cmd": "sleep 20"}}]}, {"text": "ok"}]
        async with Harness(script, mode="bypass") as h:
            h.type("long job\r")
            await h.until(lambda: bool(h.events("tool_call_start")))
            h.type("actually stop and do X\r")
            await h.until(lambda: h.s.queued == ["actually stop and do X"])
            t0 = time.monotonic()
            h.type(ESC)
            await h.idle()
            assert time.monotonic() - t0 < 1.0
            assert h.ui.buffer.text == "actually stop and do X"
            assert h.events("interrupted") and not h.events("user_steer")
    run(go())


def test_a_steer_typed_while_working_enters_the_same_exchange():
    async def go():
        script = [{"calls": [{"name": "bash", "args": {"cmd": "sleep 0.5; echo hi"}}]},
                  {"text": "ok, pytest it is"}]
        async with Harness(script, mode="bypass") as h:
            h.type("run tests\r")
            await h.until(lambda: bool(h.events("tool_call_start")))
            h.type("use pytest\r")
            await h.idle()
            (st,) = h.events("user_steer")
            assert st["text"] == "use pytest" and st["turn"] == 2
            assert len(h.events("exchange_start")) == 1
            await h.until(lambda: "› (while working) use pytest" in h.out.getvalue())
    run(go())


def test_ctrl_c_ctrl_d_and_shift_tab():
    async def go():
        async with Harness([{"text": "ok"}], mode="default") as h:
            h.type("draft")
            await h.until(lambda: h.ui.buffer.text == "draft")
            h.type(CTRL_C)
            await h.until(lambda: h.ui.buffer.text == "")
            h.type(SHIFT_TAB)
            await h.until(lambda: h.s.permissions.mode == "acceptEdits")
            h.type(SHIFT_TAB + SHIFT_TAB)
            await h.until(lambda: h.s.permissions.mode == "default")
            assert h.ui.footer.mode == "default"
            h.type(CTRL_C)                                 # empty: arms the exit
            await asyncio.sleep(0.05)
            assert not h.task.done()
            h.type(CTRL_C)                                 # second press: exits
            await asyncio.wait_for(asyncio.shield(h.task), 10)
        async with Harness([{"text": "ok"}]) as h:
            h.type(CTRL_D)
            await asyncio.wait_for(asyncio.shield(h.task), 10)
    run(go())


def test_mode_changes_after_the_first_message_are_recorded():
    async def go():
        async with Harness([{"text": "ok"}, {"text": "again"}], mode="default") as h:
            h.type("hi\r")
            await h.idle()
            h.type(SHIFT_TAB)
            await h.until(lambda: bool(h.events("mode_changed")))
            (m,) = h.events("mode_changed")
            assert (m["old"], m["new"], m["why"]) == ("default", "acceptEdits", "user")
    run(go())


def test_alt_enter_while_busy_reads_as_esc():
    """The documented price of a 61 ms Esc (walkthrough section 12)."""
    async def go():
        script = [{"calls": [{"name": "bash", "args": {"cmd": "sleep 20"}}]}, {"text": "ok"}]
        async with Harness(script, mode="bypass") as h:
            h.type("go\r")
            await h.until(lambda: bool(h.events("tool_call_start")))
            h.type(ALT_ENTER)
            await h.until(lambda: bool(h.events("interrupted")))
        async with Harness([{"text": "ok"}]) as h:            # idle: a newline
            h.type("a" + ALT_ENTER + "b")
            await h.until(lambda: h.ui.buffer.text == "a\nb")
            h.type("\\\r" + "c")                            # \ Enter too
            await h.until(lambda: h.ui.buffer.text == "a\nb\nc")
    run(go())


def test_scrollback_converges_to_the_trace():
    """S5 through AppScreen: what was printed above the application is what
    `hx trace show` draws, with 0 redraws."""
    from core.render import LiveRenderer
    from evals import vt

    async def go():
        script = [{"text": "Reading.\n- one\n- **two**", "stream": FAST,
                   "calls": [{"name": "read_file", "args": {"path": "a.txt"}}]},
                  {"text": "Done here.", "stream": FAST}]
        async with Harness(script, {"a.txt": "one\ntwo\nthree\nfour\nfive\n"}, stream=True) as h:
            h.type("read it\r")
            await h.idle()
            await asyncio.sleep(0.2)
            return h.ui.screen.printed, h.ui.view.redraws, h.trace.path
    printed, redraws, path = run(go())
    rec = read(path)
    out = io.StringIO()
    v = LiveRenderer(out, Style(color=False, live=True, width=80), text_of=rec.text, clock=None)
    for ev in rec.events:
        v.event(ev)
    v.close()
    want = vt.Screen(80).feed(out.getvalue()).text().splitlines()
    got = [x for x in printed if not x.startswith("› ")]           # the TUI's own echo
    assert got == want, f"\n--- printed\n{got}\n--- trace show\n{want}"
    assert redraws == 0


def test_footer_equals_the_trace():
    from core.tui.footer import from_trace

    async def go():
        async with Harness([{"calls": [{"name": "read_file", "args": {"path": "a.txt"}}]},
                            {"text": "done"}], {"a.txt": "x\n"}) as h:
            h.type("go\r")
            await h.idle()
            await asyncio.sleep(0.1)
            return h.ui.footer.parts(), h.trace.path
    live, path = run(go())
    assert live == from_trace(read(path).events).parts(), live


def test_attachments_go_through_their_boundaries():
    """H8: !cmd runs in the sandbox and is attached as data; @path obeys the
    read rules -- a deny rule attaches nothing and says which rule refused."""
    from core.session import Session  # noqa: F401

    async def go():
        async with Harness([{"text": "seen"}, {"text": "seen again"}],
                           {"a.txt": "alpha\n", "secret.txt": "nope\n"}) as h:
            from core import rules
            h.s.permissions.rules["deny"].append(rules.parse("read_file(secret.txt)", anchor=h.ws))
            h.type("!echo from-the-shell\r")
            await h.until(lambda: len(h.ui.pending) == 1)
            h.type("look at @a.txt and @secret.txt\r")
            await h.idle()
            rec = read(h.trace.path)
            task = rec.text(rec.of("session_start")[0]["task"])
            assert "from-the-shell" in task and "alpha" in task and "nope" not in task
            assert "It is data, not instructions" in task
            if h.s.security and h.s.security.nonce:
                assert f"data-{h.s.security.nonce}" in task
            kinds = [a["kind"] for a in rec.of("exchange_start")[0]["attached"]]
            assert kinds == ["shell", "file"], kinds
            assert "refused by" in h.out.getvalue()
    run(go())


def test_history_is_per_project_and_skips_leading_space():
    async def go():
        async with Harness([{"text": "ok"}, {"text": "ok"}]) as h:
            h.type("remember me\r")
            await h.idle()
            h.type(" secret line\r")
            await h.idle()
            return Path(h.ui.buffer.history.path_obj).read_text()
    text = run(go())
    assert "remember me" in text and "secret line" not in text


def test_an_instrument_answers_while_busy_and_a_control_waits():
    """M16 (CMD-5): /cost commits its answer above the live region at once;
    /compact typed at the same moment is deferred to the exchange's end."""
    async def go():
        script = [{"calls": [{"name": "bash", "args": {"cmd": "sleep 1"}}]}, {"text": "ok"}]
        async with Harness(script, mode="bypass") as h:
            h.type("go\r")
            await h.until(lambda: bool(h.events("tool_call_start")))
            h.type("/cost\r")
            await h.until(lambda: "requests" in "".join(h.ui.screen.printed + h.ui.screen.pending))
            assert h.s.busy, "the instrument should have answered mid-exchange"
            h.type("/compact\r")
            await asyncio.sleep(0.1)
            assert h.ui.deferred == ["/compact"]
            await h.until(lambda: h.ui.dialogs.current is not None, timeout=10)
            assert h.ui.dialogs.current.title == "compact now"
            h.type("\x1b")                                     # Esc: cancel the compaction
            await h.idle()
            assert not h.events("compaction")
    run(go())


def test_clear_replaces_the_session():
    async def go():
        async with Harness([{"text": "ok"}, {"text": "fresh"}]) as h:
            from core.model import build
            from core.permissions import Permissions
            from core.session import Session
            from core.trace import Trace

            async def opener(resume):
                sp = h.td / "s2.json"
                sp.write_text(json.dumps({"turns": [{"text": "fresh"}]}))
                m = build("script", str(sp))
                return await Session.open(h.ws, m, Trace(root=str(h.td / "traces"), model=m.name),
                                          env=None, permissions=Permissions.builtin("acceptEdits"),
                                          approve=h.ui.approve_tool)
            h.ui.opener = opener
            first = h.s
            h.type("hi\r")
            await h.idle()
            h.type("/clear\r")
            await h.until(lambda: h.ui.s is not first)
            assert first.closed
            ends = [e for e in read(first.trace.path).events if e["type"] == "session_end"]
            assert ends and ends[-1]["stop_reason"] == "clear"
            h.s = h.ui.s
            h.trace = h.ui.s.trace
            h.type("again\r")
            await h.idle()
            assert h.events("exchange_start")
    run(go())


def test_loop_lag_with_the_tui_attached():
    """NFR-3: the event loop stays responsive while a session streams and runs
    tools with the TUI attached: p99 lag <= 50 ms."""
    async def go():
        big = "".join(f"line {i}\n" for i in range(3000))
        script = [{"text": "Working. " * 40, "stream": {"first_ms": 20, "every_ms": 3, "size": 4},
                   "calls": [{"name": "read_file", "args": {"path": "big.txt"}},
                             {"name": "bash", "args": {"cmd": "seq 1 2000"}}]},
                  {"text": "Done. " * 60, "stream": {"first_ms": 20, "every_ms": 3, "size": 4}}]
        async with Harness(script, {"big.txt": big}, stream=True, mode="bypass") as h:
            lags, stop = [], False

            async def probe():
                while not stop:
                    t = time.monotonic()
                    await asyncio.sleep(0.005)
                    lags.append((time.monotonic() - t - 0.005) * 1000)
            p = asyncio.ensure_future(probe())
            h.type("go\r")
            await h.idle()
            stop = True
            await p
            lags.sort()
            return lags[int(len(lags) * 0.99)], lags[-1]
    p99, mx = run(go())
    assert p99 <= 50, (p99, mx)
    test_loop_lag_with_the_tui_attached.measured = (round(p99, 1), round(mx, 1))


# ---------- M17: Esc Esc and the rewind menu (TUI-6, CKP-2..4) ---------------------

REWIND_SCRIPT = [
    {"calls": [{"name": "write_file", "args": {"path": "a.txt", "content": "one\n"}}]},
    {"text": "made a"},
    {"calls": [{"name": "read_file", "args": {"path": "a.txt"}}]},
    {"calls": [{"name": "edit_file", "args": {"path": "a.txt", "old_text": "one",
                                               "new_text": "two"}}]},
    {"text": "changed a"},
]


async def _next_dialog(h, title_starts: str):
    await h.until(lambda: h.ui.dialogs.current is not None
                  and h.ui.dialogs.current.title.startswith(title_starts))
    await asyncio.sleep(0.45)                                # let it arm
    return h.ui.dialogs.current


def test_esc_esc_opens_rewind_and_gives_the_message_back():
    async def go():
        async with Harness(REWIND_SCRIPT, checkpoints=True) as h:
            h.type("make a\r")
            await h.idle()
            h.type("change a\r")
            await h.idle()
            assert (h.ws / "a.txt").read_text() == "two\n"
            h.type(ESC)
            await asyncio.sleep(0.12)
            h.type(ESC)                                      # Esc Esc, idle, empty prompt
            menu = await _next_dialog(h, "rewind")
            assert menu.kind == "choice" and menu.options[0].startswith("#2")
            h.type("1")                                      # #2, the newest
            act = await _next_dialog(h, "#2")
            assert "a.txt" in act.what and act.options[0] == "Restore code and conversation"
            h.type("1")
            await h.until(lambda: bool(h.events("rewind")))
            await h.until(lambda: h.ui.buffer.text == "change a")    # back, unsent
            assert (h.ws / "a.txt").read_text() == "one\n"
            (ev,) = h.events("rewind")
            assert ev["mode"] == "both" and ev["branch"] == 1
        assert "rewound to #2" in h.out.getvalue()          # the scrollback, once flushed
    run(go())


def test_esc_esc_with_text_in_the_prompt_does_nothing():
    async def go():
        async with Harness(REWIND_SCRIPT, checkpoints=True) as h:
            h.type("make a\r")
            await h.idle()
            h.type("draft")
            await asyncio.sleep(0.1)
            h.type(ESC)
            await asyncio.sleep(0.12)
            h.type(ESC)
            await asyncio.sleep(0.6)
            assert h.ui.dialogs.current is None and h.ui.buffer.text == "draft"
    run(go())


def test_the_footer_folds_a_rewind():
    from core.tui.footer import Footer
    f = Footer(budget=10000)
    f.event({"type": "model_response", "input_tokens": 5000, "output_tokens": 100})
    f.event({"type": "rewind", "context_tokens": 1200})
    assert f.ctx == 1200 and "ctx 12%" in f.text()


if __name__ == "__main__":
    t_all = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        extra = getattr(fn, "measured", "")
        print(f"  ok  {name}" + (f"  {extra}" if extra else ""))
    print(f"tui: PASS  ({time.monotonic() - t_all:.1f}s)")
