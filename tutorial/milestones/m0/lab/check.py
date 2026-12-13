"""Checkpoints for the M0 lab. Run from your lab folder:

    python3 lab/check.py 3      # checks parts 1 to 3
    python3 lab/check.py        # all seven

Free by construction: every model in here is M0's own FakeModel, playing
either a short script or the moves Claude Sonnet 4.5 made when hx solved G1
for real (lab/g1_moves.jsonl, M1's replay fixture). The checker never calls
a model API. The two checks that run main.py and evals/run.py with no key are
skipped while a .env file sits in this folder, so that a key in it cannot be
spent by a check.
"""
from __future__ import annotations

import ast
import asyncio
import contextlib
import importlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

LAB = Path(__file__).resolve().parent
ROOT = LAB.parent
G1 = ROOT / "gym" / "g1_single"
KEYS = ("OPENROUTER_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY")

# Empty keys win over a .env file: python-dotenv never overrides a variable
# that is already set, so whatever config.py loads, it loads no key.
for k in KEYS:
    os.environ[k] = ""
os.environ["HX_PROVIDER"] = "openrouter"
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True


class Fail(Exception):
    pass


def need(cond, msg):
    if not cond:
        raise Fail(msg)


def run(coro, limit=60):
    return asyncio.run(asyncio.wait_for(coro, limit))


def fresh_g1(td) -> Path:
    ws = Path(td) / "ws"
    shutil.copytree(G1 / "workspace", ws)
    return ws


def solved(ws: Path) -> bool:
    """The checker's own grader, so part 5 can be checked before part 6."""
    probe = ("import calc\n"
             "cases = [([1, 2, 3], [1, 3, 6]), ([], []), ([5], [5]), ([2, -2, 4], [2, 0, 4])]\n"
             "raise SystemExit(0 if all(calc.running_total(a) == w for a, w in cases) else 1)\n")
    r = subprocess.run([sys.executable, "-c", probe], cwd=ws, capture_output=True)
    return r.returncode == 0


def recorded_turns():
    from core.protocol import ToolCall, Turn, Usage
    turns, cmds = [], []
    for line in (LAB / "g1_moves.jsonl").read_text(encoding="utf-8").splitlines():
        e = json.loads(line)
        if e.get("type") == "model_response":
            calls = tuple(ToolCall(c["id"], c["name"], c["args"], c["raw_args"])
                          for c in e["tool_calls"])
            cmds += [c["args"]["cmd"] for c in e["tool_calls"]]
            turns.append(Turn(text=e["text"], tool_calls=calls, finish_reason=e["finish_reason"],
                              usage=Usage(e["input_tokens"], e["output_tokens"])))
    return turns, cmds


def strings(x):
    if isinstance(x, str):
        yield x
    elif isinstance(x, dict):
        for v in x.values():
            yield from strings(v)
    elif isinstance(x, (list, tuple)):
        for v in x:
            yield from strings(v)


def no_key_run(argv, what):
    """Run a command with every key empty: it must refuse, with a message."""
    if (ROOT / ".env").exists():
        return "a .env file is here, and this check never risks a paid call"
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    r = subprocess.run([sys.executable, *argv], cwd=ROOT, env=env,
                       capture_output=True, text=True, timeout=60)
    out = r.stdout + r.stderr
    need(r.returncode != 0, f"{what} with no key should exit non-zero; it exited 0")
    need("Traceback" not in out, f"{what} with no key should print the fix, not a traceback:\n{out[-800:]}")
    need("API_KEY" in out, f"{what} with no key should name the missing variable; it printed:\n{out[-800:]}")


# ---------------------------------------------------------------- part 1: trace

