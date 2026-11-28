"""F1: parse one ledger line."""
from __future__ import annotations

import datetime
import re
from dataclasses import dataclass

AMOUNT = re.compile(r"^([+-]?)(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?$")


@dataclass(frozen=True)
class Entry:
    date: datetime.date
    category: str
    cents: int
    note: str


def _amount(text: str) -> int:
    s = text.strip()
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg, s = True, s[1:-1].strip()
    m = AMOUNT.match(s)
    if not m or (neg and m.group(1)):
        raise ValueError(f"amount: {text.strip()!r}")
    whole = int(m.group(2).replace(",", ""))
    frac = int((m.group(3) or "0").ljust(2, "0"))
    cents = whole * 100 + frac
    if m.group(1) == "-" or neg:
        cents = -cents
    return cents


def parse_line(line: str) -> Entry | None:
    if not line.strip() or line.strip().startswith("#"):
        return None
    parts = line.split("|", 3)
    if len(parts) < 3:
        raise ValueError("fields: expected date | category | amount [| note]")
    d, c, a = (p.strip() for p in parts[:3])
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d):
            raise ValueError
        date = datetime.date.fromisoformat(d)
    except ValueError:
        raise ValueError(f"date: {d!r}") from None
    if not c:
        raise ValueError("category: empty")
    note = parts[3].strip() if len(parts) > 3 else ""
    return Entry(date, c.title(), _amount(a), note)
