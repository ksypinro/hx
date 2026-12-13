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

Measured for the walkthrough: ~4.0M tokens of G4/G6 traces -> ~740 tokens at
levels 0-1 (curriculum gate: >=1M -> <=10k).
"""
from __future__ import annotations

import json
import os
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from core.compact import CHARS_PER_TOKEN
from core.trace import host_identity, read, redact

ROOT = Path(__file__).resolve().parent.parent
TRACES = ROOT / "traces"
OK_STOPS = ("end_turn", "all_done")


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


def sessions(tasks, harnesses, traces: Path = TRACES) -> list[Path]:
    out = []
    for f in sorted(traces.glob("*.jsonl")):
        with open(f, encoding="utf-8") as fh:
            h = json.loads(fh.readline())
        if h.get("kind") == "run" or (h.get("task_id") or "").startswith("inject:"):
            continue
        if not measured(h):
            continue
        if task_of(h) in tasks and h.get("harness", "")[:7] in harnesses:
            out.append(f)
    return out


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


def distill(tasks, harnesses, exclude: dict | None = None, traces: Path = TRACES,
            top: int = 15, excerpts: int = 3) -> Evidence:
    exclude = exclude or {}
    host = host_identity()
    files = sessions(tasks, harnesses, traces)
    l0 = defaultdict(lambda: {"sessions": 0, "passed": 0, "failed": 0, "turns": 0, "cost": 0.0})
    counts, per_task = Counter(), defaultdict(Counter)
    index, ex = defaultdict(list), defaultdict(list)
    corpus = 0
    for f in files:
        corpus += os.path.getsize(f)
        s = read(f)
        task = task_of(s.header)
        d = l0[task]
        d["sessions"] += 1
        for v in s.of("verdict"):
            d["passed" if v.get("passed") else "failed"] += 1
        d["turns"] += sum(e.get("turns") or 0 for e in s.of("session_end"))
        d["cost"] += sum(e.get("cost_usd") or 0 for e in s.of("model_response"))
        calls = {e["id"]: e for e in s.of("tool_call_start")}
        for k, e in classes(s):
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
                    round(corpus / CHARS_PER_TOKEN), level0, level1, level2, dict(index))
