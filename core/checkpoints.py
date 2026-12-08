"""M17 -- checkpoints: snapshot before write (spec CKP-1..5; Book 3.3;
walkthrough sections 07-12, 16).

Every user message opens a checkpoint, named by its exchange number (#n).
Before hx's edit tools first change a file inside it, the file's prior bytes
and mode -- or its absence -- are stored, content-addressed, and a manifest
says where:

    write-ahead   blob, then manifest, then the edit; each step a rename (R1)
    exact         bytes, not text, and the mode; "absent" is a snapshot (R2)
    reversible    a code restore snapshots what it overwrites first (R7)

What hx cannot snapshot -- anything bash writes, anything the person's editor
writes -- it reports instead, by comparing fingerprints (section 08, R3).
Files have ONE timeline, so a restore walks the manifests in time order, never
in conversation order (section 11). Nothing here runs during replay: replay
serves tool results from the trace and never touches a file.

    <trace dir>/checkpoints/blobs/ab/abcdef...      shared by every session here
    <trace dir>/checkpoints/<session>/0002.json     the manifest of checkpoint #2
    <trace dir>/checkpoints/<session>/r0003.json    a restore point (after #3)
    <trace dir>/checkpoints/<session>/fingerprint.json.gz   the last, at close
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import stat
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

VERSION = 1


class CheckpointError(OSError):
    """The snapshot could not be stored, so the edit must not happen."""


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def atomic_write(p: Path, data: bytes, mode: int | None = None) -> None:
    """Durable before visible, and all or nothing (rename(2))."""
    tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None:
            os.chmod(tmp, stat.S_IMODE(mode))      # measurement 7: a new file is 0644
        os.replace(tmp, p)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


class BlobStore:
    """Bytes named by their hash -- git's object store, without trees."""

    def __init__(self, root: Path):
        self.root = Path(root)

    def path(self, h: str) -> Path:
        return self.root / h[:2] / h

    def put(self, data: bytes) -> str:
        h = sha(data)
        p = self.path(h)
        if not p.exists():                         # stored once, however often seen
            p.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(p, data)
        return h

    def get(self, h: str) -> bytes:
        try:
            data = self.path(h).read_bytes()
        except OSError as exc:
            raise CheckpointError(f"blob {h[:12]} is missing (expired? see cleanupPeriodDays)") from exc
        if sha(data) != h:                         # a damaged blob is refused, never restored
            raise CheckpointError(f"blob {h[:12]} is damaged")
        return data


@dataclass
class Entry:
    before: str | None                             # blob hash; None: the file did not exist
    mode: int | None = None                        # st_mode before
    dirs: list[str] = field(default_factory=list)  # directories the first write created
    after: str | None = None                       # sha of what hx last wrote (CKP-4)


@dataclass
class Manifest:
    exchange: int                                  # the checkpoint's name: #exchange
    prompt: str
    opened: float
    kind: str = "message"                          # or "restore": a restore point (R7)
    files: dict[str, Entry] = field(default_factory=dict)
    # Section 08: files whose size or mtime moved while this checkpoint was the
    # current one (and the idle time after it). None: nobody watched.
    changed: list[str] | None = field(default_factory=list)

    @property
    def order(self) -> tuple[int, int]:
        """Time order. A restore point after exchange n comes after #n."""
        return (self.exchange, 1 if self.kind == "restore" else 0)

    def name(self) -> str:
        return ("r" if self.kind == "restore" else "") + f"{self.exchange:04d}.json"

    @property
    def label(self) -> str:
        return ("r" if self.kind == "restore" else "#") + str(self.exchange)


# ---------- section 08: what changed outside hx's edit tools ----------------------

SKIP = {".git", ".hg", ".svn", ".venv", "venv", "node_modules", "__pycache__",
        ".mypy_cache", ".pytest_cache", ".ruff_cache", ".tox", ".DS_Store"}
MAX_FILES = 50_000                                  # beyond this: say so, never guess
RACY_NS = 2_000_000_000                             # racy-git: too recent to trust


