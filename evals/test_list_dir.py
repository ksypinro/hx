"""M22 -- list_dir(glob=...) is hx's glob tool, and it respects .gitignore by
asking git (spec TOOL-3; walkthrough M22 section 13; rule D1: the tool and its
description do not change, so no prefix does).

  ignore rules     traces/, *.log with !keep.log, a nested sub/.gitignore:
                   the glob sees what `git status` sees
  untracked        an untracked, unignored file is found
  deny list        a committed .env is never shown -- git narrows the search,
                   the sandbox still bounds it
  explicit path    list_dir("traces") lists an ignored directory; a plain
                   listing counts what it shows that git ignores
  hostile config   a repository whose config names an fsmonitor command, and
                   one whose hooksPath points into it, runs nothing
  not a repo       behaves exactly as at M21
  caps             more than MAX_HITS matches gives the cap note
"""
from __future__ import annotations

import asyncio
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "evals")]

from core.sandbox import Sandbox  # noqa: E402
from core.tools import layer as L  # noqa: E402
from core.tools.layer import ToolLayer  # noqa: E402

GIT = ["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t",
       "-c", "init.defaultBranch=main"]


def repo(files: dict, commit: tuple = (), git: bool = True) -> Path:
    ws = Path(tempfile.mkdtemp(prefix="hx-glob-"))
    for rel, text in files.items():
        (ws / rel).parent.mkdir(parents=True, exist_ok=True)
        (ws / rel).write_text(text)
    if git:
        subprocess.run([*GIT, "init", "-q", str(ws)], check=True)
        if commit:
            subprocess.run([*GIT, "-C", str(ws), "add", "-f", *commit], check=True)
            subprocess.run([*GIT, "-C", str(ws), "commit", "-qm", "x"], check=True)
    return ws


def ls(ws: Path, path=".", glob=None) -> str:
    lay = ToolLayer(ws, sandbox=Sandbox(ws, backend="host"))
    return asyncio.run(lay.list_dir(path, glob)).output


def names(out: str) -> set[str]:
    return {ln.split()[-1] for ln in out.splitlines() if ln.strip() and not ln.startswith("[")}


FILES = {
    ".gitignore": "traces/\n*.log\n!keep.log\n",
    "keep.log": "k", "debug.log": "d", "traces/t1.json": "{}", "src/app.py": "x",
    "src/sub/.gitignore": "gen.py\n", "src/sub/gen.py": "g", "src/sub/real.py": "r",
    "notes.txt": "untracked", ".env": "KEY=secret", "a.json": "{}",
}


def test_the_glob_sees_what_git_sees():
    ws = repo(FILES, commit=(".gitignore", "keep.log", "src/app.py", ".env"))
    assert names(ls(ws, glob="*.log")) == {"keep.log"}
    assert names(ls(ws, glob="*.py")) == {"src/app.py", "src/sub/real.py"}
    assert names(ls(ws, glob="*.json")) == {"a.json"}                # traces/ ignored
    every = names(ls(ws, glob="*"))
    assert "notes.txt" in every and "src/" in every                   # untracked, a dir
    assert ".env" not in every and "debug.log" not in every and "traces/" not in every
    sub = names(ls(ws, "src", glob="*.py"))
    assert sub == {"src/app.py", "src/sub/real.py"}, sub


def test_an_explicit_path_is_not_a_search():
    ws = repo(FILES)
    out = ls(ws, "traces")
    assert "t1.json" in out, out
    top = ls(ws)
    assert "traces/" in top and "debug.log" in top
    assert "[2 entries here are ignored by .gitignore]" in top, top   # traces/, debug.log


def test_a_hostile_repository_config_runs_nothing():
    ws = repo({"a.py": "x"})
    mark = ws.parent / f"{ws.name}-ran"
    hook = ws / "evil.sh"
    hook.write_text(f"#!/bin/sh\ntouch {mark}\n")
    hook.chmod(0o755)
    for k, v in (("core.fsmonitor", str(hook)), ("core.hooksPath", str(ws)),
                 ("core.pager", str(hook)), ("core.untrackedCache", "true")):
        subprocess.run(["git", "-C", str(ws), "config", k, v], check=True)
    out = ls(ws, glob="*.py")
    assert "a.py" in out
    assert not mark.exists(), "the repository's config ran a command"


