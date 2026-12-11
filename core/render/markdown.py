"""M14 -- Markdown, one complete line at a time (spec TUI-2; walkthrough section 14).

Measured over 685 final replies (walkthrough section 05): inline code in 94%,
bold in 75%, lists in 44%, fences in 27%, headings in 9%, tables in 2.6%. So:
a line-local subset, one bit of state for fences, tables printed as written.

Book: none -- a terminal front end; it renders what the session records and implements no chapter.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .style import Style

FENCE = re.compile(r"^\s*(```|~~~)")
INLINE = re.compile(r"(`[^`\n]+`)|(\*\*[^*\n]+\*\*)")
HEADING = re.compile(r"^(#{1,6}) (.*)$")
BULLET = re.compile(r"^(\s*)[-*] (.*)$")


@dataclass
class MdState:
    in_fence: bool = False


def line(text: str, st: MdState, s: Style) -> str:
    """One COMPLETE line of Markdown, styled. Only the fence crosses lines."""
    if FENCE.match(text):
        st.in_fence = not st.in_fence
        return s.paint(text, "dim")
    if st.in_fence:
        return s.paint("│ ", "dim") + s.paint(text, "code")
    m = HEADING.match(text)
    if m:
        return s.paint(m.group(2), "heading")
    m = BULLET.match(text)
    if m:
        text = f"{m.group(1)}• {m.group(2)}"
    return INLINE.sub(lambda g: (s.paint(g.group(1)[1:-1], "code") if g.group(1)
                                 else s.paint(g.group(2)[2:-2], "bold")), text)
