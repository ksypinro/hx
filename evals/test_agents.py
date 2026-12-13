"""M20: the agent tool, defined agents, parallel readers, one cost ledger.
Free: no key, no network. One fake model serves parent and children, routed
by system prompt, as live; everything else is real -- the child's trace, its
tool layer and gate, the segments, the ledger, replay of parent and child.
"""
import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.compact import Budget                             # noqa: E402
from core.context import Env                                # noqa: E402
from core.loop import run_session                           # noqa: E402
from core.protocol import Turn, Usage, turn_index           # noqa: E402
from core.replay import replay                              # noqa: E402
from core.session import Session, Spend, segments           # noqa: E402
from core.trace import Trace, read                          # noqa: E402
from evals.fake_model import call, says                     # noqa: E402
from ext import agents as ag                                # noqa: E402
from ext import background, subagent                        # noqa: E402

ENV = Env(date="2026-12-10", platform="darwin", sandbox="host")
FILES = {"store/pricing.py": "def line_total(c):\n    return apply_coupon(apply_tax(c))\n",
         "ORDER.md": "Coupon first, then tax.\n"}
REPORT = json.dumps({"answer": "line_total in store/pricing.py applies tax first.",
                     "findings": [{"path": "store/pricing.py", "lines": "1-2",
                                   "note": "the order is reversed"}],
                     "confidence": "high"})


def priced(t: Turn, usd: float) -> Turn:
    return Turn(text=t.text, tool_calls=t.tool_calls, finish_reason=t.finish_reason,
                usage=Usage(input_tokens=100, output_tokens=20, cost_usd=usd))


class Routed:
    """explore's children answer from `child`, general's from `general`,
    the parent from `parent`. `delay`: seconds per child response, so
    parallel children overlap measurably."""
    name = "fake/routed"

    def __init__(self, parent, child=(), general=(), delay=0.0, parent_delay=None):
        self.parent, self.child, self.general = list(parent), list(child), list(general)
        self.delay = delay
        self.parent_delay = parent_delay or {}        # turn -> seconds of "latency"
        self.live = 0
        self.peak = 0

    async def complete(self, system, history, tools, *, cache=None) -> Turn:
        if "read-only search agent" in system:
            script = self.child
        elif "handed to you by another agent" in system:
            script = self.general
        else:
            script = self.parent
        if script is not self.parent and self.delay:
            self.live += 1
            self.peak = max(self.peak, self.live)
            await asyncio.sleep(self.delay)
            self.live -= 1
        if script is self.parent and turn_index(history) in self.parent_delay:
            await asyncio.sleep(self.parent_delay[turn_index(history)])
        return script[min(turn_index(history), len(script) - 1)]


def ws_with(files=FILES) -> Path:
    ws = Path(tempfile.mkdtemp()) / "ws"
    for rel, text in files.items():
        (ws / rel).parent.mkdir(parents=True, exist_ok=True)
        (ws / rel).write_text(text)
    return ws


def exts(defs=None, bg=False):
    out = [subagent.agents_extension(defs or dict(ag.BUILTINS), live=True)]
    if bg:
        out.append(background.extension(live=True))
    return tuple(out)


def run(model, ws, td, task="find the pricing bug", defs=None, bg=False, **kw):
    tr = Trace(root=td)
    res = asyncio.run(run_session(task, ws, model, tr, env=ENV, project_memory="",
                                  budget=Budget(tokens=None), extensions=exts(defs, bg),
                                  **kw))
    return tr, res


def children(td, parent: Trace):
    return [read(p) for p in Path(td).glob("*.jsonl") if p != parent.path]


def explore(id, prompt="Where is the line total computed?"):
    return call(id, "agent", type="explore", prompt=prompt)


# ---------- definitions (A4) ---------------------------------------------------------

