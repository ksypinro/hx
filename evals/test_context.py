"""M16 -- /context adds up (spec CTX-6; walkthrough sections 11, 12).

    the property   on every request of the committed DeepSeek fixtures, rebuilt
                   exactly as sent: the CALIBRATED, UNSCALED category sum is
                   within 5% of the provider's input_tokens for >= 90% of
                   requests, and none beyond 10% -- what the display's scaling
                   would otherwise hide. The 95% bar is the CORPUS's (evals/
                   fit_context.py: 95.1% on held-out sessions); 79 fixture
                   requests are too few to hold it to, and measured 93.7% -- one
                   small-head session runs 5-7% under.
    the raw sum    is NOT (section 05, measurement 2): the estimator is
                   conservative on purpose, and summing it misses the bill
    the display    sums to the anchored total exactly; the residual is printed;
                   after a compaction the basis is "estimated" until a count
    the factors    belong to the estimator they were fitted against

Free: fixtures and the scripted provider.
"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.report import FACTORS, FACTORS_FOR, GROUP, calibrated, categories   # noqa: E402
from evals.context_corpus import calibrated_model, rebuilt_requests           # noqa: E402

FIXTURES = sorted(p for p in (ROOT / "evals" / "fixtures").glob("*.jsonl") if calibrated_model(p))


def _errors():
    raw_err, cal_err = [], []
    for f in FIXTURES:
        for view, tools, reported in rebuilt_requests(f):
            raw = categories(view, tools)
            raw_err.append(sum(raw.values()) / reported - 1)
            cal_err.append(sum(calibrated(raw).values()) / reported - 1)
    return raw_err, cal_err


def test_the_calibrated_breakdown_adds_up_to_the_provider_count():
    raw_err, cal_err = _errors()
    n = len(cal_err)
    assert n > 50, n
    within = sum(abs(e) <= 0.05 for e in cal_err) / n
    assert within >= 0.90, f"{within:.1%} of {n} requests within 5%"
    assert max(abs(e) for e in cal_err) <= 0.10, max(cal_err, key=abs)
    raw_within = sum(abs(e) <= 0.05 for e in raw_err) / n
    assert raw_within < 0.5, "the raw sum now adds up: the estimator changed -- re-fit"
    test_the_calibrated_breakdown_adds_up_to_the_provider_count.measured = (
        f"{n} requests: calibrated {within:.1%} within 5%, raw {raw_within:.1%}")


def test_the_factors_belong_to_this_estimator():
    from core.compact import ESTIMATOR
    assert FACTORS_FOR == ESTIMATOR, "the estimator changed: run evals/fit_context.py"
    assert set(GROUP.values()) == set(FACTORS)


def test_the_display_sums_to_the_anchored_total():
    from core.model import build
    from core.permissions import Permissions
    from core.report import context_report
    from core.session import Session
    from core.trace import Trace

    async def go():
        td = Path(tempfile.mkdtemp())
        ws = td / "ws"
        ws.mkdir()
        (ws / "a.txt").write_text("alpha\n" * 50)
        sp = td / "s.json"
        sp.write_text(json.dumps({"turns": [
            {"calls": [{"name": "read_file", "args": {"path": "a.txt"}}],
             "usage": {"input_tokens": 2600, "cached_tokens": 2000}},
            {"text": "done", "usage": {"input_tokens": 3100}}]}))
        m = build("script", str(sp))
        s = await Session.open(ws, m, Trace(root=str(td / "t"), model=m.name), env=None,
                               permissions=Permissions.builtin("bypass"))
        before = context_report(s)
        await s.send("read it")
        after = context_report(s)
        await s.close()
        return before, after
    before, after = asyncio.run(go())
    assert before["basis"].startswith("estimated") and before["last"] is None
    assert after["basis"] == "anchored" and after["last"]["input"] == 3100
    for r in (before, after):
        assert sum(r["categories"].values()) == r["total"]
        assert r["residual"] is not None


if __name__ == "__main__":
    t_all = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        m = getattr(fn, "measured", "")
        print(f"  ok  {name}" + (f"  ({m})" if m else ""))
    print(f"context: PASS  ({time.monotonic() - t_all:.1f}s)")
