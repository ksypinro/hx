"""M1 trace: a versioned, append-only event log with a content store.

Three things are new since M0, and each exists for a consumer that does not
exist yet:

    schema version   M10 will read traces you recorded months earlier
    content store    large payloads stored once, by hash, out of line
    redaction        applied at write time, because a secret that has
                     already reached disk is already leaked

What has not changed: every event carries (seq, ts, session, type), and
nothing in the harness writes anywhere else.
"""
from __future__ import annotations

import getpass
import hashlib
import json
import os
import re
import subprocess
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = 1
INLINE_MAX = 2048          # chars; longer payloads move to the blob store


# ---------- redaction ------------------------------------------------------

_SHAPES = [
    re.compile(r"sk-or-v1-[A-Za-z0-9]{16,}"),
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"sk-[A-Za-z0-9]{32,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
]
_ENV_HINTS = ("API_KEY", "TOKEN", "SECRET", "PASSWORD")


def live_secrets() -> list[str]:
    """Literal values we must never write. Longest first, so a short secret
    that is a prefix of a longer one cannot leave a fragment behind."""
    vals = {v for k, v in os.environ.items()
            if any(h in k.upper() for h in _ENV_HINTS) and len(v) >= 12}
    return sorted(vals, key=len, reverse=True)


def host_identity() -> list[tuple[re.Pattern, str]]:
    """The machine's own name for its user, as (pattern, placeholder).

    Not a secret, but personal, and it reaches a trace the first time the
    agent runs `ls -la` (the owner column) or reads a traceback: found at M8,
    one make_fixture from being committed.

    The home directory goes first, longest form first: it contains the name,
    and replacing the name first would leave "/Users/<user>" behind. Both
    match whole words only -- "<name>s-laptop" is not the name, and
    "<home>x" is not the home. A home of "/" would redact every path, so it
    is never a pattern.
    """
    out: list[tuple[re.Pattern, str]] = []
    try:
        home = Path.home()
        homes = {str(home), str(home.resolve())}
    except (RuntimeError, OSError):            # no HOME and no passwd entry
        homes = set()
    for h in sorted(homes - {"", "/"}, key=len, reverse=True):
        out.append((re.compile(re.escape(h) + r"(?!\w)"), "<home>"))
    try:
        user = getpass.getuser()
    except (KeyError, OSError):                # a uid with no passwd entry
        user = ""
    if user:
        out.append((re.compile(rf"(?<!\w){re.escape(user)}(?!\w)"), "<user>"))
    return out


def redact(text: str, secrets: list[str], host=()) -> str:
    # Secrets first: a secret that contains the user's name must still match
    # as a whole, or the rest of it would be written out.
    for s in secrets:
        text = text.replace(s, "[redacted:env]")
    for rx in _SHAPES:
        text = rx.sub("[redacted:shape]", text)
    for rx, mark in host:
        text = rx.sub(mark, text)
    return text


# ---------- hashing --------------------------------------------------------

def digest(obj) -> str:
    """Stable hash of any JSON-able structure.

    sort_keys is load-bearing: dict order is an implementation detail, and a
    hash that depends on it is a replay failure waiting to happen.
    """
    blob = json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def harness_sha() -> str:
    """Which code produced this trace. A replay that fails against a trace
    recorded by different code has told you nothing -- this is how you tell
    the two cases apart."""
    def git(*a: str) -> str:
        r = subprocess.run(["git", *a], cwd=ROOT, capture_output=True,
                           text=True, timeout=5)
        return r.stdout.strip()
    from .buildinfo import build_info, is_checkout
    if not is_checkout():
        # M22: an install has no git to ask; the release script recorded the
        # sha in the wheel (evals/release.py). Without it, say so.
        info = build_info()
        return info["sha"] if info else "unknown"
    try:
        sha = git("rev-parse", "--short", "HEAD") or "unknown"
        # Outputs are not code. A snapshot one arm writes while another arm
        # is still running made every later trace "-dirty" at M4 and M5 with
        # no code changed; excluding exactly the two output directories keeps
        # "-dirty" meaning what it says.
        status = git("status", "--porcelain", "--", ".",
                     ":(exclude)evals/snapshots", ":(exclude)traces")
        return sha + ("-dirty" if status else "")
    except Exception:
        return "unknown"


# ---------- content store --------------------------------------------------