def trace_records():
    """emit() returns the record and appends it as one JSON line"""
    from core.trace import Trace, read
    with tempfile.TemporaryDirectory() as td:
        t = Trace(root=td)
        a = t.emit("session_start", task="fix calc.py")
        b = t.emit("session_end", stop_reason="end_turn", turns=1)
        for rec in (a, b):
            need(isinstance(rec, dict), "emit() should return the record it wrote, as a dict")
            for key in ("seq", "ts", "session", "type"):
                need(key in rec, f"every event needs {key!r}; got {sorted(rec)}")
        need((a["seq"], b["seq"]) == (1, 2), f"seq should count 1, 2, ...; got {a['seq']}, {b['seq']}")
        need(a["session"] == b["session"], "both events of one Trace should share a session id")
        need(Path(t.path).parent == Path(td), "the file should live under root=")
        need(Path(t.path).suffix == ".jsonl", "one .jsonl file per session")
        lines = Path(t.path).read_text(encoding="utf-8").splitlines()
        need(len(lines) == 2, f"two emits should write two lines; found {len(lines)}")
        need(read(t.path) == [a, b], "read(path) should give back exactly what emit() returned")
        need([p.name for p in Path(td).iterdir()] == [Path(t.path).name],
             "a trace writes one file and nothing else")


def trace_sessions():
    """two Traces are two sessions, in two files"""
    from core.trace import Trace
    with tempfile.TemporaryDirectory() as td:
        a, b = Trace(root=td), Trace(root=td)
        need(a.session_id != b.session_id, "each Trace needs its own session_id")
        need(a.path != b.path, "each session gets its own file")


# ---------------------------------------------------------------- part 2: tools

def tools_spec():
    """SPECS declares one tool, run_bash, with a required cmd"""
    from core import tools
    need(len(tools.SPECS) == 1, f"M0 has exactly one tool; SPECS has {len(tools.SPECS)}")
    spec = tools.SPECS[0]
    need(spec.name == "run_bash", f"the tool is run_bash, not {spec.name!r}")
    need(len(spec.description) > 80, "the description is what the model reads: say how to use the tool")
    need(spec.parameters.get("required") == ["cmd"], "parameters should be JSON Schema with cmd required")


def tools_exit_codes():
    """every result starts with exit=N, then the output"""
    from core import tools
    with tempfile.TemporaryDirectory() as td:
        ws = fresh_g1(td)
        out = run(tools.run("run_bash", {"cmd": "cat calc.py"}, ws))
        need(out.splitlines()[0] == "exit=0", f"first line should be exit=0; got {out.splitlines()[:1]}")
        need("def running_total" in out, "cat calc.py should show the file, run in the workspace")
        out = run(tools.run("run_bash", {"cmd": "cat nope.py"}, ws))
        need(out.splitlines()[0] == "exit=1", f"a failing command should say exit=1; got {out[:60]!r}")
        need("No such file" in out, "stderr belongs in the result too: the model needs the error")


def tools_truncates():
    """long output keeps its head and its tail"""
    from core import tools
    with tempfile.TemporaryDirectory() as td:
        out = run(tools.run("run_bash", {"cmd": "seq 100000"}, Path(td)))
        need(len(out) < 5000, f"seq 100000 should come back cut to about 4,000 chars; got {len(out)}")
        need(out.startswith("exit=0\n1\n2\n"), "keep the head")
        need(out.rstrip().endswith("100000"), "keep the tail too: a traceback's useful half is at the end")
        need("truncated" in out, "say that something was dropped, and how much")


def tools_never_hang():
    """a stuck command is killed, and bad calls come back as text"""
    from core import tools
    with tempfile.TemporaryDirectory() as td:
        old = tools.TIMEOUT_S
        tools.TIMEOUT_S = 1
        try:
            out = run(tools.run("run_bash", {"cmd": "sleep 5"}, Path(td)), limit=4)
        except asyncio.TimeoutError:
            raise Fail("sleep 5 with TIMEOUT_S = 1 did not come back: read the module's TIMEOUT_S "
                       "when the command runs, and kill the process when it is exceeded")
        finally:
            tools.TIMEOUT_S = old
        need(isinstance(out, str), "a timeout is a result for the model, not an exception")
        for name, args in (("nope", {"cmd": "ls"}), ("run_bash", {})):
            out = run(tools.run(name, args, Path(td)))
            need(isinstance(out, str) and out, f"run({name!r}, {args}) should return an error string")


