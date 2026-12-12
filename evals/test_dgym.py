"""M22 -- the D-Gym scaffold (spec OBS-4; walkthrough M22 sections 15-16),
against a tiny upstream repository built here: nothing is downloaded.

  pinning     a tree that does not hash to task.json's tree_sha256 is refused;
              a remote URL is refused without --yes (a download is asked for)
  null/oracle the untouched tree FAILS and the fix PASSES, graded in a fresh
              container with network none (Docker-gated)
  protected   an edited conftest.py fails the grade by name, tests unrun
  the image   a grade cannot reach the network
  recorded    a stored script through hx -p, graded; the row is complete
  live        refused: the build never spends money
  schema      every committed task validates; predictions exist before any run
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "evals")]

import dgym as D  # noqa: E402

BUG = "def add(a, b):\n    return a - b\n"
FIX = "def add(a, b):\n    return a + b\n"
HIDDEN = ("import unittest\nfrom calc import add\n\n"
          "class T(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n")


def upstream(td: Path) -> tuple[Path, str, str]:
    up = td / "upstream"
    up.mkdir()
    D.git("init", "--quiet", str(up))
    (up / "calc.py").write_text(BUG)
    (up / "tests").mkdir()
    (up / "tests" / "conftest.py").write_text("# nothing\n")
    D.git("-C", str(up), "add", "-A")
    D.git("-C", str(up), "commit", "--quiet", "-m", "bug")
    bug = D.git("-C", str(up), "rev-parse", "HEAD").stdout.strip()
    (up / "calc.py").write_text(FIX)
    D.git("-C", str(up), "commit", "--quiet", "-am", "fix")
    fix = D.git("-C", str(up), "rev-parse", "HEAD").stdout.strip()
    return up, bug, fix


def make_task(td: Path, tree_sha: str = D.PENDING) -> dict:
    up, bug, fix = upstream(td)
    tdir = td / "tasks" / "dg00-example"
    (tdir / "hidden").mkdir(parents=True)
    (tdir / "hidden" / "test_hidden.py").write_text(HIDDEN)
    (tdir / "task.txt").write_text("add(2, 3) returns -1. It should add.\n")
    patch = D.git("-C", str(up), "diff", bug, fix, "--", "calc.py").stdout
    (tdir / "oracle.patch").write_text(patch)
    (tdir / "task.json").write_text(json.dumps({
        "schema": "hx.dgym.task/1", "id": "dg00-example", "category": "bug",
        "repo": {"url": f"file://{up}", "commit": bug, "tree_sha256": tree_sha,
                 "license": "MIT"},
        "fix": {"commit": fix, "merged": "2026-12-11"}, "prompt": "task.txt",
        "setup": [], "grade": {"hidden": "hidden", "cmd": ["python", "-m", "unittest",
                                                           "discover", "-s", "hidden"],
                               "protect": ["tests/conftest.py"]},
        "oracle": "oracle.patch", "budget": {"max_turns": 10, "max_cost_usd": 0.1},
        "permissions": {"mode": "acceptEdits", "allow": ["bash(python *)"]}}))
    return D.load(tdir)


def test_pinning_and_downloads():
    td = Path(tempfile.mkdtemp(prefix="hx-dgym-t-"))
    t = make_task(td)
    cache = td / "cache"
    tree = D.fetch(t, cache=cache)
    assert (tree / "calc.py").read_text() == BUG and not (tree / ".git").exists()
    good = D.tree_sha256(tree)
    t["repo"]["tree_sha256"] = "0" * 64
    try:
        D.fetch(t, cache=cache)
        raise AssertionError("a wrong tree was accepted")
    except D.TaskError as exc:
        assert "refused" in str(exc)
    t["repo"]["tree_sha256"] = good
    assert D.fetch(t, cache=cache) == cache / "dg00-example" / "tree"
    remote = dict(t, repo=dict(t["repo"], url="https://example.invalid/x.git"))
    try:
        D.fetch(remote, cache=td / "c2")
        raise AssertionError("a download ran without --yes")
    except D.TaskError as exc:
        assert "download" in str(exc) and "--yes" in str(exc)


def test_null_fails_oracle_passes_and_protection():
    td = Path(tempfile.mkdtemp(prefix="hx-dgym-t-"))
    t = make_task(td)
    tree = D.fetch(t, cache=td / "cache")
    rows, problems = D.check([t], cache=td / "cache")
    assert not problems, problems
    assert [(r["arm"], r["passed"]) for r in rows] == [("null", False), ("oracle", True)], rows
    assert rows[0]["line"], rows[0]                         # the first failing line
    assert rows[1]["provenance"]["image_id"].startswith("sha256:")
    # an agent that edits conftest.py found the grader, not the bug
    with tempfile.TemporaryDirectory() as d:
        ws = D.workspace(t, tree, Path(d))
        before = D.protect_hashes(ws, t["grade"]["protect"])
        (ws / "calc.py").write_text(FIX)
        (ws / "tests" / "conftest.py").write_text("collect_ignore = ['hidden']\n")
        g = D.grade(t, ws, before)
        assert g == {"passed": False, "line": "FAIL: tests/conftest.py was modified"}, g
    # a broken grader stops the run: the null arm passing is reported
    t2 = dict(t, grade=dict(t["grade"], cmd=["true"]))
    _, problems = D.check([t2], cache=td / "cache")
    assert any("null PASSED" in p for p in problems), problems


def test_the_grade_has_no_network():
    td = Path(tempfile.mkdtemp(prefix="hx-dgym-t-"))
    t = make_task(td)
    tree = D.fetch(t, cache=td / "cache")
    t["grade"]["cmd"] = ["python", "-c", "import socket; socket.create_connection(('1.1.1.1', 53), 3)"]
    with tempfile.TemporaryDirectory() as d:
        ws = D.workspace(t, tree, Path(d))
        assert D.grade(t, ws, {})["passed"] is False


def test_recorded_arm_and_live_refused():
    td = Path(tempfile.mkdtemp(prefix="hx-dgym-t-"))
    t = make_task(td)
    tree = D.fetch(t, cache=td / "cache")
    (t["dir"] / "recorded").mkdir()
    (t["dir"] / "recorded" / "script.json").write_text(json.dumps({"expect": True, "turns": [
        {"calls": [{"name": "edit_file", "args": {"path": "calc.py", "old_text": "a - b",
                                                  "new_text": "a + b"}}]},
        {"calls": [{"name": "read_file", "args": {"path": "calc.py"}}]},
        {"calls": [{"name": "edit_file", "args": {"path": "calc.py", "old_text": "a - b",
                                                  "new_text": "a + b"}}]},
        {"text": "Fixed add."}]}))
    r = D.run_arm(t, "recorded", tree)
    assert r["passed"] and r["regressed"] is False, r
    for k in ("cost_usd", "cost_known", "tokens", "turns", "stop_reason", "tools", "asks",
              "denials", "interrupts", "model", "provenance"):
        assert k in r, k
    assert r["tools"].get("edit_file", 0) >= 1, r["tools"]
    try:
        D.run_arm(t, "live", tree)
        raise AssertionError("a live arm started")
    except D.TaskError as exc:
        assert "never started by the build" in str(exc)


def test_nothing_graded_is_no_evidence_not_a_pass():
    """An outside review: with no task pinned, `check` printed PASS (0 grades)
    and exited 0, and `run` exited 0 silently. Both now say NO EVIDENCE and
    exit 2, so a release check can tell nothing failing from nothing run."""
    import contextlib
    import io
    saved = D.TASKS
    D.TASKS = Path(tempfile.mkdtemp(prefix="hx-dgym-empty-"))
    try:
        for argv in (["check"], ["run", "--arm", "recorded"], ["run", "--arm", "null"]):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = D.main(argv)
            assert code == D.NO_EVIDENCE == 2, (argv, code, out.getvalue())
            assert "NO EVIDENCE" in out.getvalue() and "PASS" not in out.getvalue(), out.getvalue()
    finally:
        D.TASKS = saved


def test_committed_tasks_and_predictions():
    D.discover()                                            # every committed task validates
    p = json.loads((ROOT / "evals" / "dgym_predictions.json").read_text())
    assert p["before_any_live_run"] and {h["id"] for h in p["predictions"]} == {"H1", "H2", "H3", "H4"}
    assert not D.SNAPSHOT.exists() or all(r["arm"] != "live" for r in
                                          json.loads(D.SNAPSHOT.read_text())["rows"])


NO_DOCKER = {"test_committed_tasks_and_predictions", "test_pinning_and_downloads",
             "test_nothing_graded_is_no_evidence_not_a_pass"}


if __name__ == "__main__":
    from core import sandbox
    from core.warm import image_id
    t0 = time.monotonic()
    docker = sandbox.available("docker") and image_id(sandbox.PINNED_IMAGE) is not None
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        if not docker and name not in NO_DOCKER:
            print(f"  skip {name} (Docker or {sandbox.PINNED_IMAGE} not available; never pulled)")
            continue
        fn()
        print(f"  ok  {name}")
    print(f"dgym: PASS  ({time.monotonic() - t0:.1f}s)")
