"""M7: the search subagent, tested for free. No key, no network.

One fake model serves both sides, routed by system prompt: the parent's
script and the child's script. Everything else is real -- the fork, the
child's own trace, tool layer, policy gate and sandbox, the scope check, the
report check, the SubagentStop hook, cancellation and replay.
"""
import asyncio
import json
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.compact import Budget                             # noqa: E402
from core.context import Env                                # noqa: E402
from core.loop import run_session                           # noqa: E402
from core.protocol import ToolCall, Turn, Usage, turn_index  # noqa: E402
from core.replay import replay                              # noqa: E402
from core.tools import SPECS                                # noqa: E402
from core.tools.lint import lint                            # noqa: E402
from core.trace import Trace, read                          # noqa: E402
from evals.fake_model import call, says                     # noqa: E402
from ext import subagent                                    # noqa: E402
from ext.subagent import (SEARCH, SEARCH_AGENT, SubagentSpec, Subagents,  # noqa: E402
                          check_report, parse_report)

ENV = Env(date="2026-11-27", platform="darwin", sandbox="host")
FILES = {"store/pricing.py": "def line_total(c):\n    return apply_coupon(apply_tax(c))\n",
         "ORDER.md": "Coupon first, then tax.\n"}
REPORT = json.dumps({"answer": "line_total in store/pricing.py applies tax first.",
                     "findings": [{"path": "store/pricing.py", "lines": "1-2",
                                   "note": "the order is reversed"}],
                     "confidence": "high"})


def q(id: str, question: str) -> ToolCall:
    return call(id, "search", question=question)


class Routed:
    """Parent and child share one model object, as they do live; the system
    prompt says which script to answer from. Stateless, like FakeModel."""
    name = "fake/routed"

    def __init__(self, parent, child):
        self.parent, self.child = parent, child
        self.child_results = []

    async def complete(self, system, history, tools, *, cache=None) -> Turn:
        script = self.child if "read-only search agent" in system else self.parent
        if script is self.child:
            self.child_results += [s for s in history if type(s).__name__ == "ToolStep"]
        i = turn_index(history)
        return script[min(i, len(script) - 1)]


def ws_with(files=FILES) -> Path:
    ws = Path(tempfile.mkdtemp()) / "ws"
    for rel, text in files.items():
        (ws / rel).parent.mkdir(parents=True, exist_ok=True)
        (ws / rel).write_text(text)
    return ws


def session(model, ws, trace, spec=SEARCH_AGENT, task="fix the invoice", **kw):
    ext = subagent.extension(spec, workspace=ws, trace=trace, model=model)
    return asyncio.run(run_session(task, ws, model, trace, env=ENV, project_memory="",
                                   budget=Budget(tokens=None), extensions=(ext,), **kw))


def traces(td):
    out = {}
    for p in Path(td).glob("*.jsonl"):
        s = read(p)
        out[s.header.get("task_id") or "parent"] = out.get(s.header.get("task_id") or "parent", []) + [s]
    return out


# ---------- the basics -----------------------------------------------------------

def test_the_search_tool_passes_m2_lint():
    assert lint(list(SPECS) + [SEARCH]) == []


def test_the_child_gets_the_question_and_the_parent_gets_only_the_report():
    ws = ws_with()
    child = [says("", call("k1", "read_file", path="store/pricing.py")), says(REPORT)]
    parent = [says("", q("p1", "Where is the line total computed?")), says("Done.")]
    model = Routed(parent, child)
    with tempfile.TemporaryDirectory() as td:
        tr = Trace(root=td, provider="fake", model=model.name, task_id="parent")
        res = session(model, ws, tr)
        t = traces(td)
    assert res["stop_reason"] == "end_turn"
    (p,), (c,) = t["parent"], t["subagent:search"]
    # Linked both ways.
    assert c.header["parent"] == {"session": p.id, "call_id": "p1"}
    spawn, ret = p.of("subagent_spawn")[0], p.of("subagent_return")[0]
    assert spawn["child"] == ret["child"] == c.id and ret["problem"] is None
    # The child read the file; the parent's context holds only the report.
    assert "apply_coupon" in c.text(c.of("tool_call_end")[0]["output"])
    out = p.text(p.of("tool_call_end")[0]["output"])
    assert json.loads(out)["answer"].startswith("line_total") and "apply_coupon" not in out
    # The child ran as its own agent, recorded as such.
    cs = c.of("session_start")[0]
    assert cs["agent"] == "search" and cs["tools"] == ["grep", "list_dir", "read_file"]
    assert cs["memory"] is None and cs["env"] is None
    assert p.of("session_start")[0]["extensions"][0]["agent"] == "search"
    # Cost attribution agrees with the child's own trace.
    assert ret["input_tokens"] == sum(e["input_tokens"] for e in c.of("model_response"))


