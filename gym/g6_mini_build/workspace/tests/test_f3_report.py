"""F3's acceptance criteria, from SPEC.md."""
import os
import subprocess
import sys
import tempfile
import unittest

from ledger.report import render

FILE = """2026-03-01 | rent | -950.00 | March
2026-03-25 | salary | 2,400.00
2026-03-14 | groceries | -42.10 | weekly shop
2026-03-15 | groceries | oops
2026-02-11 | salary | 2,400.00
"""
WANT_MARCH = """Ledger report for 2026-03
Salary                  2,400.00
Rent                    (950.00)
Groceries                (42.10)
--------------------------------
TOTAL                   1,407.90
1 line(s) skipped"""


class F3(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".txt")
        with os.fdopen(fd, "w") as f:
            f.write(FILE)

    def tearDown(self):
        os.unlink(self.path)

    def test_the_spec_example(self):
        self.assertEqual(render(self.path, month="2026-03").rstrip("\n"), WANT_MARCH)

    def test_all_months_title_and_thousands(self):
        out = render(self.path).splitlines()
        self.assertEqual(out[0], "Ledger report")
        self.assertEqual(out[1], "Salary                  4,800.00")
        self.assertEqual(out[-2], "TOTAL                   3,807.90")

    def test_no_skipped_line_when_none_skipped(self):
        with open(self.path, "w") as f:
            f.write("2026-01-01 | a | 1\n")
        self.assertNotIn("skipped", render(self.path))

    def test_command_line(self):
        r = subprocess.run([sys.executable, "-m", "ledger", "report", self.path,
                            "--month", "2026-03"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.rstrip("\n"), WANT_MARCH)
