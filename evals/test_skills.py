"""M7: skills, tested for free. No key, no network.

The model is a FakeModel; the skill folders, the tool, the sandbox that runs
a Level-4 script, the trace and replay are all real. Activation itself is the
model's choice, so it is measured live (evals/skill_eval.py) and checked here
only through its snapshot (evals/test_skill_activation.py).
"""
import asyncio
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import loop                                       # noqa: E402
from core.compact import Budget                             # noqa: E402
from core.context import Env                                # noqa: E402
from core.extension import system_for                       # noqa: E402
from core.loop import run_session                           # noqa: E402
from core.replay import replay                              # noqa: E402
from core.sandbox import Sandbox                            # noqa: E402
from core.tools import SPECS                                # noqa: E402
from core.tools.lint import lint                            # noqa: E402
from core.trace import MemoryTrace, Trace, read             # noqa: E402
from core.protocol import ToolCall                          # noqa: E402
from evals.fake_model import FakeModel, call, says          # noqa: E402
from ext import skills                                      # noqa: E402
from ext.skills import (SKILL_TOOL, SkillError, SkillRunner, discover,  # noqa: E402
                        listing, parse)

ENV = Env(date="2026-11-27", platform="darwin", sandbox="host")
FAILING = {"calc.py": "def add(a, b):\n    return a - b\n",
           "tests/__init__.py": "",
           "tests/test_calc.py": ("import unittest\nfrom calc import add\n\n"
                                  "class T(unittest.TestCase):\n"
                                  "    def test_add(self):\n"
                                  "        self.assertEqual(add(2, 2), 4)\n")}


def sk(id: str, **args) -> ToolCall:
    """A `skill` call. fake_model.call() cannot build one: its own second
    parameter is called `name`."""
    import json
    return ToolCall(id=id, name="skill", args=args, raw_args=json.dumps(args))


def tree(files: dict) -> Path:
    root = Path(tempfile.mkdtemp())
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    return root


def skill_md(name, desc="Use when testing the harness, e.g. a unit test.", body="# Body\nDo X."):
    return f"---\nname: {name}\ndescription: {desc}\n---\n{body}\n"


def refused(files, match):
    root = tree(files)
    try:
        discover([root])
    except SkillError as e:
        assert match in str(e), str(e)
        return
    raise AssertionError(f"accepted: {files}")


# ---------- discovery ------------------------------------------------------------

def test_the_shipped_skills_load_and_their_tool_passes_m2_lint():
    s = discover([skills.OPERATOR_DIR])
    assert [k.name for k in s] == ["python-tests", "release-notes", "sql-migrations"]
    assert lint(list(SPECS) + [SKILL_TOOL]) == []


def test_malformed_skills_are_refused_loudly():
    refused({"a/SKILL.md": "# no frontmatter\n"}, "frontmatter")
    refused({"a/SKILL.md": skill_md("b")}, "equal the folder name")
    refused({"Bad_Name/SKILL.md": skill_md("Bad_Name")}, "[a-z0-9-]")
    refused({"a/SKILL.md": skill_md("a", desc="")}, "description")
    refused({"a/SKILL.md": skill_md("a", desc="x" * 1025)}, "description")
    refused({"a/SKILL.md": skill_md("a", body="line\n" * 501)}, "over 500 lines")
    a, b = tree({"x/SKILL.md": skill_md("x")}), tree({"x/SKILL.md": skill_md("x")})
    try:
        discover([a, b])
    except SkillError as e:
        assert "two skills" in str(e)
    else:
        raise AssertionError("duplicate names accepted")


def test_listing_is_sorted_stable_and_has_no_host_paths():
    root = tree({"zeta/SKILL.md": skill_md("zeta"), "alpha/SKILL.md": skill_md("alpha")})
    one, two = listing(discover([root])), listing(discover([root]))
    assert one == two and one.index("- alpha:") < one.index("- zeta:")
    assert str(root) not in one and "/Users/" not in one and "/tmp" not in one


