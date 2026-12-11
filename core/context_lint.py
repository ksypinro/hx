"""M4 -- fail the build if a volatile value can reach the cached prefix (Lab 1.2).

Two nets. The strong one assembles the context twice with deliberately
different environments and tasks and asserts that no stable layer moved --
that catches anything derived from env or state, whatever its shape. The
regex is the second net, for values that would NOT differ between two test
runs, like a build stamp pasted into the prompt.

Tool schemas are scanned too: on the wire they sit IN FRONT of the system
prompt, so a volatile value there invalidates everything behind it.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict

from .context import ContextConfig, Env, assemble
from .protocol import UserStep

VOLATILE = [
    (re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}"), "timestamp"),
    (re.compile(r"\b1[6-9]\d{8}\b"), "epoch seconds"),
    (re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"), "uuid"),
    (re.compile(r"/(?:private/)?(?:var/folders|tmp)/\S+"), "temp path"),
    (re.compile(r"\b[0-9a-f]{16,}\b"), "hex id"),
]
ENV_A = Env(date="2026-01-01", platform="linux", sandbox="host")
ENV_B = Env(date="2031-12-31", platform="darwin", sandbox="docker")


def lint_prefix(system: str, specs, memory: str = "") -> list[str]:
    """Every problem found, or []. The dashboard refuses to run on any."""
    cfg = ContextConfig(system=system, memory=memory)
    a = assemble({"history": [UserStep("task A")]}, ENV_A, cfg)
    b = assemble({"history": [UserStep("a completely different task")]}, ENV_B, cfg)
    problems = []
    for la, lb in zip(a.layers, b.layers):
        if la.text != lb.text:
            problems.append(f"layer {la.name!r} changed with env or task -- it "
                            "cannot sit in front of a breakpoint")
    scanned = [(l.name, l.text) for l in a.layers]
    scanned.append(("tool schemas", json.dumps([asdict(s) for s in specs])))
    for name, text in scanned:
        for rx, what in VOLATILE:
            m = rx.search(text)
            if m:
                problems.append(f"{name} contains a {what}: {m.group(0)!r}")
    return problems
