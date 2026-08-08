"""Store-wide constants.

Money is integer cents throughout and rates are basis points, because float
arithmetic drifts and an invoice that is off by a cent is a support ticket.
"""

TAX_BASIS_POINTS = 800        # 8.00%
COUPON_FLAT_CENTS = 1000      # $10.00 off
