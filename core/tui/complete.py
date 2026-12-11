"""M15 -- completion for / commands and @ paths (spec TUI-7; walkthrough section 18).

/ completes only at the start of the input (CMD-5). @ completes workspace
paths: `git ls-files` in a repository, otherwise a walk that skips hidden and
ignored-looking directories; capped at MAX entries and computed OFF the event
loop, so a huge repository cannot stall typing (H6).

Book: none -- a terminal front end; it renders what the session records and implements no chapter.
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from prompt_toolkit.completion import Completer, Completion

MAX = 2000
SKIP = {".git", "node_modules", "__pycache__", ".venv", "venv", ".hx", "dist", "build"}
AT = re.compile(r"@([\w./\-]*)$")


def workspace_paths(ws: Path) -> list[str]:
    try:
        out = subprocess.run(["git", "ls-files"], cwd=ws, capture_output=True, text=True,
                             timeout=5, stdin=subprocess.DEVNULL)
        if out.returncode == 0 and out.stdout.strip():
            files = out.stdout.split("\n")[:MAX]
            dirs = sorted({str(Path(f).parent) + "/" for f in files if "/" in f})
            return [f for f in files if f] + dirs[: max(0, MAX - len(files))]
    except (OSError, subprocess.TimeoutExpired):
        pass
    found: list[str] = []
    for root, dirnames, files in os.walk(ws):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP and not d.startswith("."))
        rel = Path(root).relative_to(ws)
        for d in dirnames:
            found.append(f"{(rel / d).as_posix()}/")
        for f in sorted(files):
            found.append((rel / f).as_posix())
        if len(found) >= MAX:
            break
    return found[:MAX]


class HxCompleter(Completer):
    def __init__(self, commands: dict, paths=lambda: []):
        self.commands, self.paths = commands, paths

    def get_completions(self, document, complete_event):
        text = document.text_before_cursor
        if text.startswith("/") and " " not in text:
            for name, c in sorted(self.commands.items()):       # core/commands.REGISTRY (M16)
                if name.startswith(text):
                    yield Completion(name, start_position=-len(text), display_meta=c.help)
            return
        m = AT.search(text)
        if m:
            frag = m.group(1)
            for p in self.paths():
                if p.startswith(frag) and p != frag:
                    yield Completion(p, start_position=-len(frag))
