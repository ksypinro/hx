"""M8 -- validating the initializer's plan. Pure, and run twice: as the
initializer's Stop hook (a check hook running validate_plan.py), and by the
loop after the initializer's window, however that window ended -- two of
eight measured initializers kept rewriting a valid plan until their turn cap
and never reached Stop."""
from __future__ import annotations

import json
import re
from pathlib import Path

from .state import CHECK, DIR, run_check

SPEC_IDS = re.compile(r"^## (F\d+)\b", re.M)
KEYS = ("id", "title", "acceptance", "check", "depends_on", "status")


def validate(ws: Path, *, run_checks: bool = True) -> list[str]:
    """Every problem with .hx/features.json, or []."""
    ws = Path(ws)
    try:
        fs = json.loads((ws / DIR / "features.json").read_text())
    except FileNotFoundError:
        return ["no .hx/features.json yet: write it with write_file"]
    except json.JSONDecodeError as e:
        return [f".hx/features.json is not valid JSON: {e}"]
    if not isinstance(fs, list) or not fs or not all(isinstance(f, dict) for f in fs):
        return ["features.json must be a non-empty JSON list of feature objects"]
    spec = ws / "SPEC.md"
    want = SPEC_IDS.findall(spec.read_text()) if spec.exists() else []
    ids = [f.get("id") for f in fs]
    errs = []
    if want and sorted(map(str, ids)) != sorted(want):
        errs.append(f"ids are {ids}; the specification defines {want} -- one entry each, "
                    "none added, merged or dropped")
    if len(set(map(str, ids))) != len(ids):
        errs.append("ids must be unique")
    for f in fs:
        fid = f.get("id")
        errs += [f"{fid}: missing {k!r}" for k in KEYS if k not in f]
        if not isinstance(f.get("acceptance"), list) or not f.get("acceptance"):
            errs.append(f"{fid}: acceptance must be a non-empty list of criteria")
        if f.get("status") != "todo":
            errs.append(f"{fid}: status must be 'todo' -- nothing is built yet")
        chk = str(f.get("check", "")).strip()
        m = CHECK.fullmatch(chk)
        if not m or not (ws / (m.group(1).replace(".", "/") + ".py")).exists():
            errs.append(f"{fid}: check must be 'python3 -m unittest tests.<module>' for a "
                        f"test module that exists in tests/ (got {chk!r})")
        elif run_checks and run_check(ws, chk).ok:
            # M6's check_verifier, applied to a plan the model wrote: a check
            # that passes before anything is built verifies nothing.
            errs.append(f"{fid}: its check already passes with nothing built -- it checks nothing")
        deps = f.get("depends_on")
        if not isinstance(deps, list):
            errs.append(f"{fid}: depends_on must be a list of ids")
            continue
        for d in deps:
            if d not in ids:
                errs.append(f"{fid}: depends on unknown {d!r}")
            elif ids.index(d) >= ids.index(fid):
                errs.append(f"{fid}: depends on {d}, which does not come before it")
    return errs
