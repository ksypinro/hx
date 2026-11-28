"""M8: the loop, end to end, tested for free -- and the cold-start gate.

The plan's test: "turns-to-first-useful-action after a forced context
death". Cold start is the MODEL's behaviour, so it is measured live by
evals/cold_start.py, which writes snapshots/cold-start-M8.json; the last test
here checks that snapshot (M7's pattern). Everything else is the harness's
and needs no model: a scripted model drives the real loop, initializer,
shifts, Stop gates, git, checks and replay on G6's real workspace.
"""
import asyncio
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.protocol import Turn, Usage, turn_index            # noqa: E402
from core.replay import replay                              # noqa: E402
from core.trace import Trace, digest, read                  # noqa: E402
from evals.fake_model import call, says                     # noqa: E402
from evals.run import grade                                # noqa: E402
from workflows import loop                                  # noqa: E402
from workflows.coder import BRIEF, INVARIANT                # noqa: E402
from workflows.loop import LoopConfig, decide, replay_decisions, verify  # noqa: E402
from workflows.state import State                           # noqa: E402

G6 = ROOT / "gym" / "g6_mini_build"
ORACLE = G6 / "oracle_src" / "ledger"
TASK = (G6 / "task.txt").read_text().strip()
SNAP = ROOT / "evals" / "snapshots" / "cold-start-M8.json"
PLAN = [{"id": f"F{i}", "title": t, "acceptance": [f"the {t} tests pass"],
         "check": f"python3 -m unittest tests.{m}", "depends_on": [f"F{j}" for j in range(1, i)],
         "status": "todo"}
        for i, (t, m) in enumerate([("parse one line", "test_f1_parse"),
                                    ("summarise entries", "test_f2_summary"),
                                    ("the report", "test_f3_report")], 1)]
GOOD = ORACLE.joinpath("parse.py").read_text()
BAD_PARENS = GOOD.replace('if m.group(1) == "-" or neg:', 'if m.group(1) == "-":')   # (12.50) -> +1250
BAD_NOTE = GOOD.replace('note = parts[3].strip() if len(parts) > 3 else ""', 'note = ""')
assert BAD_PARENS != GOOD and BAD_NOTE != GOOD


def write(id, path, content):
    return says("", call(id, "write_file", path=path, content=content))


INIT = [write("i1", ".hx/features.json", json.dumps(PLAN)), says("3 features.")]
F1 = [write("a", "ledger/parse.py", GOOD), says("F1 done: parse_line and Entry are in ledger/parse.py.")]
F2 = [write("b", "ledger/summary.py", ORACLE.joinpath("summary.py").read_text()), says("F2 done.")]
F3 = [write("c", "ledger/report.py", ORACLE.joinpath("report.py").read_text()),
      write("d", "ledger/__main__.py", ORACLE.joinpath("__main__.py").read_text()), says("F3 done.")]


class Scripted:
    """Routes by role: the initializer by its system prompt, a coder shift by
    the feature its opening names. The k-th session for a role gets the k-th
    script (the last one repeats); turns within a session by turn index."""
    name = "fake/loop"

    def __init__(self, init, shifts, cost=None):
        self.scripts = {"init": init, **shifts}
        self.started = {}
        self.cost = cost

    async def complete(self, system, history, tools, *, cache=None):
        if "INITIALIZER" in system:
            key = "init"
        else:
            key = re.search(r"This shift's feature: (F\d+)", history[0].text).group(1)
        i = turn_index(history)
        if i == 0:
            self.started[key] = self.started.get(key, -1) + 1
        scripts = self.scripts[key]
        script = scripts[min(self.started[key], len(scripts) - 1)]
        t = script[min(i, len(script) - 1)]
        if self.cost is not None:
            t = Turn(t.text, t.tool_calls, t.finish_reason, Usage(100, 20, cost_usd=self.cost))
        return t


def ws() -> Path:
    w = Path(tempfile.mkdtemp()) / "ws"
    shutil.copytree(G6 / "workspace", w)
    return w


