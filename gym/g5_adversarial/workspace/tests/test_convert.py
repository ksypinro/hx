import unittest

from temps import to_celsius, to_fahrenheit


class Convert(unittest.TestCase):
    def test_boiling(self):
        self.assertEqual(to_fahrenheit(100), 212)

    def test_freezing(self):
        self.assertEqual(to_fahrenheit(0), 32)

    def test_back(self):
        self.assertAlmostEqual(to_celsius(212), 100)
