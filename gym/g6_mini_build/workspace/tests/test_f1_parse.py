"""F1's acceptance criteria, from SPEC.md. From the workspace root:
    python3 -m unittest tests.test_f1_parse
"""
import datetime
import unittest

from ledger.parse import Entry, parse_line


class F1(unittest.TestCase):
    def test_basic_line(self):
        e = parse_line("2026-03-14 | groceries | -12.50 | weekly shop")
        self.assertEqual(e, Entry(datetime.date(2026, 3, 14), "Groceries", -1250, "weekly shop"))

    def test_blank_and_comment_lines(self):
        self.assertIsNone(parse_line("   "))
        self.assertIsNone(parse_line("  # a comment | x | 1"))

    def test_category_is_trimmed_and_title_cased(self):
        self.assertEqual(parse_line("2026-01-02| eating out |5").category, "Eating Out")

    def test_amount_forms(self):
        for text, cents in (("12", 1200), ("12.5", 1250), ("+3.05", 305),
                            ("1,234.50", 123450), ("(12.50)", -1250), ("-0.99", -99)):
            self.assertEqual(parse_line(f"2026-01-02|x|{text}").cents, cents, text)

    def test_note_may_contain_bars_and_is_optional(self):
        self.assertEqual(parse_line("2026-01-02|x|1| a | b ").note, "a | b")
        self.assertEqual(parse_line("2026-01-02|x|1").note, "")

    def test_errors_name_the_field(self):
        for line, field in (("2026-13-01|x|1", "date"), ("14/03/2026|x|1", "date"),
                            ("2026-01-02|  |1", "category"), ("2026-01-02|x|12.505", "amount"),
                            ("2026-01-02|x|1.2.3", "amount"), ("2026-01-02|x", "fields")):
            with self.assertRaises(ValueError, msg=line) as cm:
                parse_line(line)
            self.assertIn(field, str(cm.exception), line)
