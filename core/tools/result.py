"""What a tool call returns. One type, six fields, each with a consumer.

Note that `output` -- the only field the model sees -- is now the smallest
part of the object. Everything else exists for the harness: the trace, the
metrics, the policy gate, the no-progress detector. That asymmetry is the
point. A tool layer that returns only what the model sees leaves the harness
guessing about its own behaviour, which is exactly what M1 had to do when it
parsed "exit=N" back out of the front of a string.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ToolResult:
    output: str
    """What goes into the conversation. The only field the model reads."""

    ok: bool = True
    """False for a rejected or failed call. Replaces exit-code sniffing as the
    source of tool_error_rate, and works for the five tools that have no exit
    code at all."""

    error_kind: str | None = None
    """A taxonomy slug: not_found | is_dir | unread | stale | no_match |
    ambiguous | bad_offset | bad_pattern | outside_root | nonzero_exit |
    unknown_tool | bad_args | timeout | encoding | mixed_newlines | os_error |
    hard_link | memory_first (a write held until its directory's memory was shown).
    The recovery experiment groups by this, so a weak
    error message is attributable to a specific failure mode rather than to
    vibes. M3's policy gate adds `denied`."""

    exit_code: int | None = None
    """Only bash sets this. Structured now, not parsed out of the text."""

    truncated: bool = False
    """The model saw less than the whole thing. Set by the tool that did the
    truncating, which is the only code that actually knows."""

    changed: bool = False
    """Did this call mutate the workspace? Curriculum 1.5 lists this under
    industry practice, and M6's no-progress detector is its consumer: a run of
    turns with changed=False everywhere is an agent spinning."""

    changed_known: bool = True
    """M22: `changed` is an observation (edit_file saw the bytes change, or
    saw they did not). False: it is an estimate -- a shell command may have
    changed anything, so `changed` stays True, the safe side, and says so.
    Recorded on tool_call_end only when False."""

    diff: str | None = None
    """M14: a unified diff of what edit_file / write_file did, for the screen
    and `hx trace show` (spec TUI-4). Recorded on tool_call_end; NEVER shown to
    the model -- `output` is unchanged, so the history and replay are too."""

    diff_stat: tuple | None = None
    """M14: (added, removed) lines of that diff."""

    cost_usd: float | None = None
    """M20 (A1): what an agent call's child spent. Recorded on tool_call_end;
    the parent's ledger settles it when the result arrives, live and in replay."""

    created: bool = False
    """M22: write_file made this file; it was not there before. The gate keeps
    the set, so the agent may remove what it made (permissions.categorize).
    Recorded on tool_call_end only when True, and served back by replay."""

    spilled: dict | None = None
    """M21 (TOOL-8): the whole output, when it was over its cap -- {path,
    bytes, sha}. `output` is then the preview the model saw. Recorded on
    tool_call_end with the whole as a blob; replay never reads the file."""
