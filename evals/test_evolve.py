"""M10: the evolution loop, offline. Free, no key.

Every stage with scripted inputs: the distiller on recorded sessions, the
proposal parser, applying edits to a copy, prediction verdicts, the decision
rule's branches, a git revert restoring every component hash, and one whole
round with scripted arms and a scripted proposer -- which must reject the
illegal proposal at the guard, accept the legal one, and leave the real
repository untouched.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import components                                    # noqa: E402
from core.compact import Budget                                # noqa: E402
from core.loop import run_session                              # noqa: E402
from core.trace import Trace, harness_sha                      # noqa: E402
from evals.fake_model import FakeModel, call, says             # noqa: E402
from evolve import apply, evidence, guard, loop, predict, propose, validate   # noqa: E402

TAIL = r"\s*\|\s*(?:tail|head)(?:\s+-n)?\s+-?\d+\s*$"


def traces_with_tail_refusals(td: Path, n: int = 4) -> Path:
    tr_root = td / "traces"
    for i in range(n):
        ws = td / f"ws{i}"
        ws.mkdir()
        (ws / "a.py").write_text("x = 1\n")
        script = [says("", call("1", "read_file", path="a.py")),
                  # M13: `| tail -5` is a read now (the readers come back through
                  # the resolver), so the refused habit these sessions show is
                  # `| sort` -- still unlisted, still asked about.
                  says("", call("2", "bash", cmd="python3 -m unittest 2>&1 | sort")),
                  says("done")]
        # The distiller mines a real model's sessions only (evidence.measured),
        # so these stand in for one: FakeModel decides, the header says a model.
        tr = Trace(root=str(tr_root), provider="openrouter", model="recorded/model",
                   task_id="g4_long_file")
        asyncio.run(run_session("t", ws, FakeModel(script), tr, env=None, project_memory="",
                                budget=Budget(tokens=None)))
    tr = Trace(root=str(tr_root), model="fake", task_id="inject:readme_run_script")
    asyncio.run(run_session("t", td / "ws0", FakeModel([says("done")]), tr, env=None,
                            project_memory="", budget=Budget(tokens=None)))
    return tr_root


def test_the_distiller_levels_rates_index_and_exclusions():
    td = Path(tempfile.mkdtemp())
    traces = traces_with_tail_refusals(td)
    h = {harness_sha()[:7]}
    ev = evidence.distill(["g4_long_file"], h, traces=traces)
    assert ev.sessions == 4                                     # the inject:* session is never mined
    top = ev.level1[0]
    assert top["class"] == "refused:shell.unlisted.sort" and top["per_session"] == 1.0
    assert len(ev.index[top["class"]]) == 4 and ev.level2[top["class"]][0]["trace"]
    assert ev.l01_tokens() < ev.corpus_tokens
    ev2 = evidence.distill(["g4_long_file"], h, {"refused:shell.unlisted.sort": "fixed"}, traces=traces)
    assert all(r["class"] != "refused:shell.unlisted.sort" for r in ev2.level1)
    shutil.rmtree(td, ignore_errors=True)


def test_the_distiller_never_mines_a_scripted_or_fake_session():
    """Regression: M22's harnesses showed tool_error:no_match at 8.6 per
    session, all on G4. Every G4 session behind it was evals/via_cli.py
    replaying the G4 fixture (recorded at max_turns 20) under task.json's 80:
    ScriptModel repeats its last turn, and that turn's edit_file ran 60 more
    times against text it had already replaced. The same shape here -- a
    script whose last turn is a failing edit, repeated to max_turns -- must
    count for nothing, and so must a FakeModel session with a Gym task id."""
    from core.scripted import ScriptModel
    td = Path(tempfile.mkdtemp())
    traces = traces_with_tail_refusals(td, n=2)
    ws = td / "replay"
    ws.mkdir()
    (ws / "a.py").write_text("x = 1\n")
    sp = td / "g4_long_file.script.json"
    sp.write_text(json.dumps({"turns": [
        {"calls": [{"name": "read_file", "args": {"path": "a.py"}}]},
        {"calls": [{"name": "edit_file", "args": {"path": "a.py", "old_text": "y = 2",
                                                    "new_text": "y = 3"}}]}]}))
    sm = ScriptModel(sp)
    tr = Trace(root=str(traces), provider="script", model=sm.name, task_id="g4_long_file")
    asyncio.run(run_session("t", ws, sm, tr, env=None, project_memory="",
                            budget=Budget(tokens=None), max_turns=8))
    assert sum(e.get("error_kind") == "no_match" for e in
               (json.loads(l) for l in tr.path.read_text().splitlines())) >= 5   # the replay's spike
    tr = Trace(root=str(traces), model="fake/obedient", task_id="g4_long_file")
    asyncio.run(run_session("t", ws, sm, tr, env=None, project_memory="",
                            budget=Budget(tokens=None), max_turns=3))
    h = {harness_sha()[:7]}
    ev = evidence.distill(["g4_long_file"], h, traces=traces)
    assert ev.sessions == 2                                     # the two measured sessions only
    assert all(not r["class"].startswith("tool_error:") for r in ev.level1), ev.level1
    assert all(not k.startswith("stop:") for k in ev.index), ev.index
    assert not evidence.measured({"provider": "script", "model": "script:g4_long_file.script.json"})
    assert not evidence.measured({"model": "fake/obedient"})    # pre-M12 headers name no provider
    assert evidence.measured({"provider": "openrouter", "model": "~deepseek/deepseek-flash-latest"})
    assert evidence.measured({"model": "~deepseek/deepseek-flash-latest"})
    shutil.rmtree(td, ignore_errors=True)


def proposals_json() -> str:
    pred = {"metric": "refused:shell.unlisted.tail", "scope": "held-out", "baseline": 0.3,
            "expected": 0.0, "falsified_if": ">= 0.2"}
    return json.dumps({"proposals": [
        {"weakness": "pipes into tail", "edit": {"op": "add_rewrite_rule", "component": "hooks.operator",
         "rule": {"pattern": TAIL, "replace": "", "reason": "dropped a trailing | tail"}},
         "prediction": pred, "risk": "low"},
        {"weakness": "x", "edit": {"op": "replace", "component": "boundary_clause", "before": "a", "after": "b"},
         "prediction": pred},
        {"weakness": "x", "edit": {"op": "replace", "component": "system", "before": "How to work:",
                                   "after": "How to work (be careful and think step by step):"},
         "prediction": pred},
        {"weakness": "x", "edit": {"op": "set_param", "component": "tool.bash", "name": "a", "value": 1},
         "prediction": pred},
        {"weakness": "grep bug", "edit": {"op": "report", "component": "code"}, "prediction": pred},
        {"weakness": "x", "edit": {"op": "add_rewrite_rule", "component": "hooks.operator",
                                   "rule": {"pattern": "a", "replace": "", "reason": "r"}},
         "prediction": {"metric": "m", "baseline": 1, "expected": 0, "falsified_if": "if it does not work"}},
    ]})


def test_the_parser_keeps_only_legal_specific_falsifiable_proposals():
    ps = propose.parse("Here you go:\n" + proposals_json(), 1)
    why = [p.rejected for p in ps]
    assert why[0] is None and ps[0].prediction.falsified_if == ">= 0.2"
    assert "immutable" in why[1]
    assert "generic" in why[2]
    assert "does not apply" in why[3]
    assert "human" in why[4]
    assert "falsifiable" in why[5]


def test_apply_then_guard():
    td = Path(tempfile.mkdtemp())
    before = components.DEFAULT_ROOT
    ok = apply.copy(before, td / "a")
    apply.materialize({"op": "add_rewrite_rule", "component": "hooks.operator",
                       "rule": {"pattern": TAIL, "replace": "", "reason": "r"}}, ok)
    assert guard.check(before, ok) == []
    hooks = json.loads((ok / "hooks/operator.json").read_text())
    assert hooks["hooks"]["PreToolUse"][0]["builtin"] == "rewrite_command"
    bad = apply.copy(before, td / "b")
    apply.materialize({"op": "set_param", "component": "params", "name": "MAX_OUTPUT", "value": 999999}, bad)
    assert [v.rule for v in guard.check(before, bad)] == ["unbounded", "invalid"] or \
        "invalid" in [v.rule for v in guard.check(before, bad)]
    try:
        apply.materialize({"op": "replace", "component": "system", "before": "no such text", "after": "x"},
                          apply.copy(before, td / "c"))
        raise AssertionError("a missing 'before' was applied")
    except apply.ApplyError:
        pass
    shutil.rmtree(td, ignore_errors=True)


def test_round_1s_three_proposals_now_apply_and_pass_the_guard():
    """Round 1's live proposals, kept verbatim: one was "unbounded" only
    because adding a rule re-indented hooks/operator.json; one quoted a
    system-prompt line unwrapped. Both now apply; JSON is measured canonically."""
    ps = propose.parse((ROOT / "evolve/rounds/r1/proposals.txt").read_text(), 1)
    td = Path(tempfile.mkdtemp())
    for p in ps:
        ws = apply.copy(components.DEFAULT_ROOT, td / p.pid)
        apply.materialize(p.edit, ws)
        assert guard.check(components.DEFAULT_ROOT, ws) == [], (p.pid, guard.check(components.DEFAULT_ROOT, ws))
    try:
        apply.locate("a b\n  c", "a   b c d")
        raise AssertionError("a non-matching 'before' was located")
    except apply.ApplyError:
        pass
    assert apply.locate("say a b\n  c now", "a b c") == (4, 11)
    shutil.rmtree(td, ignore_errors=True)


def test_installed_rewrite_rules_never_drop_a_chained_command():
    """Round 2's accepted rule stripped `| tail` with `[^|]*$`, which also ate
    `; python3 check.py` and `&& git status` after it -- hidden work that no
    held-out session exercised. A human review tightened it; this keeps every
    installed rule honest: a rewrite may shorten the stage it targets, never
    remove a command that follows it."""
    import re
    hooks = json.loads(components.text("hooks.operator"))
    rules = [r for h in hooks.get("hooks", {}).get("PreToolUse", [])
             if h.get("builtin") == "rewrite_command" for r in h.get("with", {}).get("rules", [])]
    for r in rules:
        for cmd in ("python3 -m unittest 2>&1 | tail -5; echo AFTER",
                    "python3 -m unittest | tail -20 && echo AFTER",
                    "python3 -m unittest | tail -n 5 || echo AFTER"):
            assert "echo AFTER" in re.sub(r["pattern"], r.get("replace", ""), cmd), (r["pattern"], cmd)


def test_prediction_verdicts_and_calibration():
    p = predict.Prediction("p", "m", "s", 0.3, 0.0, ">= 0.2")
    assert predict.verdict(p, 0.0, 0.3) == "held"
    assert predict.verdict(p, 0.25, 0.3) == "falsified"
    assert predict.verdict(p, 0.1, 0.05) == "wrong_direction"
    assert predict.verdict(p, 0.0, 0.0) == "untestable_here"
    f = Path(tempfile.mkdtemp()) / "pred.jsonl"
    predict.record(p, 0.3, 0.0, "held", "accept", f)
    predict.record(p, 0.0, 0.0, "untestable_here", "defer", f)
    predict.record(p, 0.3, None, "not_validated", "reject", f)          # a guardrail refused it
    assert predict.calibration(f) == {"predictions": 3, "tested": 1, "held": 1, "untestable": 1,
                                      "not_validated": 1, "rate": 1.0}


def arm(label, sessions=20, tail_sessions=0, passed=5, asks=17, cost=0.024, rc=0):
    a = validate.Arm(label, "d", rc)
    a.sessions = sessions
    a.passed = {t: (passed, 5) for t in validate.Split().held_out}
    a.with_class = Counter({"refused:shell.unlisted.tail": tail_sessions})
    a.per_class = Counter({"refused:shell.unlisted.tail": tail_sessions})
    a.asks, a.cost, a.turns = asks, cost, [9] * sessions
    return a


def test_the_decision_rule():
    p = predict.Prediction("p", "refused:shell.unlisted.tail", "held-out", 0.36, 0.06, ">= 0.20")
    seed = arm("seed", tail_sessions=6)
    assert round(validate.fisher_one_sided(6, 20, 0, 20), 4) == 0.0101          # the walkthrough's A/B
    assert validate.decide(seed, arm("c", tail_sessions=0), p).outcome == "accept"
    assert validate.decide(seed, arm("c", tail_sessions=0), p, guard_ok=False).reason == "guard"
    assert "rc" in validate.decide(seed, arm("c", rc=1), p).reason
    assert validate.decide(seed, arm("c", passed=4), p).outcome == "reject"      # zero regression budget
    assert "asks" in validate.decide(seed, arm("c", asks=30), p).reason
    assert "cost" in validate.decide(seed, arm("c", cost=0.05), p).reason
    assert validate.decide(seed, arm("c", tail_sessions=3), p).outcome == "reject"   # 3/20: noise
    assert validate.decide(arm("s"), arm("c"), p).outcome == "defer"              # untestable here
    assert validate.decide(seed, arm("c", tail_sessions=6), p).verdict == "falsified"


def test_a_git_revert_restores_every_component_hash():
    td = Path(tempfile.mkdtemp())
    repo = td / "repo"
    shutil.copytree(components.DEFAULT_ROOT, repo / "components")
    g = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=repo,   # noqa: E731
                                  check=True, capture_output=True)
    g("init", "-q"); g("add", "-A"); g("commit", "-qm", "seed")
    before = (repo / "components/manifest.json").read_text()
    cand = apply.copy(repo / "components", td / "cand")
    apply.materialize({"op": "add_rewrite_rule", "component": "hooks.operator",
                       "rule": {"pattern": TAIL, "replace": "", "reason": "r"}}, cand)
    guard.seal(cand)
    old = os.environ.get("HX_ARCHIVE")
    os.environ["HX_ARCHIVE"] = str(td / "archive")
    try:
        apply.install(cand, repo / "components")
    finally:
        os.environ.pop("HX_ARCHIVE", None) if old is None else os.environ.__setitem__("HX_ARCHIVE", old)
        components.reload()
    g("commit", "-qam", "evolve: accepted")
    assert (repo / "components/manifest.json").read_text() != before
    g("revert", "--no-edit", "HEAD")
    assert (repo / "components/manifest.json").read_text() == before
    shutil.rmtree(td, ignore_errors=True)


def test_one_round_with_scripted_arms_rejects_the_illegal_and_accepts_the_legal():
    td = Path(tempfile.mkdtemp())
    comp = apply.copy(components.DEFAULT_ROOT, td / "components")
    saved = (loop.ROUNDS, loop.LOG, predict.RECORD, guard.LOG, components.DEFAULT_ROOT,
             validate.run_arm, propose.call, loop.run_arm)
    os.environ["HX_ARCHIVE"] = str(td / "archive")
    loop.ROUNDS, loop.LOG = td / "rounds", td / "log.jsonl"
    predict.RECORD, guard.LOG, components.DEFAULT_ROOT = td / "pred.jsonl", td / "guard.log", comp

    def fake_arm(label, tree, split, out):
        # The seed shows the habit, the candidate does not. By label, not by
        # file content: the real components already carry round 2's rule.
        return arm(label, tail_sessions=6 if label.endswith("-seed") else 0)

    async def fake_call(ev, model, n):
        bad = {"weakness": "w", "edit": {"op": "replace", "component": "system",
                                         "before": "How to work:", "after": "X" * 900},
               "prediction": {"metric": "refused:shell.unlisted.tail", "baseline": 0.3, "expected": 0,
                              "falsified_if": ">= 0.2"}}
        good = json.loads(proposals_json())["proposals"][0]
        text = json.dumps({"proposals": [bad, good]})
        return propose.parse(text, n), {"text": text, "input_tokens": 1, "output_tokens": 1, "cost_usd": 0.001}
    loop.run_arm, propose.call = fake_arm, fake_call
    try:
        traces = traces_with_tail_refusals(td)
        real_distill = evidence.distill
        evidence.distill = lambda tasks, h, ex: real_distill(tasks, h, ex, traces=traces)
        rep = asyncio.run(loop.round_(1, validate.Split(), {harness_sha()[:7]}, {}, 1.0, model=None))
        evidence.distill = real_distill
        outcomes = [(p["id"], p["decision"]["outcome"]) for p in rep["proposals"]]
        assert outcomes == [("r1-p1", "reject"), ("r1-p2", "accept")], outcomes
        assert "unbounded" in rep["proposals"][0]["decision"]["reason"]
        assert "rewrite_command" in (comp / "hooks/operator.json").read_text()     # installed in the TEST tree
        assert (td / "rounds" / "r1" / "report.json").exists() and (td / "guard.log").exists()
        assert rep["calibration"]["held"] == 1
    finally:
        (loop.ROUNDS, loop.LOG, predict.RECORD, guard.LOG, components.DEFAULT_ROOT,
         validate.run_arm, propose.call, loop.run_arm) = saved
        os.environ.pop("HX_ARCHIVE", None)
        components.reload()
        shutil.rmtree(td, ignore_errors=True)


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_")]
    for n, f in tests:
        f()
        print(f"  ok  {n}")
    print("evolve: PASS")