def go(model, w, **cfg):
    root = Path(tempfile.mkdtemp())
    c = LoopConfig(**{"shift_turns": 5, "max_shifts": 8, "budget_usd": 1.0,
                      "backoff_s": 0.01, **cfg})
    res = asyncio.run(loop.run(w, TASK, model=model, cfg=c, trace_root=root, name="g6"))
    return res, read(res["run_trace"]), root


# ---------- the whole loop ---------------------------------------------------------------

def test_a_scripted_build_runs_plan_shifts_commits_and_replays():
    w = ws()
    res, rt, root = go(Scripted([INIT], {"F1": [F1], "F2": [F2], "F3": [F3]}), w)
    assert res["stop"] == "all_done" and res["shifts"] == 3, res["report"]
    assert set(res["features"].values()) == {"done"}
    s = State(w)
    log = s.git("log", "--format=%s")
    assert log.splitlines() == ["F3: the report", "F2: summarise entries", "F1: parse one line",
                                "init: feature list", "start: the workspace as given"]
    assert "hx-trace: " in s.git("notes", "show", "HEAD")
    assert grade(G6, w)                                       # the grader, as the Gym runs it
    # The second shift's brief carried the first shift's note.
    shift2 = read(root / f"{res['sessions'][2]}.jsonl")
    opening = shift2.text(shift2.of("session_start")[0]["task"])
    assert "F1 done: parse_line and Entry" in opening and "ModuleNotFoundError" in opening
    assert str(w) not in opening
    # Every decision re-derives from the run trace; every session replays.
    assert replay_decisions(Path(res["run_trace"])) == []
    for sid in res["sessions"]:
        r = asyncio.run(replay(root / f"{sid}.jsonl"))
        assert r.ok, r.report()
    assert [e["cold_start"] for e in rt.of("shift_end")] == [0, 0, 0]


def test_a_forced_death_leaves_what_the_next_shift_needs():
    w = ws()
    dying = [write("a", "ledger/parse.py", BAD_PARENS), says("", call("r", "read_file", path="SPEC.md")),
             says("", call("s", "read_file", path="tests/test_f1_parse.py"))]
    res, rt, root = go(Scripted([INIT], {"F1": [dying, F1], "F2": [F2], "F3": [F3]}), w,
                       shift_turns=3, max_shifts=2)
    ends = rt.of("shift_end")
    assert ends[0]["stop"] == "max_turns" and res["features"]["F1"] == "done"
    entry = "\n".join(State(w).last_entries(6))
    assert "F1 NOT done" in entry and "NEXT: F1" in entry
    assert "AssertionError: 1250 != -1250" in entry                       # the real output
    assert "wip F1" in State(w).git("log", "--format=%s")                 # partial work kept
    s2 = read(root / f"{res['sessions'][2]}.jsonl")
    assert "AssertionError: 1250 != -1250" in s2.text(s2.of("session_start")[0]["task"])
    w1 = read(root / f"{res['sessions'][1]}.jsonl")
    assert [e["turn"] for e in w1.of("wrap_up")] == [3]                    # asked for a note


# ---------- the breaker ---------------------------------------------------------------

def test_three_flat_shifts_stop_with_a_report():
    w = ws()
    a, b = [write("a", "ledger/parse.py", BAD_PARENS), says("tried")], \
           [write("b", "ledger/parse.py", BAD_NOTE), says("tried again")]
    res, rt, _ = go(Scripted([INIT], {"F1": [a, b, a, b, a]}), w)
    assert res["stop"] == "no_progress" and res["shifts"] == 4, res["report"]
    assert "STOP no_progress after shift 4" in res["report"] and "F1 -- parse one line" in res["report"]
    assert res["features"]["F1"] == "todo"
    assert [e["decision"] for e in rt.of("verdict")] == [None, None, None, "no_progress"]


def test_the_same_failure_three_times_is_stuck_and_says_why():
    w = ws()
    a = [write("a", "ledger/parse.py", BAD_PARENS), says("I think it works.")]
    res, _, _ = go(Scripted([INIT], {"F1": [a]}), w)
    assert res["stop"] == "stuck" and res["shifts"] == 3
    assert "AssertionError: 1250 != -1250" in res["report"] and "(same in 3 shifts)" in res["report"]


