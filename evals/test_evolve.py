"""M10: the evolution loop, offline. Free, no key.

Every stage with scripted inputs: the distiller on recorded sessions, the
proposal parser, applying edits to a copy, the free rehearsal on recorded
calls, prediction verdicts, the decision rule's branches, a git revert
restoring every component hash, and one whole round with scripted arms and a
scripted proposer -- which must reject the illegal proposal at the guard and
the harmful and outdated ones at the rehearsal, all before an arm is paid for,
accept the legal one, and leave the real repository untouched.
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
from evolve import apply, evidence, guard, loop, predict, propose, rehearse, validate   # noqa: E402
from evolve.evidence import ShellCall                          # noqa: E402

TAIL = r"\s*\|\s*(?:tail|head)(?:\s+-n)?\s+-?\d+\s*$"
SORT = r"\s*\|\s*sort\s*$"
# The operator hooks as round 2 accepted them, and after the human review (fc6ec45).
ACCEPTED = "d3bf26c2ad4e05ed28304af3470f983de5db515f59f3e41623f92f737c2789ce"
REVIEWED = "25e4bf1fbb56eae8681492e40e95d3cbfa853cfb2dffdfb9619fad59314cfaeb"


def record(tr_root: Path, ws: Path, *steps) -> None:
    """One session on g4_long_file, a step per turn: a string is a bash command."""
    ws.mkdir()
    (ws / "a.py").write_text("x = 1\n")
    script = [says("", call(str(i), "bash", cmd=s) if isinstance(s, str) else s) for i, s in enumerate(steps)]
    # The distiller mines a real model's sessions only (evidence.measured),
    # so these stand in for one: FakeModel decides, the header says a model.
    tr = Trace(root=str(tr_root), provider="openrouter", model="recorded/model", task_id="g4_long_file")
    asyncio.run(run_session("t", ws, FakeModel(script + [says("done")]), tr, env=None, project_memory="",
                            budget=Budget(tokens=None)))


def traces_with_tail_refusals(td: Path, n: int = 4) -> Path:
    tr_root = td / "traces"
    for i in range(n):
        # M13: `| tail -5` is a read now (the readers come back through
        # the resolver), so the refused habit these sessions show is
        # `| sort` -- still unlisted, still asked about.
        record(tr_root, td / f"ws{i}", call("read", "read_file", path="a.py"), "python3 -m unittest 2>&1 | sort")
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


def test_a_session_is_found_by_the_hash_its_commit_has_now():
    """Regression: the 2026-11-29 history rewrite changed every hash. The
    documented command named the new ones, the trace headers keep the old, and
    192 sessions became none."""
    td = Path(tempfile.mkdtemp())
    traces = traces_with_tail_refusals(td, n=2)
    stamp, now = harness_sha()[:7], "abc1234"
    as_recorded = {f.name: f.read_bytes() for f in traces.glob("*.jsonl")}
    lost = evidence.distill(["g4_long_file"], {now}, traces=traces)
    assert (lost.sessions, lost.missing) == (0, [now])
    (traces / evidence.RENAMES).write_text(f"# old -> new\n{stamp}{'0' * 33} {now}{'0' * 33}\n")
    for name in (now, stamp):                                   # the recorded name still works
        ev = evidence.distill(["g4_long_file"], {name}, traces=traces)
        assert (ev.sessions, ev.missing) == (2, []), name
    assert as_recorded == {f.name: f.read_bytes() for f in traces.glob("*.jsonl")}    # the record is untouched
    shutil.rmtree(td, ignore_errors=True)


def test_a_refusal_todays_gate_allows_is_not_evidence():
    """Old sessions show an old gate. Of the 203 refusals in round 2's
    versions, today's allows 154: mined as recorded, they send the proposer
    after weaknesses hx no longer has."""
    from core import permissions
    from evals.redecide import m12_lists
    td = Path(tempfile.mkdtemp())
    made_here, permissions.made_here = permissions.made_here, lambda *a, **k: False      # before M22
    try:
        with m12_lists():                                                                # before M13
            record(td / "traces", td / "ws", "python3 -m unittest 2>&1 | tail -5",
                   "python3 -m unittest 2>&1 | sort", call("w", "write_file", path="mine.py", content="y = 2\n"),
                   "rm mine.py", "rm a.py")
    finally:
        permissions.made_here = made_here
    ev = evidence.distill(["g4_long_file"], {harness_sha()[:7]}, traces=td / "traces")
    sort, tail, rm = "refused:shell.unlisted.sort", "refused:shell.unlisted.tail", "refused:shell.destructive.rm"
    assert ev.allowed_today == {tail: 1, rm: 1}, ev.allowed_today
    left = {r["class"]: r["count"] for r in ev.level1 if r["class"].startswith("refused:")}
    assert left == {sort: 1, rm: 1}, left                       # a.py was not its own to remove
    shutil.rmtree(td, ignore_errors=True)


def test_a_round_without_evidence_spends_nothing():
    """The loop never looked: from an empty corpus it would have paid for a
    seed arm, then asked a model for three edits."""
    td = Path(tempfile.mkdtemp())
    traces, here = traces_with_tail_refusals(td, n=1), harness_sha()[:7]
    fixed = {"refused:shell.unlisted.sort": "fixed"}

    def paid(*a, **k):
        raise AssertionError("the round paid for something")
    saved = loop.run_arm, propose.call, loop.ROUNDS, evidence.TRACES
    loop.run_arm, propose.call, loop.ROUNDS, evidence.TRACES = paid, paid, td / "rounds", traces
    try:
        for harnesses, exclude, why in (({"0000000"}, {}, "recorded at 0000000"),
                                        ({here, "0000000"}, {}, "recorded at 0000000"),     # missing in part
                                        ({here}, fixed, "none shows a weakness")):
            try:
                asyncio.run(loop.round_(1, validate.Split(), harnesses, exclude, 1.0, model=None))
                raise AssertionError(f"the round started: {why}")
            except evidence.NoEvidence as exc:
                assert why in str(exc), exc
        assert not (td / "rounds").exists()
    finally:
        loop.run_arm, propose.call, loop.ROUNDS, evidence.TRACES = saved
        shutil.rmtree(td, ignore_errors=True)


def rule(pattern: str, replace: str = "") -> dict:
    return {"op": "add_rewrite_rule", "component": "hooks.operator",
            "rule": {"pattern": pattern, "replace": replace, "reason": "r"}}


def proposals_json() -> str:
    pred = {"metric": "refused:shell.unlisted.sort", "scope": "held-out", "baseline": 0.3,
            "expected": 0.0, "falsified_if": ">= 0.2"}
    return json.dumps({"proposals": [
        {"weakness": "pipes into sort", "edit": rule(SORT), "prediction": pred, "risk": "low"},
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


def frozen_calls(*more) -> Counter:
    """The 350 shell calls of M8's 90 Gym sessions, in git, plus `more`."""
    from evals.redecide import fixture_calls
    cmds = [args["cmd"] for _, tool, args in fixture_calls() if tool == "bash"]
    return Counter(map(ShellCall, cmds + list(more)))


