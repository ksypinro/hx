"""M14 -- the renderer package (spec TUI-2, 3, 4, 10; walkthrough sections 13-17).

    style.py     what the terminal can do: colour, the live tail, width
    markdown.py  one complete line of Markdown
    tools.py     tool lines, folded output
    diff.py      edit diffs
    live.py      the state machine: events in, a terminal out

M11's API stays: render(events) -> text for a recorded stream (plain mode),
follow(subscription, out) for a live one. M11's own line renderer is kept as
core/render_m11.py for anyone comparing.

Book: none -- a terminal front end; it renders what the session records and implements no chapter.
"""
from __future__ import annotations

import io

from .live import LiveRenderer, text_of
from .style import Style


def render(events, *, style: Style | None = None, text=text_of) -> str:
    """A recorded event stream, rendered. Plain by default: the golden test's
    rendering, and what a pipe gets."""
    out = io.StringIO()
    r = LiveRenderer(out, style or Style.plain(), text_of=text, clock=None)
    for ev in events:
        r.event(ev)
    r.close()
    return out.getvalue()


async def follow(subscription, out, style: Style | None = None, *, spinner: bool = True):
    """Render a live session's events as they are published, until the bus
    closes. The spinner ticks every 100 ms while nothing visible has come."""
    import asyncio
    r = LiveRenderer(out, style or Style.detect(out), spinner=spinner)

    async def ticker():
        while True:
            await asyncio.sleep(0.1)
            r.tick()
    tick = asyncio.ensure_future(ticker()) if r.spinner_on else None
    try:
        async for ev in subscription:
            r.event(ev)
    finally:
        if tick is not None:
            tick.cancel()
        r.close()
    return r


__all__ = ["LiveRenderer", "Style", "follow", "render", "text_of"]
