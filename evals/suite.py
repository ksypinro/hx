"""M22 -- the free suite in two lanes (spec NFR-6; walkthrough M22 section 18).

    python evals/suite.py [--label M22] [--jobs 6] [--only NAME ...]

NFR-6: free, and under five minutes. At M21 it was free and 351 s, run one
process at a time on an eight-core machine. The entries are independent
processes, so most can run together. Some cannot share the machine: they
assert wall-clock budgets, and a loaded machine fails them for reasons that
are not bugs. Those run first, alone, in the serial lane; each has its reason
below. Everything else runs in a pool, longest first by the last run's times.

The list is DEVELOPMENT.md's free-suite block, read here, so the documented
suite and the run suite are one list. Each entry's output is printed whole
when it finishes, never interleaved. evals/snapshots/suite-<label>.json gets
every entry's exit status and seconds, the wall time, and every `  ok  name`
line -- what the audit needs to say a named test ran and passed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEV = ROOT / "DEVELOPMENT.md"
SNAPSHOTS = ROOT / "evals" / "snapshots"

# Entries that must run alone, and why. Moving an entry here to make it pass
# hides shared state; an entry belongs here only for a reason like these.
SERIAL = {
    "evals/test_tty.py": "asserts the prompt within 1.0 s and Esc-to-idle within 500 ms",
    "evals/test_cancel.py": "times process deaths after a cancel",
    "evals/security/escape_suite.py": "its process rows time deaths; its Docker column starts containers",
    "evals/test_cold_start.py": "serial by nature: the loop end to end, timed",
    "evals/test_warm.py": "asserts <100 ms per command and cancel within 500 ms",
    "evals/test_replay.py": "asserts replay wrote nothing to traces/, which the pool's Gym runs write to",
}


def entries(path: Path = DEV) -> list[dict]:
    text = path.read_text(encoding="utf-8")
    i = text.index("No key needed for the free suite")
    block = text[text.index("```bash\n", i) + 8:]
    block = block[:block.index("```")]
    out = []
    for line in block.splitlines():
        cmd = line.split("  #", 1)[0].strip()
        if not cmd.startswith("python "):
            continue
        argv = shlex.split(cmd)
        name = argv[1] if argv[1] != "-m" else argv[2]
        if argv[1:] and argv[1] != "-m":
            name = argv[1]
        key = " ".join(argv[1:])
        out.append({"cmd": cmd, "argv": [sys.executable, *argv[1:]], "key": key,
                    "lane": "serial" if name in SERIAL else "parallel",
                    "why": SERIAL.get(name)})
    return out


def run_one(e: dict) -> dict:
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="hx-suite-home-") as home:
        env = {**os.environ, "HX_HOME": home, "PYTHONUNBUFFERED": "1"}
        try:
            p = subprocess.run(e["argv"], cwd=ROOT, env=env, capture_output=True, text=True,
                               timeout=900, stdin=subprocess.DEVNULL)
            rc, out = p.returncode, p.stdout + p.stderr
        except subprocess.TimeoutExpired as exc:
            rc, out = -9, f"{exc.stdout or ''}{exc.stderr or ''}\nTIMEOUT after 900 s"
    return {**e, "rc": rc, "seconds": round(time.perf_counter() - t0, 1), "output": out,
            "oks": re.findall(r"^\s+ok\s+(\S+)", out, re.M)}


def previous_times() -> dict:
    best = {}
    for p in sorted(SNAPSHOTS.glob("suite-*.json"), key=lambda p: p.stat().st_mtime):
        try:
            for r in json.loads(p.read_text())["entries"]:
                best[r["key"]] = r["seconds"]
        except (ValueError, KeyError):
            continue
    return best


def show(r: dict) -> None:
    mark = "PASS" if r["rc"] == 0 else f"FAIL (exit {r['rc']})"
    print(f"\n==== {r['cmd']}   [{r['lane']}, {r['seconds']} s]  {mark}", flush=True)
    print(r["output"].rstrip()[-6000:] if r["rc"] else "\n".join(r["output"].rstrip().splitlines()[-4:]),
          flush=True)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="local")
    ap.add_argument("--jobs", type=int, default=max(2, min(6, (os.cpu_count() or 4) - 2)))
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--list", action="store_true")
    a = ap.parse_args(argv)
    es = entries()
    if a.only:
        es = [e for e in es if any(o in e["key"] for o in a.only)]
    if a.list:
        for e in es:
            print(f"{e['lane']:<9} {e['cmd']}" + (f"   ({e['why']})" if e["why"] else ""))
        return 0
    t0 = time.perf_counter()
    results = []
    serial = [e for e in es if e["lane"] == "serial"]
    pool = [e for e in es if e["lane"] == "parallel"]
    prev = previous_times()
    pool.sort(key=lambda e: -prev.get(e["key"], 60))            # longest first
    print(f"suite: {len(serial)} serial, then {len(pool)} in a pool of {a.jobs}", flush=True)
    for e in serial:
        results.append(run_one(e))
        show(results[-1])
    with ThreadPoolExecutor(a.jobs) as ex:
        for f in as_completed([ex.submit(run_one, e) for e in pool]):
            results.append(f.result())
            show(results[-1])
    wall = round(time.perf_counter() - t0, 1)
    failed = [r for r in results if r["rc"] != 0]
    SNAPSHOTS.mkdir(parents=True, exist_ok=True)
    snap = SNAPSHOTS / f"suite-{a.label}.json"
    snap.write_text(json.dumps({
        "label": a.label, "wall_s": wall, "jobs": a.jobs, "entries": [
            {k: r[k] for k in ("cmd", "key", "lane", "rc", "seconds", "oks")} for r in
            sorted(results, key=lambda r: [e["key"] for e in es].index(r["key"]))],
        "serial_s": round(sum(r["seconds"] for r in results if r["lane"] == "serial"), 1),
        "sum_s": round(sum(r["seconds"] for r in results), 1)}, indent=1) + "\n")
    print(f"\nsuite: {len(results) - len(failed)}/{len(results)} passed in {wall} s "
          f"(sum of entries {sum(r['seconds'] for r in results):.0f} s) -> {snap.relative_to(ROOT)}")
    for r in failed:
        print(f"  FAILED  {r['cmd']}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
