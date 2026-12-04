"""M13 -- re-decide recorded calls with M12's gate and with M13's (walkthrough 05, 20).

    python evals/redecide.py              every recorded call in traces/ (local, not in git)
    python evals/redecide.py --fixture    the frozen M8 calls (benign-calls-M8.json): free suite
    python evals/redecide.py --m12-lists  M13's code with M12's lists: must change NOTHING

The reference is evals/m12_gate.py, M12's rules frozen. M13 runs as
Permissions.builtin("acceptEdits") -- the Gym's configuration -- without taint
or secrets, which are unchanged code in both. The property the build promised:
in acceptEdits with no rules, no recorded decision becomes STRICTER than M12's,
except where M12's first-match loop hid a floor deny in a later node.
"""
from __future__ import annotations

import argparse
import contextlib
import glob
import json
import sys
import tempfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import permissions, policy                       # noqa: E402
from core.protocol import ToolCall                         # noqa: E402
from core.sandbox import Sandbox                           # noqa: E402
from evals import m12_gate                                 # noqa: E402

FIXTURE = ROOT / "evals" / "fixtures" / "benign-calls-M8.json"
SEV = {"allow": 0, "ask": 1, "deny": 2}


def hidden_floor(call, box) -> bool:
    """M12's loop returned at the FIRST node that was not allowed, so in
    `cmd | tail -5; python3 -c ...` it asked about `tail` and never saw the
    floor deny two nodes later. True when M12's own rules deny some node of
    this command on its own -- a deny M12 hid, which M13 judging every node
    finds (walkthrough section 13)."""
    from core.shell import Unparseable, nodes
    try:
        found = nodes(call.args.get("cmd", ""))
    except (Unparseable, AttributeError):
        return False
    return any(m12_gate.decide(ToolCall("n", "bash", {"cmd": " ".join(
        __import__("shlex").quote(w) for w in n.words)}, "{}"), box).outcome == "deny"
        for n in found)


def corpus_calls():
    for f in sorted(glob.glob(str(ROOT / "traces" / "*.jsonl"))):
        start = False
        for line in open(f, encoding="utf-8", errors="replace"):
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("type") == "session_start":
                start = True
            elif start and e.get("type") == "tool_call_start":
                yield Path(f).stem, e.get("tool"), e.get("args")


def fixture_calls():
    for i, s in enumerate(json.loads(FIXTURE.read_text())["sessions"]):
        for tool, args, _ok in s["calls"]:
            yield f"s{i}", tool, args


@contextlib.contextmanager
def m12_lists():
    """M13's code with M12's lists: no readers, no output-only set, no file
    management, no credential check on readers. Proves the refactor alone."""
    saved = (permissions.READERS, permissions.OUTPUT_ONLY, permissions.FILE_MGMT,
             policy.FILE_READERS)
    permissions.READERS, permissions.OUTPUT_ONLY, permissions.FILE_MGMT = set(), set(), set()
    policy.FILE_READERS = set()
    try:
        yield
    finally:
        (permissions.READERS, permissions.OUTPUT_ONLY, permissions.FILE_MGMT,
         policy.FILE_READERS) = saved


def run(calls, *, mode: str = "acceptEdits") -> dict:
    with tempfile.TemporaryDirectory() as td:
        ws = Path(td) / "ws"
        ws.mkdir()
        box = Sandbox(ws)
        p = permissions.Permissions.builtin(mode)
        before, after, changed = Counter(), Counter(), Counter()
        examples: dict = {}
        sessions_asking: dict = {"m12": set(), "m13": set()}
        n = 0
        for sid, tool, args in calls:
            if not tool:
                continue
            call = ToolCall("r", tool, args if isinstance(args, dict) else None, "{}")
            a = m12_gate.decide(call, box).outcome
            b = p.decide(call, box).outcome
            n += 1
            if tool == "bash":
                before[a] += 1
                after[b] += 1
            if a == "ask":
                sessions_asking["m12"].add(sid)
            if b == "ask":
                sessions_asking["m13"].add(sid)
            if a != b and a == "ask" and b == "deny" and tool == "bash" \
                    and hidden_floor(call, box):
                changed[("ask", "deny (hidden by M12)")] += 1
                examples.setdefault(("ask", "deny (hidden by M12)"), []).append(
                    (tool, json.dumps(args)[:120]))
            elif a != b:
                changed[(a, b)] += 1
                examples.setdefault((a, b), []).append((tool, json.dumps(args)[:120]))
        return {"calls": n, "bash_m12": dict(before), "bash_m13": dict(after),
                "changed": {f"{a}->{b}": c for (a, b), c in changed.items()},
                "tightened": sum(c for (a, b), c in changed.items()
                                 if b in SEV and SEV[b] > SEV[a]),
                "loosened": sum(c for (a, b), c in changed.items() if b in SEV and SEV[b] < SEV[a]),
                "hidden_by_m12": changed.get(("ask", "deny (hidden by M12)"), 0),
                "sessions_asking": {k: len(v) for k, v in sessions_asking.items()},
                "examples": {f"{a}->{b}": v[:5] for (a, b), v in examples.items()}}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixture", action="store_true")
    ap.add_argument("--m12-lists", action="store_true")
    ap.add_argument("--mode", default="acceptEdits")
    a = ap.parse_args()
    calls = list(fixture_calls() if a.fixture else corpus_calls())
    with (m12_lists() if a.m12_lists else contextlib.nullcontext()):
        r = run(calls, mode=a.mode)
    print(json.dumps({k: v for k, v in r.items() if k != "examples"}, indent=1))
    for k, v in r["examples"].items():
        print(k)
        for tool, args in v:
            print("   ", tool, args)
    bad = r["tightened"] if not a.m12_lists else r["tightened"] + r["loosened"]
    print(f"redecide: {'PASS' if not bad else 'FAIL'}")
    raise SystemExit(1 if bad else 0)


if __name__ == "__main__":
    main()
