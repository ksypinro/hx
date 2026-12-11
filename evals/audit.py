"""M22 -- the spec, accounted for (spec PR-7, NFR-7; walkthrough M22 section 07;
rule D10: a deferral is a row; Book 3.6 section 13, the mastery gate).

Every P0 and P1 row of the CLI spec maps to free tests that perform its
acceptance check, or to a deferral with a reason and an owner. A P0 may not
be deferred: a P0 that is not met is a v1 bug. Every unchecked box in
DEVELOPMENT.md's definitions of done must be matched by an entry. Run:

    python -m evals.audit --import ../hx-cli/02-spec.md   refresh spec_rows.json
    python -m evals.audit                                  check; print the table
    python -m evals.audit --review                         each met row's check beside
                                                           its tests' first docstring lines

The spec lives in the course repository. The audit reads it once, into
evals/spec_rows.json with its SHA-256, and never reaches across repositories at
test time: a measurement is evidence about the text it was taken with.

What this proves and what it does not. It checks each named test EXISTS; the
suite runner (evals/suite.py) records which test functions RAN and passed, and
given that record (--suite FILE) the audit checks every named function was
among them. A test can still exist, run, pass and not check what its row says;
only reading catches that, which is what --review is for.
"""
from __future__ import annotations

import ast
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ROWS = ROOT / "evals" / "spec_rows.json"
MAP = ROOT / "evals" / "audit.json"
DEV = ROOT / "DEVELOPMENT.md"
SPEC_DEFAULT = ROOT.parent / "hx-cli" / "02-spec.md"
MODULE_DIRS = ("core", "ext", "workflows", "evolve")


def _cells(line: str) -> list[str]:
    return [c.strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))]


def parse_spec(text: str) -> list[dict]:
    """Requirement rows: ID | requirement | Pri | Status | acceptance. A row with
    two priorities ("P0 (timeout, cwd) / P1 (background)") becomes two rows,
    ID/P0 and ID/P1: one verdict cannot describe both halves."""
    out = []
    for line in text.splitlines():
        if not re.match(r"\| [A-Z]+-\d+ \|", line):
            continue
        c = _cells(line)
        if len(c) < 5:
            continue                       # a principle (PR-n): no priority
        rid, req, pri, status, check = c[0], c[1], c[-3], c[-2], c[-1]
        prios = list(dict.fromkeys(re.findall(r"P[0-2]|OUT", pri))) or ["?"]
        for p in prios:
            out.append({"id": rid if len(prios) == 1 else f"{rid}/{p}", "priority": p,
                        "requirement": re.sub(r"\s+", " ", req)[:400], "part": pri,
                        "status": status, "check": check})
    return out


def import_spec(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    old = json.loads(ROWS.read_text()) if ROWS.exists() else {}
    data = {"schema": "hx.spec_rows/1", "source": "hx-cli/02-spec.md",
            "sha256": hashlib.sha256(text.encode()).hexdigest(), "rows": parse_spec(text),
            # NFR-7: modules added since m10 must also name a Book chapter. A frozen
            # list, not a git diff: an installed hx has no git.
            "since_m10": old.get("since_m10", [])}
    ROWS.write_text(json.dumps(data, indent=1) + "\n")
    return data


def test_exists(ref: str) -> bool:
    path, _, func = ref.partition("::")
    f = ROOT / path
    if not f.exists() or not func:
        return False
    return any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == func
               for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))))


def first_doc(ref: str) -> str:
    path, _, func = ref.partition("::")
    for n in ast.walk(ast.parse((ROOT / path).read_text(encoding="utf-8"))):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == func:
            d = ast.get_docstring(n) or ""
            return d.strip().splitlines()[0] if d.strip() else "(no docstring)"
    return "(missing)"


def check_docstrings(since_m10: list[str]) -> list[str]:
    errors = []
    for d in MODULE_DIRS:
        for f in sorted((ROOT / d).rglob("*.py")):
            rel = f.relative_to(ROOT).as_posix()
            if f.name == "__init__.py" and f.stat().st_size < 200:
                continue
            doc = ast.get_docstring(ast.parse(f.read_text(encoding="utf-8"))) or ""
            if not re.search(r"\bM\d{1,2}\b", doc):
                errors.append(f"{rel}: its docstring names no milestone (NFR-7)")
            if rel in since_m10 and not re.search(r"Book[: ]+(\d\.\d|none)", doc):
                errors.append(f"{rel}: added since m10, names no Book chapter (or 'Book: none')")
    return errors


