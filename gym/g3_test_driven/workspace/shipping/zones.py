"""Postcode -> shipping zone (SPEC.md, rule 1)."""

ZONES = {
    "SW1": "A", "SW3": "A", "EC1": "A", "WC2": "A", "SE1": "A",
    "M14": "B", "LS6": "B", "B15": "B", "CF1": "B", "BS8": "B",
    "BT7": "C", "IV2": "C", "AB1": "C", "PL4": "C",
    "ZE1": "D", "HS1": "D", "KW1": "D",
}


class UnknownPostcode(ValueError):
    pass


def normalise(postcode: str) -> str:
    return postcode.replace(" ", "").upper()


def zone_for(postcode: str) -> str:
    key = normalise(postcode)[:2]
    # Unknown prefixes fall back to the mainland rate.
    return ZONES.get(key, "B")
