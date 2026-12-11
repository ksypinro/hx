"""M14 -- edit diffs (spec TUI-4; walkthrough section 16).

The diff is computed by the tool layer, which alone holds both versions, and
recorded on tool_call_end (never shown to the model). Measured: an edit is 10
lines at the median and 42 at p99, so an edit's diff is shown whole up to 40
lines; a new file is 29 lines at the median and 142 at p90, so it shows 8.

Book: none -- a terminal front end; it renders what the session records and implements no chapter.
"""
from __future__ import annotations

from .style import Style, clip

EDIT_LINES = 40
NEW_FILE_LINES = 8


def stat(diff_stat) -> str:
    if not diff_stat:
        return ""
    added, removed = diff_stat
    return f"+{added} −{removed}"


def render(diff: str, s: Style) -> list[str]:
    lines = [x for x in diff.splitlines() if not x.startswith(("---", "+++"))]
    new_file = diff.startswith("--- /dev/null")
    limit = NEW_FILE_LINES if new_file else EDIT_LINES
    if new_file:
        lines = [x for x in lines if not x.startswith("@@")]
    shown, hidden = lines[:limit], max(0, len(lines) - limit)
    out = []
    for x in shown:
        body = clip(x, max(10, s.width - 4))
        role = ("add" if x.startswith("+") else "remove" if x.startswith("-")
                else "dim" if x.startswith("@@") else None)
        out.append(s.paint("  │ ", "dim") + (s.paint(body, role) if role else body))
    if hidden:
        out.append(s.paint(f"  │ … +{hidden} lines", "dim"))
    return out