def test_the_child_cannot_use_tools_outside_its_scope():
    for name, args in (("edit_file", {"path": "ORDER.md", "old_text": "Coupon", "new_text": "X"}),
                       ("write_file", {"path": "new.py", "content": "boom"}),
                       ("bash", {"command": "touch pwned"}),
                       ("search", {"question": "recurse?"}),
                       ("skill", {"name": "python-tests"})):
        ws = ws_with()
        before = {p: p.read_text() for p in ws.rglob("*") if p.is_file()}
        bad = ToolCall(id="k1", name=name, args=args, raw_args=json.dumps(args))
        model = Routed([says("", q("p1", "q")), says("Done.")], [says("", bad), says(REPORT)])
        tr = Trace(root=tempfile.mkdtemp(), provider="fake", model="fake")
        session(model, ws, tr)
        after = {p: p.read_text() for p in ws.rglob("*") if p.is_file()}
        assert after == before, name
        child_result = model.child_results[0]
        assert "not available to this agent" in child_result.output, (name, child_result)


def test_read_before_edit_is_per_agent():
    """The child read pricing.py; the parent did not. Its edit must fail."""
    ws = ws_with()
    child = [says("", call("k1", "read_file", path="store/pricing.py")), says(REPORT)]
    parent = [says("", q("p1", "where?")),
              says("", call("p2", "edit_file", path="store/pricing.py",
                            old_text="apply_coupon(apply_tax(c))",
                            new_text="apply_tax(apply_coupon(c))")),
              says("Done.")]
    tr = Trace(root=tempfile.mkdtemp(), provider="fake", model="fake")
    session(Routed(parent, child), ws, tr)
    end = [e for e in read(tr.path).of("tool_call_end") if e["id"] == "p2"][0]
    assert not end["ok"] and "apply_coupon(apply_tax" in (ws / "store/pricing.py").read_text()


# ---------- the return channel ---------------------------------------------------

def test_reports_are_parsed_strictly_but_a_fence_is_allowed():
    assert parse_report(REPORT)[1] is None
    assert parse_report(f"```json\n{REPORT}\n```")[1] is None
    assert parse_report("The total is in pricing.py.")[1] == "not_json"
    assert parse_report('{"answer": "x"}')[1] == "bad_schema"
    assert parse_report("  ")[1] == "empty"


def test_pointers_are_verified_not_trusted():
    ws = ws_with()
    r = json.dumps({"answer": "a", "confidence": "low", "findings": [
        {"path": "store/pricing.py", "lines": "1-2", "note": "real"},
        {"path": "store/nope.py", "lines": "1", "note": "invented"},
        {"path": "store/pricing.py", "lines": "40-48", "note": "past the end"},
        {"path": "../../etc/passwd", "lines": "1", "note": "outside"}]})
    out, problem, bad = check_report(r, ws, SEARCH_AGENT)
    f = json.loads(out)["findings"]
    assert problem is None and bad == 3
    assert "unverified" not in f[0] and f[1]["unverified"] == "no such file"
    assert f[2]["unverified"] == "the file has 2 lines" and f[3]["unverified"] == "no such file"


def test_subagentstop_rejects_prose_once_then_takes_the_json():
    ws = ws_with()
    child = [says("It is in pricing.py, the order is reversed."), says(REPORT)]
    model = Routed([says("", q("p1", "where?")), says("Done.")], child)
    with tempfile.TemporaryDirectory() as td:
        tr = Trace(root=td, provider="fake", model="fake", task_id="parent")
        session(model, ws, tr)
        t = traces(td)
    c = t["subagent:search"][0]
    rej = c.of("stop_rejection")
    assert len(rej) == 1 and rej[0]["hook"] == "report_schema"
    assert t["parent"][0].of("subagent_return")[0]["problem"] is None


def test_an_empty_report_is_an_error_the_parent_can_see():
    ws = ws_with()
    model = Routed([says("", q("p1", "where?")), says("Done.")], [says("")])
    tr = Trace(root=tempfile.mkdtemp(), provider="fake", model="fake")
    session(model, ws, tr)
    end = read(tr.path).of("tool_call_end")[0]
    assert not end["ok"] and end["error_kind"] == "subagent_empty"


def test_the_last_child_turn_asks_for_the_report():
    ws = ws_with()
    spec = SubagentSpec(**{**{k: getattr(SEARCH_AGENT, k)
                              for k in SEARCH_AGENT.__dataclass_fields__}, "max_turns": 3})
    child = [says("", call("k1", "grep", pattern="total", path=".")),
             says("", call("k2", "list_dir", path=".")), says(REPORT)]
    with tempfile.TemporaryDirectory() as td:
        tr = Trace(root=td, provider="fake", model="fake", task_id="parent")
        session(Routed([says("", q("p1", "where?")), says("Done.")], child), ws, tr, spec=spec)
        c = traces(td)["subagent:search"][0]
    assert [e["turn"] for e in c.of("wrap_up")] == [3]
    assert c.of("session_end")[0]["stop_reason"] == "end_turn"