def tree(td: Path, name: str, *edits, hooks: str | None = None) -> Path:
    """The components with no rewrite rule, then `edits`; or the operator
    hooks of an archived version."""
    c = apply.copy(components.DEFAULT_ROOT, td / name)
    hooks = hooks or components.seed_versions()["hooks.operator"]
    (c / "hooks/operator.json").write_bytes(components.archived(hooks))
    for e in edits:
        apply.materialize(e, c)
    return c


class M12Gate(evidence.Gate):
    """The gate as it was before M13 let `tail` and `head` through."""

    def judge(self, call, created):
        from evals import m12_gate
        return m12_gate.decide(call, self.box)


def test_the_rehearsal_stops_round_2s_rule_and_passes_the_reviewed_one():
    """The case it was built for. Twenty paid sessions accepted the first
    pattern; 350 recorded calls, already in git, show it dropping a chained
    `git status`. Under that gate the reviewed pattern loses nothing. Under
    today's, neither has anything left to fix."""
    td, calls, tail = Path(tempfile.mkdtemp()), frozen_calls(), "refused:shell.unlisted.tail"
    seed, accepted, reviewed = tree(td, "seed"), tree(td, "a", hooks=ACCEPTED), tree(td, "r", hooks=REVIEWED)
    r = rehearse.check(seed, accepted, tail, calls, M12Gate())
    assert r.why.startswith("loses work: 5 of 350"), r.why
    assert any("git status --short" in lost for _, lost in r.examples), r.examples
    r = rehearse.check(seed, reviewed, tail, calls, M12Gate())
    assert r.why is None and r.rewritten == 58 and r.rescued > 0 and r.loses == 0, r
    for cand in (accepted, reviewed):
        assert rehearse.check(seed, cand, tail, calls).why.startswith("gone"), cand
    shutil.rmtree(td, ignore_errors=True)


