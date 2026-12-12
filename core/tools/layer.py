"""The tool layer: one instance per session, because it has state.

`read_at` records the hash of every file at the moment it was read, which is
what lets edit_file refuse a blind overwrite. That state's lifetime is exactly
one session -- a read from a session that ended an hour ago must not authorise
an edit now -- so the layer is constructed per session and its `run` method is
handed to the loop as the tool_runner.

The seam M1 cut for replay turns out to be exactly the seam a stateful tool
layer needs, which is the usual reward for cutting a seam in the right place.
"""
from __future__ import annotations

import asyncio
import difflib
import fnmatch
import hashlib
import re
import errno
import os
import secrets
import stat
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path

from .. import components
from ..protocol import ToolCall
from ..sandbox import Sandbox
from .result import ToolResult
from .specs import SHAPES_BY_VERSION, SPECS

# Every parameter's schema, across shape versions: what _check_args holds a
# call to. A name in two versions has one type in both.
_PROPS: dict[str, dict] = {}
for _shape in SHAPES_BY_VERSION.values():
    for _name, _s in _shape.items():
        _PROPS.setdefault(_name, {}).update(_s["properties"])

TIMEOUT_S = 60
# M12: bash's own wall clock, set per call by the model (shape version 2).
# The 60 s default never fired in 4,642 recorded Gym calls (max 10.3 s); real
# repositories run test suites and builds that take minutes.
BASH_TIMEOUT_DEFAULT, BASH_TIMEOUT_MAX = 120, 600
CWD_MARK = "__hx_cwd__"
# M20 (A7): what a foreground call says when its end-of-call sweep stopped
# processes it had started -- once silent, which left the model holding the
# PID of a process that no longer existed (walkthrough measurement 6).
SWEPT = ("[hx: {n} process{es} this command left running {was} stopped when it ended.{hint}]")
SWEPT_HINT = " To keep something running, call bash with run_in_background=true."
MOVED = ("[moved to the background by the person as task {id}. Its output so far, and "
         "from now on, is in {path}. You will get a notice when it ends.]")
MAX_OUTPUT = components.param("MAX_OUTPUT")
DIFF_LINES = 400                     # M14: stored; the renderer shows far fewer      # M10: params.json, bounded
DEFAULT_LIMIT = components.param("DEFAULT_LIMIT")
MAX_LINE = 500          # a minified bundle must not eat the whole window
MAX_HITS = components.param("MAX_HITS")
IGNORED_DIRS = {".git", "__pycache__", ".venv", "node_modules", ".pytest_cache"}
WALK_CAP_S = 2.0            # M22: a glob outside git stops here, and says so


# ---- M22 (TOOL-3): .gitignore, by asking git -----------------------------------
# Re-implementing gitignore (negation, anchoring, nested files, info/exclude,
# the person's global excludes) gets one rule wrong and then disagrees with
# `git status`. Git answers exactly. It runs as a harness process with a clean
# environment: no system config, an empty HOME, fsmonitor off -- a cloned
# repository's config must not run a command (M9: the harness never executes
# the repository's configuration). The person's own global excludes file is
# passed explicitly.

def _git(root: Path, *args: str):
    """M22: through core/gitrun -- contained, and with every program-running
    key off (the snapshot and /diff ran a repository's core.fsmonitor)."""
    from .. import gitrun
    r = gitrun.run(root, *args)
    return r.stdout if r is not None and r.returncode == 0 else None


def _git_candidates(root: Path) -> tuple[set[str] | None, str]:
    """Files a glob may match, relative to root: tracked plus untracked but
    not ignored. None outside a git work tree (M2's walk applies)."""
    out = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", ".")
    if out is None:
        return None, "walk"
    return {n for n in out.decode("utf-8", "replace").split("\0") if n}, "git"


def _git_ignored_here(root: Path) -> int:
    """How many entries directly in root git ignores (0 outside git)."""
    out = _git(root, "ls-files", "-z", "--others", "--ignored", "--exclude-standard",
               "--directory", "--", ".")
    if not out:
        return 0
    here = [n.rstrip("/") for n in out.decode("utf-8", "replace").split("\0") if n]
    return len({n for n in here if n and "/" not in n and n not in IGNORED_DIRS})

# M0 built this phrase inline. Naming it made truncation detectable by
# something other than the model reading it -- which M1 needed and M2 no
# longer does, because bash reports `truncated` structurally. It stays only
# because the string itself is still what the model sees.
TRUNCATION_MARK = "chars truncated"


def _glob_rx(glob: str) -> "re.Pattern":
    """A glob over a path relative to the search root, as grep has always
    read one: matched from the right, like PurePath.match ("*.py" anywhere,
    "tests/*.py" in any tests/), with `**` for any number of directories, as
    rglob gave it. `*`, `?` and `[...]` stay inside one path segment."""
    def seg(x: str) -> str:
        out, i = [], 0
        while i < len(x):
            c = x[i]
            if c == "*":
                out.append("[^/]*")
            elif c == "?":
                out.append("[^/]")
            elif c == "[":
                j = i + 1
                if j < len(x) and x[j] == "!":
                    j += 1
                if j < len(x) and x[j] == "]":
                    j += 1                      # a leading ] is a member
                j = x.find("]", j)
                if j < 0:                       # no close: a literal [
                    out.append(re.escape(c))
                else:
                    body = x[i + 1:j].replace("\\", "\\\\")
                    out.append("[" + ("^" + body[1:] if body.startswith("!") else body) + "]")
                    i = j
            else:
                out.append(re.escape(c))
            i += 1
        return "".join(out)
    parts = [p for p in glob.strip("/").split("/") if p] or ["*"]
    rx = "(?:[^/]+/)*"                       # matched from the right
    for i, p in enumerate(parts):
        last = i == len(parts) - 1
        if p == "**":
            rx += ".*" if last else "(?:[^/]+/)*"
        else:
            rx += seg(p) + ("" if last else "/")
    return re.compile(rx + r"\Z", re.S)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


