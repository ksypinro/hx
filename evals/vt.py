"""M14 -- a 40-line terminal emulator, for comparing screens (walkthrough sections 13, 20).

Understands exactly the renderer's vocabulary (rule S8): printable text, \\n
(as a terminal with ONLCR shows it: a new line at column 0), \\r, erase line
(\\x1b[2K), cursor up (\\x1b[<n>A), and SGR (\\x1b[...m), which only styles and
is dropped here. Anything else raises: the renderer cannot quietly start using
a fourth cursor code. Auto-wrap follows real terminals: writing the last
column leaves the cursor PENDING there; the next character wraps.

M15: Screen(strict=False) is the TUI's vocabulary, measured (walkthrough
section 05, measurement 12): what prompt_toolkit 3.0.52 wrote on a pty --
cursor up/forward/back (A C D), erase below (J), erase line (K), the cursor
position request (6n, answered by the test's driver), and five private modes
(?1 ?7 ?12 ?25 ?2004; ?7 is autowrap and is honoured). Eleven control
functions; a twelfth still raises. Strict mode is M14's three, unchanged.
"""
from __future__ import annotations

import re
import unicodedata

ESC = re.compile(r"\x1b\[(\??)([0-9;]*)([A-Za-z])")
MODES = {"1", "7", "12", "25", "2004"}


class Unsupported(Exception):
    pass


class Screen:
    def __init__(self, width: int = 80, strict: bool = True):
        self.w, self.rows, self.r, self.c, self.pending = width, [[]], 0, 0, False
        self.strict, self.wrap = strict, True

    def _row(self) -> list:
        while len(self.rows) <= self.r:
            self.rows.append([])
        return self.rows[self.r]

    def _put(self, ch: str) -> None:
        cw = 2 if unicodedata.east_asian_width(ch) in "WF" else (0 if unicodedata.combining(ch) else 1)
        if (self.pending or self.c + cw > self.w) and self.wrap:
            self.r, self.c, self.pending = self.r + 1, 0, False
        elif self.c + cw > self.w:
            self.c = self.w - cw                       # autowrap off: overwrite the last column
        row = self._row()
        row.extend(" " * (self.c + cw - len(row)))
        row[self.c] = ch
        for k in range(1, cw):
            row[self.c + k] = ""
        self.c += cw
        if self.c >= self.w:
            self.c, self.pending = self.w - 1, True

    def feed(self, data: str) -> "Screen":
        i = 0
        while i < len(data):
            m = ESC.match(data, i)
            if m:
                priv, arg, op = m.groups()
                if priv:
                    if self.strict or op not in "hl" or arg not in MODES:
                        raise Unsupported(repr(m.group(0)))
                    if arg == "7":
                        self.wrap = op == "h"
                elif op == "m":
                    pass
                elif op == "K" and arg == "2":
                    self._row()[:] = []
                elif op == "A":
                    self.r, self.pending = max(0, self.r - int(arg or 1)), False
                elif self.strict:
                    raise Unsupported(repr(m.group(0)))
                elif op == "K" and arg in ("", "0"):
                    del self._row()[self.c:]
                elif op == "J" and arg in ("", "0"):
                    del self._row()[self.c:]
                    del self.rows[self.r + 1:]
                elif op == "C":
                    self.c, self.pending = min(self.w - 1, self.c + int(arg or 1)), False
                elif op == "D":
                    self.c, self.pending = max(0, self.c - int(arg or 1)), False
                elif op == "n" and arg == "6":
                    pass                               # the driver answers it
                else:
                    raise Unsupported(repr(m.group(0)))
                i = m.end()
                continue
            ch = data[i]
            if ch == "\n":
                self.r, self.c, self.pending = self.r + 1, 0, False
                self._row()
            elif ch == "\r":
                self.c, self.pending = 0, False
            elif ch == "\x08" and not self.strict:          # backspace: one column left
                self.c, self.pending = max(0, self.c - 1), False
            elif ch == "\x1b" or (ch == "\x08" and self.strict):
                raise Unsupported(repr(data[i:i + 6]))
            else:
                self._put(ch)
            i += 1
        return self

    def cursor(self) -> tuple[int, int]:
        return self.r, self.c

    def text(self) -> str:
        lines = ["".join(r).rstrip() for r in self.rows]
        while lines and not lines[-1]:
            lines.pop()
        return "\n".join(lines)
