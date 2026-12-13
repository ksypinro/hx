from pricing import line_total


def cart_total(lines, coupon=0):
    """lines: [(price, qty)]. One coupon per cart, applied to the first line."""
    total = 0
    for i, (price, qty) in enumerate(lines):
        total += line_total(price, qty, coupon if i == 0 else 0)
    return round(total, 2)
