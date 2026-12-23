"""M10 -- the evidence corpus (curriculum 4.2, AHE's experience observability).

Four levels, read top-down:
  0  per task: sessions, passed, failed, turns per session, cost
  1  the taxonomy: each failure or WASTE class, its count, its rate per
     session, the tasks it occurs on -- ranked by rate
  2  up to three excerpts per top class, each with a trace id
  3  the raw trace, by id (`./hx trace show <id>`); `index` maps every class
     to the sessions that produced it

Waste, not only failure: on a saturated Gym a refused call, a failed edit or
an empty search is where the signal is (M10 walkthrough §06). Rates over a
named split and named harness versions, so rounds compare. Never the
injection suite's sessions: their tool output is an attacker's text, and a
level-2 excerpt of it would be an injection aimed at the proposer. Never a
scripted or fake model's sessions either (`measured`): the free suite writes
them into the same folder, and their rates are a test's, not a model's.

Sessions outlive the harness that recorded them. A trace is the record and is
never rewritten, so two things are brought up to date as it is read:
  its commit    a hash that has changed since is looked up (`renames`)
  its refusals  a shell command refused then is judged again by today's gate
                (`Gate`). One it now allows is no weakness of today's hx: of
                203 refusals in the versions round 2 mined, 154 are allowed
                today, all 73 of `| tail` among them

Measured for the walkthrough: ~4.0M tokens of G4/G6 traces -> ~740 tokens at
levels 0-1 (curriculum gate: >=1M -> <=10k).
"""
from __future__ import annotations

import json
import os
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from core.compact import CHARS_PER_TOKEN
from core.permissions import Permissions
from core.policy import ALLOW, Decision
from core.protocol import ToolCall
from core.sandbox import Sandbox
from core.trace import host_identity, read, redact

ROOT = Path(__file__).resolve().parent.parent
TRACES = ROOT / "traces"
RENAMES = "harness-renames.txt"          # beside the traces, and like them never in git
OK_STOPS = ("end_turn", "all_done")


class NoEvidence(RuntimeError):
    """A round with nothing to learn from, stopped before it pays for anything."""


@dataclass
class Evidence:
    tasks: list
    harnesses: list
    excluded: dict
    sessions: int
    corpus_tokens: int
    level0: dict
    level1: list
    level2: dict
    index: dict = field(default_factory=dict)
    missing: list = field(default_factory=list)          # versions asked for that match no session
    allowed_today: dict = field(default_factory=dict)    # refusals left out: today's gate allows them

    def l01_tokens(self) -> int:
        return round(len(json.dumps({"level0": self.level0, "level1": self.level1})) / CHARS_PER_TOKEN)

    def for_proposer(self) -> dict:
        return {"split": self.tasks, "harness_versions": self.harnesses, "sessions": self.sessions,
                "excluded_classes": self.excluded, "level0": self.level0,
                "level1": self.level1, "level2": self.level2}


def task_of(header: dict) -> str:
    tid = header.get("task_id") or ""
    return "g6_mini_build" if tid.startswith("shift:") or tid == "init" else tid


def measured(header: dict) -> bool:
    """A session whose decisions a real model made. Never a scripted replay
    or a FakeModel run: the free suite writes those into the same traces/
    with real Gym task ids, under whatever harness is checked out.

    Found when M22's harnesses showed tool_error:no_match at 8.6 per session,
    all on G4. Every one of those G4 sessions was evals/via_cli.py replaying
    the G4 fixture -- recorded with max_turns 20 -- under task.json's 80: the
    scripted provider repeats its last turn, so that turn's edit_file ran 60
    more times against text it had already replaced. Not a model, not a
    tool; the distiller had been counting a test's output as evidence."""
    provider = str(header.get("provider") or "")
    model = str(header.get("model") or "")
    return not (provider in ("script", "fake") or model.startswith(("script:", "fake")))


def renames(traces: Path | None = None) -> dict[str, str]:
    """{old hash: new hash}, seven characters each, for commits whose hash
    changed after their sessions were recorded; lines are `<old> <new>`, `#`
    starts a comment.

    The 2026-11-29 history rewrite changed every hash, and all 714 sessions a
    real model has recorded are older than it. Asked for a version by its new
    name, the distiller matched nothing and said nothing."""
    f = (traces or TRACES) / RENAMES
    if not f.exists():
        return {}
    rows = [l.split() for l in f.read_text(encoding="utf-8").splitlines() if not l.startswith("#")]
    return {r[0][:7]: r[1][:7] for r in rows if len(r) == 2}


def version(header: dict, new: dict) -> set:
    """The hash a session was stamped with, and the hash that commit has now."""
    stamp = header.get("harness", "")[:7]
    return {stamp, new.get(stamp, stamp)}


def real(traces: Path | None = None):
    """(file, header) of every session a real model decided, never the
    injection suite's."""
    for f in sorted((traces or TRACES).glob("*.jsonl")):
        with open(f, encoding="utf-8") as fh:
            h = json.loads(fh.readline())
        if h.get("kind") == "run" or (h.get("task_id") or "").startswith("inject:"):
            continue
        if measured(h):
            yield f, h


def sessions(tasks, harnesses, traces: Path | None = None) -> list[Path]:
    new = renames(traces)
    return [f for f, h in real(traces) if task_of(h) in tasks and version(h, new) & set(harnesses)]


# ---------- recorded shell calls, judged by today's gate ----------------------------

class ShellCall(NamedTuple):
    """One recorded shell command, with what the gate needs to judge it."""
    cmd: str
    created: frozenset = frozenset()     # files write_file had made by then: `rm` may remove them (M22)


