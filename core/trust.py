"""M13 -- folder trust (spec TRU-1, TRU-3; M13 walkthrough section 08).

    ~/.hx/trust.json   {"version": 1, "folders": {"<real path>": {"at": ..., "config_sha": ...}}}

Trust is consent to CONTENT: the hash of the folder's configuration files when
you trusted it. Change the files and the folder is `changed` -- untrusted
until you look again (direnv's rule). The store is outside every workspace and
written by hx alone; a corrupt store trusts nothing (fail closed).

States:  none       no workspace configuration: nothing to trust, nothing asked
         untrusted  configuration present, folder never trusted
         changed    trusted, but the configuration's hash differs
         trusted    trusted at this content
         flag       --trust-workspace: this run only, nothing recorded
"""
from __future__ import annotations

import contextlib
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path

# Every file of workspace CONFIGURATION -- what trust pins and what the sandbox
# keeps read-only to programs. M19 adds hooks, skills, commands, agents; M21 mcp.json.
CONFIG_FILES = (".hx/settings.json",)


def config_sha(ws: Path) -> str | None:
    """One hash over every configuration file present, by relative path, so a
    renamed or added file changes it too. None when there are none."""
    h, found = hashlib.sha256(), False
    for rel in CONFIG_FILES:
        f = Path(ws) / rel
        if f.is_file():
            found = True
            h.update(rel.encode() + b"\0" + f.read_bytes() + b"\0")
    return h.hexdigest() if found else None


def atomic_write(path: Path, text: str, mode: int = 0o600) -> None:
    """A crash mid-write must not leave half a file; nobody else needs to
    read which folders you trust or which commands you approved."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, path)


@contextlib.contextmanager
def locked(path: Path):
    """An advisory lock beside `path`, for read-modify-write by two processes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + ".lock"), "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


class Store:
    def __init__(self, path: Path | None = None):
        from . import store
        self.path = Path(path) if path else store.hx_home() / "trust.json"

    def folders(self) -> dict:
        try:
            d = json.loads(self.path.read_text())
            return dict(d["folders"]) if d.get("version") == 1 else {}
        except (OSError, ValueError, KeyError, TypeError):
            return {}                         # unreadable: nothing is trusted

    def state(self, ws: Path, flag: bool = False) -> str:
        sha = config_sha(ws)
        if sha is None:
            return "none"
        if flag:
            return "flag"
        rec = self.folders().get(str(Path(ws).resolve()))
        if not isinstance(rec, dict):
            return "untrusted"
        return "trusted" if rec.get("config_sha") == sha else "changed"

    def trust(self, ws: Path) -> None:
        with locked(self.path):
            folders = self.folders()
            folders[str(Path(ws).resolve())] = {
                "at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                "config_sha": config_sha(ws)}
            self._write(folders)

    def revoke(self, ws: Path) -> bool:
        with locked(self.path):
            folders = self.folders()
            gone = folders.pop(str(Path(ws).resolve()), None) is not None
            self._write(folders)
        return gone

    def _write(self, folders: dict) -> None:
        atomic_write(self.path, json.dumps({"version": 1, "folders": folders},
                                           indent=1, sort_keys=True) + "\n")