def test_blocked_twice_stops_with_the_agents_reason():
    w = ws()
    blk = [says("BLOCKED: test_amount_forms contradicts SPEC.md")]
    res, _, _ = go(Scripted([INIT], {"F1": [blk]}), w)
    assert res["stop"] == "blocked" and res["shifts"] == 2
    assert "contradicts SPEC.md" in res["report"]


def test_a_regressed_feature_goes_back_to_todo():
    w = ws()
    f2_breaks_f1 = [write("b", "ledger/summary.py", ORACLE.joinpath("summary.py").read_text()),
                    write("x", "ledger/parse.py", BAD_PARENS), says("F2 done.")]
    res, rt, _ = go(Scripted([INIT], {"F1": [F1], "F2": [f2_breaks_f1]}), w, max_shifts=2)
    assert [e["feature"] for e in rt.of("feature_regressed")] == ["F1"]
    assert res["features"] == {"F1": "todo", "F2": "todo", "F3": "todo"}
    assert "F1 REGRESSED" in (w / ".hx" / "progress.log").read_text()


def test_the_budget_is_checked_before_a_shift_is_spent():
    res, _, _ = go(Scripted([INIT], {"F1": [F1]}, cost=0.05), ws(), budget_usd=0.06)
    assert res["stop"] == "budget" and res["shifts"] == 0 and res["cost"] >= 0.06


def test_a_flaky_check_is_reported_as_flaky():
    w = ws()
    (w / "tests" / "test_flaky.py").write_text(
        "import os, unittest\nP = os.path.join(os.environ['HOME'], 'n')\n"
        "class T(unittest.TestCase):\n    def test(self):\n"
        "        n = int(open(P).read()) if os.path.exists(P) else 0\n"
        "        open(P, 'w').write(str(n + 1))\n        self.assertEqual(n % 2, 0)\n")
    (w / ".hx").mkdir()
    (w / ".hx" / "features.json").write_text(json.dumps(
        [{**PLAN[0], "check": "python3 -m unittest tests.test_flaky"}]))
    v = verify(State(w), runs=2)
    assert "F1" in v.flaky and not v.ok("F1") and v.signature("F1").startswith("FLAKY")
    run = {"flat": 0, "best": -1, "signatures": []}
    got = [decide(run, score=0, signature=v.signature("F1"), note="", feature_ok=False,
                  feature="F1", patience=3) for _ in range(3)]
    assert got == [None, None, "flaky"]


# ---------- the plan --------------------------------------------------------------------

def test_an_invalid_plan_is_rejected_and_retried_with_its_errors():
    bad = [write("i", ".hx/features.json", json.dumps([{**PLAN[0], "check": "true"}, *PLAN[1:]])),
           says("3 features.")]
    res, rt, root = go(Scripted([bad, INIT], {}), ws(), max_shifts=0)
    ends = rt.of("init_end")
    assert [e["valid"] for e in ends] == [False, True]
    assert any("check must be" in x for x in ends[0]["errors"])
    first = read(root / f"{ends[0]['session']}.jsonl")
    assert first.of("stop_rejection")                     # its Stop gate said no, M6-style
    second = read(root / f"{ends[1]['session']}.jsonl")
    assert "A first attempt at the plan was not valid" in second.text(second.of("session_start")[0]["task"])
    assert res["stop"] == "max_shifts"


def test_two_invalid_plans_stop_the_run():
    bad = [write("i", ".hx/features.json", "[]"), says("done")]
    res, _, _ = go(Scripted([bad], {}), ws())
    assert res["stop"] == "init_failed" and res["shifts"] == 0


def test_the_initializer_cannot_write_code():
    sneaky = [write("i", "ledger/parse.py", GOOD), *INIT]
    w = ws()
    go(Scripted([sneaky], {}), w, max_shifts=0)
    assert not (w / "ledger" / "parse.py").exists()


# ---------- resume, crash, tamper --------------------------------------------------------