READ_CHUNK = 1 << 20     # characters per step of a windowed read
# Every character str.splitlines() breaks on. \r is among them, though the
# decoder's universal newlines leave none behind.
_BREAKS = frozenset("\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029")


def _line_batches(f, *, h=None, cap: int | None = None):
    """The lines of text file `f`, a batch per chunk read -- exactly what
    f.read().splitlines() gives, without holding the file: the last,
    unfinished line of a chunk is carried into the next. `h`: a hash fed
    each chunk's UTF-8. `cap`: an unfinished line is kept to this many
    characters (it holds no break, so counting is unchanged)."""
    carry = ""
    while True:
        chunk = f.read(READ_CHUNK)
        if not chunk:
            break
        if h is not None:
            h.update(chunk.encode("utf-8"))
        buf = carry + chunk
        lines = buf.splitlines()
        # the last line goes on unless the buffer ends in a break
        carry = "" if buf[-1] in _BREAKS else lines.pop()
        if lines:
            yield lines
        if cap is not None and len(carry) > cap:
            carry = carry[:cap]
    if carry:
        yield [carry]


def _window(p: Path, offset: int, limit: int) -> tuple[list[str], int, str]:
    """(the lines offset..offset+limit, the file's line count, _sha of its
    text) -- what read_file needs, in one streaming pass. An outside review:
    read_file(limit=1) read, decoded, split and hashed a whole file in memory
    (37 MiB for a 4.8 MiB CSV), on the event loop. Now only the window is
    kept, and a line outside it never more than MAX_LINE + 1 characters.

    Byte for byte what `p.read_text(errors="replace").splitlines()` gave: the
    same decoder (universal newlines, so no \\r is left to split on) and the
    same splitlines (_line_batches). The hash is over the same text, so the
    read-before-edit check (edit_file compares against _sha(read_text())) is
    unchanged."""
    h = hashlib.sha256()
    kept: list[str] = []
    n = 0
    end = offset + limit
    with open(p, encoding="utf-8", errors="replace") as f:
        for lines in _line_batches(f, h=h, cap=MAX_LINE + 1):
            if n < end and n + len(lines) > offset:
                kept.extend(lines[max(offset - n, 0):end - n])
            n += len(lines)
    return kept, n, h.hexdigest()


def _truncate(text: str) -> str:
    """Head + tail, never head alone: a traceback's useful half is at the end."""
    if len(text) <= MAX_OUTPUT:
        return text
    half = MAX_OUTPUT // 2
    dropped = len(text) - MAX_OUTPUT
    return (f"{text[:half]}\n\n... [{dropped} {TRUNCATION_MARK}] ...\n\n"
            f"{text[-half:]}")



GREP_CAP_S = 10.0           # a search longer than this stops, and says so
GREP_MAX_FILE = 8 << 20     # bigger files are not read: a log, a dump, a bundle


@dataclass
class _Scan:
    hits: list = field(default_factory=list)
    scanned: int = 0
    refused: int = 0
    binary: int = 0
    large: int = 0
    more: bool = False
    stopped: bool = False

    def notes(self) -> str:
        skipped = [f"{n} {what}" for n, what in ((self.binary, "binary"),
                                                  (self.large, "over 8 MiB")) if n]
        return f"\n[{', '.join(skipped)} file(s) skipped]" if skipped else ""


def _refused_note(n: int) -> str:
    return (f"\n[{n} file(s) not searched: credentials, or outside the readable scope]"
            if n else "")


def _as_read(s: str) -> str:
    """Text as read_file sees it: universal newlines."""
    return s.replace("\r\n", "\n").replace("\r", "\n")


def _on_disk(disk: str, old: str, new: str, replace_all: bool) -> str | None:
    """The edit applied to the file's own text, line endings kept.

    read_file translated CRLF to LF, so old_text and new_text arrive in LF.
    An LF file takes them as they are. A CRLF file takes them with CRLF. A
    file that mixes the two takes an edit within one line; one spanning a
    line break returns None rather than guess which ending each line had."""
    count = -1 if replace_all else 1
    if "\r\n" not in disk:
        return disk.replace(old, new, count)
    if "\n" not in disk.replace("\r\n", ""):
        crlf = lambda t: t.replace("\r\n", "\n").replace("\n", "\r\n")   # noqa: E731
        return disk.replace(crlf(old), crlf(new), count)
    if "\n" in old or "\n" in new:
        return None
    return disk.replace(old, new, count)


def unified(rel: str, before: str | None, after: str) -> tuple[str, int, int]:
    """M14: (diff, added, removed). `before` None: a new file."""
    import difflib
    a = (before or "").splitlines(keepends=True)
    b = after.splitlines(keepends=True)
    lines = [x if x.endswith("\n") else x + "\n" for x in difflib.unified_diff(
        a, b, fromfile=f"a/{rel}" if before is not None else "/dev/null",
        tofile=f"b/{rel}", n=2)]
    added = sum(1 for x in lines if x.startswith("+") and not x.startswith("+++"))
    removed = sum(1 for x in lines if x.startswith("-") and not x.startswith("---"))
    if len(lines) > DIFF_LINES:
        lines = lines[:DIFF_LINES] + [f"... {len(lines) - DIFF_LINES} more diff lines\n"]
    return "".join(lines), added, removed

