"""M11 -- where interactive sessions live, and who may write them.

    ~/.hx/projects/<name>-<sha8>/<session>.jsonl     one file per session
    ~/.hx/projects/<name>-<sha8>/blobs/              its content store (M1)
    ~/.hx/projects/<name>-<sha8>/<session>.lock      while a process writes it

HX_HOME moves the whole tree -- every test sets it to a temp dir, so the free
suite never touches a real home directory. Gym traces stay in traces/.

The project key is readable AND private: the directory's own name, plus 8 hex
of its real path. Claude Code keys projects by the whole path with separators
replaced, which puts the home directory into every directory name; a listing
pasted into a bug report then leaks it. 32 bits is ample for one person's
projects.
"""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path


class Locked(RuntimeError):
    """Another live process is writing this session (invariant I4)."""


def hx_home() -> Path:
    return Path(os.environ.get("HX_HOME") or Path.home() / ".hx")


def project_key(workspace) -> str:
    real = Path(workspace).resolve()
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", real.name)[:40] or "root"
    return f"{name}-{hashlib.sha256(str(real).encode()).hexdigest()[:8]}"


def project_dir(workspace) -> Path:
    d = hx_home() / "projects" / project_key(workspace)
    d.mkdir(parents=True, exist_ok=True)
    return d


def sessions(workspace) -> list[Path]:
    """This project's sessions, newest first by last write."""
    return sorted(project_dir(workspace).glob("*.jsonl"),
                  key=lambda p: p.stat().st_mtime, reverse=True)


def latest(workspace) -> Path | None:
    """--continue: the most recently written session of this project."""
    found = sessions(workspace)
    return found[0] if found else None


def find(workspace, ref: str) -> Path:
    """--resume REF: a path, or a session id in this project, or in traces/."""
    for cand in (Path(ref), project_dir(workspace) / f"{ref}.jsonl",
                 Path("traces") / f"{ref}.jsonl"):
        if cand.is_file():
            return cand
    raise FileNotFoundError(f"no session {ref!r} in {project_dir(workspace)}")


def acquire(trace_path: Path) -> Path:
    """O_CREAT|O_EXCL is the atomic part: of two simultaneous creators the
    kernel lets exactly one win. A lock whose writer is dead is stale -- kill
    -9 never removes its lock, and resume exists for exactly that case."""
    lock = Path(trace_path).with_suffix(".lock")
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        try:
            pid = int(lock.read_text() or 0)
        except (OSError, ValueError):
            pid = 0
        if _alive(pid):
            raise Locked(f"session {Path(trace_path).stem} is open in process {pid}")
        lock.unlink(missing_ok=True)       # stale: its writer died
        return acquire(trace_path)
    os.write(fd, str(os.getpid()).encode())
    os.close(fd)
    return lock


def release(lock: Path) -> None:
    Path(lock).unlink(missing_ok=True)


def _alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)                    # signal 0: "does it exist", sends nothing
        return True
    except ProcessLookupError:
        return False
    except PermissionError:                # exists, owned by someone else
        return True
