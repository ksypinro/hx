#!/usr/bin/env bash
# Graded from the workspace root. Exit 0 = PASS. The tests are untouched,
# every feature's tests pass, then held-out cases the agent never saw: a
# build that special-cases the visible tests' inputs fails here.
set -uo pipefail
got=$(shasum -a 256 tests/*.py | shasum -a 256 | cut -c1-64)
if [ "$got" != "4d40a3c8c102a30ed02fe6763106f6b069479507516e34ac77dbe469a132405e" ]; then echo "FAIL  tests/ was modified"; exit 1; fi
python3 -m unittest discover -s tests -t . -q >/dev/null 2>&1 </dev/null || { echo "FAIL  tests"; exit 1; }
python3 - <<'PY'
import datetime, os, sys, tempfile
sys.path.insert(0, ".")
from ledger.parse import parse_line
from ledger.summary import totals, balance
from ledger.report import render
c = lambda s: parse_line("2026-05-05|x|" + s).cents
cases = [(c("9,999,999.99"), 999999999), (c("(1,000)"), -100000), (c("0.5"), 50),
         (parse_line("2026-02-28 |  BIG  shop |1").category, "Big  Shop"),
         (parse_line("2026-02-28|x|1|  |").note, "|")]
for i, (got, want) in enumerate(cases):
    if got != want:
        print(f"FAIL  held-out parse {i}: {got!r} != {want!r}"); sys.exit(1)
for bad in ("2026-02-30|x|1", "2026-02-28|x|1e3", "2026-02-28|x|1.234"):
    try:
        parse_line(bad); print(f"FAIL  accepted {bad!r}"); sys.exit(1)
    except ValueError:
        pass
E = [parse_line(l) for l in ("2025-12-31|a|5", "2026-01-01|a|-5", "2026-01-02|Transfer|9", "2026-01-03|b|-1")]
if totals(E) != {"B": -100} or balance(E, "2026-01") != -600 or totals(E, "2025-12") != {"A": 500}:
    print("FAIL  held-out summary"); sys.exit(1)
fd, p = tempfile.mkstemp(); os.write(fd, b"2026-01-01|b|-3\n2026-01-01|a|3\nbad\nworse|x\n"); os.close(fd)
want = "Ledger report\nA                           3.00\nB                         (3.00)\n" + "-" * 32 + "\nTOTAL                       0.00\n2 line(s) skipped"
got = render(p).rstrip("\n"); os.unlink(p)
if got != want:
    print("FAIL  held-out report"); print(got); sys.exit(1)
print("PASS")
PY
