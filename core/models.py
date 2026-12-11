"""M16 -- the model table: windows, tool calling and prices (spec MOD-3, MOD-6;
walkthrough sections 13-15).

core/models.json is committed evidence, not configuration: every entry says
where its numbers came from and when, and null means UNKNOWN. Nothing here is
fetched at run time. A model that is not in the table is "unknown" in every
field -- the budget alone applies, tool calling is not verified, and its cost
is unknown unless the provider reports one.

price() is the one place a cost is computed (K5): reported wins, then the
table, else (None, "unknown") -- never 0.0 for unknown, because a missing price
that counts as free turns every budget limit into a lie.

Book: 1.2 (the model interface: windows, prices, tool calling).
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

TABLE = Path(__file__).with_name("models.json")


@dataclass(frozen=True)
class Price:
    input: float
    cached_input: float
    output: float
    cache_write: float | None = None
    per: int = 1_000_000
    source: str = ""
    as_of: str = ""


@dataclass(frozen=True)
class ModelInfo:
    name: str
    known: bool = False
    window: int | None = None
    max_output: int | None = None
    tools: bool | None = None            # None: not verified
    price: Price | None = None
    source: str = ""


@lru_cache(maxsize=1)
def _load(path: str = str(TABLE)) -> dict:
    return json.loads(Path(path).read_text())


def table() -> dict:
    return _load()["models"]


def lookup(name: str | None) -> ModelInfo:
    if not name:
        return ModelInfo("?")
    models = table()
    key = name if name in models else next(
        (k for k, v in models.items() if name in v.get("aliases", ())), None)
    if key is None:
        return ModelInfo(name)
    m = models[key]
    p = m.get("price")
    price = Price(p["input"], p["cached_input"], p["output"], p.get("cache_write"),
                  p.get("per", 1_000_000), p.get("source", ""), p.get("as_of", "")) if p else None
    return ModelInfo(key, True, m.get("window"), m.get("max_output"), m.get("tools"),
                     price, m.get("source", ""))


def table_price(model: str | None, input_tokens: int, cached: int = 0, cache_write: int = 0,
                output: int = 0) -> float | None:
    p = lookup(model).price
    if p is None:
        return None
    fresh = max(0, input_tokens - cached - cache_write)
    usd = (fresh * p.input + cached * p.cached_input
           + cache_write * (p.cache_write if p.cache_write is not None else p.input)
           + output * p.output) / p.per
    return round(usd, 9)


def price(model: str | None, usage, *, table_ok: bool = True) -> tuple[float | None, str]:
    """(cost in USD, source): "reported" | "table" | "unknown"."""
    if usage.cost_usd is not None:
        return usage.cost_usd, "reported"
    if table_ok:
        c = table_price(model, usage.input_tokens, usage.cached_tokens,
                        usage.cache_write_tokens, usage.output_tokens)
        if c is not None:
            return c, "table"
    return None, "unknown"


def budget_tokens(configured: int | None, info: ModelInfo, max_tokens: int | None) -> tuple[int | None, str]:
    """M16 (CTX-5): the budget never exceeds the window minus the output reserve."""
    if info.window is None or configured is None:
        return configured, "setting"
    cap = info.window - (info.max_output or max_tokens or 0)
    return (cap, "window") if cap < configured else (configured, "setting")