def _hash_file(p: str) -> str:
    try:
        with open(p, "rb") as fh:
            return sha(fh.read())[:16]
    except OSError:
        return "?"


def fingerprint(root, skip=SKIP) -> dict[str, tuple] | None:
    """(mtime_ns, size) per file, plus a content hash for files modified within
    two seconds of the walk -- a same-size rewrite inside one mtime tick is
    otherwise invisible. None: too large to watch, and the menu says so."""
    root = str(root)
    started = time.time_ns()
    out: dict[str, tuple] = {}
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in skip]
        for fn in files:
            if fn in skip:
                continue
            p = os.path.join(d, fn)
            try:
                st = os.lstat(p)                    # a symlink is itself, never its target
            except OSError:
                continue                            # vanished mid-walk; the next walk sees it
            v: tuple = (st.st_mtime_ns, st.st_size)
            if st.st_mtime_ns >= started - RACY_NS and stat.S_ISREG(st.st_mode):
                v += (_hash_file(p),)
            out[Path(os.path.relpath(p, root)).as_posix()] = v
            if len(out) > MAX_FILES:
                return None
    return out


def changed(a: dict, b: dict) -> set[str]:
    """Files added, removed or different between two fingerprints. A file in
    the hashed window on one side only is compared by (mtime, size)."""
    out = set()
    for k in a.keys() | b.keys():
        x, y = a.get(k), b.get(k)
        if x is None or y is None:
            out.add(k)
        elif tuple(x[:2]) != tuple(y[:2]) or (len(x) > 2 and len(y) > 2 and x[2] != y[2]):
            out.add(k)
    return out


def group(paths: list[str], over: int = 5) -> list[str]:
    """For a person: more than `over` files under one directory read as
    'build/ (214 files)'. The full list stays in the event."""
    by: dict[str, list[str]] = {}
    for p in paths:
        top = p.split("/", 1)[0] + "/" if "/" in p else p
        by.setdefault(top, []).append(p)
    out = []
    for top, ps in sorted(by.items()):
        out += [f"{top} ({len(ps)} files)"] if top.endswith("/") and len(ps) > over else sorted(ps)
    return out


# ---------- section 11: planning and applying a restore ---------------------------

@dataclass
class Step:
    rel: str
    want: str | None                 # the blob to write back; None: must not exist
    mode: int | None
    dirs: list[str]
    now: str | None                  # sha on disk now; None: absent
    external: bool                   # CKP-4: neither hx's last write nor the target


@dataclass
class Plan:
    target: Manifest
    steps: list[Step]                # only files that would actually change
    unchanged: list[str]             # tracked, and already as they were at the target
    outside: list[str]               # changed outside hx's edit tools: not restorable
    outside_known: bool

    @property
    def external(self) -> list[Step]:
        return [s for s in self.steps if s.external]

    def summary(self) -> str:
        back = [s.rel for s in self.steps if s.want is not None]
        gone = [s.rel for s in self.steps if s.want is None]
        parts = []
        if back:
            parts.append("written back: " + ", ".join(back))
        if gone:
            parts.append("deleted: " + ", ".join(gone))
        if self.unchanged:
            parts.append("already as they were: " + ", ".join(self.unchanged))
        if not parts:
            parts.append("no files to restore")
        return " · ".join(parts)


