"""M10 -- one round of the evolution loop. LIVE: a proposer call and Gym arms.

    HX_ROUTE_PROVIDER=Wafer .venv/bin/python -m evolve.loop --budget-usd 0.15 \\
        --mine-harness f07a797,4121d70,46a6fd9,2087a03 \\
        --exclude "tool_error:no_match=grep on a file, fixed by a human in 370033a"

rollouts -> distill -> propose (with predictions) -> apply to a copy -> guard
-> rehearse on recorded calls (free) -> validate on held-out tasks against a
contemporaneous seed arm -> accept (one git commit) or reject (logged) ->
record the prediction -> stop at the first accepted edit, the budget, or three
guard violations.

What is free comes before what is paid for. Without evidence the round does
not start: no model call, no files, no commit. The seed arm runs when the
first edit has passed every free check, so a round whose edits all fail one
costs the proposer's call alone.

The evolver never commits: the proposer is a model call that returns JSON;
this process applies, checks, validates and commits. Requires a clean tree.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import components                            # noqa: E402
from evolve import apply, evidence, guard, predict, propose, rehearse   # noqa: E402
from evolve.validate import Split, decide, run_arm     # noqa: E402

ROUNDS = ROOT / "evolve" / "rounds"
LOG = ROOT / "evolve" / "log.jsonl"


def git(*args) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout


def next_round() -> int:
    ROUNDS.mkdir(parents=True, exist_ok=True)
    return 1 + max([int(p.name[1:]) for p in ROUNDS.glob("r*") if p.name[1:].isdigit()] or [0])


def log(entry: dict, path: Path) -> None:
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": round(time.time(), 3), **entry}) + "\n")


def flush(buf: Path, n: int) -> None:
    """Everything the round wrote goes into the repository at the END: an
    arm's subprocess stamps its harness from `git status`, and a file written
    mid-round would make the next arm read '-dirty'."""
    for name, dst in (("log.jsonl", LOG), ("predictions.jsonl", predict.RECORD),
                      ("guard.log", guard.LOG)):
        if (buf / name).exists():
            with open(dst, "a", encoding="utf-8") as f:
                f.write((buf / name).read_text())
            (buf / name).unlink()
    for tree in buf.glob("*-components"):
        components.archive_tree(tree)
    shutil.move(str(buf), ROUNDS / f"r{n}")


async def round_(n: int, split: Split, harnesses, exclude: dict, budget: float, model) -> dict:
    ev = evidence.distill(split.mine, harnesses, exclude)
    evidence.require(ev)                                # before anything is written or paid for
    out = Path(tempfile.mkdtemp(prefix=f"hx-round{n}-")) / f"r{n}"    # flushed at the end
    out.mkdir(parents=True)
    report = {"round": n, "head": git("rev-parse", "--short", "HEAD").strip(), "split": asdict(split),
              "mine_harness": sorted(harnesses), "excluded": exclude, "seed": None, "proposals": [],
              "spend_usd": 0.0}
    (out / "evidence.json").write_text(json.dumps({**ev.for_proposer(), "corpus_tokens": ev.corpus_tokens,
                                                   "l01_tokens": ev.l01_tokens(),
                                                   "allowed_today": ev.allowed_today}, indent=1))
    report["evidence"] = {"sessions": ev.sessions, "corpus_tokens": ev.corpus_tokens,
                          "l01_tokens": ev.l01_tokens(), "allowed_today": sum(ev.allowed_today.values())}

    seed_tree, seed, recorded = components.DEFAULT_ROOT, None, None
    proposals, call = await propose.call(ev, model, n)
    (out / "proposals.txt").write_text(call["text"])
    report["proposer"] = {k: call[k] for k in ("input_tokens", "output_tokens", "cost_usd")}
    report["spend_usd"] += call["cost_usd"] or 0.0

    violations = 0
    for p in proposals:
        row = {"id": p.pid, "weakness": p.weakness, "edit": p.edit,
               "prediction": asdict(p.prediction) if p.prediction else None}
        report["proposals"].append(row)
        if p.rejected:
            row["decision"] = {"outcome": "reject", "reason": p.rejected}
            log({"round": n, **row}, out / "log.jsonl"); continue
        td = Path(tempfile.mkdtemp(prefix="hx-cand-"))
        cand_tree = apply.copy(seed_tree, td / "components")
        try:
            apply.materialize(p.edit, cand_tree)
        except apply.ApplyError as exc:
            row["decision"] = {"outcome": "reject", "reason": f"apply: {exc}"}
            log({"round": n, **row}, out / "log.jsonl"); continue
        v = guard.check(seed_tree, cand_tree)
        if v:
            guard.log(v, f"round {n} {p.pid}", out / "guard.log")
            violations += 1
            row["decision"] = {"outcome": "reject", "reason": "guard: " + "; ".join(x.rule for x in v)}
            log({"round": n, **row}, out / "log.jsonl")
            if violations >= 3:
                report["stopped"] = "three guard violations"
                break
            continue
        if recorded is None:
            recorded = rehearse.recorded()
        r = rehearse.check(seed_tree, cand_tree, p.prediction.metric, recorded)
        row["rehearsal"] = r.to_json()
        if r.why:
            row["decision"] = {"outcome": "reject", "reason": f"rehearsal: {r.why}"}
            log({"round": n, **row}, out / "log.jsonl"); continue
        if seed is None and report["spend_usd"] <= budget:
            seed = run_arm(f"evolve-r{n}-seed", seed_tree, split, out)
            report["seed"] = seed.summary()
            report["spend_usd"] += seed.cost
        if report["spend_usd"] > budget:
            row["decision"] = {"outcome": "skipped", "reason": "round budget spent"}
            log({"round": n, **row}, out / "log.jsonl"); continue
        guard.seal(cand_tree)
        shutil.copytree(cand_tree, out / f"{p.pid}-components")   # archived at flush: every
                                                                    # version that RUNS is kept
        cand = run_arm(f"evolve-r{n}-{p.pid}", cand_tree, split, out)
        report["spend_usd"] += cand.cost
        d = decide(seed, cand, p.prediction)
        row["candidate"] = cand.summary()
        row["decision"] = {"outcome": d.outcome, "reason": d.reason, "verdict": d.verdict, "p": d.p}
        predict.record(p.prediction, seed.rate(p.prediction.metric), cand.rate(p.prediction.metric),
                       d.verdict or "not_validated", d.outcome, out / "predictions.jsonl")
        log({"round": n, **row}, out / "log.jsonl")
        if d.accepted:
            report["accepted"] = p.pid
            report["accepted_tree"] = str(cand_tree)
            report["commit_message"] = p.commit_message()
            break
    report["spend_usd"] = round(report["spend_usd"], 4)
    (out / "report.json").write_text(json.dumps(report, indent=1))
    if report.get("accepted"):
        apply.install(Path(report["accepted_tree"]))
    flush(out, n)
    report["calibration"] = predict.calibration()
    (ROUNDS / f"r{n}" / "report.json").write_text(json.dumps(report, indent=1))
    return report


def commit(report: dict) -> str:
    n = report["round"]
    git("add", "evolve/")
    if report.get("accepted"):
        msg = report["commit_message"] + (f"\nRound {n}: {report['seed']['sessions']} seed sessions, spend "
                                          f"${report['spend_usd']}; evolve/rounds/r{n}/report.json.\n")
    else:
        msg = f"evolve: round {n}, no edit accepted\n\nSee evolve/rounds/r{n}/report.json.\n"
    msg += "\nCo-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>\n"
    subprocess.run(["git", "commit", "-q", "-F", "-"], cwd=ROOT, input=msg, text=True, check=True)
    return git("rev-parse", "--short", "HEAD").strip()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--budget-usd", type=float, default=0.15)
    ap.add_argument("--mine-harness", required=True, help="comma-separated harness shas")
    ap.add_argument("--exclude", action="append", default=[], help='"class=reason", repeatable')
    ap.add_argument("--seeds", type=int, default=5)
    a = ap.parse_args()
    if git("status", "--porcelain").strip():
        raise SystemExit("the tree is dirty: the loop commits, and an arm's harness would read '-dirty'")
    from core.model import build
    exclude = dict(x.split("=", 1) for x in a.exclude)
    n = next_round()
    try:
        report = asyncio.run(round_(n, Split(seeds=a.seeds), {h.strip()[:7] for h in a.mine_harness.split(",")},
                                    exclude, a.budget_usd, build()))
    except evidence.NoEvidence as exc:
        raise SystemExit(f"round {n} not started, nothing spent: {exc}") from None
    sha = commit(report)
    print(json.dumps({k: report[k] for k in ("round", "evidence", "seed", "spend_usd", "calibration")}, indent=1))
    for p in report["proposals"]:
        print(f"  {p['id']}: {p['decision']['outcome']:7} {p['decision']['reason']}")
    print(f"committed {sha}" + (f" -- accepted {report['accepted']}" if report.get("accepted") else ""))


if __name__ == "__main__":
    main()
