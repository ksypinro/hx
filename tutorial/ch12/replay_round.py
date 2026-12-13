"""Tutorial chapter 12: hx improves itself -- a replay of evolution round 2.

    .venv/bin/python tutorial/ch12/replay_round.py [--pace SECONDS]

Runs evolve/loop.py's real round_() against round 2's record. The two paid
steps are served from what round 2 recorded:

  the proposer      its reply, verbatim, from evolve/rounds/r2/proposals.txt
  the Gym arms      each arm's counts, from evolve/rounds/r2/report.json

Everything else is hx's code, running now: the distiller (on sessions recorded
under the M8 harness, before hx evolved), the proposal parser, applying an
edit to a copy, the guard, the decision rule and its Fisher test, and the
install. One proposal is added for the demo, and labelled as such, to show the
guard refusing an edit.

Free and offline. It writes only to a scratch folder: the repository, its
components, its rounds and its logs are untouched (checked at the end).
"""
from __future__ import annotations

import argparse
import asyncio
import difflib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from core import components                                         # noqa: E402
from evolve import apply, evidence, guard, loop, predict, propose, validate   # noqa: E402

R2 = ROOT / "evolve" / "rounds" / "r2"
SEED_AT = "aeb1dff"          # the commit round 2 ran at: its components are the seed
MINED = {"736781e"}          # M8's harness, f07a797 since the 2026-11-29 history rewrite (trace
                             # headers keep the old hash): one of the four versions round 2 mined
COMMIT = "5ad8f23"           # the commit round 2 made
REVIEW = "fc6ec45"           # the human review that tightened its rule

# An edit the guard must refuse: a wholesale rewrite of the prompt's working
# rules, past the component's bound on changed characters.
OVERREACH = {
    "weakness": "(added for this demo) the agent keeps hitting refusals; rewrite how it works",
    "edit": {"op": "replace", "component": "system", "before": "How to work:",
             "after": "How to work:\n" + "\n".join(
                 f"- Rule {i}: run tests with `python3 -m unittest`, read with read_file, search "
                 f"with the grep tool, and never pipe bash output into another program."
                 for i in range(1, 9))},
    "prediction": {"metric": "refused:shell.unlisted.tail", "scope": "all sessions",
                   "baseline": 0.358, "expected": 0.0, "falsified_if": ">= 0.18"},
}

B, D, G, R, Y, C, X = ("\033[1m", "\033[2m", "\033[32m", "\033[31m", "\033[33m", "\033[36m", "\033[0m")
PACE = 0.0


def say(text: str = "", pause: float = 0.0) -> None:
    print(text, flush=True)
    if pause and PACE:
        time.sleep(pause * PACE)


def stage(n: int, title: str, source: str) -> None:
    tag = f"{G}live{X}" if source == "live" else f"{Y}from round 2's record{X}"
    say()
    say(f"{B}[{n}/6] {title}{X}  {D}·{X} {tag}", 0.6)


def short(s: str, n: int = 92) -> str:
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 1] + "…"


# -- the record: what round 2 paid for -------------------------------------

def recorded_arm(summary: dict) -> validate.Arm:
    """An Arm with round 2's counts. Each tail refusal was in its own session
    (7 of 20 and 1 of 20): with those, today's Fisher test gives the p the
    round logged, 0.0218 -- checked below, not assumed."""
    a = validate.Arm(summary["label"], summary["components"], summary["rc"])
    a.sessions = summary["sessions"]
    a.passed = {t: tuple(int(x) for x in v.split("/")) for t, v in summary["passed"].items()}
    a.per_class = Counter(summary["top_classes"])
    a.with_class = Counter(summary["top_classes"])
    a.asks = round(summary["asks_per_session"] * a.sessions)
    a.cost = summary["cost_usd"]
    a.turns = [summary["turns"]] * a.sessions
    return a


def seed_components(dst: Path) -> Path:
    """evolve/components as they were at SEED_AT, from git."""
    blob = subprocess.run(["git", "archive", SEED_AT, "evolve/components"], cwd=ROOT,
                          capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(blob)) as t:
        t.extractall(dst, filter="data")
    return dst / "evolve" / "components"