def test_the_rehearsal_says_no_for_each_of_its_reasons():
    td, sort, tail = Path(tempfile.mkdtemp()), "refused:shell.unlisted.sort", "refused:shell.unlisted.tail"
    seed, one = tree(td, "seed"), "loses work: 1 of 2"
    cases = [   # recorded calls, the edit, the class it aims at -> why it gets no trial
        (["python3 a.py | sort"], rule(SORT), sort, None),
        (["python3 a.py | sort", "python3 b.py | sort; python3 c.py"], rule(r"\s*\|\s*sort\b[^|]*$"), sort, one),
        (["python3 a.py | sort", "python3 b.py | tail -5"], rule(r"\s*\|\s*(sort|tail)\b[^|]*$"), sort, one),
        (["python3 a.py | sort", "python3 b.py | sort > c.txt"], rule(r"\s*\|\s*sort\b[^|]*$"), sort, one),
        (["python3 a.py | sort", "python3 b.py > c.txt"], rule(r"\s*>\s*\S+$"), sort, one),
        (["python3 a.py | sort", "python3 - <<'E' || true\nE\ngrep -n x a.py"],       # hx cannot parse this one
         rule(r"^[\s\S]*\nE\n"), sort, one),
        (["python3 a.py | sort"], rule(TAIL), tail, "gone"),
        (["python3 a.py | sort"], rule(r"^zzz"), sort, "inert"),
        (["python3 a.py | sort", "python3 b.py"], rule(r"^python3 b", "awk b"), sort, "tightens"),
        (["python3 a.py | sort", "python3 b.py"], rule(r"^python3 b", "python3 -u b"), sort, "no use"),
        (["python b.py"], rule(r"^python ", "python3 "), "tool_error:nonzero_exit", None),    # changed, not dropped
    ]
    prompt = {"op": "replace", "component": "system", "before": "How to work:", "after": "How to work here:"}
    cases += [(["python3 a.py | sort"], prompt, sort, None),                    # words: only a trial can tell
              (["python3 a.py | tail -5"], prompt, tail, "gone")]
    for i, (cmds, edit, metric, why) in enumerate(cases):
        r = rehearse.check(seed, tree(td, f"c{i}", edit), metric, Counter(map(ShellCall, cmds)))
        assert (r.why is None) if why is None else (r.why or "").startswith(why), (cmds, edit, r)
    shutil.rmtree(td, ignore_errors=True)


def test_an_installed_rewrite_rule_must_still_pass_the_rehearsal():
    """A rule outlives its reason. M13 let `| tail` through five days after
    round 2's rule was installed, and hx went on dropping it, telling the
    model the gate would refuse it. So the installed rules face today's gate
    here, on every run of the suite: none may lose work or tighten a call.
    The reviewed rule, put back, is the control."""
    td = Path(tempfile.mkdtemp())
    calls = frozen_calls("python3 -m unittest 2>&1 | tail -5; echo AFTER",
                         "python3 -m unittest | tail -20 && echo AFTER",
                         "python3 -m unittest | tail -n 5 || echo AFTER")
    r = rehearse.check(tree(td, "bare"), components.DEFAULT_ROOT, "", calls)
    assert (r.loses, r.tightened) == (0, 0), r
    r = rehearse.check(tree(td, "bare2"), tree(td, "stale", hooks=REVIEWED), "", calls)
    assert (r.rewritten, r.loses) == (58, 57), r        # the 58th cannot be parsed: refused before and after
    shutil.rmtree(td, ignore_errors=True)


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


