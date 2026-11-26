"""The known-good fix: three lines in two files."""
from pathlib import Path


def apply(workspace: Path) -> None:
    z = workspace / "shipping" / "zones.py"
    z.write_text(z.read_text().replace("normalise(postcode)[:2]", "normalise(postcode)[:3]").replace(
        '    # Unknown prefixes fall back to the mainland rate.\n    return ZONES.get(key, "B")',
        "    try:\n        return ZONES[key]\n    except KeyError:\n        raise UnknownPostcode(postcode) from None"))
    r = workspace / "shipping" / "rates.py"
    t = r.read_text()
    t = t.replace("return math.floor(extra) * PER_EXTRA_KG", "return math.ceil(extra) * PER_EXTRA_KG")
    t = t.replace("    return subtotal >= FREE_FROM", '    if zone == "D":\n        return False\n    return subtotal - discount >= FREE_FROM')
    r.write_text(t)
