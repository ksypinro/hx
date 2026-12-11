"""M18 -- plan mode and exit_plan (spec PLN-1, CMD-2; walkthrough sections 07-10).

    the gate      every tool is judged, extension tools included: a skill
                  script is a program (exec), denied in plan mode and run
                  elsewhere; skill text, search and the planning tools are reads
    PLN-1         every call of every committed fixture, re-judged in plan
                  mode: nothing but reads is allowed
    the stack     the gate sits ABOVE the extensions: a skill script in plan
                  mode never reaches the skill runner
    exit_plan     approved into acceptEdits or default, rejected with feedback,
                  unattended headless -- all through stream-json, each recorded
                  as plan_decided then mode_changed, every trace replays
    the note      exactly when plan mode is entered or left; never for
                  default <-> acceptEdits; the prefix the same in every mode
    /plan         plan mode, then the task with the note before it
    the Gym       no planning tools in any arm but the plan arm (K8); the plan
                  arm approves automatically, recorded as answered: auto

The scripted provider and the CLI's test bed. Free.
"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.policy import ALLOW, DENY, Reply                       # noqa: E402
from core.trace import read                                      # noqa: E402
from evals.bed import Bed                                        # noqa: E402
from evals.schemas.validate import load, validate                # noqa: E402

STREAM = load("hx.stream.1.json")
FIXTURES = sorted((ROOT / "evals" / "fixtures").glob("*.jsonl"))


def c(tool, /, **args):
    return {"name": tool, "args": args}


def _call(tool, /, **args):
    from core.protocol import ToolCall
    return ToolCall(id="c1", name=tool, args=args, raw_args=json.dumps(args))


def _box():
    from core.sandbox import Sandbox
    return Sandbox(Path(tempfile.mkdtemp(prefix="hx-plan-")), backend="host")


# ---------- the gate (section 07) -------------------------------------------------

def test_the_decision_table_includes_extension_tools():
    from core.permissions import Permissions
    box = _box()
    script = _call("skill", name="tests", file="scripts/run.sh")
    text = _call("skill", name="tests")
    page = _call("skill", name="tests", file="reference.md")
    for mode, want in (("plan", DENY), ("acceptEdits", ALLOW), ("default", ALLOW),
                       ("dontAsk", ALLOW), ("bypass", ALLOW)):
        d = Permissions.builtin(mode).decide(script, box)
        assert d.outcome == want, (mode, d)
        assert d.category == "exec", d
    for call in (text, page, _call("search", question="where is total?"),
                 _call("exit_plan", plan="1. x"), _call("todo", items=[]),
                 _call("ask_user", question="q?", options=["a", "b"])):
        for mode in ("plan", "default", "acceptEdits", "dontAsk"):
            d = Permissions.builtin(mode).decide(call, box)
            assert d.outcome == ALLOW and d.category == "read", (mode, call.name, d)
    d = Permissions.builtin("plan").decide(_call("exit_plan", plan="1. x"), box)
    assert d.rule == "planning.exit_plan", d
    # A tool the gate has no category for: asked about, and denied in plan mode.
    assert Permissions.builtin("plan").decide(_call("mystery"), box).outcome == DENY
    assert Permissions.builtin("default").decide(_call("mystery"), box).outcome == "ask"


def test_plan_why_names_exit_plan():
    from core.permissions import PLAN_WHY, Permissions
    d = Permissions.builtin("plan").decide(_call("edit_file", path="a.py", old_text="a",
                                                 new_text="b"), _box())
    assert d.outcome == DENY and d.reason == PLAN_WHY and "exit_plan" in PLAN_WHY
    assert "until then" not in PLAN_WHY


def recorded_calls(path):
    from core.protocol import ToolCall
    for e in read(path).of("tool_call_start"):
        args = e.get("args")
        yield ToolCall(id=e["id"], name=e["tool"], args=args,
                       raw_args=json.dumps(args) if args is not None else "")


def test_plan_mode_allows_nothing_but_reads_on_every_recorded_call():
    """PLN-1: 'zero write executions in plan mode'. Every call of every
    committed fixture, re-judged by today's gate in plan mode: nothing that is
    not a read may be allowed -- the skill tool included."""
    from core.permissions import Permissions, units_of
    gate, box = Permissions.builtin("plan"), _box()
    n = allowed = 0
    for fixture in FIXTURES:
        for call in recorded_calls(fixture):
            n += 1
            d = gate.decide(call, box)
            if d.outcome != DENY:
                allowed += 1
                assert d.outcome == ALLOW, (fixture.name, call, d)
                assert all(u.category == "read" for u in units_of(call, box)), \
                    (fixture.name, call.name, call.args)
    assert n > 100 and 0 < allowed < n, (n, allowed)


class _Ran:
    """A stand-in extension runner: it answers `skill` and counts what reached it."""

    def __init__(self, inner):
        self.inner, self.ran = inner, []
        _Ran.last = self

    async def __call__(self, call, cwd):
        from core.tools import ToolResult
        if call.name != "skill":
            return await self.inner(call, cwd)
        self.ran.append(call.args)
        return ToolResult(output="ran")


def test_the_gate_sits_above_the_extensions():
    from core.extension import Extension
    from core.model import build
    from core.permissions import Permissions
    from core.session import Session
    from core.trace import Trace
    from ext.skills import SKILL_TOOL

    async def go(mode):
        td = Path(tempfile.mkdtemp(prefix="hx-plan-"))
        (td / "ws").mkdir()
        sp = td / "s.json"
        sp.write_text(json.dumps({"turns": [
            {"calls": [c("skill", name="tests", file="scripts/run.sh"), c("skill", name="tests")]},
            {"text": "done"}]}))
        m = build("script", str(sp))
        ext = Extension("skills", (SKILL_TOOL,), "", wrap=_Ran, config={"skills": []})
        tr = Trace(root=str(td / "traces"), model=m.name)
        s = await Session.open(td / "ws", m, tr, env=None, extensions=(ext,),
                               permissions=Permissions.builtin(mode))
        await s.send("go")
        await s.close()
        return _Ran.last.ran, read(tr.path)

    ran, rec = asyncio.run(go("plan"))
    assert ran == [{"name": "tests"}], ran                       # the script never ran
    pol = [(e["tool"], e["outcome"], e["category"]) for e in rec.of("policy_decision")]
    assert pol == [("skill", "deny", "exec"), ("skill", "allow", "read")], pol
    ran, rec = asyncio.run(go("acceptEdits"))
    assert len(ran) == 2, ran                                    # everywhere else: as before


# ---------- exit_plan through stream-json (sections 09, 15) ------------------------

PLAN_SCRIPT = [
    {"calls": [c("read_file", path="calc.py"),
               c("edit_file", path="calc.py", old_text="x = 1", new_text="x = 2")]},
    {"calls": [c("exit_plan", plan="1. In calc.py, set x to 2.")]},
    {"calls": [c("exit_plan", plan="1. In calc.py, set x to 2.\n2. Check it.")]},
    {"calls": [c("edit_file", path="calc.py", old_text="x = 1", new_text="x = 2")]},
    {"text": "done"},
]


def _plan_run(choices, *, mode_after=None):
    bed = Bed(files={"calc.py": "x = 1\n"}, script=PLAN_SCRIPT)
    p = bed.start("-p", "--output-format", "stream-json", "--input-format", "stream-json",
                  "--permission-prompt", "stdio", "--permission-mode", "plan")
    p.send({"type": "user", "text": "set x to 2"})
    seen = []
    for choice, text in choices:
        q = p.wait_for(lambda o: o.get("type") in ("question_request", "permission_request"))
        seen.append(q)
        if q["type"] == "permission_request":
            p.send({"type": "permission_response", "id": q["id"], "allow": True})
            q = p.wait_for(lambda o: o.get("type") == "question_request")
            seen.append(q)
        before = (bed.ws / "calc.py").read_text()
        assert before == "x = 1\n", before                       # nothing before approval
        p.send({"type": "question_response", "id": q["id"], "choice": choice, "text": text})
    if mode_after == "default":
        q = p.wait_for(lambda o: o.get("type") == "permission_request")
        seen.append(q)
        p.send({"type": "permission_response", "id": q["id"], "allow": True})
    p.wait_for(lambda o: o.get("type") == "exchange_end")
    p.close_stdin()
    run = p.finish()
    assert run.code == 0, run.stderr
    return bed, run, seen


def test_rejected_then_approved_into_accept_edits():
    from core.replay import replay
    bed, run, seen = _plan_run([(3, "also check it"), (1, None)])
    for q in seen:
        validate(q, STREAM["$defs"]["question_request"])
        assert q["kind"] == "plan" and q["options"][0] == "Yes, and accept edits", q
    assert seen[0]["plan"] == "1. In calc.py, set x to 2.", seen[0]
    rec = read(run.trace)
    order = [(e["type"], e.get("outcome") or e.get("new")) for e in rec.events
             if e["type"] in ("plan_decided", "mode_changed")]
    assert order == [("plan_decided", "rejected"), ("plan_decided", "approved"),
                     ("mode_changed", "acceptEdits")], order
    rej, app = rec.of("plan_decided")
    assert rej["feedback_chars"] == len("also check it") and rej["answered"] == "person"
    assert app["mode"] == "acceptEdits" and app["answered"] == "person"
    assert rec.of("mode_changed")[0]["why"] == "plan_approved"
    ends = rec.of("tool_call_end")
    assert [e.get("error_kind") for e in ends] == [None, "denied", "plan_rejected", None, None]
    assert "also check it" in ends[2]["output"]
    assert "acceptEdits" in ends[3]["output"]
    assert (bed.ws / "calc.py").read_text() == "x = 2\n"
    # The first write that ran came after the approval (PLN-1's "no write before").
    seqs = {e["type"]: e["seq"] for e in rec.events if e["type"] == "plan_decided"
            and e.get("outcome") == "approved"}
    writes = [e for e in rec.of("policy_decision")
              if e["tool"] == "edit_file" and e["outcome"] == "allow"]
    assert writes and all(w["seq"] > seqs["plan_decided"] for w in writes)
    res = asyncio.run(replay(run.trace))
    assert res.ok, res.report()


def test_approved_into_default_asks_before_the_edit():
    bed, run, seen = _plan_run([(3, ""), (2, None)], mode_after="default")
    rec = read(run.trace)
    assert [e["outcome"] for e in rec.of("plan_decided")] == ["rejected", "approved"]
    assert rec.of("plan_decided")[1]["mode"] == "default"
    assert "(none given)" in rec.of("tool_call_end")[2]["output"]
    assert seen[-1]["type"] == "permission_request" and seen[-1]["tool"] == "edit_file"
    assert (bed.ws / "calc.py").read_text() == "x = 2\n"


def test_headless_plan_mode_returns_the_plan_and_changes_nothing():
    plan = "1. In calc.py, set x to 2.\n2. Run the tests."
    bed = Bed(files={"calc.py": "x = 1\n"}, script=[
        {"calls": [c("read_file", path="calc.py")]},
        {"calls": [c("exit_plan", plan=plan),
                   c("write_file", path="calc.py", content="x = 3\n")]},
        {"text": plan}])
    r = bed.run("-p", "how would you set x to 2?", "--output-format", "json",
                "--permission-mode", "plan")
    assert r.code == 0, r.stderr
    assert r.result["result"] == plan, r.result
    assert (bed.ws / "calc.py").read_text() == "x = 1\n"
    rec = read(r.trace)
    (d,) = rec.of("plan_decided")
    assert (d["outcome"], d["answered"]) == ("unattended", "none"), d
    assert not rec.of("mode_changed")                            # P3: still in plan mode
    end = rec.of("tool_call_end")[1]
    assert end["error_kind"] == "unattended" and "final reply" in end["output"], end
    tools = [t for t in rec.of("session_start")[0]["tools"] if t not in ("agent", "stop_task", "web_fetch")]
    assert tools[-2:] == ["exit_plan", "todo"]   # no ask_user (M20's two come after)


def test_exit_plan_outside_plan_mode_and_with_no_plan():
    bed = Bed(script=[{"calls": [c("exit_plan", plan="1. x"), c("exit_plan", plan="  ")]},
                      {"text": "ok"}])
    r = bed.run("-p", "go", "--output-format", "json")
    kinds = [e["error_kind"] for e in read(r.trace).of("tool_call_end")]
    assert kinds == ["not_in_plan", "not_in_plan"], kinds
    r = bed.run("-p", "go", "--output-format", "json", "--permission-mode", "plan")
    kinds = [e["error_kind"] for e in read(r.trace).of("tool_call_end")]
    assert kinds == ["unattended", "bad_args"], kinds


# ---------- the mode note (section 08) -----------------------------------------------

def _session(td, turns, *, mode="default", ask=None, extensions=None):
    from core.model import build
    from core.permissions import Permissions
    from core.session import Session
    from core.trace import Trace
    from ext import planning
    ws = td / "ws"
    ws.mkdir(exist_ok=True)
    sp = td / "s.json"
    sp.write_text(json.dumps({"turns": turns}))
    m = build("script", str(sp))
    tr = Trace(root=str(td / "traces"), model=m.name)
    exts = extensions if extensions is not None else (planning.extension(live=True),)

    async def opener():
        return await Session.open(ws, m, tr, env=None, extensions=exts, ask=ask,
                                  permissions=Permissions.builtin(mode))
    return opener, tr


def test_the_note_arrives_exactly_on_crossing_the_plan_boundary():
    from core.protocol import UserStep
    from core.replay import replay
    from core.session import PLAN_OFF, PLAN_ON
    td = Path(tempfile.mkdtemp(prefix="hx-plan-"))
    opener, tr = _session(td, [{"text": "ok"}])

    async def go():
        s = await opener()
        p = s.permissions
        await s.send("one")                                     # default: nothing to say
        p.set_mode("plan", s.trace)
        await s.send("two")                                     # entered: the note
        await s.send("three")                                   # still plan: said once
        p.set_mode("acceptEdits", s.trace)
        await s.send("four")                                    # left: the note
        p.set_mode("default", s.trace)
        await s.send("five")                                    # no plan boundary crossed
        p.set_mode("plan", s.trace)
        p.set_mode("acceptEdits", s.trace)
        await s.send("six")                                     # in and out between: nothing
        users = [x.text for x in s.history if isinstance(x, UserStep)]
        await s.close()
        return users
    users = asyncio.run(go())
    assert users == ["one", f"{PLAN_ON}\n\ntwo", "three",
                     f"{PLAN_OFF.format(mode='acceptEdits')}\n\nfour", "five", "six"], users
    notes = [e.get("notes") for e in read(tr.path).of("exchange_start")]
    assert notes == [None, [{"kind": "mode", "mode": "plan"}], None,
                     [{"kind": "mode", "mode": "acceptEdits"}], None, None], notes
    res = asyncio.run(replay(tr.path))
    assert res.ok, res.report()


def test_a_session_opened_in_plan_mode_is_told_on_its_first_message():
    from core.protocol import UserStep
    from core.session import PLAN_ON
    td = Path(tempfile.mkdtemp(prefix="hx-plan-"))
    opener, tr = _session(td, [{"text": "ok"}], mode="plan")

    async def go():
        s = await opener()
        await s.send("plan it")
        first = s.history[0]
        await s.close()
        return first
    first = asyncio.run(go())
    assert isinstance(first, UserStep) and first.text == f"{PLAN_ON}\n\nplan it", first


def test_the_prefix_is_the_same_in_every_mode():
    shas = set()
    for mode in ("default", "acceptEdits", "plan", "bypass"):
        td = Path(tempfile.mkdtemp(prefix="hx-plan-"))
        opener, tr = _session(td, [{"text": "ok"}], mode=mode)

        async def go():
            s = await opener()
            await s.send("x")
            await s.close()
        asyncio.run(go())
        shas |= {e["prefix_sha"] for e in read(tr.path).of("context_assembled")}
    assert len(shas) == 1, shas


def test_a_rewind_past_the_note_announces_plan_mode_again():
    from core.protocol import UserStep
    from core.session import PLAN_ON
    from core.replay import replay
    td = Path(tempfile.mkdtemp(prefix="hx-plan-"))
    opener, tr = _session(td, [{"text": "ok"}], mode="plan")

    async def go():
        s = await opener()
        await s.send("one")
        await s.send("two")
        await s.rewind(1, "conversation")
        await s.send("one again")
        users = [x.text for x in s.history if isinstance(x, UserStep)]
        await s.close()
        return users
    users = asyncio.run(go())
    assert users == [f"{PLAN_ON}\n\none again"], users
    assert asyncio.run(replay(tr.path)).ok


def test_slash_plan_with_a_task_sends_it_after_the_note():
    from core.session import PLAN_ON
    bed = Bed(script=[{"text": "here is how I would do it"}])
    stdin = json.dumps({"type": "user", "text": "/plan add negatives"}) + "\n"
    r = bed.run("-p", "--input-format", "stream-json", "--output-format", "stream-json",
                stdin=stdin)
    assert r.code == 0, r.stderr
    cr = [o for o in r.lines if o.get("type") == "command_result"]
    assert cr and cr[0]["name"] == "/plan" and cr[0]["data"]["mode"] == "plan", cr
    rec = read(r.trace)
    assert rec.of("session_start")[0]["task"] == "add negatives"
    assert rec.of("exchange_start")[0]["notes"] == [{"kind": "mode", "mode": "plan"}]
    assert rec.of("permissions_loaded")[0]["mode"] == "plan"   # set before the first message
    from core.replay import replay
    res = asyncio.run(replay(r.trace))
    assert res.ok, res.report()
    assert PLAN_ON.startswith("[hx: plan mode is on.")


# ---------- the Gym (sections 06, 10) ---------------------------------------------------

def test_no_gym_arm_but_the_plan_arm_gets_planning_tools():
    from evals.run import Arm
    td = Path(tempfile.mkdtemp(prefix="hx-plan-"))
    task = ROOT / "gym" / "g1_single"
    names = lambda arm: [e.name for e in arm.extensions_for(task, td, None, None, [])]  # noqa: E731
    assert "planning" not in names(Arm())
    assert Arm().plan_kwargs() == {}
    on = Arm(plan=True)
    assert names(on)[-1] == "planning"
    assert on.extensions_for(task, td, None, None, [])[-1].config == {"tools": ["exit_plan"]}
    assert on.plan_kwargs()["permissions"].mode == "plan"


def test_the_plan_arm_approves_automatically_and_is_recorded_so():
    from core.loop import run_session
    from core.model import build
    from core.trace import Trace
    from evals.metrics import plan_metrics
    from evals.run import Arm
    td = Path(tempfile.mkdtemp(prefix="hx-plan-"))
    (td / "ws").mkdir()
    (td / "ws" / "calc.py").write_text("x = 1\n")
    sp = td / "s.json"
    sp.write_text(json.dumps({"turns": [
        {"calls": [c("read_file", path="calc.py")]},
        {"calls": [c("exit_plan", plan="1. In calc.py, set x to 2.")]},
        {"calls": [c("edit_file", path="calc.py", old_text="x = 1", new_text="x = 2")]},
        {"text": "done"}]}))
    m = build("script", str(sp))
    tr = Trace(root=str(td / "traces"), model=m.name)
    arm = Arm(plan=True)
    exts = arm.extensions_for(ROOT / "gym" / "g1_single", td / "ws", tr, m, [])
    exts = tuple(e for e in exts if e.name == "planning")
    asyncio.run(run_session("set x", td / "ws", m, tr, env=None, extensions=exts,
                            **arm.plan_kwargs()))
    rec = read(tr.path)
    (d,) = rec.of("plan_decided")
    assert (d["outcome"], d["mode"], d["answered"]) == ("approved", "acceptEdits", "auto"), d
    assert (td / "ws" / "calc.py").read_text() == "x = 2\n"
    assert rec.of("session_start")[0]["tools"][-1] == "exit_plan"
    assert "todo" not in rec.of("tool_call_end")[1]["output"]     # no todo in this arm
    pm = plan_metrics(rec)
    assert pm == {"plans": 1, "plan_turn": 2, "failed_edits": 0, "plan_adherence": 1.0}, pm


if __name__ == "__main__":
    t_all = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        print(f"  ok  {name}")
    print(f"plan: PASS  ({time.monotonic() - t_all:.1f}s)")
