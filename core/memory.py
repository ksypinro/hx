"""Project memory: the CLAUDE.md pattern, built small (curriculum 1.3).

HX.md files are concatenated from least to most specific. `@relative/path.md`
on a line of its own imports another file, transitively, with cycle detection
and a depth cap. A cycle, an over-deep chain or an oversized file is an ERROR,
not a silent truncation: a memory file that quietly lost half its imports is
a prompt nobody reviewed.

Memory is loaded ONCE by the caller and passed into assemble() through the
config. Reading it inside the assembler would make the assembler impure, and
an agent that edited HX.md mid-session would then move the prefix under its
own feet and miss the cache on the next turn.

The user-global file is opt-in (HX_MEMORY_USER=1). Gym runs must not pick up
whatever happens to be in the operator's home directory -- that would make a
snapshot depend on the machine that produced it.

M16 (spec CTX-1; walkthrough section 09): the hierarchy. For the CLI profile
the user's own ~/.hx/HX.md is ON (store.hx_home(), so HX_HOME redirects it and
a test never reads a developer's real file); then every HX.md from the
repository root down to the workspace; then HX.local.md, this checkout's own
notes. The Gym keeps M4's discovery exactly (K8). load_memory() also returns
which files contributed (the banner, /memory) and the "## Compact
instructions" section the summariser is given (section 13).

M19 (CTX-2, CTX-3): a directory's memory is its HX.md or, when it has none,
its AGENTS.md. Files BELOW the workspace load on demand (Nested): the first
time the agent's file tool works in that subtree, appended to that result --
in the tail, never the prefix. CLI profile only; the Gym is unchanged (K8).
"""
from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path

MAX_DEPTH = 5
MAX_CHARS_PER_FILE = 4000      # memory is pointers and conventions, not content
FILENAME = "HX.md"
LOCAL = "HX.local.md"
AGENTS = "AGENTS.md"
FILE_TOOLS = ("read_file", "edit_file", "write_file", "list_dir", "grep")
WRITE_TOOLS = ("edit_file", "write_file")
MEMORY_FIRST = ("Not written: {files} applies to {path} and had not been shown to you. "
                "It is below. Nothing was changed; check the {verb} against it and "
                "send the call again.")


class MemoryError_(Exception):
    pass


class MemoryCycle(MemoryError_):
    pass


class MemoryTooDeep(MemoryError_):
    pass


class MemoryTooLarge(MemoryError_):
    pass


def discover(workspace: Path) -> list[Path]:
    """Least specific first. More specific files come later and so win any
    disagreement by being read last. M4's discovery -- the Gym's (K8)."""
    paths: list[Path] = []
    if os.getenv("HX_MEMORY_USER", "") == "1":
        paths.append(Path.home() / ".hx" / FILENAME)
    paths.append(Path(workspace) / FILENAME)
    return paths


def repo_root(ws: Path) -> Path | None:
    for d in (ws, *ws.parents):
        if (d / ".git").exists():
            return d
    return None


def memory_file(d: Path, agents_md: bool = True) -> Path | None:
    """CTX-3: a directory's memory is its HX.md, or, when it has none, its
    AGENTS.md -- the file other agents read. One per directory, never both."""
    if (d / FILENAME).is_file():
        return d / FILENAME
    if agents_md and (d / AGENTS).is_file():
        return d / AGENTS
    return None


def hierarchy(workspace: Path, *, user: bool = True, agents_md: bool = False) -> list[Path]:
    """M16 (CTX-1): ~/.hx/HX.md, every HX.md from the repository root down to the
    workspace, then HX.local.md. Least specific first. M19 (CTX-3): with
    agents_md, a directory without HX.md contributes its AGENTS.md."""
    from .store import hx_home
    ws = Path(workspace).resolve()
    paths = [hx_home() / FILENAME] if user else []
    root = repo_root(ws) or ws
    chain = [ws, *ws.parents]
    top = chain.index(root) if root in chain else 0
    paths += [(memory_file(d, agents_md) or d / FILENAME) for d in reversed(chain[: top + 1])]
    paths.append(ws / LOCAL)
    return paths


@dataclass(frozen=True)
class Memory:
    text: str
    files: tuple = ()                    # ({"path", "chars", "sha"}, ...) in load order
    compact_instructions: str = ""


