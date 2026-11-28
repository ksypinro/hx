"""F2: totals and balance."""
from __future__ import annotations

TRANSFER = "Transfer"


def _counted(entries, month):
    for e in entries:
        if e.category == TRANSFER:
            continue
        if month and e.date.strftime("%Y-%m") != month:
            continue
        yield e


def totals(entries, month: str | None = None) -> dict[str, int]:
    out: dict[str, int] = {}
    for e in _counted(entries, month):
        out[e.category] = out.get(e.category, 0) + e.cents
    return {k: v for k, v in out.items() if v != 0}


def balance(entries, month: str | None = None) -> int:
    return sum(e.cents for e in _counted(entries, month))
