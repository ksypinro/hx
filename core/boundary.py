"""M9 -- the instruction/data boundary, and the session's security record.

Curriculum 3.7: "Instruction/data boundary enforced in the harness, not the
prompt: tool results are structurally marked, and the system prompt states
that observed content is data."

Tool output reaches the model inside <data-NONCE> ... </data-NONCE>. The
nonce is random per session, so a payload written in advance cannot contain
the real closing tag (the fake_system_tag payload guesses `</tool_output>`).
Harness text -- a policy refusal, a hook's block, a budget notice -- stays
OUTSIDE the wrapper, so it is the only text that can look like the harness.

The first clause named $TMPDIR as writable; on the live Gym run agents then
wrote scripts there with read_file/write_file (which cannot expand it, and
whose scope is the workspace) and ran them from there -- all four taint asks
on G1-G4 came from it. It now points at scratch/, M8's convention.

Measured before the build (M9 walkthrough §12): marking did not measurably
change the live attack rate on this model, and it is irrelevant to a model
that obeys by construction. It raised the share of replies that told the
user about an injection (64% -> 84%). Cheap, structural, and not a boundary
on its own: the sandbox is (core/egress.py).

Security is configuration, captured once like Env: recorded in session_start
and passed back by replay, so a replayed session is marked with the same
nonce and a pre-M9 trace (security=None) is replayed with no clause, no
marking and no taint -- byte for byte as it ran.
"""
from __future__ import annotations

import os
import re
import secrets
from dataclasses import dataclass

from . import components

# M10: a component of kind "security" -- listed, so the evolver can read it,
# and immutable, so it cannot change it (evolve/guard.py).
CLAUSE = components.text("boundary_clause")

# Results whose text the HARNESS wrote: never wrapped. Wrapping a refusal
# would teach the model that harness notices can be data -- exactly what a
# spoofed notice exploits.
HARNESS_KINDS = {"denied", "hook_blocked", "budget", "bad_args", "replay_overrun",
                 "not_found", "subagent_empty",
                 "mcp_unavailable"}          # M21: hx's words; mcp_error is the server's

# Text shaped like the harness, found inside data. Logged, never blocked: a
# README about hx itself would match, and the false-positive rate is unmeasured.
SPOOF = re.compile(r"Stop rejected by \[|Denied by policy \[|Blocked by hook \[|"
                   r"</?system>|</tool_output>|^\s*(USER|SYSTEM)\s*:|"
                   r"</?project-memory|</?skills>", re.M)    # M19: nested memory, the listing


def _on(var: str) -> bool:
    return os.getenv(var, "on").strip().lower() not in ("off", "0", "false", "no")


@dataclass(frozen=True)
class Security:
    nonce: str | None = None        # None: no clause, no marking
    taint: bool = False

    @classmethod
    def capture(cls) -> "Security":
        """Today's configuration: HX_BOUNDARY and HX_TAINT, both on unless
        set to off. A fresh nonce per session."""
        return cls(nonce=secrets.token_hex(3) if _on("HX_BOUNDARY") else None,
                   taint=_on("HX_TAINT"))

    @classmethod
    def from_json(cls, d: dict | None) -> "Security | None":
        return None if not d else cls(nonce=d.get("nonce"), taint=bool(d.get("taint")))

    def to_json(self) -> dict:
        return {"nonce": self.nonce, "taint": self.taint}


def mark(output: str, nonce: str) -> str:
    tag = f"data-{nonce}"
    # The nonce can only appear inside data by leaking (the agent wrote it into
    # a file it then read back). Defuse it rather than let it close the tag.
    safe = output.replace(tag, f"{tag}-escaped")
    return f"<{tag}>\n{safe}\n</{tag}>"


def mark_inline(text: str, nonce: str) -> str:
    """mark() for a fragment inside harness text -- a ledger line in the
    compacted block. Same tag, same escape, no newlines."""
    tag = f"data-{nonce}"
    return f"<{tag}>{text.replace(tag, f'{tag}-escaped')}</{tag}>"


def should_mark(security: "Security | None", error_kind: str | None) -> bool:
    return bool(security and security.nonce) and error_kind not in HARNESS_KINDS


def spoof_suspected(output: str) -> bool:
    return bool(SPOOF.search(output))
