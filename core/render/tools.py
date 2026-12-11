"""M14 -- tool lines and folded output (spec TUI-3; walkthrough section 15).

Measured (walkthrough section 05): tool output is 6 lines at the median and
202 at p90; 54% of outputs exceed 4 lines. A tool line shows three lines and
a count. bash shows its LAST three -- test runners, compilers and linters put
their verdict at the end, pass or fail; every other tool its FIRST three.

Book: none -- a terminal front end; it renders what the session records and implements no chapter.
"""
from __future__ import annotations

import json

from .style import Style, clip

SHOWN = 3
KEY_ARG = {"read_file": "path", "write_file": "path", "edit_file": "path",
           "list_dir": "path", "grep": "pattern", "bash": "cmd", "skill": "name",
           "search": "question", "exit_plan": "plan", "ask_user": "question"}


def brief(tool: str, args) -> str:
    if not isinstance(args, dict):
        return "(unparseable arguments)"
    key = KEY_ARG.get(tool)
    value = args.get(key) if key else None
    text = str(value) if value is not None else json.dumps(args, ensure_ascii=False)
    text = " ".join(text.split())
    return text if len(text) <= 80 else text[:77] + "..."


def size(n: int) -> str:
    return f"{n} B" if n < 1024 else f"{n / 1024:.1f} KB"


def fold_output(tool: str, output: str, s: Style) -> list[str]:
    lines = output.rstrip("\n").split("\n") if output.strip() else []
    if len(lines) <= SHOWN + 1:                    # hiding one line saves nothing
        kept, hidden, where = lines, 0, ""
    elif tool == "bash":                           # the verdict is at the end, pass or fail
        kept, hidden, where = lines[-SHOWN:], len(lines) - SHOWN, "above"
    else:
        kept, hidden, where = lines[:SHOWN], len(lines) - SHOWN, "below"
    out = [s.paint("  │ " + clip(x, max(10, s.width - 4)), "dim") for x in kept]
    if hidden:
        out.append(s.paint(f"  │ … +{hidden} lines {where}", "dim"))
    return out


def status(end: dict, decision: dict | None) -> tuple[bool, str]:
    """(ok, the words after the key argument) for a finished call."""
    ms = f"{end.get('ms', 0):,} ms"
    if end.get("ok"):
        return True, ms
    if end.get("error_kind") == "denied" and decision:
        src = decision.get("source")
        return False, f"denied · {decision.get('rule')}" + (f" ({src})" if src else "")
    if end.get("exit_code") not in (None, 0):
        return False, f"exit {end['exit_code']} · {ms}"
    return False, f"{end.get('error_kind') or 'error'} · {ms}"


def done_line(tool: str, args, ok: bool, words: str, s: Style, extra: str = "") -> str:
    mark = s.paint("✓", "ok") if ok else s.paint("✗", "fail")
    return (f"{mark} {tool}  {s.paint(brief(tool, args), 'bold')}  "
            + s.paint(f"· {words}" + (f" · {extra}" if extra else ""), "dim"))
