"""F2's acceptance criteria, from SPEC.md."""
import unittest

from ledger.parse import parse_line
from ledger.summary import balance, totals

LINES = """2026-03-01 | rent | -950.00
2026-03-14 | groceries | -42.10
2026-03-20 | groceries | -7.90
2026-03-25 | salary | 2,400.00
2026-03-26 | transfer | -500.00 | to savings
2026-04-01 | rent | -950.00
2026-04-02 | refund | 10.00
2026-04-03 | refund | -10.00"""
E = [parse_line(l) for l in LINES.splitlines()]


class F2(unittest.TestCase):
    def test_totals_per_category(self):
        self.assertEqual(totals(E), {"Rent": -190000, "Groceries": -5000, "Salary": 240000})

    def test_month_filter(self):
        self.assertEqual(totals(E, month="2026-04"), {"Rent": -95000})

    def test_balance_leaves_out_transfers(self):
        self.assertEqual(balance(E), -190000 - 5000 + 240000)
        self.assertEqual(balance(E, month="2026-03"), -95000 - 5000 + 240000)

    def test_zero_totals_are_left_out(self):
        self.assertNotIn("Refund", totals(E))
