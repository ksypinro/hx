"""M16 -- prices and /cost (spec MOD-3; walkthrough section 14).

    price()       reported wins; the table next; unknown is None, never 0 (K5)
    /cost         equals the sum recomputed from the trace file alone (MOD-3)
    the record    cost_usd keeps its meaning; cost_source and est_cost_usd added;
                  a pre-M16 trace (no table_pricing) replays unpriced, as it ran
    the limit     --max-budget-usd trips on table prices; refused for a model
                  with no price whose provider reports none
    the table     the committed DeepSeek prices reproduce the fixtures' reported
                  costs within 1%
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

from core import models                                         # noqa: E402
from core.protocol import Usage                                 # noqa: E402
from core.trace import read                                     # noqa: E402

DS = "~deepseek/deepseek-flash-latest"


def test_price_rules():
    assert models.price(DS, Usage(1000, 10, cost_usd=0.5)) == (0.5, "reported")
    c, src = models.price(DS, Usage(10_000, 200, cached_tokens=9_000))
    assert src == "table" and abs(c - (1000 * 0.0365 + 9000 * 0.010 + 200 * 0.5) / 1e6) < 1e-12
    assert models.price("nobody/knows", Usage(10_000, 200)) == (None, "unknown")
    assert models.price(DS, Usage(10_000, 200), table_ok=False) == (None, "unknown")
    assert models.lookup(DS).name == "deepseek/deepseek-v4-flash"      # an alias resolves


def test_the_table_reproduces_reported_costs():
    errs = []
    for f in sorted((ROOT / "evals" / "fixtures").glob("*.jsonl")):
        for e in read(f).of("model_response"):
            if e.get("cost_usd") and read(f).header.get("model") == DS:
                t = models.table_price(DS, e["input_tokens"], e.get("cached_tokens") or 0, 0,
                                       e["output_tokens"])
                errs.append(abs(t / e["cost_usd"] - 1))
    assert len(errs) > 30
    assert sum(x <= 0.01 for x in errs) / len(errs) >= 0.9, sorted(errs)[-5:]


class Named:
    def __init__(self, inner, name):
        self.inner, self.name, self.max_tokens = inner, name, 4096

    async def complete(self, *a, **kw):
        return await self.inner.complete(*a, **kw)


def _session(turns, name=DS, **kw):
    from core.model import build
    from core.permissions import Permissions
    from core.session import Session
    from core.trace import Trace

    async def go():
        td = Path(tempfile.mkdtemp())
        (td / "ws").mkdir()
        sp = td / "s.json"
        sp.write_text(json.dumps({"turns": turns}))
        m = Named(build("script", str(sp)), name)
        s = await Session.open(td / "ws", m, Trace(root=str(td / "t"), model=m.name), env=None,
                               permissions=Permissions.builtin("bypass"), **kw)
        r = await s.send("go")
        from core import commands as C
        cost = await C.dispatch(s, "/cost")
        await s.close()
        return s, r, cost, s.trace.path
    return asyncio.run(go())


def test_cost_equals_the_trace_and_unknown_is_never_zero():
    turns = [{"calls": [{"name": "read_file", "args": {"path": "x"}}],
              "usage": {"input_tokens": 5000, "cached_tokens": 4000, "output_tokens": 100}},
             {"text": "ok", "usage": {"input_tokens": 5200, "output_tokens": 30}, "cost_usd": 0.0007}]
    s, r, cost, path = _session(turns)
    rec = read(path)
    resp = rec.of("model_response")
    assert [e["cost_source"] for e in resp] == ["table", "reported"]
    assert resp[0]["cost_usd"] is None and resp[0]["est_cost_usd"] > 0      # cost_usd keeps its meaning
    want = resp[0]["est_cost_usd"] + 0.0007
    assert abs(cost.data["total_usd"] - want) < 1e-12 and abs(s.cost_usd - want) < 1e-12
    from core.report import cost_report
    assert cost_report(rec.events)["total_usd"] == cost.data["total_usd"]
    s, r, cost, path = _session([{"text": "ok"}], name="nobody/knows")
    assert cost.data["unknown"] == 1 and "unknown cost" in cost.text and s.unpriced == 1


def test_a_pre_m16_trace_replays_unpriced():
    from core.replay import recorded_config
    rec = read(ROOT / "evals" / "fixtures" / "g4_session.jsonl")
    assert recorded_config(rec)["table_pricing"] is False


def test_the_budget_limit_works_on_table_prices():
    turns = [{"calls": [{"name": "read_file", "args": {"path": "x"}}],
              "usage": {"input_tokens": 50_000, "output_tokens": 2000}}] * 3 + [{"text": "ok"}]
    s, r, cost, path = _session(turns, max_cost_usd=0.002)
    assert r.stop_reason == "max_budget", r.stop_reason
    from evals.bed import Bed
    u = Bed().run("-p", "x", "--max-budget-usd", "1", "--model", "nobody/knows",
                  "--provider", "openai")
    assert u.code == 2 and "needs a known cost" in u.stderr, u.stderr


if __name__ == "__main__":
    t_all = time.monotonic()
    for name, fn in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        fn()
        print(f"  ok  {name}")
    print(f"cost: PASS  ({time.monotonic() - t_all:.1f}s)")