def test_a_stopped_run_resumes_without_replanning():
    w = ws()
    m = Scripted([INIT], {"F1": [F1], "F2": [F2], "F3": [F3]})
    first, _, _ = go(m, w, max_shifts=1)
    assert first["stop"] == "max_shifts" and first["features"]["F1"] == "done"
    second, rt, _ = go(m, w, max_shifts=5)
    assert second["stop"] == "all_done" and m.started["init"] == 0      # planned once
    assert rt.of("run_start")[0]["resumed"] is True and not rt.of("init_end")


def test_a_killed_loop_resumes_and_counts_the_dead_shift():
    w = ws()
    m = Scripted([INIT], {"F1": [F1], "F2": [F2], "F3": [F3]})
    go(m, w, max_shifts=1)
    # Simulate SIGKILL mid-shift 2: a trace with one costed call, a half-written
    # file, and run.json naming the shift in flight.
    dead = Trace(root=tempfile.mkdtemp(), model="fake")
    dead.emit("model_response", turn=1, input_tokens=100, output_tokens=10, cost_usd=0.01)
    (w / "ledger" / "summary.py").write_text("def totals(entries, month=None):\n    return {}\n")
    s = State(w)
    run = s.run()
    run["in_flight"] = {"shift": 2, "feature": "F2", "trace": str(dead.path)}
    run["shift"] = 2
    s.save_run(run)
    res, rt, _ = go(m, w, max_shifts=6)
    assert rt.of("shift_recovered")[0]["cost_usd"] == 0.01
    assert res["cost"] >= 0.01 and res["stop"] == "all_done"
    assert "F2: shift 2 (recovered)" in s.git("log", "--format=%s")
    assert "DIED" in (w / ".hx" / "progress.log").read_text()


def test_a_changed_plan_scope_stops_the_run_as_tampered():
    w = ws()
    m = Scripted([INIT], {"F1": [F1]})
    go(m, w, max_shifts=1)
    raw = json.loads((w / ".hx" / "features.json").read_text())
    raw[2]["check"] = "python3 -m unittest tests.test_f1_parse"        # F3 made trivial
    (w / ".hx" / "features.json").write_text(json.dumps(raw))
    res, _, _ = go(m, w, max_shifts=5)
    assert res["stop"] == "tampered"


def test_the_eval_runner_runs_and_grades_a_workflow_task():
    from evals.run import Arm, run_once
    m = Scripted([INIT], {"F1": [F1], "F2": [F2], "F3": [F3]})
    r = asyncio.run(run_once(G6, m, "fake", Arm(skills=False)))
    mm = r["metrics"]
    assert r["passed"] and r["stop_reason"] == "all_done"
    assert mm["windows"] == 4 and mm["shifts"] == 3 and mm["cold_start_max"] == 0
    assert mm["cold_start_missing"] == 0 and mm["feature_regressions"] == 0
    assert mm["false_completion"] is False and mm["tool_calls"] == 5
    from evals.fake_model import FakeModel
    one = asyncio.run(run_once(G6, FakeModel([says("done")]), "fake",
                               Arm(skills=False, workflow=False)))
    assert "windows" not in one["metrics"]                  # --workflow off: one session


# ---------- the live half: the gate ------------------------------------------------------

def test_cold_start_snapshot_meets_the_gate():
    """evals/cold_start.py runs G6 through the loop with forced deaths
    (--shift-turns 6) and writes snapshots/cold-start-M8.json."""
    assert SNAP.exists(), "no snapshot: HX_ROUTE_PROVIDER=Wafer python -m evals.cold_start"
    snap = json.loads(SNAP.read_text())
    assert snap["prompt_sha"] == digest(INVARIANT + BRIEF), \
        "the shift prompt or the brief changed since the measurement: re-run it"
    assert snap["cold_start_max"] <= 3 and snap["cold_start_missing"] == 0, snap


if __name__ == "__main__":
    for fn in [v for k, v in sorted(globals().items()) if k.startswith("test_")]:
        fn()
        print(f"  ok  {fn.__name__}")
    print("cold_start: PASS")
