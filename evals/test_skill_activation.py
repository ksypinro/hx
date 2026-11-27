"""M7: skill activation precision and recall >= 0.9. Offline: no key.

The plan's test: "30 prompts, precision/recall >= 0.9". Activation is the
model's choice, so it is MEASURED live by evals/skill_eval.py, which writes
evals/snapshots/skills-M7.json. This file checks the snapshot -- and first
that it still describes the skills in the repository. Edit a description and
forget to re-run the live eval, and the first test fails: M4's prefix-hash
idea applied to an eval result.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from evals.skill_eval import SNAP, listing_sha     # noqa: E402

GATE = 0.9


def snap() -> dict:
    assert SNAP.exists(), "no activation snapshot: run `python -m evals.skill_eval --k 4`"
    return json.loads(SNAP.read_text())


def test_snapshot_matches_the_skills_in_the_repo():
    assert snap()["listing_sha"] == listing_sha(), \
        "skill descriptions changed since the eval ran: python -m evals.skill_eval --k 4"


def test_thirty_dev_prompts_fifteen_each_and_k_repetitions():
    s = snap()
    first = [r for r in s["rows"] if r["split"] == "dev" and r["rep"] == 0]
    assert len(first) == 30 and sum(1 for r in first if r["expect"]) == 15
    assert s["k"] >= 3, "one run is not a measurement: pool k >= 3"


def test_dev_set_pooled_precision_and_recall():
    d = snap()["scores"]["dev"]
    assert d["precision"] >= GATE and d["recall"] >= GATE, d


def test_heldout_set_is_reported():
    h = snap()["scores"]["heldout"]
    assert h["tp"] + h["fn"] == 10 * snap()["k"] and h["precision"] is not None, h


if __name__ == "__main__":
    for fn in [v for k, v in sorted(globals().items()) if k.startswith("test_")]:
        fn()
        print(f"  ok  {fn.__name__}")
    print("skill_activation: PASS")