class Blobs:
    """Content-addressed, write-once payload store.

    The dedup is not a space optimisation -- at pilot scale it saves
    kilobytes. It is a measurement: two tool calls that land on the same hash
    read the same bytes twice, and that ratio is the redundant-read metric M2
    exists to drive down.
    """

    def __init__(self, root: str | Path):
        self.dir = Path(root) / "blobs"
        self.dir.mkdir(parents=True, exist_ok=True)

    def put(self, text: str) -> str:
        h = hashlib.sha256(text.encode("utf-8")).hexdigest()
        path = self.dir / f"{h}.txt"
        if not path.exists():                    # write-once, never rewrite
            # M11: to a temp name, then an atomic rename. A blob killed
            # mid-write under its FINAL name would be permanent -- put() skips
            # names that exist -- and every later event with this hash would
            # read garbage.
            tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}")
            tmp.write_text(text, encoding="utf-8")
            os.replace(tmp, path)
        return h

    def get(self, ref: str) -> str:
        text = (self.dir / f"{ref}.txt").read_text(encoding="utf-8")
        if len(ref) == 64 and hashlib.sha256(text.encode("utf-8")).hexdigest() != ref:
            raise ValueError(f"blob {ref[:12]} does not match its hash: corrupt")
        return text


# ---------- writers --------------------------------------------------------

