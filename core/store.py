"""M11 -- where interactive sessions live, and who may write them.

    ~/.hx/projects/<name>-<sha8>/<session>.jsonl     one file per session
    ~/.hx/projects/<name>-<sha8>/blobs/              its content store (M1)
    ~/.hx/projects/<name>-<sha8>/<session>.lock      while a process writes it
    ~/.hx/projects/<name>-<sha8>/checkpoints/        M17: snapshots (core/checkpoints.py)

M17 adds names (SES-8), the session list, fork (SES-7) and garbage collection
(CKP-5). Every listing is computed from the trace files themselves, every time:
there is no index to fall out of date (R9, walkthrough section 15).

HX_HOME moves the whole tree -- every test sets it to a temp dir, so the free
suite never touches a real home directory. Gym traces stay in traces/.

The project key is readable AND private: the directory's own name, plus 8 hex
of its real path. Claude Code keys projects by the whole path with separators
replaced, which puts the home directory into every directory name; a listing
pasted into a bug report then leaks it. 32 bits is ample for one person's
projects.

Book: 1.8 (the observability plane: where sessions are kept).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path


class Locked(RuntimeError):
    """Another live process is writing this session (invariant I4)."""


def hx_home() -> Path:
    return Path(os.environ.get("HX_HOME") or Path.home() / ".hx")


def project_key(workspace) -> str:
    real = Path(workspace).resolve()
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", real.name)[:40] or "root"
    return f"{name}-{hashlib.sha256(str(real).encode()).hexdigest()[:8]}"


def project_dir(workspace, create: bool = True) -> Path:
    """M22: create=False for readers -- hx doctor and hx config list must not
    leave a project folder behind for a workspace they only looked at (D3)."""
    d = hx_home() / "projects" / project_key(workspace)
    if create:
        d.mkdir(parents=True, exist_ok=True)
    return d


def sessions(workspace) -> list[Path]:
    """This project's sessions, newest first by last write."""
    return sorted(project_dir(workspace).glob("*.jsonl"),
                  key=lambda p: p.stat().st_mtime, reverse=True)