# ---------- budgets, parallelism, cancellation -----------------------------------

def test_the_spawn_cap_refuses_and_three_refusals_end_the_session():
    ws = ws_with()
    spec = SubagentSpec(**{**{k: getattr(SEARCH_AGENT, k)
                              for k in SEARCH_AGENT.__dataclass_fields__}, "max_spawns": 2})
    parent = [says("", q(f"p{i}", f"q{i}")) for i in range(20)]      # never stops asking
    tr = Trace(root=tempfile.mkdtemp(), provider="fake", model="fake")
    res = session(Routed(parent, [says(REPORT)]), ws, tr, spec=spec, max_turns=40)
    s = read(tr.path)
    assert len(s.of("subagent_spawn")) == 2
    assert res["stop_reason"] == "tool_budget" and res["turns"] == 5
    assert [e["error_kind"] for e in s.of("tool_call_end")][2:] == ["budget"] * 3


def test_fan_out_runs_bounded_and_returns_in_argument_order():
    ws = ws_with()
    running, peak = [0], [0]

    class Slow(Routed):
        async def complete(self, system, history, tools, *, cache=None):
            running[0] += 1
            peak[0] = max(peak[0], running[0])
            await asyncio.sleep(0.05 * (5 - len(history)))         # finish out of order
            running[0] -= 1
            q_ = re.search(r"question \d", history[0].text).group(0)
            return says(json.dumps({"answer": q_, "findings": [], "confidence": "high"}))

    tr = Trace(root=tempfile.mkdtemp(), provider="fake", model="fake")
    sub = Subagents(None, SEARCH_AGENT, workspace=ws, trace=tr, model=Slow([], []))
    outs = asyncio.run(sub.fan_out([f"question {i}" for i in range(6)]))
    assert [json.loads(o.output)["answer"] for o in outs] == [f"question {i}" for i in range(6)]
    assert peak[0] <= SEARCH_AGENT.max_parallel


def test_cancelling_the_parent_ends_the_child():
    ws = ws_with()

    class Stuck(Routed):
        async def complete(self, system, history, tools, *, cache=None):
            if "read-only search agent" in system:
                await asyncio.sleep(30)
            return await super().complete(system, history, tools, cache=cache)

    model = Stuck([says("", q("p1", "where?")), says("Done.")], [])
    with tempfile.TemporaryDirectory() as td:
        tr = Trace(root=td, provider="fake", model="fake", task_id="parent")
        ext = subagent.extension(SEARCH_AGENT, workspace=ws, trace=tr, model=model)

        async def go():
            t = asyncio.create_task(run_session("t", ws, model, tr, env=ENV, project_memory="",
                                                budget=Budget(tokens=None), extensions=(ext,)))
            await asyncio.sleep(0.3)
            t.cancel()
            try:
                await asyncio.wait_for(t, 2)
            except asyncio.CancelledError:
                return "cancelled"
        assert asyncio.run(go()) == "cancelled"
        t_ = traces(td)
    assert t_["subagent:search"][0].of("session_end")[0]["stop_reason"] == "cancelled"
    assert t_["parent"][0].of("session_end")[0]["stop_reason"] == "cancelled"


# ---------- replay ----------------------------------------------------------------

def test_replay_crosses_the_fork_and_notices_an_edited_child_prompt():
    ws = ws_with()
    child = [says("", call("k1", "read_file", path="store/pricing.py")), says(REPORT)]
    model = Routed([says("", q("p1", "where?")), says("Done.")], child)
    with tempfile.TemporaryDirectory() as td:
        tr = Trace(root=td, provider="fake", model="fake", task_id="parent")
        session(model, ws, tr)
        r = asyncio.run(replay(tr.path))
        assert r.ok and len(r.children) == 1, r.report()
        saved = subagent.AGENTS["search"]
        subagent.AGENTS["search"] = SubagentSpec(
            **{**{k: getattr(saved, k) for k in saved.__dataclass_fields__},
               "system": saved.system + " Be brief."})
        try:
            r2 = asyncio.run(replay(tr.path))
        finally:
            subagent.AGENTS["search"] = saved
        assert not r2.ok and r2.children[0].divergences[0].kind == "prefix", r2.report()
        # And the child's trace missing is reported, not ignored.
        Path(td, f"{r.children[0].session}.jsonl").unlink()
        r3 = asyncio.run(replay(tr.path))
        assert [d.kind for d in r3.divergences] == ["child"]


if __name__ == "__main__":
    for fn in [v for k, v in sorted(globals().items()) if k.startswith("test_")]:
        fn()
        print(f"  ok  {fn.__name__}")
    print("subagent: PASS")
