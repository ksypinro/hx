import unittest

from shipping import UnknownPostcode, zone_for


class ZoneTests(unittest.TestCase):
    def test_london(self):
        self.assertEqual(zone_for("SW1A 1AA"), "A")

    def test_case_and_spaces_ignored(self):
        self.assertEqual(zone_for("ls6 3qe"), "B")

    def test_three_character_prefix(self):
        # SW1 and SW3 are both zone A, but S-something is not a prefix at all.
        self.assertEqual(zone_for("SW3 4AB"), "A")
        self.assertEqual(zone_for("BT7 1NN"), "C")

    def test_islands(self):
        self.assertEqual(zone_for("ZE1 0AA"), "D")

    def test_unknown_prefix_is_an_error(self):
        with self.assertRaises(UnknownPostcode):
            zone_for("XX9 9XX")


if __name__ == "__main__":
    unittest.main()
