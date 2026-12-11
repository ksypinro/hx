"""M15 -- hx's interactive front end (spec CLI-1, TUI-1..9, SES-4, SBX-2;
walkthrough sections 07-19).

A prompt_toolkit Application, NOT full screen, on hx's own event loop. It owns
the terminal and nothing else:

  H1  every change to the session goes through a Session or Permissions
      method -- send, steer, interrupt, answer, set_mode -- each reachable from
      print mode's stream-json channel too
  H7  everything it shows comes from the event stream: M14's renderer writes
      the scrollback (through AppScreen), the footer folds events

The live region, top to bottom: committed-not-yet-printed lines and M14's
tail; the queue; a dialog; the input line; a transient note; the footer.

Book: none -- a terminal front end; it renders what the session records and implements no chapter.
"""
from __future__ import annotations

import asyncio
import os
import pydoc
import signal
import sys
import time
from pathlib import Path

NOTICE_RUN = 3                  # M20 (A9): notice exchanges in a row, at most

from prompt_toolkit.application import Application, run_in_terminal
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import ANSI
from prompt_toolkit.key_binding import merge_key_bindings
from prompt_toolkit.key_binding.defaults import load_key_bindings
from prompt_toolkit.layout import HSplit, Layout, Window
from prompt_toolkit.layout.containers import ConditionalContainer
from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension
from prompt_toolkit.styles import Style as PTStyle
from prompt_toolkit.widgets import SearchToolbar

from .. import attach
from ..render import LiveRenderer
from ..render.style import Style
from ..render.tools import fold_output
from .complete import HxCompleter, workspace_paths
from .dialog import Dialogs, network_ask, plan_ask, question_ask, tool_ask
from .dialog import render as render_dialog


async def ask_line(text: str, opts: list[str]) -> int | None:
    """A numbered question on the terminal, before the full screen starts."""
    import sys as _sys
    if not _sys.stdin.isatty():
        return None
    q = "\n".join([f"? {text}", *(f"  {i}. {o}" for i, o in enumerate(opts, 1)), "> "])
    try:
        a = (await asyncio.to_thread(input, q)).strip()
    except (EOFError, KeyboardInterrupt):
        return None
    return int(a) if a.isdigit() and 1 <= int(a) <= len(opts) else None
from .footer import Footer
from .history import ProjectHistory
from .screen import AppScreen

ESC_TIMEOUT_S = float(os.getenv("HX_ESC_TIMEOUT", "0.05"))   # section 05, measurement 6
CTRL_C_WINDOW_S = 2.0
STYLE = PTStyle.from_dict({
    "dim": "#888888", "ask": "ansiyellow bold", "what": "bold", "sel": "ansiblue bold",
    "footer": "#888888", "queue": "ansiyellow", "note": "ansiyellow", "prompt": "bold"})


