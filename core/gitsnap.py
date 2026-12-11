"""M16 -- the git snapshot at session start (spec CTX-4, GIT-1; walkthrough section 10).

Captured ONCE at open, like Env, and never re-read mid-session: the opening is
protected (M5), and a prefix that changed with `git status` would miss the
cache every round. Recorded in session_start.git, so replay and resume rebuild
the same bytes. Commit subjects are other people's text -- DATA, so the block
is marked with the session's boundary (M9). Capped: a repository with 4,000
untracked files gets 20 lines and a count. The CLI profile only (K8): the Gym's
openings stay byte-identical, and so do its numbers.

Measured before the build (section 05, measurement 11): 20-25 ms and 130-280
tokens on two real repositories.

Book: 1.3 (context assembly: the git snapshot in the opening).
"""
from __future__ import annotations

import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path

from . import boundary

MAX_STATUS, MAX_LOG, TIMEOUT_S = 20, 5, 2.0


@dataclass(frozen=True)
class GitSnapshot:
    branch: str
    status: tuple = ()
    more: int = 0
    log: tuple = ()

    @classmethod
    def capture(cls, ws) -> "GitSnapshot | None":
        """None when ws is not inside a repository, or git is missing or slow."""
        def git(*a):
            return subprocess.run(["git", "-C", str(ws), *a], capture_output=True, text=True,
                                  timeout=TIMEOUT_S, stdin=subprocess.DEVNULL)
        try:
            st = git("status", "--porcelain=v1", "-b", "--untracked-files=normal")
            if st.returncode != 0:
                return None
            lg = git("log", f"-{MAX_LOG}", "--format=%h %s")
        except (OSError, subprocess.TimeoutExpired):
            return None
        lines = st.stdout.splitlines()
        head = lines[0][3:] if lines and lines[0].startswith("## ") else "?"
        body = [x for x in lines[1:] if x.strip()]
        log = tuple(lg.stdout.splitlines()) if lg.returncode == 0 else ()
        return cls(head, tuple(body[:MAX_STATUS]), max(0, len(body) - MAX_STATUS), log)

    def to_json(self) -> dict:
        d = asdict(self)
        d["status"], d["log"] = list(self.status), list(self.log)
        return d

    @classmethod
    def from_json(cls, d: dict | None) -> "GitSnapshot | None":
        if not d:
            return None
        return cls(d["branch"], tuple(d.get("status") or ()), d.get("more", 0),
                   tuple(d.get("log") or ()))

    def render(self, nonce: str | None = None) -> str:
        body = [f"branch: {self.branch}", "status at session start:"]
        body += [f"  {x}" for x in self.status] or ["  clean"]
        if self.more:
            body.append(f"  ... and {self.more} more")
        if self.log:
            body += ["recent commits:", *[f"  {x}" for x in self.log]]
        text = "\n".join(body)
        return "<git>\n" + (boundary.mark(text, nonce) if nonce else text) + "\n</git>"
