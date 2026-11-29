"""M10 -- decision observability: every proposal predicts, every prediction is scored.

Curriculum 4.2: a proposer "whose predictions never verify is not improving
your harness, it's doing random search with extra steps." A prediction names
its metric (a level-1 class rate, per session), the scope it is measured on,
the expected value and the value that falsifies it. After validation it gets
one of four verdicts:

  held               moved as predicted, not falsified
  falsified          the falsifier is true of the measured value
  wrong_direction    moved the other way
  untestable_here    the validation split never exhibits the weakness --
                     the grep fix's verdict in the walkthrough; scoring it
                     "falsified" would punish a real fix
"""
from __future__ import annotations

import json
import operator
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path

RECORD = Path(__file__).resolve().parent / "predictions.jsonl"
OPS = {">=": operator.ge, "<=": operator.le, ">": operator.gt, "<": operator.lt}


@dataclass
class Prediction:
    proposal: str
    metric: str            # a level-1 class, e.g. "refused:shell.unlisted.tail"
    scope: str
    baseline: float
    expected: float
    falsified_if: str      # e.g. ">= 0.20" -- on the measured rate per session

    @classmethod
    def parse(cls, pid: str, d: dict) -> "Prediction":
        f = str(d["falsified_if"]).strip()
        m = re.search(r"(>=|<=|>|<)\s*([0-9.]+)", f)
        if not m:
            raise ValueError(f"falsified_if must be a comparison with a number, got {f!r}")
        return cls(pid, str(d["metric"]).strip(), str(d.get("scope", "")),
                   float(d["baseline"]), float(d["expected"]), f"{m.group(1)} {m.group(2)}")


def falsifies(rule: str, measured: float) -> bool:
    op, num = rule.split()
    return OPS[op](measured, float(num))


def verdict(p: Prediction, measured: float | None, baseline_now: float | None) -> str:
    if measured is None or not baseline_now:
        return "untestable_here"
    if falsifies(p.falsified_if, measured):
        return "falsified"
    if (measured - baseline_now) * (p.expected - p.baseline) < 0:
        return "wrong_direction"
    return "held"


def record(p: Prediction, seed_rate, cand_rate, v: str, decision: str, path: Path | None = None) -> None:
    with open(path or RECORD, "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": round(time.time(), 3), **asdict(p), "measured_seed": seed_rate,
                            "measured_candidate": cand_rate, "verdict": v, "decision": decision}) + "\n")


def calibration(path: Path | None = None) -> dict:
    """Over the whole record. Small numbers are reported as small numbers."""
    path = path or RECORD
    rows = [json.loads(l) for l in path.read_text().splitlines()] if path.exists() else []
    tested = [r for r in rows if r["verdict"] in ("held", "falsified", "wrong_direction")]
    held = sum(r["verdict"] == "held" for r in tested)
    return {"predictions": len(rows), "tested": len(tested), "held": held,
            "untestable": sum(r["verdict"] == "untestable_here" for r in rows),
            "not_validated": sum(r["verdict"] not in ("held", "falsified", "wrong_direction",
                                                      "untestable_here") for r in rows),
            "rate": round(held / len(tested), 2) if tested else None}
