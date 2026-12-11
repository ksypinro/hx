"""M15 -- per-project prompt history (spec TUI-1; walkthrough section 18).

~/.hx/projects/<key>/prompt_history, mode 0600, beside the session traces:
outside the workspace, so it is never committed with a repository. A message
that starts with a space is not saved, as with a shell's ignorespace -- the
trace still records it, because the trace records what the model saw.

Book: none -- a terminal front end; it renders what the session records and implements no chapter.
"""
from __future__ import annotations

import os
from pathlib import Path

from prompt_toolkit.history import FileHistory


class ProjectHistory(FileHistory):
    def __init__(self, workspace):
        from .. import store
        path = store.project_dir(Path(workspace)) / "prompt_history"
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.touch(mode=0o600)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        self.path_obj = path
        super().__init__(str(path))

    def store_string(self, string: str) -> None:
        if string.startswith(" "):
            return
        super().store_string(string)