class Checkpoints:
    """The file half of every checkpoint of one session (the conversation half
    is core/session.ConversationState). Loads what is on disk, so it survives
    resume without replay doing anything (CKP-5)."""

    def __init__(self, workspace, session_dir: Path, blobs: BlobStore):
        self.ws = Path(workspace).resolve()
        self.dir, self.blobs = Path(session_dir), blobs
        self.dir.mkdir(parents=True, exist_ok=True)
        self.manifests: list[Manifest] = sorted(
            (m for m in (self._load(p) for p in self.dir.glob("*.json")) if m is not None),
            key=lambda m: m.order)
        self.current: Manifest | None = None
        # CKP-4: what hx itself last put in each file, newest write wins
        self.last_written: dict[str, str | None] = {}
        for m in self.manifests:
            for rel, e in m.files.items():
                if e.after is not None or m.kind == "restore":
                    self.last_written[rel] = e.after
        # Section 08: the last fingerprint, and the checkpoint whose stretch it
        # began. Written at close; None after a crash -- a gap, said so.
        self.fp = self._read_fp()
        self.fp_owner: Manifest | None = self.manifests[-1] if self.manifests else None

    @classmethod
    def for_trace(cls, workspace, trace_path: Path, session_id: str) -> "Checkpoints":
        root = Path(trace_path).parent / "checkpoints"
        return cls(workspace, root / session_id, BlobStore(root / "blobs"))

    # ---- opening, and the two hooks the edit tools call --------------------

    def open(self, exchange: int, prompt: str) -> Manifest:
        m = Manifest(exchange, prompt, time.time())
        self.manifests = [x for x in self.manifests if x.order != m.order] + [m]
        self.current = m
        self._save(m)
        return m

    def before_write(self, p: Path) -> None:
        """After the tool's checks pass, before it writes. Only the FIRST write
        to a file inside a checkpoint saves anything: later ones would save
        hx's own intermediate versions, which nobody asked to return to."""
        m = self.current
        if m is None:
            return
        rel = self.rel(p)
        if rel is None or rel in m.files:
            return
        try:
            if p.exists():
                st = p.stat()
                e = Entry(self.blobs.put(p.read_bytes()), st.st_mode)      # bytes (R2)
            else:
                e = Entry(None, dirs=self._missing_dirs(p.parent))
            m.files[rel] = e
            self._save(m)                            # R1: the manifest before the write
        except OSError as exc:
            m.files.pop(rel, None)
            raise CheckpointError(f"could not checkpoint {rel}: {exc}") from exc

    def after_write(self, p: Path) -> None:
        rel = self.rel(p)
        m = self.current
        if rel is None or m is None or rel not in m.files:
            return
        try:
            h = sha(Path(p).read_bytes())            # what is on disk, not what was meant
        except OSError:
            return
        m.files[rel].after = h
        self.last_written[rel] = h
        self._save(m)

    # ---- section 08 ----------------------------------------------------------

    def observe(self, fp: dict | None, owner: "Manifest | None" = None) -> None:
        """A new fingerprint. What changed since the last one happened while
        the checkpoint that owned the last one was current (and in the idle
        time after it); it is added to that checkpoint's list. `owner` starts
        the next stretch: a newly opened checkpoint, or a restore point."""
        o = self.fp_owner
        if o is not None:
            if self.fp is None or fp is None or o.changed is None:
                o.changed = None
            else:
                o.changed = sorted(set(o.changed) | changed(self.fp, fp))
            self._save(o)
        self.fp, self.fp_owner = fp, owner if owner is not None else o

    def outside_since(self, target: Manifest, fp_now: dict | None) -> tuple[list[str], bool]:
        """Files changed since `target` opened that no restore can bring back:
        every recorded difference from then on, minus the files hx snapshotted.
        The flag is False when any part of that stretch was not watched."""
        later = [m for m in self.manifests if m.order >= target.order]
        known, seen = True, set()
        for m in later:                              # finished stretches
            if m.changed is None:
                known = False
            else:
                seen |= set(m.changed)
        if self.fp is None or fp_now is None:        # the stretch still open, up to now
            known = False
        else:
            seen |= changed(self.fp, fp_now)
        tracked = {rel for m in later for rel in m.files}
        return sorted(seen - tracked), known

    # ---- section 11 ----------------------------------------------------------

    def get(self, exchange: int, kind: str = "message") -> Manifest | None:
        return next((m for m in self.manifests if m.exchange == exchange and m.kind == kind), None)

    def plan(self, target: Manifest, fp_now: dict | None) -> Plan:
        want: dict[str, Entry] = {}
        for m in sorted(self.manifests, key=lambda m: m.order):       # time, not branches
            if m.order >= target.order:
                for rel, e in m.files.items():
                    want.setdefault(rel, e)          # the EARLIEST snapshot at or after it
        steps, same = [], []
        for rel, e in sorted(want.items()):
            p = self.ws / rel
            now = sha(p.read_bytes()) if p.is_file() else None
            if now == e.before:
                same.append(rel)                     # already right: nothing to do, or to ask
                continue
            steps.append(Step(rel, e.before, e.mode, list(e.dirs), now,
                              external=(rel not in self.last_written
                                        or now != self.last_written[rel])))
        outside, known = self.outside_since(target, fp_now)
        return Plan(target, steps, same, outside, known)

    def apply(self, plan: Plan, after_exchange: int, overwrite=()) -> dict:
        """Write the plan. Files that need CKP-4's question and are not in
        `overwrite` are skipped. The restore point is written BEFORE any file
        (R1, R7), so a restore interrupted halfway can still be undone."""
        overwrite = set(overwrite)
        todo = [s for s in plan.steps if not s.external or s.rel in overwrite]
        skipped = [s.rel for s in plan.steps if s not in todo]
        # Every blob is read and checked BEFORE anything is written: a damaged
        # or expired one refuses the whole restore instead of half of it.
        data = {s.rel: self.blobs.get(s.want) for s in todo if s.want is not None}
        point = None
        if todo:
            point = Manifest(after_exchange, f"before the rewind to {plan.target.label}",
                             time.time(), kind="restore")
            for s in todo:
                p = self.ws / s.rel
                point.files[s.rel] = (Entry(self.blobs.put(p.read_bytes()), p.stat().st_mode,
                                            after=s.want)
                                      if p.is_file() else Entry(None, after=s.want))
            self.manifests = [m for m in self.manifests if m.order != point.order] + [point]
            self.manifests.sort(key=lambda m: m.order)
            self._save(point)
        self.last_point = point
        for s in todo:
            p = self.ws / s.rel
            if s.want is None:
                p.unlink(missing_ok=True)
            else:
                p.parent.mkdir(parents=True, exist_ok=True)
                atomic_write(p, data[s.rel], s.mode)    # bytes and mode (R2)
            self.last_written[s.rel] = s.want        # hx wrote it: CKP-4 counts it as ours
        # Directories the deleted files' first writes created: deepest first,
        # across every file (two files can share a parent), and only if empty --
        # rmdir, never a recursive delete: something else may live there now.
        made = {d for s in todo if s.want is None for d in s.dirs}
        for d in sorted(made, key=lambda d: (-d.count("/"), d)):
            try:
                (self.ws / d).rmdir()
            except OSError:
                pass
        return {"restored": [{"path": s.rel, "blob": s.want} for s in todo],
                "skipped": skipped, "unchanged": list(plan.unchanged),
                "outside": list(plan.outside), "outside_known": plan.outside_known,
                "restore_point": point.name()[:-5] if point else None}

    def interrupted_restore(self, recorded: set[str]) -> Manifest | None:
        """A restore point with no rewind event naming it: hx died mid-restore."""
        for m in reversed(self.manifests):
            if m.kind == "restore":
                return None if m.name()[:-5] in recorded else m
        return None

    # ---- the session ends ------------------------------------------------------

    def close(self, fp_now: dict | None) -> None:
        """At session end: close the open stretch with a fresh fingerprint and
        keep it, so a resumed session knows what changed while hx was not
        running. A crash skips this, and the resumed menu says it does not know."""
        self.observe(fp_now)
        if self.fp is None:
            return
        try:
            data = json.dumps(self.fp, separators=(",", ":")).encode()
            atomic_write(self.dir / "fingerprint.json.gz", gzip.compress(data, 6))
        except OSError:
            pass                                      # a gap the next resume will report

    # ---- helpers -----------------------------------------------------------------

    def rel(self, p) -> str | None:
        try:
            return Path(p).resolve().relative_to(self.ws).as_posix()
        except ValueError:
            return None                               # outside the workspace (--add-dir)

    def _missing_dirs(self, d: Path) -> list[str]:
        out = []
        d = Path(d)
        while not d.exists() and d != self.ws and d != d.parent:
            out.append(Path(os.path.relpath(d, self.ws)).as_posix())
            d = d.parent
        return out                                    # deepest first: the order rmdir needs

    def _save(self, m: Manifest) -> None:
        data = json.dumps({"v": VERSION, **asdict(m)}, sort_keys=True).encode()
        atomic_write(self.dir / m.name(), data)

    def _load(self, p: Path) -> Manifest | None:
        try:
            d = json.loads(p.read_text())
        except (OSError, ValueError):
            return None
        d.pop("v", None)
        d["files"] = {k: Entry(**v) for k, v in (d.get("files") or {}).items()}
        return Manifest(**d)

    def _read_fp(self) -> dict | None:
        p = self.dir / "fingerprint.json.gz"
        try:
            raw = json.loads(gzip.decompress(p.read_bytes()))
        except (OSError, ValueError, EOFError):
            return None
        return {k: tuple(v) for k, v in raw.items()}


