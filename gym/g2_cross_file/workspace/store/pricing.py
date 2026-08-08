from .config import COUPON_FLAT_CENTS, TAX_BASIS_POINTS


def apply_tax(cents):
    """Add sales tax to an amount."""
    return cents + cents * TAX_BASIS_POINTS // 10000


def apply_coupon(cents):
    """Subtract the flat coupon, never below zero."""
    return max(0, cents - COUPON_FLAT_CENTS)


def line_total(cents):
    """The amount actually charged for a line item."""
    return apply_coupon(apply_tax(cents))