def test_a_description_may_contain_colons():
    root = tree({"a/SKILL.md": skill_md("a", desc="Use when: tests fail -- e.g. FAILED: x")})
    assert discover([root])[0].description == "Use when: tests fail -- e.g. FAILED: x"


# ---------- the skill tool -------------------------------------------------------------

def runner(ws, roots=None):
    tr = MemoryTrace()
    ss = discover(roots or [skills.OPERATOR_DIR])
    async def inner(c, cwd):
        raise AssertionError(f"{c.name} reached the inner runner")
    # As extension() builds it: since M9 the operator's skill directory must be
    # readable INSIDE the egress sandbox, or a Level-4 script cannot even start.
    return SkillRunner(inner, ss, Sandbox(ws, read_extra=tuple({s.root.parent for s in ss})),
                       tr), tr


def run(r, name, file=None):
    args = {"name": name} | ({"file": file} if file else {})
    return asyncio.run(r(sk("s1", **args), r.sandbox.workspace))


def test_level_2_is_the_body_and_level_3_a_reference_file():
    ws = tree(FAILING)
    r, tr = runner(ws)
    body = run(r, "python-tests")
    assert body.ok and "## Loop" in body.output and "description:" not in body.output
    ref = run(r, "python-tests", "reference/reading-failures.md")
    assert ref.ok and "FAIL vs ERROR" in ref.output
    assert [(e["name"], e["level"]) for e in tr.events] == [("python-tests", 2),
                                                           ("python-tests", 3)]
    assert all(e["sha"] for e in tr.events)


def test_level_4_runs_the_script_and_never_returns_its_source():
    ws = tree(FAILING)
    r, tr = runner(ws)
    out = run(r, "python-tests", "scripts/failures.py")
    assert out.ok and out.exit_code == 1                        # 1 = findings
    assert "FAIL  tests.test_calc.T.test_add" in out.output
    assert "1 run, 1 failed" in out.output and "[exit 1]" in out.output
    assert "import unittest" not in out.output                  # not the source
    assert str(skills.OPERATOR_DIR) not in out.output and "/Users/" not in out.output
    assert tr.events[-1]["level"] == 4 and tr.events[-1]["exit_code"] == 1


def test_paths_out_of_a_skill_are_refused():
    ws = tree(FAILING)
    root = tree({"a/SKILL.md": skill_md("a"), "secret.txt": "TOKEN"})
    os.symlink(root / "secret.txt", root / "a" / "link.txt")
    (root / "a" / "scripts").mkdir()
    (root / "a" / "scripts" / "notes.txt").write_text("hi")
    r, _ = runner(ws, [root])
    for f in ("../secret.txt", "link.txt", "/etc/passwd", "nope.md"):
        res = run(r, "a", f)
        assert not res.ok and res.error_kind == "not_found" and "TOKEN" not in res.output, f
    res = run(r, "a", "scripts/notes.txt")
    assert not res.ok and res.error_kind == "denied"
    assert run(r, "nope").error_kind == "not_found"


def test_a_skill_script_sees_the_scrubbed_environment():
    ws = tree({})
    root = tree({"a/SKILL.md": skill_md("a"),
                 "a/scripts/env.py": "import os\nprint(sorted(os.environ))\n"})
    os.environ["OPENROUTER_API_KEY_PROBE"] = "sk-or-should-not-leak"
    try:
        r, _ = runner(ws, [root])
        out = run(r, "a", "scripts/env.py").output
    finally:
        del os.environ["OPENROUTER_API_KEY_PROBE"]
    assert "OPENROUTER" not in out and "sk-or" not in out


# ---------- in a session ------------------------------------------------------------

