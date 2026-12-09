"""Context is assembled, not accumulated.

assemble() is a pure function of (state, env, config). It reads no clock, no
working directory, no environment variable, no file and no random source.
Everything volatile arrives as an argument, is captured once per session by
the caller, and is recorded in session_start -- so replay rebuilds the
identical context, and context_lint.py can prove the stable layers are stable.

Layer order follows mutation rate (curriculum 1.2). On the wire, Anthropic
caches tools -> system -> messages, so tool schemas are effectively layer 0:

    system prompt     changes when you edit it        breakpoint 1
    project memory    changes when HX.md changes       breakpoint 2 (if any)
    env + task        changes every session            (opening message)
    history           changes every turn               rolling breakpoint

The system prompt is ONE layer, not identity/policy/gate split three ways.
The split changes nothing on the wire -- the boundary lands in the same place
-- and keeping loop.SYSTEM the single source of the text is what keeps M1's
replay negative control honest: it edits loop.SYSTEM and expects a prefix
divergence, which it would not get if the text lived in two other constants.
"""
from __future__ import annotations

import datetime
import sys
from dataclasses import asdict, dataclass

from .protocol import CacheLayer, CachePlan, UserStep


@dataclass(frozen=True)
class Env:
    date: str        # "2026-11-24" -- a DATE, never a timestamp
    platform: str    # "darwin"
    sandbox: str     # "host" | "docker"

    @classmethod
    def capture(cls, sandbox: str) -> "Env":
        """The one place that reads the clock. Called once per session by the
        caller, never by assemble()."""
        return cls(date=datetime.date.today().isoformat(),
                   platform=sys.platform, sandbox=sandbox)

    def to_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, d: dict | None) -> "Env | None":
        return cls(**d) if d else None


# M16 (walkthrough section 09). Recorded in session_start as context_layout;
# replay passes the recorded one, and a trace without it is layout 1.
#   v1 (M4-M15)  memory is a system layer with its own cache breakpoint
#   v2 (M16)     memory and the git snapshot are part of the OPENING message,
#                so the system prompt and tools are byte-identical across every
#                project and a provider's cache can share them (K7)
LAYOUT = 2


@dataclass(frozen=True)
class ContextConfig:
    system: str
    memory: str = ""
    git: str = ""            # M16: the rendered snapshot block, or ""
    layout: int = 1          # callers that say nothing get M4-M15's layout
    skills: str = ""         # M19 (E5): the user's and the project's skill listing


@dataclass(frozen=True)
class Assembled:
    layers: tuple[CacheLayer, ...]   # the system prompt, in cache order
    history: tuple                   # neutral steps; env folded into step 0
    rolling: bool = True             # breakpoint on the newest message too

    @property
    def system(self) -> str:
        return "\n\n".join(l.text for l in self.layers if l.text)

    @property
    def plan(self) -> CachePlan:
        return CachePlan(layers=self.layers, rolling=self.rolling)


def render_env(env: Env) -> str:
    # A date, a platform, a backend. Deliberately NOT the working directory:
    # every Gym seed runs in a fresh /var/folders/.../ws, so an absolute path
    # would make every session's opening unique, leak a host path into the
    # trace, and tell the model nothing its relative-path tools do not.
    return ("<environment>\n"
            f"date: {env.date}\n"
            f"platform: {env.platform}\n"
            f"sandbox: {env.sandbox}\n"
            "working directory: the task workspace\n"
            "</environment>")


def assemble(state: dict, env: Env | None, cfg: ContextConfig) -> Assembled:
    """env=None means "no environment block" -- which is how a pre-M4
    recording is replayed faithfully: it never had one."""
    # The memory LAYER stays in v2, empty: a session without memory then has
    # the same layers, wire bytes and prefix_sha in both layouts -- every Gym
    # session and every recorded trace is one of those.
    in_system = cfg.layout < 2 and bool(cfg.memory)
    layers = (
        CacheLayer("system", cfg.system, breakpoint=True),
        CacheLayer("memory",
                   f"Project memory (HX.md):\n{cfg.memory}" if in_system else "",
                   breakpoint=in_system),
    )
    first, rest = state["history"][0], state["history"][1:]
    parts = [render_env(env)] if env is not None else []
    if cfg.layout >= 2 and cfg.git:
        parts.append(cfg.git)
    if cfg.layout >= 2 and cfg.memory:
        parts.append(f"<project-memory>\n{cfg.memory}\n</project-memory>")
    if cfg.skills:                                     # M19: after memory, in the tail
        parts.append(cfg.skills)
    opening = UserStep("\n\n".join([*parts, first.text])) if parts else first
    return Assembled(layers=layers, history=(opening, *rest))
