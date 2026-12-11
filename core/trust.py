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

Book: 3.7 (harness security: folder trust).
"""
from __future__ import annotations

import contextlib
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path

# Every file of workspace CONFIGURATION: what trust pins, and what the floor and
# the sandbox keep out of the agent's reach. A trailing "/" is a directory: every
# file under it. M19 adds hooks, skills and commands; M20 .hx/agents/; M21
# .hx/mcp.json. Claude Code's .mcp.json is not read (core/extend.FOREIGN): hx
# reads its own files, M19's rule (PR-9).
CONFIG_FILES = (".hx/settings.json", ".hx/hooks/", ".hx/skills/", ".hx/commands/",
                ".hx/agents/", ".hx/mcp.json")
SKIP = ("__pycache__", ".DS_Store")


def config_files(ws: Path) -> list[str]:
    """Every configuration file present, by relative path, in a stable order:
    what the hash covers and what `hx trust` lists. A symlink is listed but
    never followed: the hash must pin bytes the repository contains."""
    ws, out = Path(ws), []
    for rel in CONFIG_FILES:
        p = ws / rel.rstrip("/")
        if rel.endswith("/"):
            if p.is_dir() and not p.is_symlink():
                out += sorted(f.relative_to(ws).as_posix() for f in p.rglob("*")
                              if (f.is_file() or f.is_symlink())
                              and not any(x in f.parts for x in SKIP))
            elif p.is_symlink():
                out.append(rel.rstrip("/"))           # a linked directory: pinned as a link
        elif p.is_file() or p.is_symlink():
            out.append(rel)
    return out


def _bytes(ws: Path, rel: str) -> bytes:
    p = Path(ws) / rel
    return b"symlink:" + os.readlink(p).encode() if p.is_symlink() else p.read_bytes()


def config_sha(ws: Path) -> str | None:
    """One hash over every configuration file, path and bytes: an added, renamed
    or removed file changes it. M13's formula over more files, so a folder trusted
    with only settings.json keeps its hash and nobody is asked again."""
    h, found = hashlib.sha256(), False
    for rel in config_files(ws):
        found = True
        h.update(rel.encode() + b"\0" + _bytes(ws, rel) + b"\0")
    return h.hexdigest() if found else None


def file_shas(ws: Path) -> dict[str, str]:
    """A short hash per configuration file: what lets a change name itself."""
    return {rel: hashlib.sha256(_bytes(ws, rel)).hexdigest()[:12]
            for rel in config_files(ws)}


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
                "config_sha": config_sha(ws),
                "files": file_shas(ws)}            # M19: so a change can name itself
            self._write(folders)

    def changes(self, ws: Path) -> list[tuple[str, str]]:
        """What changed since the folder was trusted, file by file: the banner
        and `hx trust` show this for state "changed". A record written before
        M19 has no "files"; then every file present is reported as added."""
        rec = self.folders().get(str(Path(ws).resolve())) or {}
        was, now = rec.get("files") or {}, file_shas(ws)
        return sorted([(r, "added") for r in now.keys() - was.keys()]
                      + [(r, "removed") for r in was.keys() - now.keys()]
                      + [(r, "changed") for r in now.keys() & was.keys() if now[r] != was[r]])

    def revoke(self, ws: Path) -> bool:
        with locked(self.path):
            folders = self.folders()
            gone = folders.pop(str(Path(ws).resolve()), None) is not None
            self._write(folders)
        return gone

    def _write(self, folders: dict) -> None:
        atomic_write(self.path, json.dumps({"version": 1, "folders": folders},
                                           indent=1, sort_keys=True) + "\n")