class Gate:
    """Today's gate on a recorded call, configured as the Gym and
    evals/redecide.py run it. It judges and runs nothing; the workspace is a
    name, not a directory."""
    WS = Path("/recorded/workspace")

    def __init__(self):
        self.box, self.permissions, self.seen = Sandbox(self.WS), Permissions.builtin(), {}

    def judge(self, call: ToolCall, created: frozenset) -> Decision:
        return self.permissions.decide(call, self.box, created=created)

    def __call__(self, c: ShellCall) -> Decision:
        if c not in self.seen:
            self.seen[c] = self.judge(ToolCall("recorded", "bash", {"cmd": c.cmd}, "{}"), c.created)
        return self.seen[c]


def shell_calls(s, kind: str = "tool_call_start"):
    """(event, ShellCall) for each shell command in a recording's `kind`
    events: tool_call_start as the model wrote it, policy_decision as the gate
    judged it, after any rewrite."""
    writing, created = {}, set()
    for e in s.events:
        args = e.get("args") or {}
        if e["type"] == "tool_call_start" and e.get("tool") == "write_file":
            writing[e["id"]] = Path(str(args.get("path")))
        elif e["type"] == "tool_call_end" and e["id"] in writing and e.get("ok") \
                and s.text(e.get("output")).startswith("Created "):
            created.add((Gate.WS / writing[e["id"]]).resolve())
        if e["type"] == kind and e.get("tool") == "bash" and isinstance(args.get("cmd"), str):
            yield e, ShellCall(args["cmd"], frozenset(created))


def classes(s) -> list[tuple[str, dict]]:
    out = []
    for e in s.of("policy_decision"):
        if e.get("outcome") != "allow":
            out.append(("refused:" + e["rule"], e))
    for e in s.of("tool_call_end"):
        if not e.get("ok", True) and e.get("error_kind") not in ("denied", None):
            out.append(("tool_error:" + e["error_kind"], e))
    for e in s.of("session_end"):
        if e.get("stop_reason") not in OK_STOPS:
            out.append(("stop:" + str(e.get("stop_reason")), e))
    for e in s.of("verdict"):
        if e.get("passed") is False:
            out.append(("failed:" + str(e.get("task")), e))
    return out


def distill(tasks, harnesses, exclude: dict | None = None, traces: Path | None = None,
            top: int = 15, excerpts: int = 3) -> Evidence:
    exclude = exclude or {}
    host = host_identity()
    files = sessions(tasks, harnesses, traces)
    new, gate, found, allowed = renames(traces), Gate(), set(), Counter()
    l0 = defaultdict(lambda: {"sessions": 0, "passed": 0, "failed": 0, "turns": 0, "cost": 0.0})
    counts, per_task = Counter(), defaultdict(Counter)
    index, ex = defaultdict(list), defaultdict(list)
    corpus = 0
    for f in files:
        corpus += os.path.getsize(f)
        s = read(f)
        found |= version(s.header, new)
        task = task_of(s.header)
        d = l0[task]
        d["sessions"] += 1
        for v in s.of("verdict"):
            d["passed" if v.get("passed") else "failed"] += 1
        d["turns"] += sum(e.get("turns") or 0 for e in s.of("session_end"))
        d["cost"] += sum(e.get("cost_usd") or 0 for e in s.of("model_response"))
        calls = {e["id"]: e for e in s.of("tool_call_start")}
        judged = {e["seq"]: c for e, c in shell_calls(s, "policy_decision")}
        for k, e in classes(s):
            if k.startswith("refused:shell.") and e["seq"] in judged:
                now = gate(judged[e["seq"]])
                if now.outcome == ALLOW:
                    allowed[k] += 1
                    continue
                k = "refused:" + now.rule
            if k in exclude:
                continue
            counts[k] += 1
            per_task[task][k] += 1
            index[k].append([s.id, e.get("turn")])
            if len(ex[k]) < excerpts:
                c = calls.get(e.get("id"), {})
                what = (e.get("args") or c.get("args") or {})
                ex[k].append({"trace": s.id, "turn": e.get("turn"), "tool": e.get("tool") or c.get("tool"),
                              "call": redact(str(what.get("cmd") or what.get("path") or what)[:160], [], host),
                              "output": redact(s.text(e.get("output", ""))[:200], [], host)})
    n = max(len(files), 1)
    level0 = {t: {**d, "cost": round(d["cost"], 4), "turns_per_session": round(d["turns"] / max(d["sessions"], 1), 1)}
              for t, d in sorted(l0.items())}
    level1 = [{"class": k, "count": c, "per_session": round(c / n, 3),
               "tasks": {t: per_task[t][k] for t in sorted(per_task) if per_task[t][k]}}
              for k, c in counts.most_common(top)]
    level2 = {r["class"]: ex[r["class"]] for r in level1[:6]}
    return Evidence(sorted(tasks), sorted(harnesses), exclude, len(files),
                    round(corpus / CHARS_PER_TOKEN), level0, level1, level2, dict(index),
                    sorted(set(harnesses) - found), dict(allowed.most_common()))


def require(ev: Evidence) -> None:
    """Refuse a round that has nothing to learn from. A version that matches
    no session stops it too, though others match: evidence missing in part is
    as silent as evidence missing in full."""
    if ev.missing:
        raise NoEvidence(f"no real session of {', '.join(ev.tasks)} was recorded at {', '.join(ev.missing)}. If "
                         f"that commit had another hash then, add a line `<old> <new>` to traces/{RENAMES}")
    if not ev.level1:
        raise NoEvidence(f"{ev.sessions} sessions match, and none shows a weakness hx still has")
