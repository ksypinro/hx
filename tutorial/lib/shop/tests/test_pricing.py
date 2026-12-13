import unittest

from cart import cart_total
from pricing import line_total


class LineTotal(unittest.TestCase):
    def test_no_coupon(self):
        self.assertEqual(line_total(10, 2), 21.6)

    def test_coupon_comes_off_before_tax(self):
        self.assertEqual(line_total(10, 2, coupon=5), 16.2)

    def test_cart(self):
        self.assertEqual(cart_total([(10, 2), (4, 1)], coupon=5), 20.52)


if __name__ == "__main__":
    unittest.main()
