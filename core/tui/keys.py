"""M15 -- the key bindings (spec TUI-1, TUI-6; walkthrough section 12).

Filters decide which binding owns a key: a dialog first, then "hx is working",
then the idle prompt. Esc is EAGER where it acts -- it does not wait to see
whether Esc starts an Alt chord (section 05, measurement 6: 1,511 ms -> 61 ms
with ttimeoutlen 0.05). The price, written down: while hx works an Alt chord
reads as Esc, so the newline keys that work everywhere are Ctrl+J and \\ Enter.

Book: none -- a terminal front end; it renders what the session records and implements no chapter.
"""
from __future__ import annotations

import asyncio
import time

from prompt_toolkit.filters import Condition
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys



DOUBLE_ESC = 0.5                                       # M17: seconds between the two presses


def bindings(ui) -> KeyBindings:
    kb = KeyBindings()
    dialog = Condition(lambda: ui.dialogs.current is not None)
    feedback = Condition(lambda: ui.dialogs.current is not None and ui.dialogs.current.feedback)
    armed = dialog & ~feedback & Condition(ui.dialogs.armed)
    busy = Condition(lambda: ui.busy)
    empty = Condition(lambda: not ui.buffer.text)
    queued = Condition(lambda: bool(ui.s and ui.s.queued))
    typing = ~armed & ~feedback

    # ---- Esc: No in a dialog; interrupt while working (both eager) ----
    @kb.add("escape", filter=dialog, eager=True)
    def _(e):
        ui.feedback.reset()
        ui.dialogs.refuse()                             # H4: refusing is always safe
        ui.app.layout.focus(ui.buffer)

    @kb.add("escape", filter=busy & ~dialog, eager=True)
    def _(e):
        ui.interrupt()

    # ---- M17 (TUI-6): Esc Esc on an empty prompt, at idle, opens rewind ----
    # Timed by hand, not bound as ("escape", "escape"): a two-key binding makes
    # every Esc wait for a possible second one. Eager, because Alt+Enter is
    # (Esc, Enter) and would otherwise hold every Esc as a prefix; the filter
    # keeps the cost small -- only an EMPTY prompt loses Alt+Enter, where a
    # newline means nothing. With text in the prompt, Alt+Enter works as before.
    @kb.add("escape", filter=~busy & ~dialog & empty, eager=True)
    def _(e):
        now = time.monotonic()
        if now - ui.last_esc < DOUBLE_ESC:
            ui.last_esc = 0.0
            asyncio.ensure_future(ui.open_rewind())
        else:
            ui.last_esc = now

    # ---- the dialog, once armed ----
    for i in range(1, 10):                              # M17: the rewind menu has more rows
        @kb.add(str(i), filter=armed)
        def _(e, i=i):
            _choose(ui, i)

    @kb.add("up", filter=armed)
    def _(e):
        a = ui.dialogs.current
        a.selected = (a.selected - 1) % len(a.options)

    @kb.add("down", filter=armed)
    def _(e):
        a = ui.dialogs.current
        a.selected = (a.selected + 1) % len(a.options)

    @kb.add("enter", filter=armed)
    def _(e):
        _choose(ui, ui.dialogs.current.selected + 1)

    @kb.add("enter", filter=feedback)
    def _(e):
        note = ui.feedback.text.strip()
        ui.feedback.reset()
        ui.dialogs.with_text(note)                      # M18: a plan's, a question's too
        ui.app.layout.focus(ui.buffer)

    @kb.add(Keys.Any, filter=armed)
    def _(e):
        pass                                            # swallowed: nothing leaks anywhere

    # ---- the input line ----
    @kb.add("enter", filter=typing)
    def _(e):
        b = ui.buffer
        if b.complete_state is not None and b.complete_state.current_completion is not None:
            b.apply_completion(b.complete_state.current_completion)
            return
        if b.text.endswith("\\"):                      # "\ Enter": a newline
            b.delete_before_cursor(1)
            b.insert_text("\n")
            return
        text = b.text
        if text.strip():
            b.append_to_history()
        b.reset()
        ui.submit(text)

    @kb.add("c-j", filter=typing)
    def _(e):
        ui.buffer.insert_text("\n")

    @kb.add("escape", "enter", filter=typing & ~busy)   # Alt+Enter, idle only
    def _(e):
        ui.buffer.insert_text("\n")

    @kb.add("c-c")
    def _(e):
        ui.ctrl_c()

    @kb.add("c-d", filter=~dialog & empty)
    def _(e):
        ui.exit("closed")

    @kb.add("s-tab", filter=~feedback)
    def _(e):
        ui.cycle_mode()

    @kb.add("up", filter=typing & empty & queued)
    def _(e):
        ui.take_back_queued()

    @kb.add("c-r", filter=typing)                      # M22 (TUI-1): history search
    def _(e):
        ui.history_search()

    @kb.add("c-g", filter=typing)
    def _(e):
        ui.buffer.open_in_editor()

    @kb.add("c-o", filter=~dialog)
    def _(e):
        asyncio.ensure_future(ui.transcript())

    @kb.add("c-b", filter=~dialog)                      # M20 (TUI-6): to the background
    def _(e):
        ui.to_background()

    @kb.add("c-t", filter=~feedback)                    # M18 (TUI-6): the task list
    def _(e):
        ui.toggle_tasks()

    return kb


def _choose(ui, i: int) -> None:
    a = ui.dialogs.current
    if a is None or not 1 <= i <= len(a.options):
        return
    from .dialog import opens_text
    if opens_text(a, i):
        a.feedback = True                                # open the note line
        a.selected = i - 1
        ui.app.layout.focus(ui.feedback_window)
        ui.invalidate()
        return
    ui.dialogs.choose(i)