class ToolLayer:
    def __init__(self, root: Path, errors: str = "enriched",
                 sandbox: Sandbox | None = None):
        self.root = Path(root).resolve()
        self.errors = errors            # "enriched" | "naive"
        self.read_at: dict[Path, str] = {}
        # M12: where bash's shell is, relative to the root. Only bash has one;
        # every file tool resolves paths from the root, as M2 defined. Session
        # state: a resumed session starts at the root again (M11, section 17).
        self.cwd = Path(".")
        # M2 shipped _resolve with a comment saying it was "an ACI guard, not
        # a sandbox -- it does not stop a symlink". Half that debt is paid
        # here: the sandbox resolves before it checks. The other half cannot
        # be paid by path handling at all, because bash hands a string to a
        # shell; that is the policy gate's job, and the container's.
        self.sandbox = sandbox or Sandbox(self.root)
        # M17 (CKP-1, walkthrough section 07): set by a session that keeps
        # checkpoints. before_write(path) snapshots the file the first time a
        # checkpoint sees it change, and raises CheckpointError if it cannot;
        # after_write(path) records what hx left there (CKP-4). A layer built
        # by a test, the Gym or replay has neither, and behaves as before.
        self.before_write = None
        self.after_write = None
        # M20: the foreground command running now (Ctrl+B's handle), its text;
        # where a moved command went; whether this session's bash can run in
        # the background (the CLI's shape 3), so the swept note may say so.
        self.current = None
        self.current_cmd = ""
        self.moved_to: dict | None = None
        self.background_ok = False
        # M22 (TOOL-1; the audit found it missing since M2): write_file over an
        # existing file needs a current read, as edit_file does. Off for the
        # Gym, whose tools do not move (D1); the CLI profile turns it on.
        self.overwrite_needs_read = False
        # Deny rules for reads (permissions.read_denied): grep applies them to
        # each file it opens, as read_file's call would be judged. None: no rules.
        self.read_denied = None
        # M21 (TOOL-8): where an output over its cap goes whole (core/outputs.py).
        # None: M0's head-and-tail cut, as before (tests, a layer on its own).
        self.outputs = None
        self.call_id = ""

    # ---------- dispatch --------------------------------------------------

    async def run(self, call: ToolCall, cwd: Path | None = None) -> ToolResult:
        fn = {
            "read_file": self.read_file,
            "edit_file": self.edit_file,
            "write_file": self.write_file,
            "grep": self.grep,
            "list_dir": self.list_dir,
            "bash": self.bash,
        }.get(call.name)
        self.call_id = getattr(call, "id", "") or ""
        if fn is None:
            names = ", ".join(s.name for s in SPECS)
            return self._fail(
                "unknown_tool",
                f"Error: unknown tool {call.name!r}.",
                f"Error: there is no tool called {call.name!r}. "
                f"The available tools are: {names}.")
        args = call.args or {}
        if (bad := self._check_args(call.name, args)) is not None:
            return bad
        try:
            return await fn(**args)
        except OSError as exc:
            # A race (the file went, or became a directory) or a permission the
            # sandbox does not know about. One failed call, never a dead session.
            return self._fail(
                "os_error", f"Error: {type(exc).__name__}.",
                f"Error: {call.name} failed on the filesystem: {exc.strerror or exc} "
                f"({type(exc).__name__}). Nothing was changed by this call; check the "
                "path with list_dir and try again.")
        except TypeError as exc:
            # A missing or misspelled argument. Name the signature rather than
            # echoing Python's message, which talks about `self`.
            spec = next(s for s in SPECS if s.name == call.name)
            required = ", ".join(spec.parameters.get("required", []))
            optional = ", ".join(k for k in spec.parameters["properties"]
                                 if k not in spec.parameters.get("required", []))
            return self._fail(
                "bad_args",
                f"Error: bad arguments: {exc}",
                f"Error: {call.name} was called with the wrong arguments "
                f"({exc}). Required: {required or '(none)'}. "
                f"Optional: {optional or '(none)'}.")

    def _check_args(self, name: str, args: dict) -> ToolResult | None:
        """The schema's types, and the ranges the tools assume, before anything
        runs. Python takes replace_all="false" as true and limit=0 as a read of
        nothing; a malformed call must fail, not change its own meaning."""
        props = _PROPS.get(name, {})
        for k, v in args.items():
            want = (props.get(k) or {}).get("type")
            ok = {"string": isinstance(v, str),
                  "boolean": isinstance(v, bool),
                  "integer": isinstance(v, int) and not isinstance(v, bool)}.get(want, True)
            if not ok:
                return self._fail(
                    "bad_args", f"Error: {k} must be a {want}.",
                    f"Error: {name}'s {k} must be a JSON {want}, not {v!r} "
                    f"({type(v).__name__}). Nothing was run. Re-issue the call with "
                    f"{k}={'true or false' if want == 'boolean' else 'a ' + want}.")
        problem = None
        if name == "read_file":
            if args.get("offset", 0) < 0:
                problem = f"offset={args['offset']} is negative; offsets count from 0"
            elif "limit" in args and args["limit"] < 1:
                problem = f"limit={args['limit']} reads nothing; use 1 or more, or omit it"
        elif name == "edit_file" and args.get("old_text") == "":
            problem = "old_text is empty, which matches everywhere; use write_file to create a file"
        if problem:
            return self._fail("bad_args", f"Error: {problem}.",
                              f"Error: {problem}. Nothing was run.")
        return None

    def _is_dir(self, p: Path) -> ToolResult:
        return self._fail(
            "is_dir", "Error: is a directory.",
            f"Error: {self._rel(p)} is a directory, not a file. "
            f'Use list_dir(path="{self._rel(p)}") to find the file you mean.')

    # ---------- shared helpers -------------------------------------------

    def _where(self, p: Path) -> str:
        """Human phrasing for a location. _rel returns "." for the root, and
        "under .." reads like a typo."""
        r = self._rel(p)
        return "the workspace root" if r == "." else r

    def _rel(self, p: Path) -> str:
        try:
            return str(p.resolve().relative_to(self.root)) or "."
        except ValueError:
            return str(p)

    # ---------- M6: a hook changed a file after the agent did ---------------

    def fingerprint(self, call) -> str | None:
        """Hash of the file a write call targets, or None for any other call."""
        if call.name not in ("edit_file", "write_file") or not isinstance(
                (call.args or {}).get("path"), str):
            return None
        p, bad = self._resolve(call.args["path"], write=True)
        if bad or not p.is_file():
            return None
        return _sha(p.read_text(encoding="utf-8", errors="replace"))

    def note_external_write(self, call) -> None:
        """The HARNESS changed this file after the agent's edit (a PostToolUse
        hook did). Without this the agent's next edit fails as `stale` --
        measured in the M6 walkthrough, Finding 5. Read-before-edit guards
        against edits built on stale beliefs; the hook's note to the model
        handles the belief, this handles the record."""
        p, bad = self._resolve((call.args or {}).get("path", ""), write=True)
        if not bad and p.is_file():
            self.read_at[p] = _sha(p.read_text(encoding="utf-8", errors="replace"))

    def _resolve(self, path: str, *, write: bool = False
                 ) -> tuple[Path, ToolResult | None]:
        """Scope a path via the sandbox: resolve first, then check.

        Read scope and write scope are separate sets, so callers say which
        they need rather than the resolver guessing.
        """
        p, refusal = self.sandbox.resolve(path, write=write)
        if refusal is None:
            return p, None
        kind = "credential" if "denied pattern" in refusal or "credentials" \
            in refusal else "outside_root"
        return p, self._fail(kind, f"Error: path refused ({kind}).",
                             f"Error: {refusal}")

    def _fail(self, kind: str, naive: str, enriched: str) -> ToolResult:
        """Build a failure in whichever style this layer was constructed with.

        The style is per-instance rather than a module global, so the recovery
        experiment can hold two layers side by side in one process without
        them interfering.
        """
        return ToolResult(output=enriched if self.errors == "enriched" else naive,
                          ok=False, error_kind=kind)

    def _not_found(self, p: Path, hint: str = "") -> ToolResult:
        """The curriculum's own example, generalised.

        The expensive part is not the message, it is the directory listing
        that makes the message specific. That listing costs one syscall and
        saves a turn.
        """
        parent = p.parent if p.parent.exists() else self.root
        names = sorted(q.name for q in parent.iterdir()) if parent.is_dir() else []
        close = difflib.get_close_matches(p.name, names, n=3, cutoff=0.4)
        rel_dir = self._rel(parent)

        msg = f"Error: '{self._rel(p)}' not found."
        if close:
            msg += " Nearest matches in " + rel_dir + ": " + \
                   ", ".join(repr(c) for c in close) + "."
        elif names:
            msg += f" {rel_dir} has {len(names)} entries, none similar."
        msg += f' Use list_dir(path="{rel_dir}") to inspect.'
        if hint:
            msg += f" ({hint}.)"
        return self._fail("not_found", "Error: file not found.", msg)

    def _no_match(self, p: Path, needle: str, hay: str) -> ToolResult:
        """Zero matches is almost always whitespace, and almost always fixable
        once you show the model the line it nearly matched."""
        lines = hay.splitlines()
        first = next((l for l in needle.splitlines() if l.strip()), needle)
        close = difflib.get_close_matches(first.strip(),
                                          [l.strip() for l in lines],
                                          n=1, cutoff=0.6)
        msg = f"Error: old_text was not found in {self._rel(p)}."
        if close:
            i = next(k for k, l in enumerate(lines) if l.strip() == close[0])
            msg += (f"\nThe closest line in the file is line {i + 1}:\n"
                    f"{i + 1:>6}| {lines[i]}\n"
                    "Indentation and whitespace must match exactly. Copy the "
                    "text from read_file output WITHOUT the line-number gutter.")
        else:
            msg += (" Nothing in the file resembles it -- re-read the file; it "
                    "may not say what you think it says.")
        return self._fail("no_match", "Error: no match found.", msg)

    def _ambiguous(self, p: Path, needle: str, hay: str, n: int) -> ToolResult:
        """Ambiguity is an error, not a coin flip. Guessing here produces an
        edit that looks successful and is wrong somewhere the agent never
        looked -- the worst failure mode a tool layer can have."""
        first = next((l for l in needle.splitlines() if l.strip()), needle)
        at = [str(i) for i, l in enumerate(hay.splitlines(), 1)
              if first.strip() in l]
        more = "..." if len(at) > 6 else ""
        # n counts substring occurrences; `at` counts the lines they fall on,
        # and one line can hold several. Saying "7 places ... lines 4, 6, 9"
        # and listing six numbers reads like an off-by-one in the tool.
        where = (f"on lines {', '.join(at[:6])}{more}" if at
                 else "across several lines")
        return self._fail(
            "ambiguous",
            f"Error: {n} matches found.",
            f"Error: old_text occurs {n} times in {self._rel(p)} ({where}). "
            "Editing one of them would be a guess. Add the surrounding lines "
            "until the span is unique, or pass replace_all=true if you really "
            "do mean all of them.")

    def _ignored(self, p: Path) -> bool:
        return any(part in IGNORED_DIRS for part in p.parts)

    # ---------- the tools -------------------------------------------------

    async def read_file(self, path: str, offset: int = 0,
                        limit: int = DEFAULT_LIMIT) -> ToolResult:
        p, bad = self._resolve(path)
        if bad:
            return bad
        if p.is_dir():
            return self._fail(
                "is_dir",
                "Error: is a directory.",
                f"Error: {self._rel(p)} is a directory, not a file. "
                f'Use list_dir(path="{self._rel(p)}") to see what is in it.')
        if not p.exists():
            return self._not_found(p)

        kept, total, sha = await asyncio.to_thread(_window, p, offset, limit)
        if total and offset >= total:
            return self._fail(
                "bad_offset",
                "Error: offset out of range.",
                f"Error: offset={offset} but {self._rel(p)} has {total} "
                f"lines, so the last valid offset is {total - 1}. "
                "Omit offset to read from the top.")

        window = [l if len(l) <= MAX_LINE else l[:MAX_LINE] + "  ...[long line cut]"
                  for l in kept]
        # Absolute numbering: the window knows where it sits in the file, so an
        # edit reasoned from lines 200-400 is reasoned about the right lines.
        body = "\n".join(f"{i:>6}| {t}"
                         for i, t in enumerate(window, offset + 1))

        shown_to = offset + len(window)
        truncated = shown_to < total
        if truncated:
            # Name the next call with the arithmetic already done. A notice
            # that leaves the model to compute the offset is a notice that
            # will sometimes be computed wrong.
            body += (f"\n\n[showing lines {offset + 1}-{shown_to} of "
                     f'{total}. Continue with read_file(path='
                     f'"{self._rel(p)}", offset={shown_to}).]')
        elif not total:
            body = "[the file is empty]"

        self.read_at[p] = sha             # the read-before-edit precondition
        return ToolResult(output=body, truncated=truncated)

    async def edit_file(self, path: str, old_text: str, new_text: str,
                        replace_all: bool = False) -> ToolResult:
        p, bad = self._resolve(path, write=True)
        if bad:
            return bad
        if not p.exists():
            # Deliberately not "create it for them". A typo'd path that
            # silently becomes a new file is a bug the agent cannot see.
            return self._not_found(p, hint="write_file creates new files")
        if p.is_dir():
            return self._is_dir(p)

        # `text` is the file as read_file showed it (newlines translated,
        # undecodable bytes replaced): what freshness and matching are judged
        # against. The WRITE starts from the bytes on disk, so an edit changes
        # only what it replaces -- not every line ending, not a Latin-1 byte.
        text = p.read_text(encoding="utf-8", errors="replace")

        if p not in self.read_at:
            return self._fail(
                "unread",
                "Error: file not read.",
                f"Error: you have not read {self._rel(p)} in this session, so "
                "an edit here would be based on an assumption about its "
                f'contents. Call read_file(path="{self._rel(p)}") first, then '
                "edit.")

        if self.read_at[p] != _sha(text):
            return self._fail(
                "stale",
                "Error: file changed.",
                f"Error: {self._rel(p)} has changed since you read it -- "
                "another command or an earlier edit modified it, so the text "
                "you are matching against may no longer be there. Re-read it "
                f'with read_file(path="{self._rel(p)}") and base the edit on '
                "what it says now.")

        n = text.count(old_text)
        if n == 0:
            return self._no_match(p, old_text, text)
        if n > 1 and not replace_all:
            return self._ambiguous(p, old_text, text, n)

        updated = text.replace(old_text, new_text, -1 if replace_all else 1)
        if updated == text:
            return ToolResult(output=f"No change: old_text and new_text are the same, so "
                                     f"{self._rel(p)} was left as it was.", changed=False)
        raw = p.read_bytes()
        try:
            disk = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            return self._fail(
                "encoding", "Error: not UTF-8.",
                f"Error: {self._rel(p)} is not valid UTF-8 (byte {exc.start} cannot be "
                "decoded), so read_file showed a replacement character there and an "
                "edit would rewrite bytes you did not mean to change. Edit it with a "
                "bash command that works on bytes, or ask the user to convert it.")
        out = _on_disk(disk, old_text, new_text, replace_all)
        # What is written, read back the way read_file reads, must be exactly
        # the edit asked for; otherwise some ending was guessed. Refuse.
        if out is None or _as_read(out) != updated:
            return self._fail(
                "mixed_newlines", "Error: mixed line endings.",
                f"Error: {self._rel(p)} mixes line endings (CRLF, LF or CR), and this "
                "edit spans a line break, so it cannot be applied without changing "
                "endings you did not touch. Match within one line, or make several "
                "single-line edits.")
        if (bad := self._linked(p)) is not None:
            return bad
        if (bad := self._checkpoint(p)) is not None:
            return bad                          # M17: no snapshot, no edit
        if (bad := self._replace(p, out.encode("utf-8"), expect=raw)) is not None:
            return bad
        if self.after_write is not None:
            self.after_write(p)
        # The edit counts as a fresh read. Without this a second edit to the
        # same file is rejected as stale by the agent's own previous edit --
        # a precondition that correct behaviour can trip is a trap, not a rule.
        # `updated` is the file as read_file will show it (checked above), so
        # a write landing after ours is still caught by the next edit.
        self.read_at[p] = _sha(updated)

        before = text[:text.index(old_text)]
        line = before.count("\n") + 1
        diff, added, removed = unified(self._rel(p), text, updated)
        return ToolResult(
            output=(f"Edited {self._rel(p)}: {n if replace_all else 1} "
                    f"replacement(s), first at line {line}."),
            changed=True, diff=diff, diff_stat=(added, removed))

    async def write_file(self, path: str, content: str) -> ToolResult:
        p, bad = self._resolve(path, write=True)
        if bad:
            return bad
        if p.is_dir():
            return self._is_dir(p)
        existed = p.exists()
        before_raw = p.read_bytes() if existed else None
        before = before_raw.decode("utf-8", errors="replace") if existed else None
        if existed and self.overwrite_needs_read and self.read_at.get(p) != _sha(before):
            stale = p in self.read_at
            return self._fail(
                "stale" if stale else "unread",
                "Error: file changed." if stale else "Error: file not read.",
                f"Error: {self._rel(p)} already exists and "
                + ("has changed since you read it" if stale else "you have not read it in this session")
                + ", so overwriting it would throw away content you have not seen. "
                f'Call read_file(path="{self._rel(p)}") first, then write -- or use '
                "edit_file for a change to part of it.")
        if existed and (bad := self._linked(p)) is not None:
            return bad
        if (bad := self._checkpoint(p)) is not None:   # M17: before mkdir, so it sees new dirs
            return bad
        p.parent.mkdir(parents=True, exist_ok=True)
        if (bad := self._replace(p, content.encode("utf-8"), expect=before_raw)) is not None:
            return bad
        if self.after_write is not None:
            self.after_write(p)
        self.read_at[p] = _sha(content)
        n = len(content.splitlines())
        diff, added, removed = unified(self._rel(p), before, content)
        return ToolResult(
            output=f"{'Overwrote' if existed else 'Created'} {self._rel(p)} "
                   f"({n} lines).",
            changed=True, created=not existed, diff=diff, diff_stat=(added, removed))

    def _replace(self, p: Path, data: bytes, *, expect: bytes | None) -> ToolResult | None:
        """M22 (tool review, finding 3). Write `data` to p whole or not at all,
        and only if p still holds `expect` (None: p must still not exist).

        Written in place, a crash or a full disk mid-write left half a file,
        and a write by anything else between the agent's read and this one --
        a background task, a hook, the checkpoint's own pause -- was silently
        overwritten. Now: a temporary file beside p (same filesystem, so the
        rename is atomic), flushed to disk, given p's permissions; p re-read;
        then renamed over p. The re-read and the rename are not one
        operation -- POSIX has no compare-and-swap on a path -- so the window
        that remains is two system calls wide, not the whole edit."""
        exists = p.exists()
        if exists and (bad := self._linked(p)) is not None:
            return bad                           # linked since the caller looked
        if exists and not os.access(p, os.W_OK):
            # The rename would replace a file the person made read-only: the
            # in-place write refused it, and so does this.
            raise PermissionError(errno.EACCES, "Permission denied", str(p))
        mode = stat.S_IMODE(p.stat().st_mode) if exists else None
        tmp = p.with_name(f".{p.name}.hx-{secrets.token_hex(4)}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)   # the umask applies
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            if mode is not None:
                os.chmod(tmp, mode)              # an executable script stays executable
            now = p.read_bytes() if p.exists() else None
            if now != expect:
                tmp.unlink()
                return self._fail(
                    "stale",
                    "Error: file changed.",
                    f"Error: {self._rel(p)} "
                    + ("was created" if expect is None else "changed")
                    + " by something else while this call was running, so nothing was "
                    "written -- your change would have overwritten it. Re-read it with "
                    f'read_file(path="{self._rel(p)}") and make the change again.')
            os.replace(tmp, p)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        return None

    def _linked(self, p: Path) -> ToolResult | None:
        """M22 (tool review). A file with more than one hard link is refused.

        The atomic write renames a new file over p, which splits the links:
        this name gets the change and every other name keeps the old content,
        with nothing to say so. Writing in place instead would keep them
        together, but a hard link carries no path, so the other name can be
        outside the workspace -- a write through this one would change a
        file the boundary never allowed. Neither is safe to do silently."""
        try:
            n = os.stat(p, follow_symlinks=False).st_nlink
        except OSError:
            return None
        if n <= 1:
            return None
        return self._fail(
            "hard_link", "Error: file has hard links.",
            f"Error: {self._rel(p)} has {n} hard links -- other names for the same file, "
            "which may be outside the workspace. Replacing it would leave the other names "
            "with the old content, and writing through it could change a file outside "
            "the workspace, so nothing was written. Tell the user which file it is.")

    def _checkpoint(self, p: Path) -> ToolResult | None:
        """M17 (R1). Fail closed: an undo that silently did not save is worse
        than none, because the person is relying on it."""
        if self.before_write is None:
            return None
        from ..checkpoints import CheckpointError
        try:
            self.before_write(p)
            return None
        except CheckpointError as exc:
            return self._fail(
                "checkpoint", "Error: could not checkpoint.",
                f"Error: {exc}. The file was not changed. This is a problem with hx's "
                "checkpoint store, not with your edit; tell the user.")

    async def grep(self, pattern: str, path: str = ".", glob: str = "*",
                   ignore_case: bool = False) -> ToolResult:
        root, bad = self._resolve(path)
        if bad:
            return bad
        if not root.exists():
            return self._not_found(root)
        try:
            rx = re.compile(pattern, re.I if ignore_case else 0)
        except re.error as exc:
            return self._fail(
                "bad_pattern",
                f"Error: bad pattern: {exc}",
                f"Error: {pattern!r} is not a valid regular expression "
                f"({exc}). If you meant it literally, escape the "
                f"metacharacters: grep(pattern={re.escape(pattern)!r}).")

        # Found by M10's first mining round: grep given a FILE walked
        # root.rglob(), which yields nothing for a file, and said "No matches"
        # -- 230 recorded times, and all 31 of G4's no_match results at M8-M9.
        # The parameter is documented as a directory; a model handing it a
        # file is a reasonable reading of an interface that should accept one.
        #
        # The scan runs in a worker thread: a large tree must not hold the
        # event loop the person's keys arrive on. Cancelling the call sets
        # `stop`, which the scan checks between files.
        stop = threading.Event()
        try:
            sc = await asyncio.to_thread(self._scan, root, rx, glob, stop)
        except asyncio.CancelledError:
            stop.set()
            raise
        notes = _refused_note(sc.refused) + sc.notes()
        if not sc.hits:
            if sc.stopped:
                return ToolResult(output=f"[no match in {sc.scanned} file(s) before the "
                                         f"{GREP_CAP_S:g} s limit: narrow the path or glob]"
                                         + notes, truncated=True)
            return self._fail(
                "no_match",
                "Error: no matches.",
                f"No matches for {pattern!r} in {sc.scanned} file(s) under "
                f"{self._where(root)} matching glob {glob!r}.\n"
                "Things that usually explain this: the glob excluded the file "
                '(try glob="*"), the case differs (try ignore_case=true), or '
                "the symbol is spelled differently than you expect (search a "
                "shorter distinctive substring)." + notes)

        body = "\n".join(sc.hits[:MAX_HITS])
        if sc.more:
            # The scan stopped at the first match past the page: the total is
            # not known, and finding it would be the work the cap is for.
            body += (f"\n\n[more than {MAX_HITS} matches, showing the first {MAX_HITS}. "
                     "Narrow with a longer pattern, a tighter glob, or a "
                     "subdirectory path.]")
        if sc.stopped:
            body += (f"\n\n[stopped after {GREP_CAP_S:g} s and {sc.scanned} file(s): "
                     "there may be more; narrow the path or glob]")
        return ToolResult(output=body + notes, truncated=sc.more or sc.stopped)

    def _named(self, root: Path):
        """(relative path, is a directory, came from a walk) for every entry a
        name search may show. Inside git: the files git lists, tracked and
        untracked-but-not-ignored, and each directory holding one -- worked
        out from git's list, with no walk at all. Outside git, or when git
        lists nothing (an ignored directory asked for by name): a walk that
        never enters IGNORED_DIRS and never follows a link.

        M22 (tool review). It was root.rglob(glob), filtered against git's
        list afterwards: every ignored build/ and dependency tree was walked
        first, and outside git the time limit was only checked every 256
        MATCHES, so a glob matching nothing walked the whole tree."""
        allowed, _ = _git_candidates(root)
        if allowed:
            dirs = {"/".join(f.split("/")[:k]) for f in allowed for k in range(1, f.count("/") + 1)}
            for d in dirs:
                yield d, True, False
            for f in allowed:
                yield f, False, False
            return
        for d, subdirs, files in os.walk(root):
            subdirs[:] = sorted(x for x in subdirs if x not in IGNORED_DIRS)
            base = Path(d).relative_to(root).as_posix()
            pre = "" if base == "." else base + "/"
            for name in subdirs:
                yield pre + name, True, True
            for name in sorted(files):
                yield pre + name, False, True

    def _candidates(self, root: Path, glob: str):
        """Files to search, in a stable order. Inside a git work tree, what git
        lists (tracked, and untracked but not ignored) -- an ignored build/
        is never opened. Outside one, a walk that never enters IGNORED_DIRS."""
        if root.is_file():
            if glob == "*" or fnmatch.fnmatch(root.name, glob):
                yield root
            return
        # One matcher for every glob, `**` included: `**` used to take root.
        # rglob(), which listed the whole tree before the first file was
        # read -- build output and .gitignore'd trees too, with no time
        # limit until the scan began. Now it goes where every glob goes.
        match = _glob_rx(glob).match
        allowed, _ = _git_candidates(root)
        if allowed:                           # empty: an ignored path asked for by name -- walk it
            for rel in sorted(allowed):
                if match(rel):
                    f = root / rel
                    if not self._ignored(f):
                        yield f
            return
        for d, dirs, files in os.walk(root):
            dirs[:] = sorted(x for x in dirs if x not in IGNORED_DIRS)
            for name in sorted(files):
                f = Path(d) / name
                if match(f.relative_to(root).as_posix()):
                    yield f

    def _scan(self, root: Path, rx, glob: str, stop: threading.Event) -> "_Scan":
        sc = _Scan()
        deadline = time.monotonic() + GREP_CAP_S
        for f in self._candidates(root, glob):
            if stop.is_set() or time.monotonic() > deadline:
                sc.stopped = True
                break
            if not f.is_file():
                continue
            # A directory that may be read says nothing about each file under
            # it: a credential file, a symlink to somewhere outside, a path a
            # deny rule names. Every file passes the checks read_file's would.
            real, refusal = self._resolve(str(f))
            if refusal is not None or (self.read_denied is not None and self.read_denied(real)):
                sc.refused += 1
                continue
            try:
                if f.stat().st_size > GREP_MAX_FILE:
                    sc.large += 1
                    continue
                with open(f, "rb") as fb:
                    head = fb.read(8192)
                if b"\0" in head:
                    sc.binary += 1
                    continue
                sc.scanned += 1
                # A chunk at a time, never the whole file (an outside review),
                # and a file is left at the first match past the page.
                i = 0
                with open(f, encoding="utf-8", errors="replace") as ft:
                    for lines in _line_batches(ft):
                        for line in lines:
                            i += 1
                            if rx.search(line):
                                if len(sc.hits) == MAX_HITS:
                                    sc.more = True
                                    return sc
                                sc.hits.append(f"{self._rel(f)}:{i}: {line.strip()[:200]}")
            except OSError:
                continue
        return sc

    async def list_dir(self, path: str = ".", glob: str | None = None) -> ToolResult:
        p, bad = self._resolve(path)
        if bad:
            return bad
        if not p.exists():
            return self._not_found(p)
        if p.is_file():
            return self._fail(
                "is_dir",
                "Error: not a directory.",
                f"Error: {self._rel(p)} is a file, not a directory. "
                f'Use read_file(path="{self._rel(p)}") to see its contents.')

        # `glob` searches by NAME, recursively. Added after the first M2 Gym
        # run showed 16 of 45 bash calls were `find` -- the agent looking for
        # files it could not name a content pattern for. grep cannot answer
        # "does a test file exist anywhere", because grep needs something to
        # match INSIDE a file. That was a hole in the tool set, not
        # misbehaviour by the model, and it is why bash stayed the most-used
        # tool after a milestone spent trying to displace it.
        if glob:
            match = _glob_rx(glob).match
            hits, stopped = [], None
            deadline = time.monotonic() + WALK_CAP_S
            seen = 0
            for rel, is_dir, walked in self._named(p):
                if walked and not is_dir:
                    seen += 1
                    if seen % 256 == 0 and time.monotonic() > deadline:
                        stopped = seen
                        break
                if not match(rel):
                    continue
                q = p / rel
                if self._ignored(q) or (not walked and not os.path.lexists(q)):
                    continue                    # git still lists a file deleted from disk
                if not is_dir and self._resolve(self._rel(q))[1] is not None:
                    continue                    # the deny list still bounds a search
                hits.append(q)
            hits.sort()
            if not hits and stopped is not None:
                return ToolResult(output=f"[stopped after {WALK_CAP_S:g} s and {stopped} files, "
                                         "no match yet: narrow the path]", truncated=True)
            if not hits:
                return self._fail(
                    "no_match",
                    "Error: no files matched.",
                    f"No files matching {glob!r} under {self._where(p)}. "
                    'Patterns are shell globs over the name, e.g. "*.py" or '
                    '"test_*.py"; use "**/*.py" only if you need to be '
                    "explicit about depth. If you are looking for text inside "
                    "files rather than a filename, use grep.")
            rows = [f"{'dir ':>6}  {self._rel(q)}/" if q.is_dir()
                    else f"{q.stat().st_size:>6}  {self._rel(q)}" for q in hits]
            capped = len(rows) > MAX_HITS
            body = "\n".join(rows[:MAX_HITS])
            if capped:
                body += (f"\n\n[{len(rows)} matches, showing {MAX_HITS}. "
                         "Narrow the glob or give a subdirectory path.]")
            if stopped is not None:
                body += (f"\n\n[stopped after {WALK_CAP_S:g} s and {stopped} files: "
                         "narrow the path]")
            return ToolResult(output=body, truncated=capped or stopped is not None)

        rows = []
        for q in sorted(p.iterdir(), key=lambda x: (x.is_file(), x.name)):
            if q.name in IGNORED_DIRS:
                continue
            rows.append(f"{'dir ':>6}  {q.name}/" if q.is_dir()
                        else f"{q.stat().st_size:>6}  {q.name}")
        # M22: an explicit path is not a search -- ignored entries are listed,
        # and counted, so neither the model nor the person is surprised.
        n = _git_ignored_here(p)
        out = "\n".join(rows) or "[empty directory]"
        if n:
            out += f"\n[{n} entr{'y' if n == 1 else 'ies'} here {'is' if n == 1 else 'are'} ignored by .gitignore]"
        return ToolResult(output=out)

    def _move_to(self, where: str | None) -> str | None:
        """Track the shell's directory, never outside the workspace. No marker
        -- the command called `exit` itself, or was killed -- means unchanged:
        the layer does not guess. Agents cd mostly because they are unsure
        where they are (M12 walkthrough, section 05), so a move is SAID."""
        if where is None:
            return None
        real = Path(self.sandbox.to_host(where))
        try:
            rel = real.resolve().relative_to(self.root)
        except (ValueError, OSError):
            self.cwd = Path(".")
            return f"[cwd reset to the workspace root: {where} is outside it]"
        if rel != self.cwd:
            self.cwd = rel
            return f"[cwd: {rel.as_posix()}]"
        return None

    async def bash(self, cmd: str, timeout: int | None = None) -> ToolResult:
        if not cmd:
            return self._fail(
                "bad_args", "Error: empty command.",
                'Error: bash needs a non-empty cmd, e.g. bash(cmd="ls -la").')
        t = BASH_TIMEOUT_DEFAULT if timeout is None else timeout
        if not isinstance(t, int) or isinstance(t, bool) or not 1 <= t <= BASH_TIMEOUT_MAX:
            return self._fail(
                "bad_args", f"Error: timeout must be 1-{BASH_TIMEOUT_MAX} seconds.",
                f"Error: timeout={timeout!r} is not a whole number of seconds from 1 "
                f"to {BASH_TIMEOUT_MAX}; omit it for {BASH_TIMEOUT_DEFAULT}, e.g. "
                'bash(cmd="python3 -m pytest -q", timeout=300).')
        # M12: the trailer runs AFTER the agent's command, in the same shell,
        # and reports where that shell ended up. The policy gate judged `cmd`
        # as written; the trailer is the harness's. On its own line, so a
        # command ending in a comment cannot swallow it.
        wrapped = (f"{cmd}\n__hx_rc=$?; printf '\\n{CWD_MARK}%s\\n' \"$PWD\"; "
                   f"exit $__hx_rc")
        # Through the sandbox: process group, rlimits, and a kill that
        # takes the whole tree rather than just /bin/sh.
        self.current_cmd = cmd
        done = await self.sandbox.run(wrapped, cwd=self.root / self.cwd, wall_s=t,
                                      holder=self)
        if done.detached:
            # M20 (TUI-6): Ctrl+B. The task owns the command now; where its
            # shell ends up is not known yet, so the directory does not move.
            info, self.moved_to = self.moved_to or {"id": "?", "path": "?"}, None
            return ToolResult(output=MOVED.format(**info), ok=True, changed=True,
                              changed_known=False)
        if done.killed:
            # Its own kind, and what it printed before it was stopped: the
            # partial output is usually where the hang shows (a prompt, the
            # last test that started).
            r = self._fail(
                "timeout",
                f"Error: timed out after {t}s.",
                f"Error: {done.reason}. If the command was waiting for input, "
                "add a flag to make it non-interactive; if it is genuinely "
                f"long, pass a larger timeout (up to {BASH_TIMEOUT_MAX}) or run "
                "a smaller part of it.")
            partial = done.output.rstrip()
            if not partial:
                return replace(r, changed=True, changed_known=False)
            full = f"{r.output}\n\nOutput before it was stopped:\n{partial}"
            spilled = None
            if self.outputs is not None:
                text, spilled = self.outputs.spill(self.call_id, "bash", full, cap=MAX_OUTPUT,
                                                   mark=TRUNCATION_MARK, omitted=done.omitted)
            else:
                text = _truncate(full)
            return replace(r, output=text, truncated=TRUNCATION_MARK in text,
                           changed=True, changed_known=False, spilled=spilled)
        body, where = _split_cwd(done.output)
        note = self._move_to(where)
        proc_returncode = done.exit_code
        body = body.rstrip()
        if done.swept:
            swept = SWEPT.format(n=done.swept, es="" if done.swept == 1 else "es",
                                 was="was" if done.swept == 1 else "were",
                                 hint=SWEPT_HINT if self.background_ok else "")
            note = f"{note}\n{swept}" if note else swept
        full = (f"exit={proc_returncode}\n{body or '(no output)'}"
                + (f"\n{note}" if note else ""))
        spilled = None
        if self.outputs is not None:
            # M21 (TOOL-8): the same head and tail; the middle is in a file.
            text, spilled = self.outputs.spill(self.call_id, "bash", full, cap=MAX_OUTPUT,
                                               mark=TRUNCATION_MARK, omitted=done.omitted)
        else:
            text = _truncate(full)
        # A shell command can modify anything and the layer cannot know
        # whether it did. An honest over-estimate beats a confident False;
        # M6's no-progress detector will need something sharper.
        return ToolResult(output=text, ok=proc_returncode == 0,
                          error_kind=None if proc_returncode == 0 else "nonzero_exit",
                          exit_code=proc_returncode,
                          truncated=TRUNCATION_MARK in text,
                          changed=True, changed_known=False, spilled=spilled)


def _split_cwd(output: str) -> tuple[str, str | None]:
    """The command's output, and the directory the trailer reported -- the
    marker line never reaches the model."""
    i = output.rfind(CWD_MARK)
    if i < 0:
        return output, None
    line_end = output.find("\n", i)
    where = output[i + len(CWD_MARK):line_end if line_end >= 0 else None].strip()
    head = output[:i]
    if head.endswith("\n"):
        head = head[:-1]
    return head, where or None