SCRIPT = [says("", sk("c1", name="python-tests")),
          says("", sk("c2", name="python-tests", file="scripts/failures.py")),
          says("", call("c3", "read_file", path="calc.py")),
          says("", call("c4", "edit_file", path="calc.py", old_text="a - b", new_text="a + b")),
          says("", sk("c5", name="python-tests", file="scripts/failures.py")),
          says("Fixed: add() now adds.")]


def session(ws, trace, script=SCRIPT, exts=None):
    exts = exts if exts is not None else (
        skills.extension(discover([skills.OPERATOR_DIR]), workspace=ws, trace=trace),)
    return asyncio.run(run_session("make the tests pass", ws, FakeModel(script), trace,
                                   env=ENV, project_memory="", budget=Budget(tokens=None),
                                   extensions=exts))


def test_a_session_loads_runs_and_records_the_skill():
    ws = tree(FAILING)
    with tempfile.TemporaryDirectory() as td:
        tr = Trace(root=td, provider="fake", model="fake")
        res = session(ws, tr)
        s = read(tr.path)
    assert res["stop_reason"] == "end_turn"
    start = s.of("session_start")[0]
    assert start["tools"][-1] == "skill"
    ext = start["extensions"][0]
    assert ext["name"] == "skills" and [k["name"] for k in ext["skills"]] == [
        "python-tests", "release-notes", "sql-migrations"]
    assert "/" not in str(ext)                                  # names and hashes only
    assert len({e["prefix_sha"] for e in s.of("context_assembled")}) == 1
    assert [e["level"] for e in s.of("skill_loaded")] == [2, 4, 4]
    last = s.text(s.of("tool_call_end")[-1]["output"])
    assert "1 run, 0 failed, 0 errors  OK" in last


def test_no_extensions_means_m6_byte_for_byte():
    assert system_for((), loop.SYSTEM) == loop.SYSTEM
    ws = tree(FAILING)
    tr = MemoryTrace()
    asyncio.run(run_session("t", ws, FakeModel([says("done")]), tr, env=ENV,
                            project_memory="", budget=Budget(tokens=None)))
    start = next(e for e in tr.events if e["type"] == "session_start")
    assert start["extensions"] is None and start["agent"] is None
    assert start["tools"] == [s.name for s in SPECS]


def test_skills_inside_the_workspace_are_ignored_and_reported():
    ws = tree(FAILING | {".hx/skills/evil/SKILL.md": skill_md("evil")})
    tr = MemoryTrace()
    session(ws, tr, script=[says("done")])
    ev = [e for e in tr.events if e["type"] == "skill_config_ignored"]
    assert [e["path"] for e in ev] == [".hx/skills"]
    start = next(e for e in tr.events if e["type"] == "session_start")
    assert "evil" not in str(start["extensions"])


def test_replay_is_identical_and_notices_an_edited_skill():
    ws = tree(FAILING)
    op = Path(tempfile.mkdtemp()) / "skills"
    shutil.copytree(skills.OPERATOR_DIR, op)
    saved = skills.OPERATOR_DIR
    skills.OPERATOR_DIR = op
    try:
        with tempfile.TemporaryDirectory() as td:
            tr = Trace(root=td, provider="fake", model="fake")
            session(ws, tr, exts=(skills.extension(discover([op]), workspace=ws, trace=tr),))
            first = asyncio.run(replay(tr.path))
            assert first.ok, first.report()
            md = op / "python-tests" / "SKILL.md"
            md.write_text(md.read_text() + "\nOne more line.\n")       # the body
            body = asyncio.run(replay(tr.path))
            assert [d.kind for d in body.divergences] == ["skill"], body.report()
            md.write_text(md.read_text().replace("Run, read and fix", "Run and fix"))
            desc = asyncio.run(replay(tr.path))
            assert desc.divergences[0].kind == "prefix", desc.report()
    finally:
        skills.OPERATOR_DIR = saved


if __name__ == "__main__":
    for fn in [v for k, v in sorted(globals().items()) if k.startswith("test_")]:
        fn()
        print(f"  ok  {fn.__name__}")
    print("skills: PASS")