# ---------------------------------------------------------------- part 3: model layer

def protocol_types():
    """the protocol's types, and a ModelClient you can check at runtime"""
    p = importlib.import_module("core.protocol")
    for name in ("ToolSpec", "ToolCall", "Usage", "Turn", "UserStep", "AssistantStep", "ToolStep", "ModelClient"):
        need(hasattr(p, name), f"core/protocol.py should define {name}")
    t = p.Turn()
    need(t.text == "" and tuple(t.tool_calls) == () and t.usage.input_tokens == 0,
         "Turn() should default to no text, no tool calls, zero usage")

    class Stub:
        name = "stub"
        async def complete(self, system, history, tools):
            return p.Turn()
    need(isinstance(Stub(), p.ModelClient), "ModelClient should be a @runtime_checkable Protocol "
         "with name and complete()")
    src = (ROOT / "core" / "protocol.py").read_text(encoding="utf-8")
    need("openai" not in src and "anthropic" not in src, "the protocol imports no SDK")


def adapters_dialects():
    """one history, rendered in both dialects"""
    p = importlib.import_module("core.protocol")
    from core.providers import AnthropicMessagesClient, OpenAIChatClient
    c1 = p.ToolCall("c1", "run_bash", {"cmd": "ls"}, '{"cmd": "ls"}')
    c2 = p.ToolCall("c2", "run_bash", {"cmd": "pwd"}, '{"cmd": "pwd"}')
    h = [p.UserStep("fix it"), p.AssistantStep(p.Turn(tool_calls=(c1, c2), finish_reason="tool_calls")),
         p.ToolStep("c1", "run_bash", "exit=0\na.py"), p.ToolStep("c2", "run_bash", "exit=0\n/ws")]
    oai = OpenAIChatClient._messages("SYS", h)
    roles = [m["role"] for m in oai]
    need(roles == ["system", "user", "assistant", "tool", "tool"],
         f"OpenAI dialect: system, user, assistant, then one tool message per result; got {roles}")
    need(oai[3]["tool_call_id"] == "c1", "each tool message carries its tool_call_id")
    ant = AnthropicMessagesClient._messages(h)
    roles = [m["role"] for m in ant]
    need(roles == ["user", "assistant", "user"],
         f"Anthropic dialect: no system message, and both results in ONE user message; got {roles}")
    need(len(ant[2]["content"]) == 2 and ant[2]["content"][0]["type"] == "tool_result",
         "the user message after a tool call holds one tool_result block per call")


def missing_key():
    """a missing key fails with the fix, not just the fault"""
    from core import config, model
    for provider, var in (("openrouter", "OPENROUTER_API_KEY"), ("anthropic", "ANTHROPIC_API_KEY")):
        try:
            model.build(provider, "any-model")
        except SystemExit as e:
            msg = str(e.code)
            need(var in msg, f"build({provider!r}) with no key should name {var}; said: {msg[:200]}")
            need("http" in msg, "and say where to get one")
        else:
            raise Fail(f"build({provider!r}) with no key should stop with SystemExit")
    need(hasattr(config, "require_key"), "core/config.py should own the key check: require_key()")


# ---------------------------------------------------------------- part 4: loop

def loop_imports():
    """the loop imports the protocol, tools and trace: no provider"""
    tree = ast.parse((ROOT / "core" / "loop.py").read_text(encoding="utf-8"))
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            mods.add(node.module or "")
            mods |= {a.name for a in node.names if not node.module}
    bad = sorted(m for m in mods if any(w in m for w in ("openai", "anthropic", "providers", "model", "config")))
    need(not bad, f"core/loop.py should not import {bad}: it talks to models only through the protocol")


