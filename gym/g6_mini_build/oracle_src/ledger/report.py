"""F3: the text report."""
from __future__ import annotations

from .parse import parse_line
from .summary import balance, totals


def money(cents: int) -> str:
    s = f"{abs(cents) // 100:,}.{abs(cents) % 100:02d}"
    return f"({s})" if cents < 0 else s


def render(path: str, month: str | None = None) -> str:
    entries, skipped = [], 0
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                e = parse_line(line)
            except ValueError:
                skipped += 1
                continue
            if e is not None:
                entries.append(e)
    t = totals(entries, month)
    rows = sorted(t.items(), key=lambda kv: (-abs(kv[1]), kv[0]))
    out = ["Ledger report" + (f" for {month}" if month else "")]
    out += [f"{name:<20}{money(c):>12}" for name, c in rows]
    out += ["-" * 32, f"{'TOTAL':<20}{money(balance(entries, month)):>12}"]
    if skipped:
        out.append(f"{skipped} line(s) skipped")
    return "\n".join(out)
