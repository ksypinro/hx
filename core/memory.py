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
"""
from __future__ import annotations

import os
from pathlib import Path

MAX_DEPTH = 5
MAX_CHARS_PER_FILE = 4000      # memory is pointers and conventions, not content
FILENAME = "HX.md"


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
    disagreement by being read last."""
    paths: list[Path] = []
    if os.getenv("HX_MEMORY_USER", "") == "1":
        paths.append(Path.home() / ".hx" / FILENAME)
    paths.append(Path(workspace) / FILENAME)
    return paths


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