def holds_session(path: Path) -> bool:
    """A trace whose session started: its first event after the header. A run
    that stopped before its first message (`hx -p /typo`, a kill at startup)
    leaves the header alone, and there is nothing in it to continue."""
    import json
    try:
        with Path(path).open(encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                kind = json.loads(line).get("type")
                if kind != "header":
                    return kind == "session_start"
    except (OSError, ValueError, AttributeError):
        pass
    return False


def latest(workspace) -> Path | None:
    """--continue: the most recently written session of this project -- one
    that holds a session, so a mistyped command does not hide the last one."""
    return next((p for p in sessions(workspace) if holds_session(p)), None)


def find(workspace, ref: str) -> Path:
    """--resume REF: a path, or a session id in this project, or in traces/ --
    then (M17) a name. A name two sessions share is an error that lists both
    ids, never a guess."""
    for cand in (Path(ref), project_dir(workspace) / f"{ref}.jsonl",
                 Path("traces") / f"{ref}.jsonl"):
        if cand.is_file():
            return cand
    named = [r for r in listing(workspace) if r["name"] == ref]
    if len(named) == 1:
        return Path(named[0]["path"])
    if named:
        raise FileNotFoundError(f"{len(named)} sessions are named {ref!r}: "
                                + ", ".join(r["id"] for r in named) + " -- resume one by id")
    raise FileNotFoundError(f"no session {ref!r} in {project_dir(workspace)}")


# ---------- M17: names (SES-8, walkthrough section 15) ---------------------------

ID = re.compile(r"^\d{10}-[0-9a-f]{6}$")


class BadName(ValueError):
    pass


def check_name(name: str) -> str:
    name = (name or "").strip()
    if not 1 <= len(name) <= 64 or not name.isprintable() or "/" in name:
        raise BadName("a name is 1-64 printable characters, without '/'")
    if ID.match(name):
        raise BadName("that looks like a session id; -r would be ambiguous")
    return name


def new_session_id() -> str:
    return f"{int(time.time())}-{uuid.uuid4().hex[:6]}"


def _age(seconds: float) -> str:
    if seconds >= 86400:
        return f"{int(seconds // 86400)}d"
    if seconds >= 3600:
        return f"{int(seconds // 3600)}h"
    return f"{int(seconds // 60)}m"


def summarise(path: Path) -> dict | None:
    """One row of the session list, from the file alone (SES-8). The cost is
    M16's cost_report(), so it equals /cost for the same session."""
    from .report import cost_report
    from .session import name_of
    from .trace import read
    try:
        rec = read(path, torn_tail_ok=True)
    except (OSError, ValueError):
        return None
    start = (rec.of("session_start") or [{}])[0]
    first = rec.text(start.get("task")) if start else ""
    cost = cost_report(rec.events)
    forked = rec.header.get("fork_of") or start.get("fork_of")
    age = time.time() - path.stat().st_mtime
    return {"id": rec.id, "name": name_of(rec) if start else None,
            "first": (first or "").replace("\n", " ").strip(),
            "age_s": round(age), "age": _age(age),
            "exchanges": max(len(rec.of("exchange_start")), 1 if start else 0),
            "responses": len(rec.of("model_response")),
            "cost_usd": round(cost["total_usd"], 6), "cost_unknown": cost["unknown"],
            "rewinds": len(rec.of("rewind")),
            "fork_of": ({"session": forked.get("session"), "events": forked.get("events")}
                        if isinstance(forked, dict) and forked.get("session") else None),
            "checkpoints": (path.parent / "checkpoints" / rec.id).is_dir(),
            "path": str(path)}


def listing(workspace) -> list[dict]:
    """This project's sessions, newest first. Recomputed from the files every
    call: about 1 ms a session (walkthrough section 05, measurement 11)."""
    rows = [summarise(p) for p in sessions(workspace)]
    return [r for r in rows if r is not None]


# ---------- M17: fork (SES-7, walkthrough section 14) -----------------------------

REF = re.compile(rb'"ref": "([0-9a-f]{64})"')


def fork(parent: Path, workspace, name: str | None = None) -> Path:
    """SES-7 (R8). The parent is read ONCE, as bytes, and never opened for
    writing, so its hash cannot change. The fork is self-contained: its events
    up to session_forked ARE the parent's lines, byte for byte, so it replays
    with the parent deleted. The copied lines keep the parent's session id:
    those events happened there."""
    parent = Path(parent)
    data = parent.read_bytes()
    header, _, events = data.partition(b"\n")
    if not events.endswith(b"\n"):
        events = events[:events.rfind(b"\n") + 1]       # a torn last line stays behind
    h = json.loads(header)
    new_id = new_session_id()
    n = sum(1 for line in events.splitlines() if line.strip())
    fork_of = {"session": h["session"], "parent_sha256": hashlib.sha256(data).hexdigest(),
               "events_sha256": hashlib.sha256(events).hexdigest(), "events": n}
    home = project_dir(workspace)
    out = home / f"{new_id}.jsonl"
    if parent.parent.resolve() != home.resolve():
        # Long payloads live in the directory's blob store (M1): bring them along.
        (home / "blobs").mkdir(exist_ok=True)
        for ref in set(REF.findall(events)):
            src = parent.parent / "blobs" / f"{ref.decode()}.txt"
            dst = home / "blobs" / src.name
            if src.exists() and not dst.exists():
                shutil.copyfile(src, dst)
    with open(out, "xb") as fh:                          # O_EXCL: never over an existing file
        fh.write(json.dumps({**h, "session": new_id, "fork_of": fork_of},
                            ensure_ascii=False).encode() + b"\n")
        fh.write(events)
        fh.write(json.dumps({"seq": n + 1, "ts": round(time.time(), 3), "session": new_id,
                             "type": "session_forked", **fork_of,
                             **({"name": check_name(name)} if name else {})},
                            ensure_ascii=False).encode() + b"\n")
        fh.flush()
        os.fsync(fh.fileno())
    # The manifests are small JSON; the blobs they name are shared, not copied.
    src = parent.parent / "checkpoints" / h["session"]
    if src.is_dir() and parent.parent.resolve() == home.resolve():
        shutil.copytree(src, home / "checkpoints" / new_id)
    return out


# ---------- M17: garbage collection (CKP-5, walkthrough section 16) ---------------

GRACE = 24 * 3600     # a blob younger than this may belong to a manifest being written


def lock_alive(lock: Path) -> bool:
    try:
        pid = int(Path(lock).read_text() or 0)
    except (OSError, ValueError):
        return False
    return _alive(pid)


def gc(workspace, days: int, now: float | None = None) -> dict:
    """Mark and sweep, per project. Checkpoints of sessions inactive for more
    than `days` go; blobs no remaining manifest names go after a grace period.
    A running session keeps everything. NEVER touches a trace (R9)."""
    now = time.time() if now is None else now
    home = project_dir(workspace)
    root = home / "checkpoints"
    if not root.is_dir():
        return {"sessions": 0, "blobs": 0}
    removed = 0
    for d in root.iterdir():
        if d.name == "blobs" or not d.is_dir():
            continue
        trace = home / f"{d.name}.jsonl"
        if lock_alive(trace.with_suffix(".lock")):
            continue
        last = trace.stat().st_mtime if trace.exists() else d.stat().st_mtime
        if now - last > days * 86400:
            shutil.rmtree(d, ignore_errors=True)
            removed += 1
    live = set()
    for m in root.glob("*/*.json"):
        try:
            files = json.loads(m.read_text()).get("files") or {}
        except (OSError, ValueError):
            continue
        live |= {e.get("before") for e in files.values() if e.get("before")}
    swept = 0
    for b in (root / "blobs").glob("*/*"):
        try:
            if b.name not in live and now - b.stat().st_mtime > GRACE:
                b.unlink()
                swept += 1
        except OSError:
            pass
    return {"sessions": removed, "blobs": swept}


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


def gc_quietly(workspace, days) -> dict | None:
    """GC where it can delay nothing (section 16): after print mode's result,
    or in a thread once the TUI's prompt is up. A failure is a warning."""
    import sys
    try:
        return gc(workspace, int(days or 30))
    except Exception as exc:                          # noqa: BLE001
        print(f"hx: checkpoint cleanup skipped: {exc}", file=sys.stderr)
        return None
