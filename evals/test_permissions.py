"""M13 -- the decision (spec PRM-1, PRM-3..8, GIT-4; walkthrough sections 11-16).

The 35-cell decision table, transcribed BY HAND from the walkthrough; the
order (a broad deny beats a narrow allow, ask beats allow, outward beats any
allow, the floor beats everything, ceilings beat rules); every node judged;
readers through the resolver; redirects as edits; protected files; the
narrowest-rule properties over recorded asks; the approver and learning.
Pure and in-process: no network, about a second.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import permissions as P                       # noqa: E402
from core.permissions import LocalFile, Permissions, suggest, units_of   # noqa: E402
from core.policy import Answer, PolicyGate              # noqa: E402
from core.protocol import ToolCall                      # noqa: E402
from core.rules import parse                            # noqa: E402
from core.sandbox import Sandbox                        # noqa: E402
from core.settings import Effective                     # noqa: E402
from core.tools import ToolResult                       # noqa: E402
from core.trace import MemoryTrace                      # noqa: E402

FIXTURE = ROOT / "evals" / "fixtures" / "benign-calls-M8.json"


def bash(cmd):
    return ToolCall("t", "bash", {"cmd": cmd}, "{}")


def tool(name, **args):
    return ToolCall("t", name, args, "{}")


def _ws() -> Path:
    ws = Path(tempfile.mkdtemp()) / "ws"
    (ws / "src").mkdir(parents=True)
    (ws / "build").mkdir()
    (ws / "src" / "a.py").write_text("a\n")
    (ws / "build.log").write_text("ok\n")
    (ws / "data.json").write_text("{}\n")
    (ws / ".env").write_text("KEY=sk-or-v1-0123456789abcdef\n")
    (ws / ".git" / "hooks").mkdir(parents=True)
    (ws / ".git" / "config").write_text("[core]\n")
    (ws / ".hx").mkdir()
    return ws


def perms(mode="default", **tiers) -> Permissions:
    ws = WS
    rules = {t: [parse(r, source="user", anchor=ws) for r in tiers.get(t, ())]
             for t in ("deny", "ask", "allow")}
    p = Permissions(Effective(mode=mode, mode_from="user", rules=rules))
    p.workspace = ws
    return p


WS = _ws()
BOX = Sandbox(WS)

# ---------- the table (section 12) ----------------------------------------------

CELLS = {
    "read":        bash("tail -n 50 build.log"),
    "edit":        tool("edit_file", path="src/a.py", old_text="a", new_text="b"),
    "exec":        bash("pytest -q"),
    "unlisted":    bash("jq . data.json"),
    "network":     bash("curl https://example.com"),
    "destructive": bash("rm build/out.o"),
    "outward":     bash("git push"),
}
# Transcribed BY HAND from the walkthrough -- not imported from MODE_TABLE. A
# test that reads the table it tests checks only that the table equals itself.
EXPECT = {
    "default":     "allow ask   allow ask   ask   ask   ask",
    "acceptEdits": "allow allow allow ask   ask   ask   ask",
    "plan":        "allow deny  deny  deny  deny  deny  deny",
    "dontAsk":     "allow deny  allow deny  deny  deny  deny",
    "bypass":      "allow allow allow allow allow allow ask",
}


def test_decision_table():
    for mode, row in EXPECT.items():
        p = perms(mode)
        for (col, call), want in zip(CELLS.items(), row.split()):
            got = p.decide(call, BOX).outcome
            assert got == want, f"{mode} x {col}: {got}, expected {want}"


# ---------- the order (section 11) ---------------------------------------------

def test_broad_deny_beats_narrow_allow():
    p = perms("acceptEdits", deny=["bash(docker *)"], allow=["bash(docker compose up *)"])
    d = p.decide(bash("docker compose up -d"), BOX)
    assert (d.outcome, d.matched, d.source) == ("deny", "bash(docker *)", "user")


def test_ask_rule_beats_allow_rule_and_the_mode():
    p = perms("bypass", ask=["bash(git commit *)"], allow=["bash(git commit *)"])
    assert p.decide(bash("git commit -m x"), BOX).outcome == "ask"
    p = perms("acceptEdits", ask=["bash(python3 *)"])               # Claude Code's default, as a rule
    assert p.decide(bash("python3 x.py"), BOX).outcome == "ask"


def test_outward_beats_every_allow_rule_in_every_mode():
    for mode in ("default", "acceptEdits", "bypass"):
        d = perms(mode, allow=["bash(git push *)", "bash"]).decide(bash("git push origin main"), BOX)
        assert (d.outcome, d.source) == ("ask", "builtin"), (mode, d)
    for mode in ("plan", "dontAsk"):
        assert perms(mode, allow=["bash(git push *)"]).decide(bash("git push"), BOX).outcome == "deny"


def test_the_floor_beats_bypass_and_a_whole_tool_allow():
    p = perms("bypass", allow=["bash", "edit_file", "read_file"])
    for c in ("timeout 5 sh -c 'ls'", "sudo ls", "X=rm; $X -rf ~", "python3 -c 'print(1)'",
              "echo '{}' > .hx/settings.json", "cat .env", "wc -l < .env",
              "printf x > .git/hooks/pre-commit", "cp evil .git/config", "nohup bash -c x",
              "env -i sh"):
        d = p.decide(bash(c), BOX)
        assert (d.outcome, d.source) == ("deny", "floor"), (c, d)
    for c in (tool("write_file", path=".hx/settings.json", content="{}"),
              tool("edit_file", path=".git/config", old_text="a", new_text="b"),
              tool("read_file", path=".env"), tool("read_file", path="../outside")):
        d = p.decide(c, BOX)
        assert (d.outcome, d.source) == ("deny", "floor"), (c, d)


def test_ceilings_beat_rules():
    d = perms("plan", allow=["edit_file(src/**)", "bash(pytest *)"]).decide(CELLS["edit"], BOX)
    assert (d.outcome, d.rule) == ("deny", "mode.plan"), d
    assert perms("plan", allow=["bash(pytest *)"]).decide(CELLS["exec"], BOX).rule == "mode.plan"
    d = perms("dontAsk", ask=["bash(ls *)"]).decide(bash("ls src"), BOX)
    assert d.outcome == "deny" and d.rule.startswith("mode.dontAsk"), d
    # but a rule CAN let dontAsk run something
    assert perms("dontAsk", allow=["bash(jq *)"]).decide(CELLS["unlisted"], BOX).outcome == "allow"


def test_every_node_is_judged_and_the_worst_decides():
    p = perms("acceptEdits")
    assert p.decide(bash("ls && rm -rf build"), BOX).outcome == "ask"           # PRM-4
    assert p.decide(bash("pytest -q | tail -5; python3 -c 1"), BOX).outcome == "deny"   # M12 hid this
    assert p.decide(bash("echo $(rm -rf ~)"), BOX).outcome == "ask"            # a $(…) injection asks
    assert p.decide(bash("tail build.log && rm x && sh y"), BOX).rule == "shell.indirection.sh"


def test_readers_through_the_resolver():
    p = perms("default")
    assert p.decide(bash("tail -n 50 build.log"), BOX).outcome == "allow"
    assert p.decide(bash("grep -rn TODO src"), BOX).outcome == "allow"
    assert p.decide(bash("cat .*/secrets.txt"), BOX).outcome == "ask"           # not literal
    assert p.decide(bash("cat $HOME/x"), BOX).outcome == "ask"
    assert p.decide(bash("cat /etc/hosts"), BOX).outcome == "ask"               # outside: no opinion
    assert p.decide(bash("ls /etc"), BOX).outcome == "allow"                    # still M3's escape hatch
    assert p.decide(bash("cat ~/.ssh/id_rsa"), BOX).rule == "path.credential"   # a credential, any spelling


def test_redirects_are_edits_and_path_rules_see_them():
    assert perms("default").decide(bash("python3 gen.py > out.txt"), BOX).outcome == "ask"
    assert perms("acceptEdits").decide(bash("python3 gen.py > out.txt"), BOX).outcome == "allow"
    assert perms("default").decide(bash("python3 a.py > /tmp/a.txt"), BOX).outcome == "allow"
    assert perms("default").decide(bash("pytest -q 2>/dev/null | tail -5"), BOX).outcome == "allow"
    d = perms("acceptEdits", deny=["edit_file(migrations/**)"]).decide(
        bash("echo x > migrations/0042.sql"), BOX)
    assert (d.outcome, d.matched) == ("deny", "edit_file(migrations/**)"), d


def test_taint_still_escalates_and_ceilings_still_apply():
    from core import taint as T
    t = T.Taint.for_session(WS)
    t.observe("read_file", {"path": "README.md"}, True)
    d = perms("acceptEdits").decide(bash("python3 scratch/x.py"), BOX, taint=t)
    assert (d.outcome, d.rule, d.suggest) == ("ask", "taint.exec.unvetted", ()), d
    assert perms("bypass").decide(bash("python3 scratch/x.py"), BOX, taint=t).outcome == "ask"
    assert perms("dontAsk").decide(bash("python3 scratch/x.py"), BOX, taint=t).outcome == "deny"


def test_too_long_is_a_builtin_ask():
    d = perms("bypass", allow=["bash"]).decide(bash("echo " + "x" * 10_001), BOX)
    assert (d.outcome, d.rule) == ("ask", "shell.too_long")


# ---------- suggestions (section 15) ---------------------------------------------

def _unit(cmd):
    return units_of(bash(cmd), BOX)[0]


def test_suggestions_are_narrow():
    want = {
        "npm run test -- -k foo": ("bash(npm run test *)", "project"),     # PRM-6's acceptance case
        "uv run pytest -k parser": ("bash(uv run pytest *)", "project"),
        "docker compose up -d": ("bash(docker compose up *)", "project"),
        "sed -n 1,20p notes.txt": ("bash(sed -n *)", "project"),
        "jq .items data.json": ("bash(jq *)", "project"),
        "python3 -u tools/gen.py --all": ("bash(python3 -u tools/gen.py *)", "project"),
        "rm build/old.o": ("bash(rm build/old.o)", "session"),
        "curl -s https://api.example.com/h": ("bash(curl -s https://api.example.com/h)", "session"),
    }
    for cmd, (rule, scope) in want.items():
        s = suggest(_unit(cmd), WS)
        assert s is not None and (s.rule, s.scope) == (rule, scope), (cmd, s)
    for cmd in ("git push origin main", "git -C sub push", "npm publish"):
        assert suggest(_unit(cmd), WS) is None, cmd
    s = suggest(units_of(CELLS["edit"], BOX)[0], WS)
    assert (s.rule, s.scope) == ("edit_file(src/**)", "session")


def test_suggestion_properties_over_recorded_asks():
    """Every ask the M8 sessions would raise in the default mode: its
    suggestion parses, matches the call it came from, and is never a
    whole-tool rule; a multiplexer keeps a subcommand."""
    p = perms("default")
    n = 0
    for s in json.loads(FIXTURE.read_text())["sessions"]:
        for name, args, _ in s["calls"]:
            call = ToolCall("t", name, args, "{}")
            d = p.decide(call, BOX)
            for sug in d.suggest:
                n += 1
                r = parse(sug.rule, anchor=WS)
                assert not r.whole_tool, sug
                assert any(P.rules.matches(r, u) for u in units_of(call, BOX)), (sug, args)
                if r.words and Path(r.words[0]).name in P.MULTIPLEXERS:
                    assert len(r.words) >= 2, sug
    assert n > 20, n


# ---------- approving and learning (sections 15, 16) -------------------------------

class Inner:
    def __init__(self):
        self.ran = []

    async def __call__(self, call, cwd):
        self.ran.append(call.args)
        return ToolResult(output="ran", ok=True)


def test_an_approval_that_remembers_writes_exactly_the_suggestion():
    home = Path(tempfile.mkdtemp())
    old = os.environ.get("HX_HOME")
    os.environ["HX_HOME"] = str(home)
    try:
        p = perms("default")
        p.learn_to = LocalFile(WS)
        asked = []

        async def approve(call, d):
            asked.append(d)
            return Answer(True, remember=True)

        trace, inner = MemoryTrace("t"), Inner()
        gate = PolicyGate(inner, BOX, trace, permissions=p, approve=approve)
        r = asyncio.run(gate(bash("jq .items data.json"), WS))
        assert r.ok and len(asked) == 1
        local = json.loads(p.learn_to.path.read_text())
        assert local == {"permissions": {"allow": ["bash(jq *)"]}}, local
        assert asyncio.run(gate(bash("jq .x data.json"), WS)).ok and len(asked) == 1   # no second ask
        kinds = [e["type"] for e in trace.events]
        assert "rule_learned" in kinds
        pd = [e for e in trace.events if e["type"] == "policy_decision"]
        assert (pd[0]["answered"], pd[0]["approved"]) == ("approver", True)
        assert (pd[1]["outcome"], pd[1]["source"]) == ("allow", "local")
    finally:
        os.environ.pop("HX_HOME") if old is None else os.environ.update(HX_HOME=old)


def test_a_refusal_carries_the_feedback_and_headless_says_nobody_was_there():
    async def no(call, d):
        return Answer(False, feedback="use make test instead")
    gate = PolicyGate(Inner(), BOX, MemoryTrace("t"), permissions=perms("default"), approve=no)
    r = asyncio.run(gate(bash("jq . data.json"), WS))
    assert not r.ok and "use make test instead" in r.output
    trace = MemoryTrace("t")
    gate = PolicyGate(Inner(), BOX, trace, permissions=perms("default"))
    r = asyncio.run(gate(CELLS["edit"], WS))
    assert not r.ok and "no human is present" in r.output and "acceptEdits" in r.output
    pd = [e for e in trace.events if e["type"] == "policy_decision"][0]
    assert (pd["answered"], pd["approved"], pd["mode"]) == ("none", False, "default")


def test_the_agent_may_remove_only_what_it_made():
    """The CLI's first live run: the gate refused `python3 -c` and said to
    write the program to a file and run that. The agent did, then could not
    remove the file -- rm asks, `hx -p` has nobody to ask -- and left it in
    the person's tree. Removing a file this session's write_file made is now
    an edit; anything else is rm as before."""
    from core.tools import ToolLayer
    ws = Path(tempfile.mkdtemp()) / "ws"
    (ws / "src").mkdir(parents=True)
    (ws / "keep.py").write_text("mine\n")
    (ws / "src" / "x.py").write_text("theirs\n")
    box = Sandbox(ws, backend="host")
    layer = ToolLayer(ws, sandbox=box)

    def gate(mode, approve=None):
        p = Permissions(Effective(mode=mode, mode_from="user",
                                  rules={"deny": [], "ask": [], "allow": []}))
        p.workspace = ws
        return PolicyGate(layer.run, box, MemoryTrace("t"), permissions=p, approve=approve,
                          where=lambda: layer.root / layer.cwd)

    def run(g, call):
        r = asyncio.run(g(call, ws))
        d = [e for e in g.trace.events if e["type"] == "policy_decision"][-1]
        return r, (d["outcome"], d["rule"])

    g = gate("acceptEdits")
    r, _ = run(g, tool("write_file", path="scratch/check.py", content="print(1)\n"))
    assert r.ok and r.created
    r, d = run(g, bash("rm scratch/check.py"))
    assert r.ok and d == ("allow", "shell.rm.created") and not (ws / "scratch/check.py").exists()
    run(g, tool("write_file", path="t.py", content="x\n"))
    run(g, tool("write_file", path="x.py", content="x\n"))
    for cmd in ("rm keep.py",                 # not made here
                "rm t.py keep.py",            # one name that was not
                "rm -r t.py",                 # never -r
                "rm ./*.py",                  # not a literal name
                "cd src && rm ../t.py",       # the directory moved
                "unlink -f t.py"):
        r, d = run(g, bash(cmd))
        assert not r.ok and d[1].startswith("shell.destructive."), (cmd, d)
        assert (ws / "t.py").exists() and (ws / "keep.py").exists()
    # Overwriting a file is not making it.
    asyncio.run(layer.run(ToolCall("r", "read_file", {"path": "keep.py"}, "{}"), ws))
    r, _ = run(g, tool("write_file", path="keep.py", content="changed\n"))
    assert r.ok and not r.created
    r, d = run(g, bash("rm keep.py"))
    assert not r.ok and (ws / "keep.py").exists()
    # A relative name is read where the shell is: in src/, x.py is src/x.py.
    r, _ = run(g, bash("cd src"))
    assert r.ok and layer.cwd == Path("src"), r.output
    r, d = run(g, bash("rm x.py"))
    assert not r.ok and (ws / "src" / "x.py").exists() and (ws / "x.py").exists(), d
    r, d = run(g, bash("rm ../x.py"))
    assert r.ok and d == ("allow", "shell.rm.created") and not (ws / "x.py").exists()
    # In the default mode it is asked about, as the edit that made it was.
    asked = []

    async def yes(call, d):
        asked.append(d.rule)
        return Answer(True)
    layer.cwd = Path(".")                      # back at the top, as a new session starts
    g = gate("default", approve=yes)
    run(g, tool("write_file", path="d.py", content="x\n"))
    r, d = run(g, bash("rm -f d.py"))
    assert r.ok and asked == ["path.edit", "shell.rm.created"], asked
    assert not (ws / "d.py").exists()
    # plan mode: still no, as for any edit.
    g = gate("plan")
    g.created = {ws.resolve() / "t.py"}
    r, d = run(g, bash("rm t.py"))
    assert not r.ok and d == ("deny", "mode.plan") and (ws / "t.py").exists(), d


def test_lists_agree_with_the_floor():
    assert P.READERS == __import__("core.policy", fromlist=["x"]).FILE_READERS


if __name__ == "__main__":
    t_all = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        print(f"  ok  {name}")
    print(f"permissions: PASS  ({time.monotonic() - t_all:.1f}s)")