class Trace:
    """Append-only JSONL. Line 1 is always the header, and is not an event."""

    bus = None              # M11: a core.events.Events the session attaches
    torn_tail_bytes = 0     # M11: what reopen() cut off a torn last line
    _lock = None

    def __init__(self, root: str | Path = "traces",
                 session_id: str | None = None, *, lock: bool = False, **meta):
        self.session_id = session_id or f"{int(time.time())}-{uuid.uuid4().hex[:6]}"
        self.dir = Path(root)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / f"{self.session_id}.jsonl"
        self.blobs = Blobs(self.dir)
        self.secrets = live_secrets()
        self.host = host_identity()
        self._seq = 0
        if lock:                                   # M11: the store's sessions (I4)
            from .store import acquire
            self._lock = acquire(self.path)
        self._append({"type": "header", "schema": SCHEMA,
                      "session": self.session_id,
                      "started": round(time.time(), 3),
                      "harness": harness_sha(), **self._scrub(meta)})

    def as_recorded(self, text: str) -> str:
        """`text` exactly as this trace will hold it.

        The loop shows the agent tool output and hook reasons through this,
        so the agent sees what the trace records. Replay feeds the recorded
        text back and re-hashes it (a compaction's dropped_sha, a rejection's
        message_sha); a live loop that hashed the raw text instead made every
        session that compacted away an `ls -la` diverge (M8). Idempotent, so
        the writer redacting it again changes nothing.
        """
        return redact(text, self.secrets, self.host)

    def _scrub(self, value):
        """Redact deeply.

        Note the asymmetry with _pack: nested strings are redacted but never
        blobbed. A tool call's `args` has to survive verbatim or replay
        cannot compare it, so only top-level payloads move out of line.
        """
        if isinstance(value, str):
            return self.as_recorded(value)
        if isinstance(value, dict):
            return {k: self._scrub(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._scrub(v) for v in value]
        return value

    def _pack(self, value):
        return self._pack_clean(self._scrub(value))

    def _pack_clean(self, value):
        """_pack for a value already redacted: emit() scrubs once and shares
        the result between the file and the bus."""
        if isinstance(value, str) and len(value) > INLINE_MAX:
            return {"ref": self.blobs.put(value), "chars": len(value),
                    "preview": value[:160]}
        return value

    def _append(self, rec: dict) -> None:
        """M11: one os.write on an O_APPEND descriptor, looping only on a short
        write; on any error, truncate back to where the line began, so the
        file never holds half an event (a full disk, section 14)."""
        data = (json.dumps(rec, default=str, ensure_ascii=False) + "\n").encode("utf-8")
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        start = os.lseek(fd, 0, os.SEEK_END)      # one writer (the lock): ours
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
        except OSError:
            os.ftruncate(fd, start)
            raise
        finally:
            os.close(fd)

    def emit(self, type: str, **fields) -> dict:
        self._seq += 1
        head = {"seq": self._seq, "ts": round(time.time(), 3),
                "session": self.session_id, "type": type}
        clean = {k: self._scrub(v) for k, v in fields.items()}     # redact ONCE
        rec = {**head, **{k: self._pack_clean(v) for k, v in clean.items()}}
        self._append(rec)
        if self.bus is not None:
            # M11: after _append -- on disk first, on screen second. Full text,
            # not blob refs, but the SAME redacted text the file holds.
            self.bus.publish({**head, **clean})
        return rec

    def sync(self) -> None:
        """M11: once per exchange, not per event -- a power cut loses at most
        the running exchange, which resume already treats as a crash."""
        try:
            fd = os.open(self.path, os.O_RDONLY)
        except FileNotFoundError:
            return
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def release(self) -> None:
        if self._lock is not None:
            from .store import release
            release(self._lock)
            self._lock = None

    @classmethod
    def reopen(cls, path: str | Path) -> "Trace":
        """M11: append to a session that already has a header -- resume. Takes
        the writer lock (I4) and cuts a torn last line off BEFORE appending, or
        it would sit in the middle of the file forever."""
        from .store import acquire
        path = Path(path)
        t = object.__new__(cls)
        t.session_id, t.dir, t.path = path.stem, path.parent, path
        t.blobs = Blobs(path.parent)
        t.secrets, t.host = live_secrets(), host_identity()
        t.bus = None
        t._lock = acquire(path)
        raw = path.read_bytes()
        keep = raw if raw.endswith(b"\n") else raw[:raw.rfind(b"\n") + 1]
        if keep:
            try:
                json.loads(keep.splitlines()[-1])
            except json.JSONDecodeError:           # a torn line that ends in \n
                keep = keep[:keep.rstrip(b"\n").rfind(b"\n") + 1]
        t.torn_tail_bytes = len(raw) - len(keep)
        if t.torn_tail_bytes:
            os.truncate(path, len(keep))
        t._seq = sum(1 for line in keep.splitlines() if line.strip()) - 1   # minus header
        return t


class MemoryTrace:
    """The same emit() surface, with nothing on disk.

    Replay writes here. A replay that appended to traces/ would pollute the
    corpus it exists to check, and the next replay would be replaying a
    replay -- so this is a correctness measure, not a convenience.

    ts is fixed at 0.0 on purpose: replayed events have no meaningful clock,
    and zeroing it means diffing recorded against replayed never trips on
    time.
    """

    def __init__(self, session_id: str = "replay", bus=None):
        self.session_id = session_id
        self.events: list[dict] = []
        self.path = None
        self._seq = 0
        self.bus = bus             # M11: a replay can be rendered too

    def as_recorded(self, text: str) -> str:
        """Unchanged. Replay feeds this sink text that was redacted when it
        was recorded; redacting it again, with the identity of whichever
        machine is replaying, would make a replay depend on who runs it."""
        return text

    def emit(self, type: str, **fields) -> dict:
        self._seq += 1
        rec = {"seq": self._seq, "ts": 0.0, "session": self.session_id,
               "type": type, **fields}
        self.events.append(rec)
        if self.bus is not None:
            self.bus.publish(rec)
        return rec


def append_event(path: str | Path, type: str, **fields) -> dict:
    """Add one event to a session that has already ended.

    The only sanctioned way for a non-loop author to write to a trace, and it
    exists for exactly one caller: the eval runner recording its verdict
    after grading. A trace that does not contain its own outcome is useless
    to M10, which has to learn from failures without joining two datasets.
    """
    path = Path(path)
    t = object.__new__(Trace)                  # reuse emit() without a header
    t.session_id = path.stem
    t.dir = path.parent
    t.path = path
    t.blobs = Blobs(path.parent)
    t.secrets = live_secrets()
    t.host = host_identity()
    with path.open(encoding="utf-8") as f:
        t._seq = sum(1 for line in f if line.strip()) - 1     # minus the header
    return t.emit(type, **fields)


# ---------- reader ---------------------------------------------------------

class Recording:
    """A trace loaded back, with blob refs resolved on demand. Called Session
    until M11, when core/session.py's live Session arrived; the old name stays
    as an alias for code that imported it."""

    def __init__(self, header: dict, events: list[dict], blobs: Blobs):
        self.header, self.events, self._blobs = header, events, blobs

    @property
    def id(self) -> str:
        return self.header["session"]

    def of(self, *types: str) -> list[dict]:
        return [e for e in self.events if e["type"] in types]

    def text(self, value) -> str:
        """Resolve a packed payload back to the original string."""
        if isinstance(value, dict) and "ref" in value:
            return self._blobs.get(value["ref"])
        return value or ""


Session = Recording          # pre-M11 name


def read(path: str | Path, *, torn_tail_ok: bool = False) -> Recording:
    """torn_tail_ok (M11, resume): an unparseable LAST line is the event that
    was being written when the writer died -- it never happened. A bad line
    anywhere else is corruption, and still raises."""
    path = Path(path)
    with path.open(encoding="utf-8") as f:
        raw = [l for l in f if l.strip()]
    lines = []
    for i, l in enumerate(raw):
        try:
            lines.append(json.loads(l))
        except json.JSONDecodeError:
            if torn_tail_ok and i == len(raw) - 1:
                break
            raise ValueError(f"{path}:{i + 1}: corrupt line in the middle of a trace") from None
    if not lines or lines[0].get("type") != "header":
        raise ValueError(f"{path}: no header line -- an M0 trace? Re-record it.")
    head = lines[0]
    if head.get("schema") != SCHEMA:
        raise ValueError(
            f"{path}: schema v{head.get('schema')}, this build reads v{SCHEMA}. "
            "Migrate the trace or re-record it.")
    return Recording(head, lines[1:], Blobs(path.parent))
