"""M22 -- `hx trace show/stats/diff` on interactive sessions (spec OBS-1;
walkthrough M22 section 07, the audit's finding).

OBS-1's check -- "work on interactive sessions (multi-turn, rewinds, model
switches)" -- had no test: every trace command test read the Gym's one-exchange
fixtures. Two sessions are made here, the way a person makes them: one through
`hx -p --input-format stream-json` with three exchanges and three rewinds, one
in-process with a /model switch between messages. Each command must read them
without an error and say what happened in them.
"""
from __future__ import annotations

import asyncio
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "evals")]

from core.trace import read  # noqa: E402
from evals.bed import Bed  # noqa: E402
from test_rewind import THREE, _stream  # noqa: E402


def hx(*argv) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-P", str(ROOT / "hx.py"), *argv], cwd=ROOT,
                          capture_output=True, text=True, timeout=120)


def rewound_session() -> Path:
    bed = Bed(script=THREE)
    run = bed.run("-p", "--input-format", "stream-json", "--output-format", "stream-json",
                  "--permission-mode", "bypass",
                  stdin=_stream("make a", "change a", "make b", "/rewind 2 code",
                                "/rewind 3 conversation", "/rewind 2 both", "change a again"))
    assert run.code == 0, run.stderr
    rec = read(run.trace)
    assert len(rec.of("exchange_start")) >= 4 and len(rec.of("rewind")) == 3
    return Path(run.trace)


def switched_session() -> Path:
    from core import models
    from test_commands import Named, _open
    models.table()["test/other"] = {"window": 50000, "max_output": 4000, "tools": True,
                                    "price": {"input": 1.0, "cached_input": 0.1, "output": 2.0,
                                              "per": 1000000}}

    async def go():
        td = Path(tempfile.mkdtemp(prefix="hx-trace-cli-"))
        s, trace = await _open([{"text": "one"}, {"text": "two"}, {"text": "three"}], td)
        await s.send("first")
        await s.switch_model("test/other", model=Named(s.model, "test/other"))
        await s.send("second")
        await s.send("third")
        await s.close()
        return Path(trace.path)
    p = asyncio.run(go())
    assert read(p).of("model_switch")
    return p


def test_show_stats_and_diff_read_interactive_sessions():
    a, b = rewound_session(), switched_session()
    for p in (a, b):
        r = hx("trace", "show", str(p))
        assert r.returncode == 0 and r.stdout.strip(), (p.name, r.stderr[-600:])
    show_a = hx("trace", "show", str(a)).stdout
    assert "is back to before" in show_a and "not restorable" in show_a, show_a[-1500:]
    show_b = hx("trace", "show", str(b)).stdout
    assert "test/other" in show_b, show_b[-1500:]
    r = hx("trace", "stats", str(a), str(b))
    assert r.returncode == 0, r.stderr[-600:]
    rows = [ln for ln in r.stdout.splitlines() if ln.startswith((a.stem, b.stem))]
    assert len(rows) == 2, r.stdout
    r = hx("trace", "diff", str(a), str(b))
    assert r.returncode == 0 and r.stdout.strip(), r.stderr[-600:]


if __name__ == "__main__":
    t0 = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        print(f"  ok  {name}")
    print(f"trace cli: PASS  ({time.monotonic() - t0:.1f}s)")