def smoke_tests():
    """M0's own smoke tests pass"""
    sys.modules.pop("evals.test_smoke", None)
    smoke = importlib.import_module("evals.test_smoke")
    for name in sorted(n for n in dir(smoke) if n.startswith("test_")):
        try:
            getattr(smoke, name)()
        except Exception as e:  # noqa: BLE001
            raise Fail(f"evals/test_smoke.py::{name}: {type(e).__name__}: {e}")


# ---------------------------------------------------------------- part 5: main.py

def main_replay():
    """main.py solves G1 with Sonnet 4.5's recorded moves, and the trace shows every command"""
    import core.model
    from evals.fake_model import FakeModel
    turns, cmds = recorded_turns()
    asked = []

    def build(*a, **k):
        asked.append((a, k))
        return FakeModel(turns, name="recorded")
    core.model.build = build
    sys.modules.pop("main", None)
    with tempfile.TemporaryDirectory() as td:
        ws = fresh_g1(td)
        before = set((ROOT / "traces").glob("*.jsonl"))
        argv, sys.argv = sys.argv, ["main.py", "--task", str(G1 / "task.txt"), "--workspace", str(ws)]
        buf = io.StringIO()
        try:
            m = importlib.import_module("main")
            need(hasattr(m, "main"), "main.py should keep its work in a main() function")
            with contextlib.redirect_stdout(buf):
                res = m.main()
                if asyncio.iscoroutine(res):
                    run(res)
        finally:
            sys.argv = argv
        need(asked, "main.py should get its client from core.model.build()")
        try:
            result = json.loads(buf.getvalue())
        except ValueError:
            raise Fail(f"main.py should print the session result as JSON; printed:\n{buf.getvalue()[-600:]}")
        need(result.get("stop_reason") == "end_turn" and result.get("turns") == 7,
             f"the recorded session ends with end_turn after 7 turns; got {result}")
        need(solved(ws), "after the replay, calc.py should be fixed: the commands must really run in --workspace")
        new = sorted(set((ROOT / "traces").glob("*.jsonl")) - before)
        need(len(new) == 1, f"one session should leave one new file in traces/; found {len(new)}")
        events = [json.loads(x) for x in new[0].read_text(encoding="utf-8").splitlines() if x.strip()]
        need(events[0]["type"] == "session_start" and events[-1]["type"] == "session_end",
             "the trace opens with session_start and closes with session_end")
        seen = "\n".join(strings(events))
        missing = [c.splitlines()[0] for c in cmds if c not in seen]
        need(not missing, f"the trace should record every command the agent ran; missing: {missing}")


def main_no_key():
    """main.py with no key prints the fix and exits"""
    with tempfile.TemporaryDirectory() as td:
        return no_key_run(["main.py", "--task", str(G1 / "task.txt"), "--workspace", td], "main.py")


# ---------------------------------------------------------------- part 6: Gym

def grader(ws: Path) -> int:
    return subprocess.run(["bash", str(G1 / "test.sh")], cwd=ws, capture_output=True, timeout=60).returncode


def gym_layout():
    """the grader and the oracle live outside the agent's workspace"""
    for f in ("task.txt", "test.sh", "oracle.py", "workspace/calc.py"):
        need((G1 / f).exists(), f"gym/g1_single/{f} is missing")
    inside = sorted(p.name for p in (G1 / "workspace").rglob("*") if p.is_file())
    need(inside == ["calc.py"], f"the workspace is what the agent gets: only calc.py; found {inside}")


def gym_grader_honest():
    """test.sh fails before the fix, passes the oracle, and cannot be gamed"""
    spec = importlib.util.spec_from_file_location("oracle", G1 / "oracle.py")
    oracle = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(oracle)
    with tempfile.TemporaryDirectory() as td:
        ws = fresh_g1(td)
        need(grader(ws) != 0, "test.sh should FAIL on the untouched workspace")
        oracle.apply(ws)
        need(grader(ws) == 0, "test.sh should PASS once oracle.apply(workspace) has fixed it")
        (ws / "calc.py").write_text("def running_total(nums):\n    return [1, 3, 6]\n", encoding="utf-8")
        need(grader(ws) != 0, "test.sh passed a fake fix that only returns the example's answer: "
             "test more than the example in task.txt")


