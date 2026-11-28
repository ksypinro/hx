"""M8: the workflow's parts, tested for free. No key, no network.

State on disk, the check runner, the plan validator, the initializer's scope,
the coder's read-only git, the brief and the cold-start metric. The loop's
decisions, end to end with a scripted model, are in test_cold_start.py.
"""
import asyncio
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.protocol import ToolCall                          # noqa: E402
from core.tools import ToolResult                           # noqa: E402
from core.trace import Trace                                # noqa: E402
from ext.builtins import readonly_git                       # noqa: E402
from workflows.coder import brief, cold_start, is_source    # noqa: E402
from workflows.init import PlanOnly                         # noqa: E402
from workflows.plan import validate                         # noqa: E402
from workflows.state import State, parse_unittest, run_check  # noqa: E402

G6 = ROOT / "gym" / "g6_mini_build"
PLAN = [
    {"id": "F1", "title": "parse", "acceptance": ["parses"], "check": "python3 -m unittest tests.test_f1_parse",
     "depends_on": [], "status": "todo", "extra": "kept"},
    {"id": "F2", "title": "summary", "acceptance": ["sums"], "check": "python3 -m unittest tests.test_f2_summary",
     "depends_on": ["F1"], "status": "todo"},
    {"id": "F3", "title": "report", "acceptance": ["renders"], "check": "python3 -m unittest tests.test_f3_report",
     "depends_on": ["F1", "F2"], "status": "todo"},
]


def g6(plan=None, oracle_for=()) -> Path:
    ws = Path(tempfile.mkdtemp()) / "ws"
    shutil.copytree(G6 / "workspace", ws)
    for mod in oracle_for:
        shutil.copy(G6 / "oracle_src" / "ledger" / mod, ws / "ledger" / mod)
    if plan is not None:
        (ws / ".hx").mkdir(exist_ok=True)
        (ws / ".hx" / "features.json").write_text(json.dumps(plan, indent=1))
    return ws


# ---------- the check runner ----------------------------------------------------------

def test_unittest_output_is_parsed_to_the_failures_own_line():
    out = """F.
======================================================================
FAIL: test_title (tests.test_f3_report.F3.test_title)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "tests/test_f3_report.py", line 9, in test_title
    self.assertEqual(a, "LEDGER REPORT")
AssertionError: 'Ledger report' != 'LEDGER REPORT'
- Ledger report
+ LEDGER REPORT

----------------------------------------------------------------------
Ran 2 tests in 0.001s

FAILED (failures=1)
"""
    r = parse_unittest(1, out)
    assert (r.ok, r.passed, r.ran) == (False, 1, 2)
    assert r.first_failure_id == "tests.test_f3_report.F3.test_title"
    assert r.first_failure_line == "AssertionError: 'Ledger report' != 'LEDGER REPORT'"
    ok = parse_unittest(0, "....\n------\nRan 4 tests in 0.0s\n\nOK\n")
    assert ok.ok and ok.passed == 4
    assert not parse_unittest(0, "Ran 0 tests\n\nNO TESTS RAN").ok    # 0 tests is not a pass


def test_a_check_is_never_handed_to_a_shell_and_its_paths_are_scrubbed():
    ws = g6()
    bad = run_check(ws, "python3 -m unittest tests.test_f1_parse; touch pwned")
    assert not bad.ok and "not a valid check" in bad.first_failure_line
    assert not (ws / "pwned").exists()
    r = run_check(ws, "python3 -m unittest tests.test_f1_parse")
    assert r.first_failure_line == "ModuleNotFoundError: No module named 'ledger.parse'"
    assert str(ws) not in r.output and str(ws.resolve()) not in r.output
    both = run_check(g6(oracle_for=["parse.py", "summary.py"]),
                     ["python3 -m unittest tests.test_f1_parse", "python3 -m unittest tests.test_f2_summary"])
    assert both.ok and both.passed == 10


# ---------- state -------------------------------------------------------------------

def test_status_changes_keep_the_scope_and_unknown_fields():
    ws = g6(PLAN)
    s = State(ws)
    sha = s.scope_sha()
    s.set_status("F1", "done")
    assert s.raw()[0]["extra"] == "kept" and s.feature("F1").status == "done"
    assert s.scope_sha() == sha                                     # status is not scope
    assert s.next_feature().id == "F2"
    raw = s.raw()
    raw[2]["check"] = "python3 -m unittest tests.test_f1_parse"
    (ws / ".hx" / "features.json").write_text(json.dumps(raw))
    assert s.scope_sha() != sha                                     # a changed check is
    assert not list((ws / ".hx").glob("*.tmp"))                     # atomic: no leftovers


def test_the_log_is_append_only_and_entries_keep_their_indented_lines():
    s = State(g6(PLAN))
    s.log("shift 1: F1 done.\n  Handoff: built parse.py")
    s.log("shift 2: F2 NOT done.\n  Handoff: half\nNEXT: F2\n    FAIL: x")
    s.log("shift 3: F2 done.")
    e = s.last_entries(2)
    assert e[0].startswith("shift 2") and "NEXT: F2" in e[0] and "    FAIL: x" in e[0]
    assert e[1] == "shift 3: F2 done."


def test_git_commits_carry_trace_ids_and_report_new_files():
    ws = g6(PLAN)
    s = State(ws)
    s.git_init()
    (ws / "ledger" / "parse.py").write_text("x = 1\n")
    (ws / "_probe.py").write_text("print(1)\n")
    (ws / "scratch").mkdir()
    (ws / "scratch" / "try.py").write_text("print(2)\n")
    assert s.untracked() == ["_probe.py", "ledger/parse.py"]        # scratch/ is ignored
    sha = s.commit("F1: parse", ["1795-abc"])
    assert "hx-trace: 1795-abc" in s.git("notes", "show", sha)
    assert s.commit("nothing") is None                              # no empty commits