def note_for(mode: str, ev: dict) -> str | None:
    """The one line the next message carries after a rewind (section 09): the
    model remembers one version of these files and the disk holds another.
    A pure function of the rewind event, so replay rebuilds it byte for byte."""
    to = ev["to_exchange"]
    if mode == "code":
        files = [r["path"] for r in ev.get("restored") or []] + list(ev.get("skipped") or []) \
            + list(ev.get("outside") or [])
        head = (f"[hx: the user restored files to how they were at checkpoint #{to}; the "
                "conversation you remember is unchanged, so some edits you made are gone. "
                "Re-read these before relying on them:")
    elif mode == "conversation":
        files = list(ev.get("changed_since") or [])
        head = (f"[hx: the conversation was rewound to checkpoint #{to}, but the files were "
                "not. These changed after that point and are not as you last saw them; "
                "re-read them before relying on them:")
    else:
        files = list(ev.get("skipped") or []) + list(ev.get("outside") or [])
        head = (f"[hx: the conversation and hx's edits were rewound to checkpoint #{to}. These "
                "files were changed some other way and were NOT restored; re-read them "
                "before relying on them:")
    files = sorted(dict.fromkeys(files))
    if not files:
        return None
    shown = ", ".join(files[:20]) + (f", and {len(files) - 20} more" if len(files) > 20 else "")
    return f"{head} {shown}]"


