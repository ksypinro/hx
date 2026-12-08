"""M17 -- names and the session list (spec SES-8; walkthrough section 15).

    listing     equals the trace files on disk -- after a delete, a rename and a
                fork -- because it is computed from them every time
    names       --name, /rename and -r NAME; an ambiguous name is exit 2 with
                the ids, never a guess
    cost        each listed cost equals /cost for that session (M16)
    hx sessions --json prints the same rows

The test bed and the scripted provider. Free.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from evals.bed import HX, Bed                                   # noqa: E402

SCRIPT = [{"text": "hello", "usage": {"input_tokens": 1000, "output_tokens": 50},
           "cost_usd": 0.0012}]


def listing(bed: Bed) -> list[dict]:
    saved = os.environ.get("HX_HOME")
    os.environ["HX_HOME"] = str(bed.home)
    try:
        from core import store
        return store.listing(bed.ws)
    finally:
        if saved is None:
            os.environ.pop("HX_HOME", None)
        else:
            os.environ["HX_HOME"] = saved


def on_disk(bed: Bed) -> set[str]:
    return {p.stem for p in (bed.home / "projects").glob("*/*.jsonl")}


def _stream(*texts) -> str:
    return "\n".join(json.dumps({"type": "user", "text": t}) for t in texts) + "\n"


def test_the_listing_matches_the_files_through_delete_rename_and_fork():
    bed = Bed(script=SCRIPT)
    runs = [bed.run("-p", "--output-format", "json", f"task {i}") for i in range(3)]
    assert all(r.code == 0 for r in runs), [r.stderr for r in runs]
    assert {r["id"] for r in listing(bed)} == on_disk(bed) and len(on_disk(bed)) == 3
    runs[0].trace.unlink()                                     # behind the listing's back
    assert {r["id"] for r in listing(bed)} == on_disk(bed)
    r = bed.run("-p", "--input-format", "stream-json", "--output-format", "stream-json",
                "-r", runs[1].trace.stem, stdin=_stream("/rename alpha"))
    assert r.code == 0, r.stderr
    f = bed.run("-p", "--output-format", "json", "-r", "alpha", "--fork-session", "more")
    assert f.code == 0, f.stderr
    rows = {r["id"]: r for r in listing(bed)}
    assert set(rows) == on_disk(bed) and len(rows) == 3
    assert rows[runs[1].trace.stem]["name"] == "alpha"
    assert rows[f.trace.stem]["fork_of"]["session"] == runs[1].trace.stem
    assert rows[f.trace.stem]["name"] is None                  # never the parent's name
    assert rows[runs[2].trace.stem]["first"] == "task 2"


def test_names_resume_and_ambiguity_is_an_error():
    bed = Bed(script=SCRIPT)
    a = bed.run("-p", "--output-format", "json", "--name", "same", "one")
    r = bed.run("-p", "--output-format", "json", "-r", "same", "two")
    assert r.code == 0 and r.trace == a.trace, (r.stderr, r.trace, a.trace)
    bed.run("-p", "--output-format", "json", "--name", "same", "three")
    amb = bed.run("-p", "-r", "same", "four")
    assert amb.code == 2 and "2 sessions are named 'same'" in amb.stderr, amb.stderr


def test_each_listed_cost_equals_cost():
    bed = Bed(script=SCRIPT)
    r = bed.run("-p", "--input-format", "stream-json", "--output-format", "stream-json",
                stdin=_stream("hi", "again", "/cost"))
    (cost,) = [o for o in r.lines if o.get("type") == "command_result"]
    row = {x["id"]: x for x in listing(bed)}[r.trace.stem]
    assert abs(row["cost_usd"] - cost["data"]["total_usd"]) < 1e-9, (row, cost["data"])
    assert row["exchanges"] == 2 and row["responses"] == 2


def test_hx_sessions_prints_the_listing():
    bed = Bed(script=SCRIPT)
    bed.run("-p", "--output-format", "json", "--name", "first", "hello")
    p = subprocess.run([sys.executable, "-I", str(HX), "sessions", "--json",
                        "--workspace", str(bed.ws)], capture_output=True, text=True,
                       env=bed.env(), timeout=60)
    assert p.returncode == 0, p.stderr
    rows = json.loads(p.stdout)
    assert [r["name"] for r in rows] == ["first"]
    t = subprocess.run([sys.executable, "-I", str(HX), "sessions", "--workspace", str(bed.ws)],
                       capture_output=True, text=True, env=bed.env(), timeout=60)
    assert "first" in t.stdout and "cleanupPeriodDays" in t.stdout, t.stdout


if __name__ == "__main__":
    t_all = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        print(f"  ok  {name}")
    print(f"sessions: PASS  ({time.monotonic() - t_all:.1f}s)")
