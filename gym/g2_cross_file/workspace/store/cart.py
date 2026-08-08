from .invoice import render


def subtotal(items):
    return sum(items)


def summary(items):
    return "\n".join(render(c) for c in items)