_COMPACT = re.compile(r"^##\s+Compact instructions\s*$", re.I | re.M)


def compact_instructions(text: str) -> str:
    """The body of a '## Compact instructions' section, up to the next heading."""
    m = _COMPACT.search(text)
    if not m:
        return ""
    rest = text[m.end():]
    nxt = re.search(r"^#{1,2}\s", rest, re.M)
    return (rest[: nxt.start()] if nxt else rest).strip()


class Guard:
    """M22 (security review, finding 1). Memory is read by hx, before any
    tool call, into the opening message -- so it is held to what read_file
    may read. An HX.md that imports @leak.md, a symlink to ~/.ssh/config,
    sent the key to the provider before the person saw a single call. Each
    file, top or imported, is checked AFTER its links are followed:
    credentials (sandbox.credential_refusal), the read deny rules, and its
    root -- a project's memory stays in the repository, the person's own
    in ~/.hx. A refused file leaves a note, never its text."""

    def __init__(self, project_root: Path, user_roots=(), read_denied=None, deny=None):
        from .sandbox import DEFAULT_DENY
        self.project_root = Path(project_root).resolve()
        self.user_roots = tuple(Path(r).resolve() for r in user_roots)
        self.read_denied, self.deny = read_denied, deny if deny is not None else DEFAULT_DENY

    def refuse(self, top: Path, p: Path) -> str | None:
        """Why `p`, reached from the memory file `top`, may not be read."""
        from .sandbox import credential_refusal
        real = Path(p).resolve()
        if credential_refusal(real, self.deny) is not None:
            return "it is a credential file"
        here = Path(top).absolute().parent.resolve()
        # The deepest root the memory file is in: a workspace that happens to
        # sit under ~/.hx is still a repository.
        roots = [r for r in (self.project_root, *self.user_roots) if here == r or r in here.parents]
        root = max(roots, key=lambda r: len(r.parts)) if roots else self.project_root
        if not (real == root or root in real.parents):
            return "it is outside " + ("the repository" if root == self.project_root else "~/.hx")
        if self.read_denied is not None and self.read_denied(real):
            return "a deny rule names it"
        return None


def load_memory(paths: list[Path], guard: Guard | None = None) -> Memory:
    from .output import tilde
    text = load(paths, guard)
    ok = [p for p in paths if p.exists() and (guard is None or guard.refuse(p, p) is None)]
    files = tuple({"path": tilde(p), "chars": len(p.read_text(encoding="utf-8")),
                   "sha": hashlib.sha256(p.read_bytes()).hexdigest()[:12]}
                  for p in ok)
    # Per FILE: a section ends where its file ends, not at the next file's text.
    instr = "\n\n".join(x for x in (compact_instructions(p.read_text(encoding="utf-8"))
                                     for p in ok) if x)
    return Memory(text, files, instr)


def load(paths: list[Path], guard: Guard | None = None) -> str:
    seen: set[Path] = set()

    def expand(p: Path, depth: int, chain: tuple[Path, ...], top: Path, name: str) -> str:
        if guard is not None:
            why = guard.refuse(top, p)
            if why is not None:
                return f"[hx: {name} not loaded: {why}]"
        p = p.resolve()
        if p in chain:
            raise MemoryCycle(" -> ".join(str(x) for x in (*chain, p)))
        if depth > MAX_DEPTH:
            raise MemoryTooDeep(f"{p} is {depth} imports deep (max {MAX_DEPTH})")
        if p in seen:
            return ""          # a diamond import is fine; include it once
        seen.add(p)
        text = p.read_text(encoding="utf-8")
        if len(text) > MAX_CHARS_PER_FILE:
            raise MemoryTooLarge(f"{p}: {len(text)} chars (cap {MAX_CHARS_PER_FILE})")
        out = []
        for line in text.splitlines():
            target = line[1:].strip()
            if line.startswith("@") and target.endswith(".md"):
                out.append(expand(p.parent / target, depth + 1, (*chain, p), top,
                                  "@" + target))
            else:
                out.append(line)
        return "\n".join(out).strip()

    def name(p: Path) -> str:
        from .output import tilde
        return tilde(p)

    return "\n\n".join(t for t in (expand(p, 0, (), p, name(p)) for p in paths if p.exists())
                       if t)


# ---------- M19: memory below the workspace, on demand (CTX-2) -----------------------

