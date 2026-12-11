"""M14 -- what the terminal can do (spec TUI-10; walkthrough section 13).

Colour (SGR) only on a terminal, without NO_COLOR, and not TERM=dumb. The live
tail -- redrawing the last few rows with CR, erase-line and cursor-up -- only
on a terminal and not TERM=dumb. NO_COLOR removes colour, never the tail: the
convention promises no colour, nothing more. A pipe gets neither: zero escape
bytes, so `hx chat | tee log` and a CI log are plain text.

Book: none -- a terminal front end; it renders what the session records and implements no chapter.
"""
from __future__ import annotations

import os
import shutil
import unicodedata
from dataclasses import dataclass

ROLES = {"dim": "2", "bold": "1", "code": "36", "heading": "1;4", "add": "32",
         "remove": "31", "ok": "32", "fail": "31", "warn": "33"}


@dataclass(frozen=True)
class Style:
    color: bool                   # SGR allowed
    live: bool                    # the tail may be redrawn (CR, EL, CUU)
    width: int = 80

    @classmethod
    def detect(cls, stream, env=None) -> "Style":
        env = os.environ if env is None else env
        tty = bool(getattr(stream, "isatty", None)) and stream.isatty()
        dumb = env.get("TERM") == "dumb"
        color = tty and not dumb and "NO_COLOR" not in env      # no-color.org: any value
        width = shutil.get_terminal_size((80, 24)).columns if tty else 80
        return cls(color=color, live=tty and not dumb, width=max(20, width))

    @classmethod
    def plain(cls, width: int = 80) -> "Style":
        return cls(color=False, live=False, width=width)

    def paint(self, text: str, role: str) -> str:
        return f"\x1b[{ROLES[role]}m{text}\x1b[0m" if self.color and text else text


def width_of(text: str) -> int:
    """Display columns: wide East Asian characters take two, combining marks
    none. An approximation -- no grapheme clusters (walkthrough section 24)."""
    return sum(0 if unicodedata.combining(c) else
               2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def clip(text: str, cols: int) -> str:
    """One display row at most: long tool output lines are cut, not wrapped."""
    text = text.replace("\t", "    ")
    if width_of(text) <= cols:
        return text
    out, w = [], 0
    for c in text:
        cw = width_of(c)
        if w + cw > cols - 1:
            break
        out.append(c)
        w += cw
    return "".join(out) + "…"