class Tui:
    def __init__(self, workspace, *, input=None, output=None, out=None, style=None,
                 history: bool = True):
        self.workspace = Path(workspace).resolve()
        self.s = None                                   # the Session, once opened
        self.out = out or sys.stdout
        self.dialogs = Dialogs(self.invalidate)
        self.screen = AppScreen(self.invalidate, out=self.out)
        cols = self._cols(output)
        st = style or Style.detect(self.out)
        self.style = Style(color=st.color, live=True, width=cols)
        self.view = LiveRenderer(self.out, self.style, screen=self.screen, spinner=True)
        self.footer = Footer()
        self.follow_task = None
        self.note, self.note_until = "", 0.0
        self.running: dict | None = None               # the tool call in flight (events)
        self.exchange: asyncio.Task | None = None
        self.deferred: list[str] = []                  # / and ! typed while working
        self.notice_run = 0                             # M20 (A9): notice exchanges in a row
        self.pending: list = []                        # ! output waiting for the next message
        self.last_ctrl_c = 0.0
        self.last_esc = 0.0                             # M17: Esc Esc opens rewind (TUI-6)
        self.why_exit, self.exit_code = "closed", 0
        self.show_tasks = False                         # M18 (TUI-6): Ctrl+T
        self._paths: list[str] = []
        from ..commands import REGISTRY
        self.commands = REGISTRY                        # M16: the engine's registry (K1)
        self.opener = None                              # async (resume_id|None) -> Session
        self.search = SearchToolbar()
        self.buffer = Buffer(multiline=True,
                             history=ProjectHistory(self.workspace) if history else None,
                             completer=HxCompleter(REGISTRY, lambda: self._paths),
                             complete_while_typing=True)
        self.feedback = Buffer(multiline=False)
        self.feedback_window = Window(BufferControl(self.feedback), height=1,
                                      get_line_prefix=lambda *a: "  › ")
        from .keys import bindings
        self.app = Application(layout=self._layout(), style=STYLE, full_screen=False,
                               key_bindings=merge_key_bindings([load_key_bindings(),
                                                                bindings(self)]),
                               input=input, output=output, mouse_support=False,
                               erase_when_done=False)
        self.app.ttimeoutlen = ESC_TIMEOUT_S
        self.app.timeoutlen = 0.5
        self.app.key_processor.after_key_press += self._key_pressed   # after: a key never disarms itself

    # ---- small helpers ----

    def _cols(self, output=None) -> int:
        try:
            return (output.get_size().columns if output is not None
                    else os.get_terminal_size(self.out.fileno()).columns)
        except (OSError, ValueError, AttributeError):
            return 80

    def columns(self) -> int:
        try:
            return self.app.output.get_size().columns
        except Exception:                               # noqa: BLE001
            return 80

    def invalidate(self) -> None:
        app = getattr(self, "app", None)
        if app is not None and app.is_running:
            app.invalidate()

    def _key_pressed(self, _kp) -> None:
        self.dialogs.last_key = time.monotonic()

    def say(self, text: str, seconds: float = 3.0) -> None:
        self.note, self.note_until = text, time.monotonic() + seconds
        self.invalidate()

    def commit(self, lines: list[str]) -> None:
        """A front-end line in the scrollback (an echo, a command's output):
        through the renderer, so its partial-line state stays right."""
        self.view._finish_text()
        self.view._commit(lines)

    @property
    def busy(self) -> bool:
        return self.s is not None and self.s.busy

    # ---- the layout ----

    def _layout(self) -> Layout:
        dialog = Condition(lambda: self.dialogs.current is not None)
        fb = Condition(lambda: self.dialogs.current is not None and self.dialogs.current.feedback)
        return Layout(HSplit([
            ConditionalContainer(Window(FormattedTextControl(self.screen.region),
                                        dont_extend_height=True, wrap_lines=True),
                                 filter=Condition(lambda: self.screen.lines() > 0)),
            ConditionalContainer(Window(FormattedTextControl(self._queue_text),
                                        dont_extend_height=True, wrap_lines=True),
                                 filter=Condition(lambda: bool(self.s and self.s.queued))),
            ConditionalContainer(Window(FormattedTextControl(self._tasks_text),
                                        dont_extend_height=True, wrap_lines=True),
                                 filter=Condition(lambda: self.show_tasks)),
            ConditionalContainer(Window(FormattedTextControl(self._dialog_text),
                                        dont_extend_height=True, wrap_lines=True),
                                 filter=dialog),
            ConditionalContainer(self.feedback_window, filter=fb),
            Window(BufferControl(self.buffer, search_buffer_control=self.search.control),
                   get_line_prefix=self._prefix, wrap_lines=True, dont_extend_height=True,
                   height=Dimension(min=1, max=12)),
            self.search,
            ConditionalContainer(Window(FormattedTextControl(
                lambda: [("class:note", self.note)]), height=1),
                filter=Condition(lambda: bool(self.note) and time.monotonic() < self.note_until)),
            Window(FormattedTextControl(lambda: [("class:footer",
                                                  self.footer.text(self.columns()))]),
                   height=1),
        ]), focused_element=self.buffer)

    def _prefix(self, lineno, wrap_count):
        if lineno == 0 and wrap_count == 0:
            return [("class:prompt", "hx> ")]
        return [("class:dim", "... " if wrap_count == 0 else "    ")]

    def _queue_text(self):
        q = self.s.queued if self.s else []
        return [("class:queue", "".join(f"⏵ queued  {t.splitlines()[0][:200]}\n" for t in q))]

    def _tasks_text(self):
        """M18: the list as the footer folded it from the events (H7)."""
        items = self.footer.todo or []
        if not items:
            return [("class:dim", "  no task list yet (the agent keeps one with todo)\n")]
        mark = {"completed": "[x]", "in_progress": "[>]", "pending": "[ ]"}
        out = [("class:dim", "  tasks\n")]
        for i in items:
            style = "class:what" if i.get("status") == "in_progress" else (
                "class:dim" if i.get("status") == "completed" else "")
            out.append((style, f"  {mark.get(i.get('status'), '[ ]')} {i.get('content')}\n"))
        return out

    def toggle_tasks(self) -> None:
        self.show_tasks = not self.show_tasks
        self.invalidate()

    def _dialog_text(self):
        a = self.dialogs.current
        return render_dialog(a, self.dialogs.armed()) if a else []

    # ---- the approvers (M13's interface, a third implementation) ----

    async def approve_tool(self, call, d):
        return await self.dialogs.ask(tool_ask(call, d, self.workspace))

    async def approve_network(self, host: str, port: int):
        r = self.running or {}
        calling = (r.get("args") or {}).get("cmd") if r.get("tool") == "bash" else r.get("tool")
        return await self.dialogs.ask(network_ask(host, port, calling))

    async def approve_mcp(self, step: str, payload: dict):
        """M21: a server's approval. At open the screen is not up yet, so the
        question is asked on the terminal; later (/clear, /resume) as a dialog."""
        from .dialog import mcp_answer, mcp_ask, mcp_text
        text, opts = mcp_text(step, payload)
        if not self.app.is_running:
            return mcp_answer(step, await ask_line(text, opts))
        # Every definition as the model will see it, in the scrollback before
        # the dialog, as a plan is (M18): a person approves what they can read.
        self.commit(text.splitlines())
        return mcp_answer(step, await self.dialogs.ask(mcp_ask(step, payload)))

    async def ask(self, kind: str, payload: dict):
        """M18: the session's ask callback -- a plan to approve, a question."""
        return await self.dialogs.ask(plan_ask(payload) if kind == "plan"
                                      else question_ask(payload))

    # ---- actions (H1: each is one engine method) ----

    def submit(self, text: str) -> None:
        if not text.strip():
            return
        from ..commands import UnknownCommand, parse
        try:
            found = parse(text, self.s.commands)
        except UnknownCommand as exc:
            self.say(f"unknown command {exc} (/help lists them)")
            self.buffer.text = text                    # a typo is never sent to the model
            return
        if found is not None or text.startswith("!"):
            instrument = found is not None and found[0].kind == "instrument"
            if self.busy and not instrument:
                self.deferred.append(text)            # CMD-5: waits for the exchange
                self.say(f"{text.split()[0]} runs when the exchange ends")
                return
            asyncio.ensure_future(self.run_input(text))   # instruments answer at once (K2)
            return
        if self.busy:
            asyncio.ensure_future(self._steer(text))
            return
        self.exchange = asyncio.ensure_future(self.run_exchange(text))

    async def _steer(self, text: str) -> None:
        att = await self._mentions(text)
        msg = attach.message(text, att, self._nonce())
        try:
            self.s.steer(msg)                          # H2: enters at the next batch boundary
        except RuntimeError:                           # the exchange ended meanwhile
            self.exchange = asyncio.ensure_future(self.run_exchange(text))
        self.invalidate()

    def _nonce(self):
        sec = getattr(self.s, "security", None)
        return sec.nonce if sec else None

    async def _mentions(self, text: str) -> list:
        out = []
        for p in attach.mentions(text):
            a = await attach.mention(self.s, p)
            if a.kind == "refused":
                self.commit([self.style.paint(f"  {a.text}", "warn")])
            else:
                out.append(a)
        return out

    # ---- M20: background tasks (TUI-6, A9) ----

    def to_background(self) -> None:
        """Ctrl+B: the running bash command becomes a task."""
        tid = self.s.to_background() if self.s is not None else None
        if tid is None:
            self.say("Ctrl+B moves a running bash command to the background; none is running")
        else:
            self.say(f"moved to the background as {tid} (/tasks lists it)")

    def _watch_tasks(self, s) -> None:
        bg = getattr(s, "bg", None)
        if bg is not None:
            bg.listeners.append(lambda t: self._task_ended(t))

    def _task_ended(self, t) -> None:
        if t.told or t.why == "session_closed":
            return
        self.say(f"task {t.id} {t.status} ({t.what[:40]})", 4.0)
        if self.exchange is None and self.notice_run < NOTICE_RUN:
            # Nobody is talking: the notice opens its own exchange. A running
            # exchange takes it at its next round (A9), so nothing to do then.
            self.notice_run += 1
            self.exchange = asyncio.ensure_future(self.run_exchange("", origin="task"))

    async def run_exchange(self, text: str, origin: str | None = None) -> None:
        if origin == "task":
            await asyncio.sleep(0)               # let a second ending join this one
            if not self.s.bg.unannounced():
                self.exchange = None
                return
            return await self._notice_exchange()
        self.notice_run = 0                      # the person spoke
        self.commit([self.style.paint("› ", "dim") + text.splitlines()[0]]
                    + [self.style.paint("  ", "dim") + x for x in text.splitlines()[1:]])
        att = self.pending + await self._mentions(text)
        self.pending = []
        msg = attach.message(text, att, self._nonce())
        try:
            r = await self.s.send(msg, attached=attach.records(att) or None)
            while r.stop_reason != "interrupted":
                await self.run_deferred()
                left = self.s.take_queued()
                if not left:
                    break
                more = "\n\n".join(left)
                self.commit([self.style.paint("› ", "dim") + more.splitlines()[0]])
                r = await self.s.send(more)
        except Exception as exc:                       # noqa: BLE001 -- keep the prompt alive
            self.commit([self.style.paint(f"! {type(exc).__name__}: {exc}", "fail")])
        finally:
            self.exchange = None
            self.invalidate()

    async def _notice_exchange(self) -> None:
        self.commit([self.style.paint("· a background task ended", "dim")])
        try:
            await self.s.send("", origin="task")
        except Exception as exc:                       # noqa: BLE001
            self.commit([self.style.paint(f"! {type(exc).__name__}: {exc}", "fail")])
        finally:
            self.exchange = None
            self.invalidate()

    async def run_deferred(self) -> None:
        while self.deferred:
            await self.run_input(self.deferred.pop(0))

    async def run_input(self, text: str) -> None:
        if text.startswith("!"):
            cmd = text[1:].strip()
            if not cmd:
                return
            self.commit([self.style.paint("$ ", "dim") + cmd])
            a = await attach.run_shell(self.s, cmd)
            out = a.text.split("\n", 1)[1] if "\n" in a.text else ""
            self.commit(fold_output("bash", out, self.style)
                        + [self.style.paint(f"  (exit {a.record['exit_code']} · attached to "
                                            "your next message)", "dim")])
            self.pending.append(a)
            return
        await self.run_command(text)

    async def run_command(self, text: str) -> None:
        """M16: the engine runs the command (core/commands.dispatch); the TUI does
        its part -- a confirmation first for the two that move the prefix (K6),
        and whatever `then` asks."""
        from ..commands import MustWait, dispatch, parse
        from ..policy import Answer  # noqa: F401
        from .commands import KEYS
        cmd, args = parse(text, self.s.commands)
        if cmd.name == "/compact" and not await self.confirm(*self._compact_price()):
            return
        if cmd.name == "/model" and args and not await self.confirm(*self._model_price(args)):
            return
        if cmd.name == "/memory" and args.startswith("edit"):
            await self._edit_memory(args)
            return
        if cmd.name == "/rewind" and not args:
            await self.open_rewind()                   # M17: the menu, as Esc Esc opens it
            return
        try:
            r = await dispatch(self.s, text, front="tui")
        except MustWait:
            self.deferred.append(text)
            return
        if cmd.name == "/diff" and r.ok and r.text.count("\n") > 20:
            import pydoc
            await run_in_terminal(lambda: pydoc.pager(r.text))
            return
        body = r.text if cmd.name != "/help" else KEYS + "\n" + r.text
        if cmd.name == "/rewind" and r.ok and args:
            body = ""                                  # M17: the renderer draws the rewind event
        self.commit([self.style.paint("› ", "dim") + text] +
                    [self.style.paint(x, "dim") if not r.ok else x for x in body.splitlines()])
        if r.then == "send":
            self.exchange = asyncio.ensure_future(self.run_exchange(r.message))
        elif r.then == "exit":
            self.exit("closed")
        elif r.then in ("clear", "resume"):
            await self.replace_session(r.message if r.then == "resume" else None,
                                       "clear" if r.then == "clear" else "resume")
        elif r.then == "fork":
            await self.replace_session(None, "forked", fork_name=r.message or "")
        if cmd.name == "/rewind" and r.ok and r.data.get("mode") in ("both", "conversation"):
            self._give_back(r.data.get("prompt") or "")

    async def confirm(self, title: str, detail: str) -> bool:
        from .dialog import Ask
        a = await self.dialogs.ask(Ask("confirm", title, detail, "Enter or 1 to go on · Esc cancels",
                                       ["Yes", "No"]))
        return bool(getattr(a, "allow", a))

    def _compact_price(self) -> tuple[str, str]:
        from .. import models
        s = self.s
        T = s.projected_now()
        c = models.table_price(s.model.name, T, cached=round(s.cached_share() * T), output=600)
        price = f"~${c:.4f}" if c is not None else "a summary call (price unknown)"
        return ("compact now", f"one summary call ({price}) · the next request will be mostly "
                               f"uncached (about {T:,} tokens before, much fewer after)")

    def _model_price(self, name: str) -> tuple[str, str]:
        from .. import models
        s = self.s
        T = s.projected_now()
        cold = models.table_price(name, T)
        warm = models.table_price(s.model.name, T, cached=round(s.cached_share() * T))
        fmt = lambda x: f"${x:.5f}" if x is not None else "unknown"          # noqa: E731
        info = models.lookup(name)
        win = f"window {info.window:,}" if info.window else "window unknown"
        return (f"switch model to {name}",
                f"the next request will be cold: about {T:,} tokens uncached, {fmt(cold)} "
                f"instead of {fmt(warm)} · {win}")

    async def _edit_memory(self, args: str) -> None:
        import os
        import subprocess
        files = list(self.s.memory_files)
        try:
            n = int(args.split()[1])
            path = os.path.expanduser(files[n - 1]["path"])
        except (IndexError, ValueError):
            self.say("usage: /memory edit N (see /memory)")
            return
        editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi"
        await run_in_terminal(lambda: subprocess.call([editor, path]))
        self.say("saved: it takes effect in the next session (/clear)")

    async def replace_session(self, resume: str | None, why: str,
                              fork_name: str | None = None) -> None:
        """/clear, /resume and (M17) /branch: close this session, open the
        next, keep the screen. A fork is made from the CLOSED file, so the
        parent hash it records is the parent's final one (SES-7)."""
        if self.opener is None:
            self.say("this front end cannot replace its session")
            return
        old = self.s
        await old.close(stop_reason=why)
        if self.follow_task is not None:
            await self.follow_task
        if fork_name is not None:
            from ..store import fork
            try:
                resume = fork(old.trace.path, self.workspace, name=fork_name or None).stem
            except (OSError, ValueError) as exc:
                self.commit([self.style.paint(f"! fork failed: {exc}", "fail")])
                resume = old.trace.session_id
        try:
            new = await self.opener(resume)
        except Exception as exc:                       # noqa: BLE001
            self.commit([self.style.paint(f"! {exc}", "fail")])
            self.s = await self.opener(None)
            new = self.s
        self.s = new
        self.footer = Footer(mode=new.permissions.mode, budget=getattr(new.budget, "tokens", None))
        self.footer.todo = [dict(i) for i in new.tasks.items] or None   # M18: a resumed list
        self.follow_task = asyncio.ensure_future(self.follow(new.events()))
        self._watch_tasks(new)                           # M20
        self.commit([self.style.paint(f"· session {new.trace.session_id}"
                                      + (f" (resumed: {new.exchange} exchange(s))" if resume else ""),
                                      "dim")])

    # ---- M17: the rewind menu (CKP-2..4, TUI-6; walkthrough section 17) ----

    def _give_back(self, prompt: str) -> None:
        """After a conversation rewind the message goes back in the prompt,
        unsent: "ask that again, differently" is one edit and Enter."""
        if prompt and not self.buffer.text:
            self.buffer.text = prompt
            self.buffer.cursor_position = len(prompt)
        self.invalidate()

    async def open_rewind(self) -> None:
        from .dialog import Ask
        s = self.s
        if s is None or s.busy or not s.started:
            self.say("nothing to rewind yet: a checkpoint opens with each message")
            return
        rows = await asyncio.to_thread(s.checkpoint_list)
        if not rows:
            self.say("no checkpoints in this conversation")
            return

        def label(r):
            if r["undo"]:
                head = f"↶ undo the last code restore (after #{r['exchange']})"
            else:
                head = f"#{r['exchange']:<3} {(r['prompt'] or '').splitlines()[0][:48] if r['prompt'] else ''}"
            files = f"{len(r['files'])} file(s)" if r["files"] else "no files"
            out = f" · {len(r['outside'])} outside" if r["outside"] else ""
            return f"{head:<56} {files}{out}"
        pick = await self.dialogs.ask(Ask("choice", "rewind", "checkpoints, newest first",
                                          "one opens with each message; files hx's tools changed "
                                          "after it can be restored", [label(r) for r in rows]))
        if not isinstance(pick, int):
            return
        r = rows[pick - 1]
        from ..checkpoints import group
        code = (f"code: {r['summary']}" if r.get("summary") else "code: no checkpoint kept")
        outside = ("not restorable, changed outside hx's edit tools: " + ", ".join(group(r["outside"]))
                   if r["outside"] else ("changes outside hx's edit tools: none" if r["outside_known"]
                                         else "changes outside hx's edit tools: not known"))
        if r["undo"]:
            acts, modes = ["Undo the restore (code)", "Cancel"], ["code", None]
        else:
            acts, modes = ["Restore code and conversation", "Restore conversation",
                           "Restore code", "Cancel"], ["both", "conversation", "code", None]
            if not r.get("code"):
                acts, modes = ["Restore conversation", "Cancel"], ["conversation", None]
        title = (f"#{r['exchange']} · {(r['prompt'] or '').splitlines()[0][:60]}"
                 if not r["undo"] else "undo the last code restore")
        act = await self.dialogs.ask(Ask("choice", title, code, outside, acts))
        if not isinstance(act, int) or modes[act - 1] is None:
            return
        mode = modes[act - 1]
        overwrite = ()
        if mode != "conversation" and r["external"]:
            q = await self.dialogs.ask(Ask(
                "choice", "overwrite changes hx did not make", ", ".join(r["external"]),
                "these changed after hx last wrote them: another program, or you",
                ["Overwrite them, restore everything", "Skip these, restore the rest",
                 "Cancel the rewind"]))
            if q == 1:
                overwrite = tuple(r["external"])
            elif q != 2:
                return
        try:
            ev = await s.rewind(r["exchange"], mode, overwrite=overwrite, undo=r["undo"])
        except (ValueError, RuntimeError) as exc:
            self.commit([self.style.paint(f"! {exc}", "fail")])
            return
        # The renderer draws the rewind from its event (S5); nothing to add here.
        if mode != "code":
            self._give_back(ev.get("prompt") or "")

    def interrupt(self) -> None:
        if self.s is not None:
            self.s.interrupt(why="user")               # repairs; gives the queue back (H4)

    def history_search(self) -> None:
        """M22 (TUI-1; the audit found it unbuilt): Ctrl+R puts the newest line
        of this project's history containing what is typed into the prompt;
        Ctrl+R again steps to the next older match. Typing starts a new search."""
        b = self.buffer
        last = getattr(self, "_hsearch", None)
        if last is None or b.text != last[2]:
            last = (b.text, None, None)
        query, after, _ = last
        lines = list(dict.fromkeys(reversed(list(b.history.get_strings()))))   # newest first
        start = 0 if after is None else lines.index(after) + 1 if after in lines else 0
        for line in lines[start:]:
            if query in line:
                b.text, b.cursor_position = line, len(line)
                self._hsearch = (query, line, line)
                return
        self.say(f"no older line in this project's history contains {query!r}")

    def cycle_mode(self) -> None:
        p = self.s.permissions
        new = p.next_mode()
        # Before the first message nothing is recorded yet (M11): permissions_loaded
        # will carry the mode. After it, the change is an event like any other.
        p.set_mode(new, self.s.trace if self.s.started else None, why="user")
        if not self.s.started:
            self.footer.event({"type": "mode_changed", "new": new})
        if new == "plan":
            from ..commands import PLAN_ON_TEXT
            self.say(PLAN_ON_TEXT, 3.0)                  # M18
        else:
            self.say(f"mode: {new}", 2.0)

    def ctrl_c(self) -> None:
        if self.dialogs.current is not None:
            self.feedback.reset()
            self.dialogs.refuse()
        elif self.busy:
            self.interrupt()
        elif self.buffer.text:
            self.buffer.reset()
        elif time.monotonic() - self.last_ctrl_c < CTRL_C_WINDOW_S:
            self.exit("closed")
        else:
            self.last_ctrl_c = time.monotonic()
            self.say("press Ctrl+C again to exit", CTRL_C_WINDOW_S)

    def exit(self, why: str = "closed", code: int = 0) -> None:
        self.why_exit, self.exit_code = why, code
        if self.app.is_running and not self.app.future.done():
            self.app.exit()

    def take_back_queued(self) -> None:
        items = getattr(self.s.steers, "items", [])
        if items:
            text, _ = items.pop()
            self.buffer.text = text
            self.buffer.cursor_position = len(text)
            self.invalidate()

    async def transcript(self) -> None:
        """Ctrl+O: M1's full transcript of this session in $PAGER."""
        from ..trace import read
        from evals.metrics import show
        if not self.s.started:
            self.say("nothing recorded yet")
            return
        text = show(read(self.s.trace.path, torn_tail_ok=True), full=True)
        await run_in_terminal(lambda: pydoc.pager(text))

    # ---- events in ----

    async def follow(self, sub) -> None:
        async def ticker():
            while True:
                await asyncio.sleep(0.1)
                self.view.tick()
                if self.dialogs.current is not None or self.note:
                    self.invalidate()
        tick = asyncio.ensure_future(ticker())
        try:
            async for ev in sub:
                t = ev.get("type")
                self.view.event(ev)
                self.footer.event(ev)
                if t == "tool_call_start":
                    self.running = ev
                elif t == "tool_call_end":
                    self.running = None
                elif t == "user_steer":
                    text = ev.get("text") or ""
                    text = text if isinstance(text, str) else ""
                    self.commit([self.style.paint("› (while working) ", "dim")
                                 + text.splitlines()[0] if text else ""])
                elif t == "steer_returned":
                    back = "\n\n".join(ev.get("texts") or [])
                    old = self.buffer.text
                    self.buffer.text = back + ("\n\n" + old if old else "")
                    self.buffer.cursor_position = len(self.buffer.text)
                    self.say("interrupted: your queued message is back in the input, unsent")
                elif t == "hook_message":                       # M19: systemMessage
                    self.commit([self.style.paint(f"· hook {ev.get('hook')}: {ev.get('text')}", "dim")])
                elif t == "prompt_blocked":                     # M19: UserPromptSubmit said no
                    self.commit([self.style.paint(f"✗ not sent: hook {ev.get('hook')} blocked "
                                                  f"this message: {ev.get('reason') or 'no reason given'}",
                                                  "dim")])
                self.invalidate()
        finally:
            tick.cancel()

    # ---- the one way in and the one way out ----

    async def run(self, first: str | None = None) -> int:
        s = self.s
        self.footer = Footer(mode=s.permissions.mode, budget=getattr(s.budget, "tokens", None))
        self.footer.todo = [dict(i) for i in s.tasks.items] or None     # M18: a resumed list
        if hasattr(s.model, "start"):
            s.model.start()                              # the SDK import, off the critical path
        loop = asyncio.get_running_loop()
        asyncio.ensure_future(self._load_paths())
        self.follow_task = asyncio.ensure_future(self.follow(s.events()))
        self._watch_tasks(s)                             # M20
        sigs = {signal.SIGTERM: ("terminated", 143), signal.SIGHUP: ("hangup", 129),
                signal.SIGINT: ("sigint", 130)}
        for sig, (why, code) in sigs.items():
            loop.add_signal_handler(sig, self.exit, why, code)
        if first:
            loop.call_soon(self.submit, first)
        try:
            await self.app.run_async()                  # raw mode until it returns or raises
        finally:
            for sig in sigs:
                loop.remove_signal_handler(sig)
            self.screen.live = False
            s = self.s                                   # /clear or /resume may have replaced it
            if s.busy:
                s.interrupt(why="exit" if self.why_exit == "closed" else "signal")
            if self.exchange is not None:
                await asyncio.gather(self.exchange, return_exceptions=True)
            self.dialogs.cancel_all()
            await s.close(stop_reason=self.why_exit)     # session_end, hooks, the lock
            await self.follow_task                       # the bus closed: every event rendered
            self.view.close()
            self.screen.flush_now()
        return self.exit_code

    async def _load_paths(self) -> None:
        try:
            self._paths = await asyncio.to_thread(workspace_paths, self.workspace)
        except Exception:                                # noqa: BLE001
            self._paths = []