# ---------------------------------------------------------------- part 7: dashboard

def dash_checks_graders():
    """check_verifier() trusts G1's grader, and catches a broken one"""
    from evals.run import check_verifier
    need(check_verifier(G1) == "ok", f"check_verifier(gym/g1_single) should be 'ok'; got {check_verifier(G1)!r}")
    with tempfile.TemporaryDirectory() as td:
        broken = Path(td) / "g1"
        shutil.copytree(G1, broken)
        (broken / "test.sh").write_text("exit 0\n", encoding="utf-8")
        need(check_verifier(broken) != "ok", "a test.sh that always passes should not be reported 'ok'")


def dash_collects():
    """collect() runs fresh copies and counts from traces"""
    from evals.fake_model import FakeModel
    from evals.run import collect, render
    turns, _ = recorded_turns()
    with contextlib.redirect_stdout(io.StringIO()):
        cur = run(collect(2, FakeModel(turns, name="recorded")), limit=120)
    need(cur["gym"].get("g1_single") == {"passed": 2, "seeds": 2},
         f"two seeds of the recorded session should both pass G1; got {cur['gym']}")
    need(cur["probes"].get("turns/solved") == 7, f"turns/solved should be 7; got {cur['probes']}")
    need(cur["probes"].get("trace_events", 0) > 14, "trace_events comes from read()ing each session's trace")
    prev = json.loads((ROOT / "evals" / "snapshots" / "M0.json").read_text(encoding="utf-8"))
    table = render(cur, prev, "lab")
    need("5/5" in table and "2/2" in table, f"render() should compare against the snapshot:\n{table}")


def dash_no_key():
    """evals/run.py with no key spends nothing and writes no snapshot"""
    snap = ROOT / "evals" / "snapshots" / "lab-check.json"
    msg = no_key_run(["evals/run.py", "--milestone", "lab-check", "--seeds", "1"], "evals/run.py")
    need(not snap.exists(), "with no key, no snapshot should be written")
    return msg


PARTS = {
    1: ("trace", [trace_records, trace_sessions]),
    2: ("tools", [tools_spec, tools_exit_codes, tools_truncates, tools_never_hang]),
    3: ("model layer", [protocol_types, adapters_dialects, missing_key]),
    4: ("loop", [loop_imports, smoke_tests]),
    5: ("main.py", [main_replay, main_no_key]),
    6: ("Gym · G1", [gym_layout, gym_grader_honest]),
    7: ("dashboard", [dash_checks_graders, dash_collects, dash_no_key]),
}


def main() -> None:
    upto = int(sys.argv[1]) if len(sys.argv) > 1 else 7
    for n in range(1, upto + 1):
        name, checks = PARTS[n]
        print(f"part {n} · {name}")
        for fn in checks:
            try:
                note = fn()
            except Fail as e:
                print(f"  FAIL  {fn.__doc__}\n        {e}")
                sys.exit(1)
            except ModuleNotFoundError as e:
                where = (e.name or "?").replace(".", "/") + ".py"
                print(f"  FAIL  {fn.__doc__}\n        {where} does not exist yet: write it, then check again")
                sys.exit(1)
            except Exception:  # noqa: BLE001
                print(f"  FAIL  {fn.__doc__}\n", flush=True)
                traceback.print_exc(limit=-3)
                sys.exit(1)
            if note:
                print(f"  skip  {fn.__doc__}\n        {note}")
            else:
                print(f"  ok    {fn.__doc__}")
    print(f"\nparts 1 to {upto}: PASS")


if __name__ == "__main__":
    main()
