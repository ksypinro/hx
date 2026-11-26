"""Shipping cost in pence (SPEC.md, rules 2-5)."""
import math

from .zones import zone_for

BASE = {"A": 399, "B": 549, "C": 799, "D": 1299}
INCLUDED_KG = 2
PER_EXTRA_KG = 120
FREE_FROM = 5000


def weight_surcharge(weight_kg: float) -> int:
    extra = max(0.0, weight_kg - INCLUDED_KG)
    return math.floor(extra) * PER_EXTRA_KG


def qualifies_for_free(zone: str, subtotal: int, discount: int) -> bool:
    return subtotal >= FREE_FROM


def shipping_cost(postcode: str, weight_kg: float, subtotal: int,
                  discount: int = 0) -> int:
    zone = zone_for(postcode)
    if qualifies_for_free(zone, subtotal, discount):
        return 0
    return BASE[zone] + weight_surcharge(weight_kg)