def describe_rewind(ev: dict) -> str:
    """M17: a rewind event for a person -- the /rewind answer, the TUI line
    and `hx trace show` all say it this way (S5: the screen is the trace)."""
    what = {"both": "code and conversation", "conversation": "conversation",
            "code": "code"}[ev["mode"]]
    lines = [f"rewound to #{ev['to_exchange']} · {what}"
             + (" (undoing the last code restore)" if ev.get("undo") else "")]
    if ev["mode"] != "conversation":
        back = [r["path"] for r in ev.get("restored") or [] if r.get("blob")]
        gone = [r["path"] for r in ev.get("restored") or [] if not r.get("blob")]
        if back:
            lines.append("  written back: " + ", ".join(back))
        if gone:
            lines.append("  deleted: " + ", ".join(gone))
        if ev.get("unchanged"):
            lines.append("  already as they were: " + ", ".join(ev["unchanged"]))
        if ev.get("skipped"):
            lines.append("  skipped, changed after hx last wrote them: " + ", ".join(ev["skipped"]))
        if not (back or gone or ev.get("unchanged") or ev.get("skipped")):
            lines.append("  no files to restore")
    if ev.get("outside"):
        lines.append("  not restorable, changed outside hx's edit tools: "
                     + ", ".join(group(ev["outside"])))
    elif ev.get("outside_known") is False:
        lines.append("  changes outside hx's edit tools are not known for part of this stretch")
    if ev["mode"] != "code":
        lines.append(f"  the conversation is back to before #{ev['to_exchange']}: its message was")
        lines.append(f"    {(ev.get('prompt') or '').splitlines()[0][:100] if ev.get('prompt') else ''}")
    return "\n".join(lines)