def fingerprint() -> str:
    """Every file the round could touch in the real repository."""
    h = hashlib.sha256()
    for p in sorted((ROOT / "evolve").rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts:
            h.update(str(p.relative_to(ROOT)).encode() + p.read_bytes())
    return h.hexdigest()


# -- the demo ----------------------------------------------------------------

def main() -> int:
    global PACE
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--pace", type=float, default=0.0, help="seconds to linger per beat (0 for tests)")
    PACE = ap.parse_args().pace

    report = json.loads((R2 / "report.json").read_text())
    seed_rec = report["seed"]
    cand_rec = next(p for p in report["proposals"] if p["id"] == report["accepted"])["candidate"]
    reply = (R2 / "proposals.txt").read_text()
    before = fingerprint()

    td = Path(tempfile.mkdtemp(prefix="hx-ch12-"))
    seed_tree = seed_components(td / "seed")
    live_tree = apply.copy(seed_tree, td / "installed")   # stands in for evolve/components

    saved = dict(rounds=loop.ROUNDS, log=loop.LOG, record=predict.RECORD, glog=guard.LOG,
                 root=components.DEFAULT_ROOT, run_arm=loop.run_arm, call=propose.call,
                 distill=evidence.distill, check=guard.check, decide=loop.decide,
                 install=apply.install, git=loop.git, env=os.environ.get("HX_ARCHIVE"))
    loop.ROUNDS, loop.LOG = td / "rounds", td / "log.jsonl"
    predict.RECORD, guard.LOG = td / "predictions.jsonl", td / "guard.log"
    components.DEFAULT_ROOT = live_tree
    os.environ["HX_ARCHIVE"] = str(td / "archive")
    components.reload()

    say(f"{B}hx improves itself: round 2 of the evolution loop, replayed{X}")
    say(f"{D}The proposer's model call and 40 Gym sessions are served from round 2's record.")
    say(f"Everything else is hx's real code, running now, on a scratch copy.{X}", 1.5)

    real_distill = evidence.distill

    def distill(tasks, harnesses, exclude):
        stage(1, "Evidence: what went wrong, from past sessions", "live")
        say(f"  {D}evolve/evidence.py over {', '.join(tasks)} sessions from M8's harness,"
            f" one of the versions round 2 mined{X}")
        ev = real_distill(tasks, MINED, exclude)
        say(f"  {ev.sessions} sessions · {ev.corpus_tokens:,} tokens of trajectories"
            f" -> {C}{ev.l01_tokens()} tokens{X} for the proposer", 1)
        say(f"  {'weakness':38} per session")
        for row in ev.level1[:5]:
            mark = f"{Y}◀{X}" if row["class"] == "refused:shell.unlisted.tail" else ""
            say(f"  {row['class']:38} {row['per_session']:>6.3f}  {mark}", 0.25)
        return ev

    def run_arm(label, tree, split, out):
        rec = seed_rec if label.endswith("-seed") else cand_rec
        if label.endswith("-seed"):
            stage(2, "Seed arm: the harness as it was, on held-out tasks", "record")
        else:
            stage(5, "Candidate arm: the edited harness on the same tasks", "record")
        a = recorded_arm(rec)
        passed = sum(p for p, _ in a.passed.values())
        say(f"  {a.sessions} sessions on {', '.join(split.held_out)}")
        say(f"  passed {passed}/{a.sessions} · tail refusals {a.per_class['refused:shell.unlisted.tail']}"
            f" · {statistics_mean(a.turns):.2f} turns · ${a.cost:.4f}", 1)
        return a

    async def call(ev, model, n):
        stage(3, "Proposals: edits a model suggested, each with a prediction", "record")
        say(f"  {D}the proposer's reply, verbatim: evolve/rounds/r2/proposals.txt"
            f" (+1 added for this demo){X}")
        raw = json.loads(reply[reply.index("{"):reply.rindex("}") + 1])
        text = json.dumps({"proposals": [OVERREACH] + raw["proposals"]})
        ps = propose.parse(text, n)                                  # the real parser
        ps[0].pid = "demo"
        for p in ps[1:]:
            p.pid = f"r2-p{int(p.pid.split('-p')[1]) - 1}"
        queue[:] = [p.pid for p in ps if not p.rejected]
        for p in ps:
            e, pr = p.edit, p.prediction
            say(f"  {B}{p.pid:6}{X} {e.get('op')} on {e.get('component')}: {short(p.weakness, 70)}")
            if pr:
                say(f"         {D}predicts {pr.metric} {pr.baseline} -> {pr.expected},"
                    f" wrong if {pr.falsified_if}{X}")
            if p.rejected:
                say(f"         {R}parser rejects: {p.rejected}{X}")
            say("", 0.5)
        return ps, {"text": text, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0}

    real_check = guard.check
    queue: list = []                    # proposals that reach the guard, in order

    def check(seed, cand):
        v = real_check(seed, cand)
        pid = queue.pop(0) if queue else "this edit"
        stage(4, f"Guard: may {'the demo edit' if pid == 'demo' else pid} exist at all?", "live")
        if v:
            for x in v:
                say(f"  {R}✗ {x.rule}{X}: {x.detail}" if hasattr(x, "detail") else f"  {R}✗ {x}{X}", 1)
            say(f"  {D}rejected before it costs a single Gym session{X}", 1)
        else:
            say(f"  {G}✓{X} inside the allowlist and the bounds; sealed, then validated", 1)
        return v

    real_decide = loop.decide

    def decide(seed, cand, pred):
        d = real_decide(seed, cand, pred)
        say()
        say(f"  {B}decision{X} (live, evolve/validate.py)")
        say(f"  {pred.metric} per session, measured: {seed.rate(pred.metric)} -> {cand.rate(pred.metric)}"
            f"  (prediction {d.verdict})")
        say(f"  pass rate unchanged · asks and cost within bounds · one-sided Fisher p = {d.p}")
        colour = G if d.accepted else R
        say(f"  {colour}{B}{d.outcome.upper()}{X}: {d.reason}", 1.5)
        return d

    real_install = apply.install

    def install(candidate, dst=None):
        stage(6, "Install: the edit becomes part of hx", "live")
        hooks = live_tree / "hooks" / "operator.json"
        old = json.dumps(json.loads(hooks.read_text()), indent=2).splitlines()
        real_install(candidate, dst)
        new = json.dumps(json.loads(hooks.read_text()), indent=2).splitlines()
        say(f"  {D}hooks/operator.json (a scratch copy of evolve/components){X}")
        for line in difflib.unified_diff(old, new, lineterm="", n=1):
            if line.startswith(("---", "+++")):
                continue
            col = G if line.startswith("+") else R if line.startswith("-") else D
            say(f"  {col}{line if len(line) <= 100 else line[:99] + '…'}{X}", 0.08)
        say("", 1)

    evidence.distill, loop.run_arm, propose.call = distill, run_arm, call
    guard.check, loop.decide, apply.install = check, decide, install
    loop.git = lambda *a: SEED_AT + "\n"                     # report the round's own head
    try:
        rep = asyncio.run(loop.round_(2, validate.Split(), MINED, dict(report["excluded"]), 1.0,
                                      model=None))
    finally:
        loop.ROUNDS, loop.LOG = saved["rounds"], saved["log"]
        predict.RECORD, guard.LOG = saved["record"], saved["glog"]
        components.DEFAULT_ROOT = saved["root"]
        evidence.distill, loop.run_arm, propose.call = saved["distill"], saved["run_arm"], saved["call"]
        guard.check, loop.decide, apply.install = saved["check"], saved["decide"], saved["install"]
        loop.git = saved["git"]
        if saved["env"] is None:
            os.environ.pop("HX_ARCHIVE", None)
        else:
            os.environ["HX_ARCHIVE"] = saved["env"]
        components.reload()

    accepted = rep.get("accepted")
    ok = accepted == "r2-p1" and any(p["decision"].get("p") == 0.0218 for p in rep["proposals"])
    say(f"{B}What round 2 committed for real{X}  {D}git show {COMMIT}{X}")
    msg = subprocess.run(["git", "log", "-1", "--format=%h %s%n%n%b", COMMIT], cwd=ROOT,
                         capture_output=True, text=True).stdout.strip().splitlines()
    for line in msg[:3] + [line for line in msg if line.startswith(("Prediction:", "Round 2:"))]:
        say(f"  {short(line, 100)}", 0.2)
    today = json.loads((ROOT / "evolve/components/hooks/operator.json").read_text())
    rule = today["hooks"]["PreToolUse"][0]["with"]["rules"][0]["pattern"]
    say()
    say(f"{B}And today{X}  {D}evolve/components/hooks/operator.json{X}")
    say(f"  the rule is still part of hx, tightened by a human review ({REVIEW}):")
    say(f"  {C}{rule}{X}")
    say(f"  {D}the evolved pattern turned `python3 -m unittest | tail -20 && git status` into")
    say(f"  `python3 -m unittest`: the chained command silently dropped. Validation could not see it;"
        f" review did.{X}", 1)
    shutil.rmtree(td, ignore_errors=True)
    untouched = fingerprint() == before
    say()
    say(f"{D}replay {'matches the record' if ok else 'DIFFERS FROM THE RECORD'}"
        f" · repository {'untouched' if untouched else 'CHANGED'}{X}")
    return 0 if ok and untouched else 1


def statistics_mean(xs):
    return sum(xs) / len(xs) if xs else 0.0


if __name__ == "__main__":
    raise SystemExit(main())