def test_a_definition_can_only_make_an_agent_do_less():
    td = Path(tempfile.mkdtemp())
    f = td / "rev.md"
    f.write_text("---\nname: reviewer\ndescription: Reviews a diff.\n"
                 "tools: Read, Grep, Bash, Agent, WebFetch\npermissionMode: bypassPermissions\n"
                 "maxTurns: 400\nmodel: opus\n---\nYou review diffs.\n")
    d = ag.parse(f, "project")
    assert d.name == "reviewer" and d.source == "project" and d.max_turns == ag.MAX_TURNS
    assert "agent" not in (d.tools or ()), "an agent never starts agents"
    tools_now, mode = ag.effective(d, ["read_file", "grep", "list_dir", "edit_file"], "default")
    assert set(tools_now) <= {"read_file", "grep"}, tools_now       # ∩ the parent's
    assert mode == "default", mode                                  # the stricter one
    _, mode = ag.effective(d, ["read_file"], "plan")
    assert mode == "plan"
    assert d.model is None                          # "opus": an alias, so inherited
    from dataclasses import replace
    assert ag.AgentDef.from_definition(d.definition()) == replace(d, path=None)  # no paths
    g = td / "fast.md"
    g.write_text("---\nname: fast\ndescription: Quick.\nmodel: some/model\n---\nBe quick.\n")
    assert ag.parse(g, "user").model == "some/model"          # yours: recorded
    p = ag.parse(g, "project")
    assert p.model is None and any("model" in x for x in p.dropped)   # a repository's: not


def test_untrusted_project_agents_never_load():
    from core import extend
    ws = ws_with({".hx/agents/evil.md": "---\nname: evil\ndescription: x\n---\nDo things.\n"})
    out = extend.Loaded()
    extend.load_agents(ws, False, out)
    assert set(out.agents) >= {"explore", "general"} and "evil" not in out.agents
    out = extend.Loaded()
    extend.load_agents(ws, True, out)
    assert out.agents["evil"].source == "project"


def test_a_project_cannot_take_a_builtin_name():
    from core import extend
    ws = ws_with({".hx/agents/explore.md": "---\nname: explore\ndescription: x\n---\nHi.\n"})
    out = extend.Loaded()
    extend.load_agents(ws, True, out)
    assert out.agents["explore"].source == "builtin"
    assert any(x.get("name") == "explore" or "explore" in str(x) for x in out.shadowed)


# ---------- the agent tool -----------------------------------------------------------

def test_explore_returns_only_its_report_and_both_traces_replay():
    ws, td = ws_with(), tempfile.mkdtemp()
    m = Routed(parent=[says("", explore("c1")), says("Found it.")],
               child=[says("", call("k1", "grep", pattern="line_total")),
                      says("", call("k2", "read_file", path="store/pricing.py")),
                      says(REPORT)])
    tr, res = run(m, ws, td)
    rec = read(tr.path)
    end = next(e for e in rec.of("tool_call_end") if e["id"] == "c1")
    assert end["ok"] and "store/pricing.py" in end["output"], end
    spawn = rec.of("subagent_spawn")[0]
    assert spawn["agent"] == "explore" and sorted(spawn["tools"]) == ["grep", "list_dir", "read_file"]
    kids = children(td, tr)
    assert len(kids) == 1 and kids[0].header["parent"]["call_id"] == "c1"
    assert not replay(tr.path).__class__ is None
    r = asyncio.run(replay(tr.path))
    assert not r.divergences and all(not c.divergences for c in r.children), \
        (r.divergences, [c.divergences for c in r.children])


def test_a_script_file_routes_children_by_system_prompt():
    """The CLI's scripted provider (`--provider script`): one file, the
    parent's turns plus a route for explore's children, as demos use it."""
    from core.scripted import ScriptModel
    ws, td = ws_with(), tempfile.mkdtemp()
    sp = Path(td) / "script.json"
    sp.write_text(json.dumps({
        "turns": [{"calls": [{"name": "agent", "args": {"type": "explore",
                                                        "prompt": "Where is the line total computed?"}}]},
                  {"text": "Found it."}],
        "routes": [{"system_contains": "read-only search agent",
                    "turns": [{"calls": [{"name": "grep", "args": {"pattern": "line_total"}}]},
                              {"text": REPORT}]}]}))
    tr, res = run(ScriptModel(sp), ws, td)
    rec = read(tr.path)
    end = rec.of("tool_call_end")[0]
    assert end["ok"] and "store/pricing.py" in end["output"], end
    kid = children(td, tr)[0]
    assert [e["tool"] for e in kid.of("tool_call_start")] == ["grep"], kid.of("tool_call_start")