def test_outside_git_it_is_m21():
    ws = repo(FILES, git=False)
    out = names(ls(ws, glob="*.log"))
    assert out == {"keep.log", "debug.log"}, out
    assert "ignored by .gitignore" not in ls(ws)


def test_caps():
    ws = repo({f"f{i:03}.txt": "x" for i in range(L.MAX_HITS + 5)})
    out = ls(ws, glob="*.txt")
    assert f"[{L.MAX_HITS + 5} matches, showing {L.MAX_HITS}." in out, out[-200:]


def test_the_walk_stops_and_says_so():
    ws = repo({f"d{i}/f.txt": "x" for i in range(600)}, git=False)
    old = L.WALK_CAP_S
    L.WALK_CAP_S = 0.0
    try:
        out = ls(ws, glob="*.txt")
    finally:
        L.WALK_CAP_S = old
    assert "[stopped after 0 s and 256 files" in out and "narrow the path]" in out, out[-200:]


def test_the_glob_never_walks_what_git_ignores():
    """It was rglob(glob) over the whole tree, filtered against git's list
    afterwards: an ignored dependency tree was walked in full. Outside git the
    time limit was checked every 256 MATCHES, so a glob matching nothing never
    stopped. Now git's list is the search, and the walk counts what it reads."""
    files = {**FILES, "src/tests/test_a.py": "t", "src/tests/data/x.py": "d"}
    files.update({f"vendor/pkg{i}/m.py": "v" for i in range(50)})
    files.update({".gitignore": FILES[".gitignore"] + "vendor/\n", "src/gone.py": "x"})
    ws = repo(files, commit=(".gitignore", "keep.log", "src/app.py", "src/gone.py"))
    (ws / "src" / "gone.py").unlink()                      # tracked, deleted from disk
    real = Path.rglob
    Path.rglob = lambda *a, **k: (_ for _ in ()).throw(AssertionError("rglob was called"))
    try:
        py = names(ls(ws, glob="*.py"))
        assert py == {"src/app.py", "src/sub/real.py", "src/tests/test_a.py",
                      "src/tests/data/x.py"}, py             # no vendor/, no gone.py
        assert names(ls(ws, glob="tests/*.py")) == {"src/tests/test_a.py"}
        assert names(ls(ws, glob="src/**/x.py")) == {"src/tests/data/x.py"}
        assert names(ls(ws, glob="tests")) == {"src/tests/"}  # a directory, by name
        assert ls(ws, glob="vendor").startswith("No files matching 'vendor'")
        # An ignored directory asked for by name is walked, like grep.
        assert len(names(ls(ws, "vendor", glob="*.py"))) == 50
    finally:
        Path.rglob = real
    # Outside git: nothing matches, and the walk still stops.
    big = repo({f"d{i}/f.txt": "x" for i in range(600)}, git=False)
    old = L.WALK_CAP_S
    L.WALK_CAP_S = 0.0
    try:
        out = ls(big, glob="*.nothing")
    finally:
        L.WALK_CAP_S = old
    assert "[stopped after 0 s and 256 files, no match yet" in out, out


def test_hx_checkout_speed():
    """The claim in section 13: git's list for hx's own checkout is quick."""
    t = time.perf_counter()
    allowed, how = L._git_candidates(ROOT)
    ms = (time.perf_counter() - t) * 1000
    if how == "git":
        assert ms < 2000, ms
        test_hx_checkout_speed.measured = {"files": len(allowed), "ms": round(ms)}


if __name__ == "__main__":
    t0 = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        print(f"  ok  {name}" + (f"  {fn.measured}" if hasattr(fn, "measured") else ""))
    print(f"list_dir: PASS  ({time.monotonic() - t0:.1f}s)")
