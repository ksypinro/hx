"""M15 -- line mode: hx when stdout is not a terminal, or TERM=dumb (spec TUI-10).

M11's loop, moved here from hx.py and given M15's engine: plain lines through
M14's renderer (no escape codes on a pipe), a reader task instead of a blocked
input(), so a line typed while hx works is STEERED into the running exchange
(H2), and a permission question answered by the next line typed.

Book: none -- a terminal front end; it renders what the session records and implements no chapter.
"""
from __future__ import annotations

import asyncio
import signal
import sys
import threading


async def main(args, plan, ws) -> int:
    from .. import cli
    from ..events import Events
    from ..policy import Answer
    from ..render import LiveRenderer, Style
    loop = asyncio.get_running_loop()
    lines: asyncio.Queue = asyncio.Queue()
    asking: list[asyncio.Future] = []

    def reader():
        for raw in sys.stdin:
            loop.call_soon_threadsafe(lines.put_nowait, raw.rstrip("\n"))
        loop.call_soon_threadsafe(lines.put_nowait, None)
    threading.Thread(target=reader, daemon=True).start()

    async def answer(question: str) -> str | None:
        print(question, flush=True)
        fut = loop.create_future()
        asking.append(fut)
        try:
            return await fut
        finally:
            asking.remove(fut)

    async def approve(call, d):
        from .dialog import exact
        sug = ", ".join(x.rule for x in d.suggest)
        q = (f"? {call.name} needs your approval: {exact(call)}\n  {d.rule} · {d.source}\n"
             f"  1. yes   " + (f"2. yes, and don't ask again for {sug}   " if sug else "")
             + "3. no")
        a = (await answer(q) or "").strip()
        if a == "2" and sug:
            return Answer(True, remember=True)
        if a in ("1", "y", "yes"):
            return Answer(True)
        return Answer(False)

    async def approve_network(host, port):
        a = (await answer(f"? a command wants to reach {host}:{port}\n"
                          "  1. yes, for this session   2. always   3. no") or "").strip()
        return Answer(a in ("1", "2"), remember=a == "2")

    async def ask(kind, payload):
        """M18: a plan or a question, as numbered lines; the next line typed is
        the answer -- a number, or (for a question) the person's own words."""
        from ..policy import Reply
        opts = payload["options"]
        if kind == "plan":
            head = "? approve this plan"
            tail = "  (a number; anything else keeps planning, and is your feedback)"
        else:
            head = f"? {payload['question']}"
            tail = "  (a number, or type your own answer; an empty line dismisses)"
        q = "\n".join([head, *(f"  {i}. {o}" for i, o in enumerate(opts, 1)), tail])
        a = (await answer(q) or "").strip()
        if a.isdigit() and 1 <= int(a) <= len(opts):
            n = int(a)
            if kind == "plan" and n == 3:
                fb = (await answer("  what should change? (empty: just keep planning)") or "")
                return Reply(3, fb.strip())
            return Reply(n)
        return Reply(None, a)

    async def approve_mcp(step, payload):
        """M21: a server's two steps, as numbered lines."""
        from .dialog import mcp_answer, mcp_text
        text, opts = mcp_text(step, payload)
        q = "\n".join([f"? {text}", *(f"  {i}. {o}" for i, o in enumerate(opts, 1))])
        a = (await answer(q) or "").strip()
        return mcp_answer(step, int(a) if a.isdigit() else None)

    plan.update(approve=approve, approve_network=approve_network, ask=ask,
                approve_mcp=approve_mcp)
    s, resumed = await cli._open(args, plan, Events())
    view = LiveRenderer(sys.stdout, Style.detect(sys.stdout))
    sub = s.events()

    async def follow():
        async for ev in sub:
            view.event(ev)
    following = asyncio.ensure_future(follow())
    if hasattr(s.model, "start"):
        s.model.start()
    print(f"session {s.trace.session_id} · {s.model.name} · {s.permissions.mode}", flush=True)
    exchange = None
    loop.add_signal_handler(signal.SIGINT, lambda: s.interrupt() if s.busy else None)

    async def run_exchange(text):
        await cli.send_all(s, text)

    async def run_command(text) -> bool:
        """M17: commands in line mode (TUI-10) -- the engine's registry, no menu:
        /rewind lists, /rewind N MODE acts. Session commands need the TUI.
        Returns False when the command ends the session."""
        from ..commands import UnknownCommand, dispatch
        try:
            r = await dispatch(s, text, front="line")
        except UnknownCommand as exc:
            print(f"unknown command {exc} (/help lists them)", flush=True)
            return True
        if r.then in ("clear", "resume", "fork"):
            print(f"{text.split()[0]} needs the interactive screen; in line mode, start "
                  "hx again (hx -r ID, hx -r ID --fork-session)", flush=True)
            return True
        print(r.text, flush=True)
        if r.then == "send":
            await run_exchange(r.message)
        return r.then != "exit"

    try:
        first = args.prompt
        while True:
            text = first if first is not None else await lines.get()
            first = None
            if text is None:
                break
            if asking:
                if not asking[0].done():
                    asking[0].set_result(text)
                continue
            if not text.strip():
                continue
            from ..commands import is_command
            if is_command(text, s.commands) and not text.startswith("/ "):
                if exchange is not None:
                    await exchange                     # a command waits for the exchange (K3)
                if not await run_command(text):
                    break
                continue
            if s.busy:
                s.steer(text)                          # H2: at the next batch boundary
            else:
                if exchange is not None:
                    await exchange
                exchange = asyncio.ensure_future(run_exchange(text))
        if exchange is not None:
            await exchange
    finally:
        loop.remove_signal_handler(signal.SIGINT)
        if s.busy:
            s.interrupt(why="exit")
        if exchange is not None:
            await asyncio.gather(exchange, return_exceptions=True)
        await s.close()
        await following
        view.close()
    return 0
