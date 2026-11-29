"""M10: the harness as files. Free, no key.

The move from constants to evolve/components/ had one acceptance test --
every fixture replays unchanged (test_replay.py) -- and these properties:
a component that changed without the guard refuses to load; parameters stay
in their ranges; every version is archived; and a session recorded with one
version of the system prompt and tool words still replays after they change.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import components                                # noqa: E402
from core.compact import Budget                            # noqa: E402
from core.loop import SYSTEM, run_session                  # noqa: E402
from core.replay import replay                             # noqa: E402
from core.trace import Trace, read                         # noqa: E402
from evals.fake_model import FakeModel, call, says         # noqa: E402


@contextmanager
def tree(edit=None):
    """A copy of the components, optionally edited, with its manifest
    re-hashed the way the harness does after the guard approves."""
    td = Path(tempfile.mkdtemp()) / "components"
    shutil.copytree(components.DEFAULT_ROOT, td)
    shutil.copytree(components.DEFAULT_ARCHIVE, td.parent / "archive")    # never the repo's
    old = {k: os.environ.get(k) for k in ("HX_COMPONENTS", "HX_ARCHIVE")}
    os.environ.update(HX_COMPONENTS=str(td), HX_ARCHIVE=str(td.parent / "archive"))
    try:
        if edit:
            edit(td)
        components.reload()
        yield td
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        components.reload()
        shutil.rmtree(td.parent, ignore_errors=True)


def rehash(td: Path) -> None:
    m = json.loads((td / "manifest.json").read_text())
    for c in m["components"]:
        c["sha256"] = components.sha256((td / c["path"]).read_bytes())
    (td / "manifest.json").write_text(json.dumps(m, indent=1) + "\n")


def test_every_component_matches_its_manifest_and_is_archived():
    for cid, c in components.manifest().items():
        components.text(cid)                                       # raises on mismatch
        assert components.archived(c["sha256"]) == (components.root() / c["path"]).read_bytes()
    assert set(components.seed_versions()) == set(components.manifest())
    for sha in components.seed_versions().values():
        components.archived(sha)


def test_the_system_prompt_is_the_component():
    assert SYSTEM == components.text("system")
    kinds = {c["kind"] for c in components.manifest().values()}
    assert {"prompt", "tool_description", "hook_style", "param", "security"} <= kinds


def test_a_component_edited_outside_the_guard_refuses_to_load():
    with tree(lambda td: (td / "prompts" / "system.md").write_text("be careful\n")):
        try:
            components.text("system")
            raise AssertionError("a tampered component loaded")
        except components.ComponentTampered as exc:
            assert "guard" in str(exc)


def test_a_parameter_outside_its_range_refuses_to_load():
    def bad(td):
        p = json.loads((td / "params.json").read_text())
        p["MAX_OUTPUT"]["value"] = 10
        (td / "params.json").write_text(json.dumps(p))
        rehash(td)
    with tree(bad):
        try:
            components.param("MAX_OUTPUT")
            raise AssertionError("an out-of-range parameter loaded")
        except components.ComponentTampered:
            pass


def test_a_session_replays_after_its_prompt_and_tool_words_change():
    # Record with today's (seed) components...
    td = Path(tempfile.mkdtemp())
    (td / "ws").mkdir()
    (td / "ws" / "a.py").write_text("x = 1\n")
    model = FakeModel([says("", call("1", "read_file", path="a.py")), says("done")])
    tr = Trace(root=str(td / "traces"), model="fake", task_id="components")
    asyncio.run(run_session("read a.py", td / "ws", model, tr, env=None, project_memory="",
                            budget=Budget(tokens=None)))
    rec = read(tr.path).of("session_start")[0]["components"]
    assert rec == components.versions()

    # ...then change the system prompt and the bash description, as an
    # accepted edit would, and replay the old session.
    def evolve(t):
        (t / "prompts" / "system.md").write_text(components.text("system") + "\nOne more line.")
        b = json.loads((t / "tools" / "bash.json").read_text())
        b["description"] += " Output over 4000 characters is shown as head and tail."
        (t / "tools" / "bash.json").write_text(json.dumps(b, indent=1) + "\n")
        rehash(t)
        components.archive_tree(t)
    with tree(evolve):
        assert components.versions()["system"] != rec["system"]
        kw = components.replay_config(rec)
        assert kw["system"] == SYSTEM and [s.name for s in kw["specs"]][0] == "read_file"
        r = asyncio.run(replay(tr.path))
        assert r.ok, r.report()
        assert components.replay_config(None)["system"] == SYSTEM    # pre-M10: the seed
    shutil.rmtree(td, ignore_errors=True)


def test_every_fixture_replays_under_a_candidate_with_new_words():
    """Live round 1 found it: a candidate's grep description made G6's coder
    shifts and M7's subagent diverge on prefix -- agent sessions took today's
    words -- and the replay gate refused the candidate. Every fixture must
    replay under an edited system prompt AND edited tool words."""
    import subprocess

    def evolve(t):
        (t / "prompts" / "system.md").write_text(components.text("system").replace(
            "- Use bash for running tests", "- Use bash (from the workspace root) for running tests"))
        g = json.loads((t / "tools" / "grep.json").read_text())
        g["description"] += " It has no context option."
        (t / "tools" / "grep.json").write_text(json.dumps(g, indent=1, ensure_ascii=False) + "\n")
        rehash(t)
        components.archive_tree(t)
    with tree(evolve) as td:
        r = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, '.'); "
                            "from evals.run import replay_gate; replay_gate()"],
                           cwd=ROOT, env=dict(os.environ), capture_output=True, text=True)
        assert r.returncode == 0 and "OK" in r.stdout, (r.stdout + r.stderr)[-1500:]


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_")]
    for n, f in tests:
        f()
        print(f"  ok  {n}")
    print("components: PASS")