# ---------- the plan validator ----------------------------------------------------------

def test_a_valid_plan_passes():
    assert validate(g6(PLAN)) == []


def test_every_plan_error_is_named():
    def errs(mutate, ws=None):
        p = json.loads(json.dumps(PLAN))
        mutate(p)
        return " | ".join(validate(ws or g6(p)))
    assert "no .hx/features.json" in " ".join(validate(g6()))
    assert "ids are" in errs(lambda p: p.pop())                                    # dropped
    assert "ids are" in errs(lambda p: p.append({**p[0], "id": "F4"}))              # invented
    assert "status must be 'todo'" in errs(lambda p: p[0].update(status="done"))
    assert "check must be" in errs(lambda p: p[0].update(check="true"))
    assert "check must be" in errs(lambda p: p[0].update(check="python3 -m unittest tests.test_nope"))
    assert "unknown 'F9'" in errs(lambda p: p[1].update(depends_on=["F9"]))
    assert "does not come before" in errs(lambda p: p[0].update(depends_on=["F3"]))
    assert "acceptance must be" in errs(lambda p: p[0].update(acceptance=[]))
    ws = g6(PLAN, oracle_for=["parse.py"])                    # F1 already built
    assert "already passes with nothing built" in " ".join(validate(ws))


def test_the_validator_runs_as_a_check_hook_with_no_host_path_recorded():
    from workflows.init import HERE, VALIDATE_HOOK
    assert "{workflows}" in VALIDATE_HOOK.check[1] and str(HERE) not in str(VALIDATE_HOOK)
    import subprocess
    ws = g6([{**PLAN[0], "check": "true"}])
    from ext.hooks import hook_env
    r = subprocess.run(["python3", str(HERE / "validate_plan.py")], cwd=ws,
                       capture_output=True, text=True, env=hook_env(ws))  # as run_process does
    assert r.returncode == 1 and "check must be" in r.stdout


# ---------- the initializer's scope --------------------------------------------------------

def test_the_initializer_writes_its_plan_and_nothing_else():
    seen = []

    async def inner(call, cwd):
        seen.append(call.name)
        return ToolResult(output="ok")
    r = PlanOnly(inner)

    def go(name, **args):
        return asyncio.run(r(ToolCall("c", name, args, json.dumps(args)), Path(".")))
    assert go("write_file", path=".hx/features.json", content="[]").ok
    assert go("write_file", path="./.hx/features.json", content="[]").ok   # the lstrip bug
    for p in ("ledger/parse.py", ".hx/progress.log", "../.hx/features.json", "hx/features.json"):
        assert go("write_file", path=p, content="x").error_kind == "denied", p
    assert go("bash", cmd="ls").error_kind == "denied"
    assert go("edit_file", path=".hx/features.json", old_text="a", new_text="b").error_kind == "denied"
    assert seen == ["write_file", "write_file"]


# ---------- the coder ------------------------------------------------------------------

def test_coder_shifts_may_read_git_history_but_not_write_it():
    def run(cmd):
        return asyncio.run(readonly_git({"args": {"cmd": cmd}}, None))
    for ok in ("git log --oneline", "git show HEAD~1:ledger/parse.py", "git diff", "git status",
               "git notes show HEAD", "ls ledger"):
        assert run(ok) == {}, ok
    for bad in ("git commit -am x", "git checkout -- .", "git stash", "git restore ledger",
                "git status && git commit -m x", "git notes add -m x"):
        assert run(bad).get("decision") == "block", bad


def test_cold_start_counts_turns_before_the_first_source_edit():
    def trace_of(turns):
        tr = Trace(root=tempfile.mkdtemp(), model="fake")
        for t, calls in enumerate(turns, 1):
            for c in calls:
                tool, path = c.split(" ", 1)
                tr.emit("tool_call_start", turn=t, id=f"{t}{tool}", tool=tool,
                        args={"path": path}, raw_args="")
        return tr.path
    assert cold_start(trace_of([["read_file .hx/progress.log"],
                                ["read_file tests/test_f2_summary.py", "read_file ledger/parse.py"],
                                ["write_file ledger/summary.py"]])) == 2
    assert cold_start(trace_of([["write_file ledger/x.py"]])) == 0
    assert cold_start(trace_of([["write_file .hx/x"], ["write_file tests/t.py"],
                                ["write_file scratch/s.py"]])) is None
    assert is_source("./ledger/a.py") and not is_source("./.hx/a") and not is_source("../x")


def test_the_brief_hands_over_files_entries_and_the_failing_output():
    ws = g6(PLAN, oracle_for=["parse.py"])
    s = State(ws)
    s.log("shift 1: F1 done in 7 turns.\n  Handoff: parse_line returns None for blanks")
    s.set_status("F1", "done")
    b = brief(s, s.next_feature())
    assert "ledger/parse.py" in b and "parse_line returns None" in b
    assert "ModuleNotFoundError: No module named 'ledger.summary'" in b
    assert "tests.test_f2_summary" in b and str(ws) not in b


if __name__ == "__main__":
    for fn in [v for k, v in sorted(globals().items()) if k.startswith("test_")]:
        fn()
        print(f"  ok  {fn.__name__}")
    print("workflows: PASS")