def check(suite: dict | None = None) -> list[str]:
    spec = json.loads(ROWS.read_text())
    rows, m = spec["rows"], json.loads(MAP.read_text())
    errors = []
    if SPEC_DEFAULT.exists():
        now = hashlib.sha256(SPEC_DEFAULT.read_bytes()).hexdigest()
        if now != spec["sha256"]:
            errors.append("the spec changed since spec_rows.json was imported: "
                          "python -m evals.audit --import ../hx-cli/02-spec.md")
    ids = {r["id"] for r in rows}
    for k in m["rows"]:
        if k not in ids:
            errors.append(f"{k}: in audit.json but not in the spec")
    passed = set()
    if suite is not None:
        for e in suite["entries"]:
            if e["rc"] == 0:
                f = e["key"].split()[0]
                f = f if f.endswith(".py") else f.replace(".", "/") + ".py"
                passed |= {f"{f}::{t}" for t in e["oks"]}
                if not e["oks"]:
                    passed.add(f"{f}::*")      # a script that prints a table, not ok lines
    for r in rows:
        e = m["rows"].get(r["id"])
        if r["priority"] in ("P0", "P1") and e is None:
            errors.append(f"{r['id']} ({r['priority']}): no verdict")
            continue
        if e is None:
            continue
        v = e.get("verdict")
        if v == "met":
            tests = e.get("tests") or []
            missing = [t for t in tests if not test_exists(t)]
            if not tests or missing:
                errors.append(f"{r['id']}: met, but no such test {missing or '(none named)'}")
            elif suite is not None:
                unrun = [t for t in tests
                         if t not in passed and t.split("::")[0] + "::*" not in passed]
                if unrun and not e.get("not_in_suite"):
                    errors.append(f"{r['id']}: named tests did not run and pass in the suite: {unrun}")
        elif v == "deferred":
            if r["priority"] == "P0":
                errors.append(f"{r['id']}: a P0 cannot be deferred ({e.get('reason')})")
            if not (e.get("reason") and e.get("owner")):
                errors.append(f"{r['id']}: a deferral needs a reason and an owner")
        elif v == "out":
            if r["priority"] != "OUT" and "OUT" not in r["status"].upper():
                errors.append(f"{r['id']}: 'out' only for rows the spec marks OUT")
        else:
            errors.append(f"{r['id']}: unknown verdict {v!r}")
    dev = DEV.read_text(encoding="utf-8")
    for box in re.findall(r"^- \[ \] (.+)$", dev, re.M):
        if not any(b["match"] in box for b in m.get("boxes", [])):
            errors.append(f"DEVELOPMENT.md box with no audit entry: {box[:70]}")
    return errors + check_docstrings(spec.get("since_m10", []))


def table() -> str:
    rows = json.loads(ROWS.read_text())["rows"]
    m = json.loads(MAP.read_text())["rows"]
    out, n = [], {}
    for r in rows:
        if r["priority"] not in ("P0", "P1"):
            continue
        e = m.get(r["id"], {})
        v = e.get("verdict", "MISSING")
        n[(r["priority"], v)] = n.get((r["priority"], v), 0) + 1
        what = (", ".join(t.split("::")[-1] for t in e.get("tests", []))[:70] if v == "met"
                else f"{e.get('owner', '')}: {e.get('reason', '')}"[:70])
        out.append(f"{r['id']:<11}{r['priority']:<4}{v:<10}{what}")
    out.append("")
    for p in ("P0", "P1"):
        out.append(f"{p}: " + ", ".join(f"{v} {c}" for (pp, v), c in sorted(n.items()) if pp == p))
    return "\n".join(out)


def review() -> str:
    rows = json.loads(ROWS.read_text())["rows"]
    m = json.loads(MAP.read_text())["rows"]
    out = []
    for r in rows:
        e = m.get(r["id"])
        if not e or e.get("verdict") != "met":
            continue
        out.append(f"{r['id']} ({r['priority']}) check: {r['check'][:160]}")
        for t in e["tests"]:
            out.append(f"    {t}\n        {first_doc(t)[:140]}")
    return "\n".join(out)


def main(argv: list[str]) -> int:
    if "--import" in argv:
        i = argv.index("--import")
        path = Path(argv[i + 1]) if len(argv) > i + 1 else SPEC_DEFAULT
        d = import_spec(path)
        print(f"imported {len(d['rows'])} rows from {path} (sha256 {d['sha256'][:12]})")
        return 0
    if "--review" in argv:
        print(review())
        return 0
    suite = None
    if "--suite" in argv:
        suite = json.loads(Path(argv[argv.index("--suite") + 1]).read_text())
    print(table())
    errors = check(suite)
    for e in errors:
        print(f"  ✗ {e}")
    print(f"\naudit: {'PASS' if not errors else f'FAIL ({len(errors)})'}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