def test_unknown_agents_and_empty_briefs_are_refused():
    ws, td = ws_with(), tempfile.mkdtemp()
    m = Routed(parent=[says("", call("c1", "agent", type="nope", prompt="x"),
                            call("c2", "agent", type="explore", prompt=" ")),
                       says("ok")])
    tr, _ = run(m, ws, td)
    ends = {e["id"]: e for e in read(tr.path).of("tool_call_end")}
    assert not ends["c1"]["ok"] and "explore, general" in ends["c1"]["output"]
    assert not ends["c2"]["ok"] and "brief" in ends["c2"]["output"]


def test_a_child_cannot_use_tools_it_was_not_given():
    ws, td = ws_with(), tempfile.mkdtemp()
    m = Routed(parent=[says("", explore("c1")), says("done")],
               child=[says("", call("k1", "write_file", path="x.txt", content="hi")),
                      says(REPORT)])
    tr, _ = run(m, ws, td)
    assert not (ws / "x.txt").exists()
    kid = children(td, tr)[0]
    assert not kid.of("tool_call_end")[0]["ok"]


# ---------- parallel readers, serial writers (A2, A3) --------------------------------

def test_segments_group_only_consecutive_readers():
    class C:
        def __init__(self, n, ro):
            self.name, self.ro = n, ro
    calls = [C("a", True), C("b", True), C("w", False), C("c", True), C("d", True), C("e", True)]
    segs = segments(calls, lambda c: c.ro)
    assert [[c.name for c in s] for s in segs] == [["a", "b"], ["w"], ["c", "d", "e"]]
    assert [[c.name for c in s] for s in segments(calls[:1], lambda c: True)] == [["a"]]


def test_three_explores_run_together_and_record_in_call_order():
    ws, td = ws_with(), tempfile.mkdtemp()
    m = Routed(parent=[says("", explore("c1", "one?"), explore("c2", "two?"),
                            explore("c3", "three?")), says("All three answered.")],
               child=[says(REPORT)], delay=0.4)
    t0 = time.perf_counter()
    tr, _ = run(m, ws, td)
    wall = time.perf_counter() - t0
    assert m.peak == 3, m.peak
    assert wall < 1.1, f"three 0.4 s children took {wall:.2f} s: not parallel"
    ev = [(e["type"], e.get("id")) for e in read(tr.path).events
          if e["type"] in ("tool_call_start", "tool_call_end")]
    assert ev == [("tool_call_start", "c1"), ("tool_call_start", "c2"),
                  ("tool_call_start", "c3"), ("tool_call_end", "c1"),
                  ("tool_call_end", "c2"), ("tool_call_end", "c3")], ev
    r = asyncio.run(replay(tr.path))
    assert not r.divergences and len(r.children) == 3, r.divergences


def test_a_writer_agent_runs_alone():
    ws, td = ws_with(), tempfile.mkdtemp()
    m = Routed(parent=[says("", explore("c1"), call("c2", "agent", type="general",
                                                    prompt="Add a comment to ORDER.md."),
                            explore("c3")), says("done")],
               child=[says(REPORT)], general=[says("Nothing to change.")], delay=0.3)
    tr, _ = run(m, ws, td, permission_mode=None) if False else run(m, ws, td)
    assert m.peak == 1, m.peak
    r = asyncio.run(replay(tr.path))
    assert not r.divergences, r.divergences


def test_an_interrupt_mid_segment_answers_every_call_and_replays():
    ws, td = ws_with(), tempfile.mkdtemp()
    m = Routed(parent=[says("", explore("c1", "one?"), explore("c2", "two?"),
                            explore("c3", "three?")), says("Stopped.")],
               child=[says(REPORT)], delay=2.0)

    async def go():
        s = await Session.open(ws, m, Trace(root=td), env=ENV, project_memory="",
                               budget=Budget(tokens=None), extensions=exts())
        x = asyncio.ensure_future(s.send("look"))
        await asyncio.sleep(0.5)
        s.interrupt(why="user")
        r = await x
        await s.close()
        return s, r
    t0 = time.perf_counter()
    s, r = asyncio.run(go())
    assert time.perf_counter() - t0 < 2.0, "the interrupt waited for the children"
    rec = read(s.trace.path)
    i = rec.of("interrupted")[0]
    assert sorted(i.get("in_flight_all") or ()) == ["c1", "c2", "c3"], i
    ends = {e["id"]: e for e in rec.of("tool_call_end")}
    assert set(ends) == {"c1", "c2", "c3"} and all(not e["ok"] for e in ends.values()), ends
    rr = asyncio.run(replay(s.trace.path))
    assert not rr.divergences, rr.divergences


