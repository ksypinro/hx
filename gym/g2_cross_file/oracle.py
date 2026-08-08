"""The known-good fix.

The eval runner applies this to a pristine copy to prove test.sh CAN pass. A
grader nobody has proved can pass is not a grader, it is a hope.

Note how small the fix is: one line, in one of five files. That is the point
of G2 -- the work is not the edit, it is finding which line, which requires
reading the symptom in invoice.py, the logic in pricing.py, the constants in
config.py and the intended order in ORDER.md.
"""
from pathlib import Path

FIXED = '''def line_total(cents):
    """The amount actually charged for a line item.

    Coupon first, then tax -- see ORDER.md. Tax is charged on the discounted
    amount, never on money the customer did not pay.
    """
    return apply_tax(apply_coupon(cents))
'''

BUGGY = '''def line_total(cents):
    """The amount actually charged for a line item."""
    return apply_coupon(apply_tax(cents))
'''


def apply(workspace: Path) -> None:
    p = workspace / "store" / "pricing.py"
    text = p.read_text(encoding="utf-8")
    if BUGGY not in text:
        raise AssertionError(
            "oracle is stale: pricing.py no longer contains the buggy "
            "line_total it was written against")
    p.write_text(text.replace(BUGGY, FIXED), encoding="utf-8")
