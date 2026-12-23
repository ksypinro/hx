"""M11: scripted one-exchange sessions, recorded event for event.

M11 moves run_session's body into a Session class (core/session.py). The move
must not change what a one-exchange session writes, and the only way to know
that is to record what the OLD code wrote and compare. `--record` wrote
evals/golden/m10_events.json from the M10 code, before any M11 change;
test_session.test_move_is_event_identical replays these scenarios through
today's run_session and compares.

Normalised away: seq, ts, session (identity), ms and latency_ms (clocks), and
the temp workspace path. M11's own new kinds (exchange_start, exchange_end)
are dropped from the NEW side before comparing: they are additions, and the
test is about everything else staying put.
"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.boundary import Security                     # noqa: E402
from core.compact import Budget                        # noqa: E402
from core.context import Env                           # noqa: E402
from core.loop import run_session                      # noqa: E402
from core.protocol import Turn, Usage                  # noqa: E402
from core.tools import ToolResult                      # noqa: E402
from core.trace import MemoryTrace                     # noqa: E402
from evals.fake_model import FakeModel, SizedFake, bad_call, call, says  # noqa: E402
from ext.hooks import HookSpec                         # noqa: E402

GOLDEN = ROOT / "evals" / "golden" / "m10_events.json"
ENV = Env(date="2026-11-29", platform="darwin", sandbox="host")
SEC = Security(nonce="a1b2c3", taint=True)            # fixed: capture() is random
DROP = {"seq", "ts", "session", "ms", "latency_ms"}
NEW_KINDS = {"exchange_start", "exchange_end"}
# M12's additions to session_start: new fields, recorded from M12 on. Dropped
# from both sides -- the M10 goldens never had them.
DROP |= {"tool_shapes", "profile", "max_cost_usd", "system_append"}
# M12 also changed bash for NEW sessions: its words gained `timeout` and the
# working-directory sentence, on tool shape version 2. The goldens ran the M10
# configuration, so the scenarios run that configuration too -- the archived
# words on shape version 1, rebuilt exactly as replay rebuilds any old
# recording -- and prefix_sha must still match byte for byte. session_start's
# `components` names the LIVE manifest, so the ids changed since M10 are left
# out of that one map (test_session compares the rest). After M22 the operator
# hooks changed too: the evolved `| tail` rule, outdated since M13, was removed.
CHANGED_SINCE_M10 = {"tool.bash", "hooks.operator"}

# M13: what the permission system adds to every session's events, and nothing
# else. The goldens were recorded before it; m13_normalize() removes exactly
# these, so any OTHER difference still fails (walkthrough section 18).
M13_KINDS = {"permissions_loaded"}
M13_DECISION_FIELDS = ("category", "matched", "source", "file", "mode", "answered",
                       "approved", "suggest")


# M14: recorded fields added after the goldens -- facts about the call or the
# screen, never about what the model saw.
M14_FIELDS = {"model_response": ("ttft_ms",), "tool_call_end": ("diff", "diff_stat"),
              "interrupted": ("shown_chars",), "model_retry": ("discarded_chars",)}
# M16: the context layout, the memory files, the snapshot, where the budget
# came from, table pricing, and each response's cost source -- all additive.
M16_FIELDS = {"session_start": ("context_layout", "memory_files", "git", "budget_from",
                                "table_pricing"),
              "model_response": ("cost_source", "est_cost_usd")}


def normalize(events: list[dict]) -> list[dict]:
    """Remove exactly what M13, M14 and M16 add; any other difference still fails."""
    out = []
    for e in m13_normalize(events):
        drop = M14_FIELDS.get(e["type"], ()) + M16_FIELDS.get(e["type"], ())
        out.append({k: v for k, v in e.items() if k not in drop} if drop else e)
    return out


def m13_normalize(events: list[dict]) -> list[dict]:
    from core.policy import PROTECTED
    from core.trust import CONFIG_FILES
    out = []
    for e in events:
        if e["type"] in M13_KINDS:
            continue
        e = dict(e)
        if e["type"] == "policy_decision":
            for k in M13_DECISION_FIELDS:
                e.pop(k, None)
            if e.get("rule") == "path.edit":          # M12 called an allowed edit path.ok
                e["rule"] = "path.ok"
        if e["type"] == "session_start" and isinstance(e.get("egress"), dict):
            eg = dict(e["egress"])
            eg.pop("dirs", None)
            kept = [x for x in (eg.get("protect") or []) if x not in (*PROTECTED, *CONFIG_FILES)]
            eg["protect"] = kept or None
            e["egress"] = eg
        out.append(e)
    return out


def m10_config() -> dict:
    """run_session keyword arguments for the configuration the goldens ran."""
    if not GOLDEN.exists():                        # --record, on the M10 code
        return {}
    from core.components import replay_config
    start = next(e for e in json.loads(GOLDEN.read_text())["basic"]
                 if e["type"] == "session_start")
    # The goldens ran M5's projection, read coverage and block.
    return {**replay_config(start["components"], shapes=1), "anchor": 1, "facts": 1,
            "compaction": 1}


def normalise(events, ws: str) -> list[dict]:
    def scrub(v):
        if isinstance(v, str):
            return v.replace(ws, "<ws>") if ws else v
        if isinstance(v, dict):
            return {k: scrub(x) for k, x in v.items() if k not in DROP}
        if isinstance(v, list):
            return [scrub(x) for x in v]
        return v
    return [scrub(e) for e in events]


def _ws(files: dict[str, str]) -> Path:
    ws = Path(tempfile.mkdtemp()) / "ws"
    ws.mkdir()
    for rel, text in files.items():
        (ws / rel).write_text(text)
    return ws


def _run(task, ws, model, **kw) -> list[dict]:
    tr = MemoryTrace("s")
    try:
        asyncio.run(run_session(task, ws, model, tr, env=ENV, project_memory="",
                                **{**m10_config(), **kw}))
    except Exception as exc:                       # a scenario may end in an error
        tr.events.append({"type": "_raised", "error": type(exc).__name__})
    return normalise(tr.events, str(ws))


def basic():
    ws = _ws({"calc.py": "def add(a, b):\n    return a - b\n"})
    script = [says("", call("l1", "list_dir", path=".")),
              says("", call("r1", "read_file", path="calc.py")),
              says("", call("e1", "edit_file", path="calc.py",
                            old_text="return a - b", new_text="return a + b")),
              says("Fixed add().")]
    return _run("fix add", ws, FakeModel(script), budget=Budget(tokens=None), security=SEC)


def bad_args_and_truncation():
    ws = _ws({"a.txt": "hello\n"})
    script = [says("", bad_call("b1", "read_file", "{not json")),
              Turn(text="thinking...", finish_reason="length", usage=Usage(100, 4096)),
              says("", call("r1", "read_file", path="a.txt")),
              says("It says hello.")]
    return _run("what is in a.txt", ws, FakeModel(script),
                budget=Budget(tokens=None), security=None)


def max_turns():
    ws = _ws({"a.txt": "x\n"})
    script = [says("", call("l1", "list_dir", path="."))]          # repeats forever
    return _run("loop", ws, FakeModel(script), budget=Budget(tokens=None),
                max_turns=4, security=None)


def stop_hook():
    ws = _ws({"calc.py": "def add(a, b):\n    return a - b\n"})
    check = ("import calc; r = calc.add(2, 2); "
             "assert r == 4, f'add(2, 2) returned {r}, expected 4'")
    spec = HookSpec(event="Stop", name="acceptance", check=("python3", "-c", check))
    script = [says("", call("r1", "read_file", path="calc.py")),
              says("Done."),
              says("", call("e1", "edit_file", path="calc.py",
                            old_text="return a - b", new_text="return a + b")),
              says("Done.")]
    return _run("make add() add", ws, FakeModel(script), budget=Budget(tokens=None),
                hook_specs=[spec], max_turns=12, security=None)


def compaction():
    def tools():
        async def run(c, cwd):
            off = (c.args or {}).get("offset", 0) or 0
            return ToolResult(output="\n".join(f"{off + i:>6}| x = {i}  # " + "y" * 40
                                               for i in range(1, 120)))
        return run
    script = [says("", call(f"r{i}", "read_file", path="big.py", offset=i * 120))
              for i in range(8)] + [says("Audit done.")]
    tr = MemoryTrace("s")
    asyncio.run(run_session("audit big.py", Path("/nonexistent"), SizedFake(script), tr,
                            tool_runner=tools(), max_turns=20, env=ENV, project_memory="",
                            budget=Budget(tokens=9000), security=None,
                            **m10_config()))
    return normalise(tr.events, "/nonexistent")


def model_error():
    from core.model import ModelError

    class Broken(FakeModel):
        async def complete(self, *a, **k):
            from core.protocol import turn_index
            if turn_index(a[1]) >= 1:
                raise ModelError("server", RuntimeError("upstream 503"), [])
            return await super().complete(*a, **k)
    ws = _ws({"a.txt": "x\n"})
    return _run("read a", ws, Broken([says("", call("r1", "read_file", path="a.txt"))]),
                budget=Budget(tokens=None), security=None)


SCENARIOS = {f.__name__: f for f in (basic, bad_args_and_truncation, max_turns,
                                      stop_hook, compaction, model_error)}


def record() -> None:
    GOLDEN.parent.mkdir(parents=True, exist_ok=True)
    out = {name: f() for name, f in SCENARIOS.items()}
    GOLDEN.write_text(json.dumps(out, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
    for name, evs in out.items():
        print(f"  {name:28} {len(evs):3} events  ends {evs[-1]['type']}")


if __name__ == "__main__":
    if "--record" in sys.argv:
        record()