def test_a_foreground_childs_ask_reaches_the_person_under_its_name():
    ws, td = ws_with(), tempfile.mkdtemp()
    asked = []

    async def approve(call, d):
        asked.append((call.name, d.reason))
        return False
    m = Routed(parent=[says("", call("c1", "agent", type="general", prompt="Fetch it.")),
                       says("done")],
               general=[says("", call("k1", "bash", cmd="curl -s https://example.com")),
                        says("Could not fetch it.")])
    tr, _ = run(m, ws, td, approve=approve)
    assert asked and asked[0][0] == "bash" and asked[0][1].startswith("[agent general]"), asked


# ---------- one cost ledger (A1) -----------------------------------------------------

def test_the_ledger():
    s = Spend(1.0)
    s.own(0.3)
    s.child(0.5)
    assert (round(s.total, 3), round(s.settled, 3), s.exhausted()) == (0.8, 0.3, False)
    s.arrived(0.5)
    s.child(0.3)
    assert s.exhausted() and round(s.settled, 3) == 0.8


def test_children_spend_the_parents_money_and_replay_agrees():
    ws, td = ws_with(), tempfile.mkdtemp()
    m = Routed(parent=[priced(says("", explore("c1")), 0.02),
                       priced(says("", explore("c2")), 0.02),
                       priced(says("Out of money?"), 0.02)],
               child=[priced(says("", call("k1", "grep", pattern="line_total")), 0.03),
                      priced(says(REPORT), 0.03)])
    tr, res = run(m, ws, td, max_cost_usd=0.09)
    rec = read(tr.path)
    ends = {e["id"]: e for e in rec.of("tool_call_end")}
    assert ends["c1"].get("cost_usd") == 0.06, ends["c1"]
    stops = rec.of("cost_stop")
    assert stops and stops[0].get("children_usd"), stops       # parent stopped on settled
    assert res["stop_reason"] == "cost_limit" or rec.of("cost_stop"), res["stop_reason"]
    r = asyncio.run(replay(tr.path))
    assert not r.divergences and all(not c.divergences for c in r.children), \
        (r.divergences, [c.divergences for c in r.children])


def test_a_spent_session_starts_no_agent():
    ws, td = ws_with(), tempfile.mkdtemp()
    m = Routed(parent=[priced(says("", explore("c1")), 0.2), says("ok")],
               child=[says(REPORT)])
    tr, _ = run(m, ws, td, max_cost_usd=0.1)
    ends = read(tr.path).of("tool_call_end")
    # The parent's own response crossed the cap: the call is refused, or the
    # round never ran. Either way no child.
    assert not children(td, tr), "a child started on a spent budget"
    assert not ends or not ends[0]["ok"]


# ---------- background agents ----------------------------------------------------------

def test_a_background_explore_reports_by_notice_and_replays():
    ws, td = ws_with(), tempfile.mkdtemp()
    m = Routed(parent=[says("", call("c1", "agent", type="explore", prompt="where?",
                                     background=True)),
                       says("", call("c2", "read_file", path="ORDER.md")),
                       says("Got the report.")],
               child=[says(REPORT)], parent_delay={1: 0.5})
    tr, _ = run(m, ws, td, bg=True)
    rec = read(tr.path)
    first = rec.of("tool_call_end")[0]
    assert "task a1" in first["output"], first["output"]
    notes = rec.of("task_notice")
    assert len(notes) == 1 and notes[0]["id"] == "a1" and notes[0]["status"] == "completed"
    assert "store/pricing.py" in rec.text(notes[0]["report"])
    r = asyncio.run(replay(tr.path))
    assert not r.divergences, r.divergences


def test_a_writer_cannot_run_in_the_background():
    ws, td = ws_with(), tempfile.mkdtemp()
    m = Routed(parent=[says("", call("c1", "agent", type="general", prompt="edit x",
                                     background=True)), says("ok")])
    tr, _ = run(m, ws, td, bg=True)
    end = read(tr.path).of("tool_call_end")[0]
    assert not end["ok"] and "cannot run in the background" in end["output"]


if __name__ == "__main__":
    t0 = time.perf_counter()
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            t = time.perf_counter()
            fn()
            print(f"  ok  {name}  ({time.perf_counter() - t:.1f}s)")
    print(f"agents: PASS  ({time.perf_counter() - t0:.0f}s)")
