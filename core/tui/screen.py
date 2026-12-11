"""M15 -- the renderer's Screen inside a prompt_toolkit application
(walkthrough section 08).

The terminal has two owners. M14's renderer still writes every committed line;
prompt_toolkit owns only the live region at the bottom. draw() replaces the
live tail; commit() moves lines to the scrollback, printed ABOVE the
application by run_in_terminal (an erase, a print, a redraw). Two details:

  batching   at most one run_in_terminal per 50 ms -- the window M14 coalesces
             deltas in, for the same reason
  no gap     a committed line stays drawn at the top of the live region until
             it is printed, and is removed INSIDE the function that prints it,
             so the redraw after the print no longer has it

Book: none -- a terminal front end; it renders what the session records and implements no chapter.
"""
from __future__ import annotations

import asyncio
import sys

from prompt_toolkit.application import run_in_terminal
from prompt_toolkit.formatted_text import ANSI

BATCH_S = 0.05


class AppScreen:
    def __init__(self, invalidate=lambda: None, out=None):
        self.invalidate = invalidate
        self.out = out or sys.stdout
        self.tail: list[str] = []
        self.pending: list[str] = []          # committed, not printed yet
        self.printed: list[str] = []          # everything moved to the scrollback (tests)
        self._scheduled = False
        self.live = True                      # False once the application has exited

    # -- the Screen protocol (core/render/live.py) --
    def draw(self, lines: list[str]) -> None:
        self.tail = list(lines)
        self.invalidate()

    def erase(self) -> None:
        self.tail = []
        self.invalidate()

    def commit(self, lines: list[str]) -> None:
        self.pending += lines
        self.tail = []
        if not self.live:                     # after exit: plain printing, in order
            self.flush_now()
            return
        self.invalidate()
        self._schedule()

    # -- what the live region's first window shows --
    def region(self) -> ANSI:
        return ANSI("\n".join(self.pending + self.tail))

    def lines(self) -> int:
        return len(self.pending) + len(self.tail)

    def _schedule(self) -> None:
        if self._scheduled:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self.flush_now()
            return
        self._scheduled = True
        loop.call_later(BATCH_S, self._flush)

    def _write(self, n: int) -> None:
        chunk = self.pending[:n]
        self.out.write("".join(x + "\n" for x in chunk))
        self.out.flush()
        self.printed += chunk
        del self.pending[:n]                  # gone from the region in the same redraw

    def _flush(self) -> None:
        n = len(self.pending)
        if not n:
            self._scheduled = False
            return

        async def go() -> None:
            try:
                await run_in_terminal(lambda: self._write(n))
            except Exception:                 # noqa: BLE001 -- no app: print plainly
                self._write(n)
            finally:
                self._scheduled = False
                if self.pending:
                    self._schedule()
        asyncio.ensure_future(go())

    def flush_now(self) -> None:
        """After the application exits (cooked mode again): print what is left."""
        if self.pending:
            self._write(len(self.pending))
