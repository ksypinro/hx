"""Promote a recorded session into a committed replay fixture.

    python evals/make_fixture.py <session-id> [name]

Copies the trace and only the blobs it actually references -- not the whole
store -- then re-reads it to prove the copy is self-contained.

Read the result before you commit it. Once. With your eyes. It is about to
become a permanent artefact of the repo and it contains every byte the agent
read from the workspace. Redaction is a seatbelt, and the moment worth
checking by hand is the moment a trace crosses from traces/ (gitignored) into
evals/fixtures/ (committed forever).
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.trace import read                       # noqa: E402

TRACES = ROOT / "traces"
FIXTURES = ROOT / "evals" / "fixtures"


def refs(path: Path) -> set[str]:
    """Every blob this trace points at, at any depth."""
    found: set[str] = set()

    def walk(v):
        if isinstance(v, dict):
            if "ref" in v and isinstance(v["ref"], str):
                found.add(v["ref"])
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)

    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            walk(json.loads(line))
    return found


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    src = TRACES / f"{sys.argv[1]}.jsonl"
    if not src.exists():
        src = Path(sys.argv[1])
    if not src.exists():
        raise SystemExit(f"no such trace: {sys.argv[1]}")
    name = sys.argv[2] if len(sys.argv) > 2 else "g1_session"

    session = read(src)
    sha = session.header.get("harness", "unknown")
    if sha.endswith("-dirty"):
        raise SystemExit(
            f"{src.name} was recorded by {sha}.\n"
            "A fixture from an uncommitted tree cannot be attributed to any\n"
            "code, so a future divergence against it is unresolvable.\n"
            "Commit, re-record, and try again.")

    (FIXTURES / "blobs").mkdir(parents=True, exist_ok=True)
    dst = FIXTURES / f"{name}.jsonl"
    shutil.copy(src, dst)
    for ref in refs(dst):
        shutil.copy(TRACES / "blobs" / f"{ref}.txt", FIXTURES / "blobs")
    # M8: a run trace names the sessions it ran (initializer and shifts);
    # each is copied under its own id and replays as itself.
    named = [e["session"] for e in session.of("init_end", "shift_end")]
    for sid in named:
        sess = src.parent / f"{sid}.jsonl"
        if not sess.exists():
            raise SystemExit(f"{src.name} names session {sid}, whose trace is missing")
        if read(sess).header.get("harness", "").endswith("-dirty"):
            raise SystemExit(f"session {sid} was recorded by a dirty tree")
        shutil.copy(sess, FIXTURES / sess.name)
        for ref in refs(sess):
            shutil.copy(TRACES / "blobs" / f"{ref}.txt", FIXTURES / "blobs")
        for e in read(sess).of("subagent_return"):
            child = src.parent / f"{e['child']}.jsonl"
            shutil.copy(child, FIXTURES / child.name)
    # M7: a subagent's child is a session of its own, and replay looks for it
    # beside the parent BY ITS SESSION ID -- so it keeps its name.
    for e in session.of("subagent_return"):
        child = src.parent / f"{e['child']}.jsonl"
        if not child.exists():
            raise SystemExit(f"{src.name} names subagent {e['child']}, whose trace "
                             f"is missing: a fixture must carry its children")
        shutil.copy(child, FIXTURES / child.name)
        for ref in refs(child):
            shutil.copy(TRACES / "blobs" / f"{ref}.txt", FIXTURES / "blobs")

    # Prove the copy stands on its own: resolve every payload from the new
    # location, so a missing blob fails here rather than in CI six weeks on.
    check = read(dst)
    for e in check.of("tool_call_end", "model_response"):
        check.text(e.get("output", "")), check.text(e.get("text", ""))

    print(f"{dst.relative_to(ROOT)}  <- {src.name}")
    print(f"  harness {sha} · {len(check.events)} events · "
          f"{len(refs(dst))} blobs · {dst.stat().st_size} bytes")
    print(f"  read it: ./hx trace show {name}")


if __name__ == "__main__":
    main()
