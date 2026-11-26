import unittest

from shipping import shipping_cost


class BasePriceTests(unittest.TestCase):
    def test_zone_a(self):
        self.assertEqual(shipping_cost("EC1A 1BB", 1.0, 2000), 399)

    def test_zone_c(self):
        self.assertEqual(shipping_cost("BT7 1NN", 1.0, 2000), 799)


class WeightTests(unittest.TestCase):
    def test_two_kilos_included(self):
        self.assertEqual(shipping_cost("M14 5AA", 2.0, 2000), 549)

    def test_part_kilo_counts_as_a_kilo(self):
        self.assertEqual(shipping_cost("M14 5AA", 2.1, 2000), 549 + 120)

    def test_just_over_three_kilos(self):
        self.assertEqual(shipping_cost("M14 5AA", 3.01, 2000), 549 + 240)


class FreeShippingTests(unittest.TestCase):
    def test_free_over_fifty(self):
        self.assertEqual(shipping_cost("SE1 7PB", 1.0, 6000), 0)

    def test_discount_counts_against_threshold(self):
        # £52 basket, £5 discount: £47 after discount, so shipping is charged.
        self.assertEqual(shipping_cost("SE1 7PB", 1.0, 5200, discount=500), 399)

    def test_islands_never_free(self):
        self.assertEqual(shipping_cost("ZE1 0AA", 1.0, 9000), 1299)


if __name__ == "__main__":
    unittest.main()
