"""M7 -- what a Plane 2 extension may add to a session.

An extension (skills, a subagent) contributes tool schemas, a block of
system text, and a runner wrapper. All three are CONFIGURATION: fixed before
turn 1, recorded in session_start, identical on every turn. Nothing an
extension does may move the cached prefix mid-session -- a loaded skill
arrives as a tool result, never as an edit to the system prompt.

`config` is what the trace records and what replay rebuilds the extension
from. It must hold no host paths: M6 found /Users/... leaking into
session_start through a hook argument, and the same mistake is open here.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from .protocol import ToolSpec


@dataclass(frozen=True)
class Extension:
    name: str
    specs: tuple[ToolSpec, ...] = ()
    system: str = ""                       # appended to the base system prompt
    wrap: Callable | None = None           # runner -> runner; None in replay
    config: dict = field(default_factory=dict)

    def to_json(self) -> dict:
        return {"name": self.name, **self.config}


def system_for(extensions, base: str) -> str:
    """With no extensions this is `base` byte for byte, which is what keeps
    every M1-M6 fixture's prefix_sha -- and so every fixture -- valid."""
    return base + "".join(f"\n\n{e.system}" for e in extensions if e.system)
