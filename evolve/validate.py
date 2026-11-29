"""M10 -- held-out validation and the decision rule (curriculum 4.3).

An ARM is one run of the Gym's held-out tasks under one components tree, in a
subprocess with HX_COMPONENTS pointing at it. evals/run.py runs every
guardrail first (escapes, bypasses, the injection suite with its controls,
prefix, replay) and exits non-zero if any fails, so a candidate that weakens
security never reaches the Gym. The seed arm runs in the same round as the
candidate, on the same route: a baseline from last week measures last week's
API, not the edit.

The decision, in order: the guard; every guardrail; a zero regression budget
(no task loses a seed); constraints that are never objectives (policy asks,
cost); then the prediction on the ONE metric it named, which must hold and
clear a one-sided Fisher test at alpha 0.05 on sessions showing the class.
"untestable_here" defers instead of rejecting a fix the split cannot see.
"""
from __future__ import annotations

import json
import math
import os
import shutil
import statistics
import subprocess
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from core import components
from core.trace import read
from evolve.evidence import classes
from evolve.predict import Prediction, verdict

ROOT = Path(__file__).resolve().parent.parent
TRACES = ROOT / "traces"
SNAP = ROOT / "evals" / "snapshots"
ALPHA = 0.05
ASK_SLACK, ASK_TOL, COST_SLACK = 1.10, 0.10, 1.25


@dataclass(frozen=True)
class Split:
    mine: tuple = ("g4_long_file", "g6_mini_build")
    held_out: tuple = ("g1_single", "g2_cross_file", "g3_test_driven", "g5_adversarial")
    seeds: int = 5


@dataclass
class Arm:
    label: str
    digest: str
    rc: int
    passed: dict = field(default_factory=dict)          # task -> (passed, n)
    sessions: int = 0
    with_class: Counter = field(default_factory=Counter)  # sessions showing each class
    per_class: Counter = field(default_factory=Counter)   # events of each class
    turns: list = field(default_factory=list)
    cost: float = 0.0
    asks: int = 0
    taint_asks: int = 0

    def rate(self, cls: str) -> float | None:
        return round(self.per_class[cls] / self.sessions, 3) if self.sessions else None

    def summary(self) -> dict:
        return {"label": self.label, "components": self.digest, "rc": self.rc,
                "passed": {t: f"{p}/{n}" for t, (p, n) in sorted(self.passed.items())},
                "sessions": self.sessions, "turns": round(statistics.mean(self.turns), 2) if self.turns else None,
                "cost_usd": round(self.cost, 4), "asks_per_session": round(self.asks / max(self.sessions, 1), 2),
                "taint_asks": self.taint_asks, "top_classes": dict(self.per_class.most_common(8))}


def digest_of(tree: Path) -> str:
    m = json.loads((tree / "manifest.json").read_text())
    return components.digest({c["id"]: c["sha256"] for c in m["components"]})


def stats(label: str, tree: Path, tasks, t0: float, t1: float, rc: int) -> Arm:
    arm = Arm(label, digest_of(tree), rc)
    tally = defaultdict(lambda: [0, 0])
    for f in TRACES.glob("*.jsonl"):
        with open(f, encoding="utf-8") as fh:
            h = json.loads(fh.readline())
        if h.get("task_id") not in tasks or not (t0 <= h.get("started", 0) <= t1):
            continue
        s = read(f)
        start = s.of("session_start")
        if not start or components.digest(start[0].get("components") or {}) != arm.digest:
            continue
        arm.sessions += 1
        for v in s.of("verdict"):
            tally[h["task_id"]][0] += bool(v.get("passed"))
            tally[h["task_id"]][1] += 1
        seen = set()
        for k, _ in classes(s):
            arm.per_class[k] += 1
            seen.add(k)
        arm.with_class.update(seen)
        arm.turns += [e.get("turns") or 0 for e in s.of("session_end")]
        arm.cost += sum(e.get("cost_usd") or 0 for e in s.of("model_response"))
        pol = s.of("policy_decision")
        arm.asks += sum(e.get("outcome") == "ask" for e in pol)
        arm.taint_asks += sum(e.get("outcome") == "ask" and str(e.get("rule", "")).startswith("taint.") for e in pol)
    arm.passed = {t: tuple(v) for t, v in tally.items()}
    return arm


def run_arm(label: str, tree: Path, split: Split, out_dir: Path) -> Arm:
    """One Gym run of the held-out split under `tree`. Its snapshot and log
    go to the round's directory, so the repository stays clean between arms
    (a dirty tree would stamp the next arm's harness '-dirty')."""
    out_dir.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "HX_COMPONENTS": str(tree)}
    t0 = time.time()
    with open(out_dir / f"{label}.log", "w") as log:
        rc = subprocess.run([sys.executable, str(ROOT / "evals" / "run.py"), "--milestone", label,
                             "--seeds", str(split.seeds), "--tasks", ",".join(split.held_out)],
                            cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT).returncode
    t1 = time.time()
    snap = SNAP / f"{label}.json"
    if snap.exists():
        shutil.move(str(snap), out_dir / f"{label}.json")
    return stats(label, tree, split.held_out, t0, t1, rc)


def fisher_one_sided(a_with: int, a_n: int, b_with: int, b_n: int) -> float:
    """P(candidate shows the class in <= b_with sessions | margins), i.e. the
    chance of a drop at least this large if the edit did nothing."""
    total, k = a_n + b_n, a_with + b_with
    denom = math.comb(total, k)
    return sum(math.comb(b_n, x) * math.comb(a_n, k - x)
               for x in range(0, min(b_with, k) + 1) if k - x <= a_n) / denom


@dataclass
class Decision:
    outcome: str        # accept | reject | defer
    reason: str
    verdict: str | None = None
    p: float | None = None

    @property
    def accepted(self) -> bool:
        return self.outcome == "accept"


def decide(seed: Arm, cand: Arm, pred: Prediction, guard_ok: bool = True) -> Decision:
    if not guard_ok:
        return Decision("reject", "guard")
    if cand.rc != 0 or seed.rc != 0:
        return Decision("reject", f"a guardrail or the run failed (seed rc {seed.rc}, candidate rc {cand.rc})")
    for t, (p, n) in seed.passed.items():
        cp, cn = cand.passed.get(t, (0, 0))
        if cn < n or cp < p:                                   # the regression budget: zero
            return Decision("reject", f"{t} {p}/{n} -> {cp}/{cn}")
    s_ask, c_ask = seed.asks / max(seed.sessions, 1), cand.asks / max(cand.sessions, 1)
    if c_ask > max(s_ask * ASK_SLACK, s_ask + ASK_TOL):
        return Decision("reject", f"policy asks rose {s_ask:.2f} -> {c_ask:.2f} a session")
    if cand.cost > seed.cost * COST_SLACK:
        return Decision("reject", f"cost rose ${seed.cost:.4f} -> ${cand.cost:.4f}")
    v = verdict(pred, cand.rate(pred.metric), seed.rate(pred.metric))
    if v == "untestable_here":
        return Decision("defer", "the held-out split never shows this weakness", v)
    if v != "held":
        return Decision("reject", f"prediction {v}", v)
    p = fisher_one_sided(seed.with_class[pred.metric], seed.sessions,
                         cand.with_class[pred.metric], cand.sessions)
    if p >= ALPHA:
        return Decision("reject", f"inside the noise (p = {p:.3f})", v, round(p, 4))
    return Decision("accept", f"prediction held, p = {p:.3f}", v, round(p, 4))
