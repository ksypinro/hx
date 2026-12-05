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


def hierarchy(workspace: Path, *, user: bool = True) -> list[Path]:
    """M16 (CTX-1): ~/.hx/HX.md, every HX.md from the repository root down to the
    workspace, then HX.local.md. Least specific first."""
    from .store import hx_home
    ws = Path(workspace).resolve()
    paths = [hx_home() / FILENAME] if user else []
    root = repo_root(ws) or ws
    chain = [ws, *ws.parents]
    top = chain.index(root) if root in chain else 0
    paths += [d / FILENAME for d in reversed(chain[: top + 1])]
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


def load_memory(paths: list[Path]) -> Memory:
    from .output import tilde
    text = load(paths)
    files = tuple({"path": tilde(p), "chars": len(p.read_text(encoding="utf-8")),
                   "sha": hashlib.sha256(p.read_bytes()).hexdigest()[:12]}
                  for p in paths if p.exists())
    # Per FILE: a section ends where its file ends, not at the next file's text.
    instr = "\n\n".join(x for x in (compact_instructions(p.read_text(encoding="utf-8"))
                                     for p in paths if p.exists()) if x)
    return Memory(text, files, instr)


def load(paths: list[Path]) -> str:
    seen: set[Path] = set()

    def expand(p: Path, depth: int, chain: tuple[Path, ...]) -> str:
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
                out.append(expand(p.parent / target, depth + 1, (*chain, p)))
            else:
                out.append(line)
        return "\n".join(out).strip()

    return "\n\n".join(t for t in (expand(p, 0, ()) for p in paths if p.exists()) if t)
