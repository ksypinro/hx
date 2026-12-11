"""M19 (PR-9, HK-2): hx's tool and argument names as Claude Code's, and back.

A hook script written for Claude Code reads `tool_name == "Bash"` and
`tool_input.command`. Sent hx's own names it reads nothing and allows
everything, silently (M19 walkthrough, measurement 5: the bash argument is
`cmd` in every one of 3,372 recorded calls). The map lives in one module
because the way back -- a hook's updatedInput -- needs it too, and a map
written twice drifts apart.

Book: 2.1 (hooks: Claude Code's names, so its hooks run unchanged).
"""
from __future__ import annotations

from pathlib import Path

TOOL = {"read_file": "Read", "write_file": "Write", "edit_file": "Edit", "bash": "Bash",
        "grep": "Grep", "list_dir": "Glob", "skill": "Skill", "search": "Agent",
        "exit_plan": "ExitPlanMode", "todo": "TodoWrite", "ask_user": "AskUserQuestion",
        # M20: after "search", so Agent maps back to the agent tool
        "agent": "Agent", "stop_task": "TaskStop"}
FROM = {v: k for k, v in TOOL.items()}
MODE = {"default": "default", "acceptEdits": "acceptEdits", "plan": "plan",
        "dontAsk": "dontAsk", "bypass": "bypassPermissions"}
# (hx argument, Claude Code argument), per tool. A file tool's path is absolute.
ARGS = {"read_file": [("path", "file_path")], "write_file": [("path", "file_path")],
        "edit_file": [("path", "file_path"), ("old_text", "old_string"),
                      ("new_text", "new_string")],
        "bash": [("cmd", "command")], "grep": [("ignore_case", "-i")],
        "list_dir": [("glob", "pattern")], "skill": [("name", "skill")]}
ABSOLUTE = {"read_file", "write_file", "edit_file"}


def tool_input(tool: str, args: dict, ws: Path) -> dict:
    a = dict(args or {})
    for mine, theirs in ARGS.get(tool, ()):
        if mine in a:
            a[theirs] = a.pop(mine)
    if tool in ABSOLUTE and a.get("file_path") is not None:
        a["file_path"] = str((Path(ws) / str(a["file_path"])).resolve())
    if tool == "list_dir":
        a.setdefault("pattern", "*")
    return a


def from_tool_input(tool: str, inp: dict, ws: Path) -> dict:
    """The way back, for updatedInput. A path inside the workspace becomes
    relative again; one outside stays absolute, and the gate judges it as the
    outside path it is."""
    a = dict(inp or {})
    for mine, theirs in ARGS.get(tool, ()):
        if theirs in a:
            a[mine] = a.pop(theirs)
    if tool in ABSOLUTE and a.get("path"):
        p, root = Path(str(a["path"])), Path(ws).resolve()
        if p.is_absolute() and p.resolve().is_relative_to(root):
            a["path"] = p.resolve().relative_to(root).as_posix()
    if tool == "list_dir" and a.get("glob") == "*" and "glob" not in (inp or {}):
        a.pop("glob", None)
    return a


def rule(text: str) -> str | None:
    """A Claude Code permission rule in hx's grammar, or None when hx cannot
    express it: Bash(git diff:*) -> bash(git diff *), Read -> read_file."""
    text = text.strip()
    name, sep, inner = text.partition("(")
    tool = FROM.get(name.strip()) or (name.strip() if name.strip() in TOOL else None)
    if tool is None:
        return None
    if not sep:
        return tool
    inner = inner.rstrip()
    if not inner.endswith(")"):
        return None
    inner = inner[:-1]
    if inner.endswith(":*"):
        inner = inner[:-2] + " *"
    return f"{tool}({inner})"
