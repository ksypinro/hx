from .pricing import line_total


def render(cents):
    """Format a line item's charge as a currency string."""
    return f"${line_total(cents) / 100:.2f}"