def delivery(f: Path, ws: Path, why: str, guard: Guard | None = None) -> dict:
    """{path, chars, sha, text, why[, cut]}: M4's load() -- @imports, the depth
    limit, cycle detection -- except that a file over the cap is CUT here and
    says so. Halfway through a session the person cannot fix it first, and a
    long file in a subdirectory must not stop the session."""
    rel = f.relative_to(ws).as_posix()
    refused = guard.refuse(f, f) if guard is not None else None
    if refused is not None:
        text = f"[hx: {rel} not loaded: {refused}]"
        return {"path": rel, "chars": len(text), "why": why,
                "sha": hashlib.sha256(text.encode()).hexdigest()[:12], "text": text}
    raw = f.read_text(encoding="utf-8", errors="replace")
    cut = None
    try:
        text = load([f], guard)
    except MemoryTooLarge:
        text, cut = raw[:MAX_CHARS_PER_FILE], len(raw)
        text += f"\n[hx: {rel} is {len(raw)} chars; cut at {MAX_CHARS_PER_FILE}]"
    except MemoryError_ as exc:
        text, cut = raw[:MAX_CHARS_PER_FILE], len(raw)
        text += f"\n[hx: {rel}: imports not loaded ({type(exc).__name__})]"
    d = {"path": rel, "chars": len(text), "why": why,
         "sha": hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12], "text": text}
    if cut is not None:
        d["cut"] = cut
    return d


class Nested:
    """M19 (CTX-2). Memory files BELOW the workspace (the hierarchy loaded
    everything above it), each delivered once, appended to the first
    successful file-tool result that brings it into scope. Shell commands do
    not count: a shell string does not say reliably which paths it touches.
    Live only: replay serves the same deliveries from memory_loaded
    (core/replay.RecordedNested)."""

    def __init__(self, ws: Path, agents_md: bool = True, guard: Guard | None = None):
        self.ws, self.agents_md, self.guard = Path(ws).resolve(), agents_md, guard
        self.settled: set[str] = set()       # directories looked at; ConversationState

    def _chain(self, call) -> list[Path]:
        """The directories below the workspace the call's path is in,
        shallowest first."""
        args = call.args or {}
        if call.name not in FILE_TOOLS or not isinstance(args.get("path"), str):
            return []
        try:
            p = (self.ws / args["path"]).resolve()
        except (OSError, ValueError):
            return []
        if not p.is_relative_to(self.ws):
            return []
        d, chain = (p if p.is_dir() else p.parent), []
        while d != self.ws and d.is_relative_to(self.ws):
            chain.append(d)
            d = d.parent
        return list(reversed(chain))

    def pending(self, call) -> list[str]:
        """M22 (review 5.4): the memory files a WRITE would bring into scope
        that were never delivered. Delivered after the result, they arrived
        after the edit they were meant to shape; the session refuses the
        write once instead and delivers them with the refusal. Settles
        nothing: take() does, on the refusal."""
        if call.name not in WRITE_TOOLS:
            return []
        out = []
        for d in self._chain(call):
            if d.relative_to(self.ws).as_posix() in self.settled:
                continue
            f = memory_file(d, self.agents_md)
            if f is not None and (self.guard is None or self.guard.refuse(f, f) is None):
                out.append(f.relative_to(self.ws).as_posix())
        return out

    def take(self, turn: int, call) -> list[dict]:
        args = call.args or {}
        out = []
        for d in self._chain(call):
            rel = d.relative_to(self.ws).as_posix()
            if rel in self.settled:
                continue
            self.settled.add(rel)            # a directory without a file is settled too
            f = memory_file(d, self.agents_md)
            if f is not None:
                out.append(delivery(f, self.ws, why=args["path"], guard=self.guard))
        return out

    def reset(self) -> None:
        """After a compaction the delivered text is summarised away; the next
        touch delivers it again (measurement 10: at most four subtrees)."""
        self.settled = set()

    def restore(self, settled) -> None:
        self.settled = set(settled or ())


def memory_block(m: dict) -> str:
    """What the model sees after the tool result, outside the data wrapper:
    memory, with the standing of the root HX.md (M13), not tool output."""
    return (f'\n\n<project-memory path="{m["path"]}" loaded="you worked in {m["why"]}">\n'
            f'{m["text"]}\n</project-memory>')
