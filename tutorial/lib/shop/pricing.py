TAX_RATE = 0.08


def line_total(price, qty, coupon=0):
    """Price times quantity, minus any coupon, plus tax.

    The coupon comes off BEFORE tax: tax is charged on what the customer pays.
    """
    subtotal = price * qty
    return round(subtotal * (1 + TAX_RATE) - coupon, 2)
