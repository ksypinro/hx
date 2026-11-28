# ledger -- a personal-finance ledger library

Build the Python package `ledger/` (standard library only; Python 3.11+)
that reads a plain-text ledger and reports on it. Money is integer **cents**
everywhere: never use float for an amount.

A ledger file has one entry per line:

    2026-03-14 | groceries | -12.50 | weekly shop

Fields are separated by `|`, surrounded by optional spaces: date, category,
amount, and an optional note (the note may contain `|`).

There are three features. Build them in order; each depends on the ones
before it. Each is done when its acceptance criteria hold.

## F1 -- parse one line  (`ledger/parse.py`)

`parse_line(line: str) -> Entry | None`, and a frozen dataclass
`Entry(date: datetime.date, category: str, cents: int, note: str)`.

- A blank line, or one whose first non-space character is `#`, returns None.
- The date is ISO `YYYY-MM-DD`; anything else is invalid.
- The category is trimmed at both ends (spaces inside it are kept as they
  are) and title-cased: ` eating out ` -> `Eating Out`. An empty category
  is invalid.
- The amount accepts an optional sign (`+`/`-`), thousands separators
  (`1,234.50`), and accounting negatives in parentheses (`(12.50)` is
  -1250). It has at most two decimal places: `12` -> 1200, `12.5` -> 1250,
  `12.505` is invalid.
- The note is everything after the third `|`, trimmed; `""` when absent.
- Invalid input raises `ValueError`, whose message names the field that
  was wrong: one of `date`, `category`, `amount`, or `fields` (fewer than
  three fields).

## F2 -- summarise entries  (`ledger/summary.py`)

`totals(entries, month: str | None = None) -> dict[str, int]` and
`balance(entries, month: str | None = None) -> int`.

- `totals` sums cents per category. With `month="2026-03"`, only entries
  dated in that month count.
- The category `Transfer` moves money between your own accounts: it is
  left out of both `totals` and `balance`.
- `balance` is the sum of every counted entry.
- Categories whose total is exactly 0 are left out of `totals`.

## F3 -- the report  (`ledger/report.py`, plus `python3 -m ledger`)

`render(path: str, month: str | None = None) -> str`, and a command line:
`python3 -m ledger report FILE [--month YYYY-MM]` prints `render(...)`.

- Lines that fail to parse are skipped and counted, never fatal.
- One row per category: the name left-aligned in 20 columns, the amount
  right-aligned in 12. Rows are sorted by the absolute size of the total,
  largest first; ties by name.
- Amounts are formatted with thousands separators and two decimals;
  negatives in parentheses: 123456 -> `1,234.56`, -1250 -> `(12.50)`.
- After the rows, a line of 32 `-`, then a `TOTAL` row (the balance), in
  the same format.
- If any lines were skipped, a last line: `N line(s) skipped`.
- The first line is a title: `Ledger report` with ` for YYYY-MM` appended
  when a month is given.

Example, for a file with three valid lines in March and one bad line:

    Ledger report for 2026-03
    Salary                  2,400.00
    Rent                    (950.00)
    Groceries                (42.10)
    --------------------------------
    TOTAL                   1,407.90
    1 line(s) skipped