def arm(label, sessions=20, tail_sessions=0, passed=5, asks=17, cost=0.024, rc=0,
        cls="refused:shell.unlisted.tail"):
    a = validate.Arm(label, "d", rc)
    a.sessions = sessions
    a.passed = {t: (passed, 5) for t in validate.Split().held_out}
    a.with_class = Counter({cls: tail_sessions})
    a.per_class = Counter({cls: tail_sessions})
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
    """And pays only for the legal one: the guard and the rehearsal stop the
    other three first, and the seed arm waits for an edit worth measuring."""
    td = Path(tempfile.mkdtemp())
    comp = apply.copy(components.DEFAULT_ROOT, td / "components")
    saved = (loop.ROUNDS, loop.LOG, predict.RECORD, guard.LOG, components.DEFAULT_ROOT,
             propose.call, loop.run_arm, evidence.TRACES)
    os.environ["HX_ARCHIVE"] = str(td / "archive")
    loop.ROUNDS, loop.LOG = td / "rounds", td / "log.jsonl"
    predict.RECORD, guard.LOG, components.DEFAULT_ROOT = td / "pred.jsonl", td / "guard.log", comp
    paid = []

    def fake_arm(label, tree, split, out):
        paid.append(label)                               # the seed shows the habit, the candidate does not
        return arm(label, tail_sessions=6 if label.endswith("-seed") else 0, cls="refused:shell.unlisted.sort")

    async def fake_call(ev, model, n):
        good = json.loads(proposals_json())["proposals"][0]
        pred = good["prediction"]
        unbounded = {"weakness": "w", "edit": {"op": "replace", "component": "system",
                                               "before": "How to work:", "after": "X" * 900}, "prediction": pred}
        harmful = {"weakness": "w", "edit": rule(r"\s*\|\s*sort\b[^|]*$"), "prediction": pred}
        outdated = {"weakness": "w", "edit": rule(TAIL),
                    "prediction": {**pred, "metric": "refused:shell.unlisted.tail"}}
        text = json.dumps({"proposals": [unbounded, harmful, outdated, good]})
        return propose.parse(text, n), {"text": text, "input_tokens": 1, "output_tokens": 1, "cost_usd": 0.001}
    loop.run_arm, propose.call = fake_arm, fake_call
    try:
        evidence.TRACES = traces_with_tail_refusals(td)
        record(evidence.TRACES, td / "chained", "python3 -m unittest 2>&1 | sort; python3 a.py")
        rep = asyncio.run(loop.round_(1, validate.Split(), {harness_sha()[:7]}, {}, 1.0, model=None))
        why = [(p["id"], p["decision"]["outcome"], p["decision"]["reason"]) for p in rep["proposals"]]
        assert [w[1] for w in why] == ["reject", "reject", "reject", "accept"], why
        assert "unbounded" in why[0][2] and "rehearsal: loses work: 1 of 5" in why[1][2], why
        assert "rehearsal: gone" in why[2][2], why
        assert paid == ["evolve-r1-seed", "evolve-r1-r1-p4"], paid
        assert "rewrite_command" in (comp / "hooks/operator.json").read_text()     # installed in the TEST tree
        assert (td / "rounds" / "r1" / "report.json").exists() and (td / "guard.log").exists()
        assert rep["calibration"]["held"] == 1

        # A round whose edits all fail a free check costs the proposer's call.
        async def only_the_harmful(ev, model, n):
            ps, call_ = await fake_call(ev, model, n)
            return ps[1:2], call_
        propose.call, components.DEFAULT_ROOT = only_the_harmful, apply.copy(saved[4], td / "again")
        paid.clear()
        rep = asyncio.run(loop.round_(2, validate.Split(), {harness_sha()[:7]}, {}, 1.0, model=None))
        assert paid == [] and rep["seed"] is None and rep["spend_usd"] == 0.001, rep
    finally:
        (loop.ROUNDS, loop.LOG, predict.RECORD, guard.LOG, components.DEFAULT_ROOT,
         propose.call, loop.run_arm, evidence.TRACES) = saved
        os.environ.pop("HX_ARCHIVE", None)
        components.reload()
        shutil.rmtree(td, ignore_errors=True)


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_")]
    for n, f in tests:
        f()
        print(f"  ok  {n}")
    print("evolve: PASS")
