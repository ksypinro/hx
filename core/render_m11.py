"""M11 -- the event stream as plain lines.

Used by `hx chat` and by evals/test_events.py's golden test, which renders a
committed fixture's replay and compares it with a committed text file: spec
SES-2's "a renderer consumes a recorded stream and produces a stable
rendering". It reads only events -- never the session -- so whatever it shows,
the trace holds. M14 replaces it with the real renderer; the test stays.

Book: none -- a terminal front end; it renders what the session records and implements no chapter.
"""
from __future__ import annotations

import json

# The one argument worth showing for each tool, so a line stays a line.
KEY_ARG = {"read_file": "path", "write_file": "path", "edit_file": "path",
           "list_dir": "path", "grep": "pattern", "bash": "cmd", "skill": "name",
           "search": "question"}


def brief(tool: str, args) -> str:
    if not isinstance(args, dict):
        return "(unparseable arguments)"
    key = KEY_ARG.get(tool)
    value = args.get(key) if key else None
    text = str(value) if value is not None else json.dumps(args, ensure_ascii=False)
    text = " ".join(text.split())
    return text if len(text) <= 80 else text[:77] + "..."


def text_of(value) -> str:
    """Bus events carry full text; a replay sink may carry a blob ref."""
    if isinstance(value, dict):
        return value.get("preview", "") + " [...]"
    return value or ""


def line(ev: dict) -> str | None:
    t = ev["type"]
    if t == "model_response" and ev.get("text"):
        return text_of(ev["text"]).strip()
    if t == "tool_call_start":
        return f"  > {ev['tool']} {brief(ev['tool'], ev.get('args'))}"
    if t == "tool_call_end":
        status = "ok" if ev.get("ok") else (ev.get("error_kind") or "error")
        return f"    {status} · {ev.get('output_chars', 0):,} chars · {ev.get('ms', 0):,} ms"
    if t == "policy_decision" and ev.get("outcome") not in (None, "allow"):
        return f"    {ev['outcome']}: {ev.get('rule')}"
    if t == "compaction":
        return (f"  ~ compacted: {ev.get('folded_turns', 0)} rounds folded "
                f"({ev.get('strategy')})")
    if t == "stop_rejection":
        return f"  ! stop rejected by {ev.get('hook')} ({ev.get('n')})"
    if t == "model_error":
        return f"  ! model error: {ev.get('kind')}"
    if t == "interrupted":
        n = len(ev.get("repaired") or [])
        why = "" if ev.get("why") == "user" else f", {ev.get('why')}"
        return (f"  [interrupted during {ev['at']}{why}"
                + (f"; {n} call(s) answered]" if n else "]"))
    if t == "exchange_end":
        return (f"  [{ev['stop_reason']} · {ev['rounds']} rounds · "
                f"{ev['input_tokens']:,} in / {ev['output_tokens']:,} out]")
    if t == "session_resumed":
        return (f"  [resumed at exchange {ev['exchange']} · replayed in "
                f"{ev['replay_ms']} ms]")
    return None


def render(events) -> str:
    return "\n".join(x for x in (line(e) for e in events) if x is not None) + "\n"


async def follow(subscription, out) -> None:
    """Print a live session's events as they are published."""
    async for ev in subscription:
        text = line(ev)
        if text is not None:
            out.write(text + "\n")
            out.flush()
