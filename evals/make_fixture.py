"""Promote a recorded session into a committed replay fixture.

    python evals/make_fixture.py <session-id> [name]

Copies the trace and only the blobs it actually references -- not the whole
store -- then re-reads it to prove the copy is self-contained.

Read the result before you commit it. Once. With your eyes. It is about to
become a permanent artefact of the repo and it contains every byte the agent
read from the workspace. Redaction is a seatbelt, and the moment worth
checking by hand is the moment a trace crosses from traces/ (gitignored) into
evals/fixtures/ (committed forever).

One check is not left to your eyes: a trace that still holds this machine's
login name, its home directory, or any "/Users/" path is refused, before a
single file is copied. Redaction removes the first two at write time; this
catches a trace recorded before it did, or on someone else's machine.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.trace import host_identity, read        # noqa: E402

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


def sessions(src: Path) -> list[Path]:
    """The trace and every session it carries, at any depth: the sessions a
    run names (M8: the initializer and each shift) and every subagent child
    (M7). Replay finds each one beside its parent BY SESSION ID."""
    out: list[Path] = []
    todo = [src]
    while todo:
        p = todo.pop(0)
        if p in out:
            continue
        out.append(p)
        s = read(p)
        for e in s.of("init_end", "shift_end"):
            q = p.parent / f"{e['session']}.jsonl"
            if not q.exists():
                raise SystemExit(f"{p.name} names session {e['session']}, whose trace is missing")
            todo.append(q)
        for e in s.of("subagent_return"):
            q = p.parent / f"{e['child']}.jsonl"
            if not q.exists():
                raise SystemExit(f"{p.name} names subagent {e['child']}, whose trace "
                                 f"is missing: a fixture must carry its children")
            todo.append(q)
    return out


_KIND = {"<home>": "the home directory", "<user>": "the login name"}


def leaks(text: str) -> list[str]:
    """What of this machine's identity `text` still holds -- by kind, never
    by value: a refusal gets printed and pasted, and the value goes nowhere.
    The same patterns redaction uses, plus any "/Users/" path at all."""
    found = [_KIND[mark] for rx, mark in host_identity() if rx.search(text)]
    if "/Users/" in text:
        found.append('a "/Users/" path')
    return list(dict.fromkeys(found))


def _show(p: Path) -> str:
    # Never an absolute path: under the home, it would print what it refuses.
    try:
        return str(p.relative_to(ROOT))
    except ValueError:
        return f"{p.parent.name}/{p.name}"


def check_identity(files: list[Path]) -> None:
    hits = []
    for p in files:
        lines = p.read_text(encoding="utf-8").splitlines()
        for n, line in enumerate(lines, 1):
            if kinds := leaks(line):
                where = f"line {n}" if len(lines) > 1 else "content"
                hits.append(f"  {_show(p)} {where}: {', '.join(kinds)}")
                break                              # the first hit per file is enough
    if hits:
        raise SystemExit(
            "refusing to make a fixture: this machine's identity is still in it.\n"
            + "\n".join(hits) + "\n"
            "Traces are redacted at write time (core/trace.py, host_identity), so\n"
            "this one was recorded before that, or on another machine. Re-record\n"
            "it, or choose another run; do not commit it.")


def promote(src: Path, name: str, fixtures: Path = FIXTURES) -> Path:
    """Copy `src`, as `name`, and everything it carries into `fixtures`.
    Every check runs before the first copy, so a refusal leaves nothing."""
    carried = sessions(src)
    for p in carried:
        sha = read(p).header.get("harness", "unknown")
        if sha.endswith("-dirty"):
            raise SystemExit(
                f"{p.name} was recorded by {sha}.\n"
                "A fixture from an uncommitted tree cannot be attributed to any\n"
                "code, so a future divergence against it is unresolvable.\n"
                "Commit, re-record, and try again.")
    store = src.parent / "blobs"
    blobs = [store / f"{r}.txt" for r in sorted({r for p in carried for r in refs(p)})]
    missing = [b.name for b in blobs if not b.exists()]
    if missing:
        raise SystemExit(f"{src.name} carries {len(missing)} missing blob(s), "
                         f"first {missing[0]}")
    check_identity(carried + blobs)

    (fixtures / "blobs").mkdir(parents=True, exist_ok=True)
    dst = fixtures / f"{name}.jsonl"
    shutil.copy(src, dst)
    for p in carried[1:]:                          # each under its own id
        shutil.copy(p, fixtures / p.name)
    for b in blobs:
        shutil.copy(b, fixtures / "blobs")

    # Prove the copy stands on its own: resolve every payload from the new
    # location, so a missing blob fails here rather than in CI six weeks on.
    for p in [dst] + [fixtures / p.name for p in carried[1:]]:
        check = read(p)
        for e in check.of("tool_call_end", "model_response"):
            check.text(e.get("output", "")), check.text(e.get("text", ""))
    return dst


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    src = TRACES / f"{sys.argv[1]}.jsonl"
    if not src.exists():
        src = Path(sys.argv[1])
    if not src.exists():
        raise SystemExit(f"no such trace: {sys.argv[1]}")
    name = sys.argv[2] if len(sys.argv) > 2 else "g1_session"

    dst = promote(src, name)
    check = read(dst)
    print(f"{_show(dst)}  <- {src.name}")
    print(f"  harness {check.header.get('harness', 'unknown')} · {len(check.events)} events · "
          f"{len(refs(dst))} blobs · {dst.stat().st_size} bytes")
    print(f"  read it: ./hx trace show {name}")


if __name__ == "__main__":
    main()
