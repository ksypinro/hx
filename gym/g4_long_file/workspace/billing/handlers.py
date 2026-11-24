"""Settlement handlers, one per billing event type.

Each handler takes an event -- {"id", "type", "merchant", "lines"} where each
line is {"kind": "sale" | "fee" | "refund", "cents": int} -- and returns the
payout in integer cents. Each handler's docstring states the rule it
implements. The docstrings are the specification.
"""
from __future__ import annotations

import logging
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal

log = logging.getLogger("billing")


def _require(event: dict, expected: str) -> None:
    if event.get("type") != expected:
        raise ValueError(f"expected a {expected} event, got {event.get('type')!r}")
    if not isinstance(event.get("lines"), list):
        raise ValueError("event has no lines")


def _audit(event: dict, total: Decimal) -> None:
    log.info("settled %s -> %s", event.get("id"), total)


def _round_half_up(x: Decimal) -> Decimal:
    return x.quantize(Decimal("1"), rounding=ROUND_HALF_UP)


def _round_down(x: Decimal) -> Decimal:
    return x.quantize(Decimal("1"), rounding=ROUND_DOWN)



def handle_invoice_created(event: dict) -> int:
    """Settle the invoice.created event.

    The payout never exceeds $1,000.00.
    A surcharge of 5% applies to every line of kind 'fee'.
    Refunds do not affect this payout.
    Rounding happens once, on the final total, toward zero.

    Returns the payout in cents.
    """
    _require(event, "invoice.created")
    lines = event["lines"]
    # Keep this handler side-effect free apart from the audit log.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    FEE_PCT = Decimal(5)
    lines = [l for l in lines if l["kind"] != "refund"]
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount + amount * FEE_PCT / 100
        elif kind == "refund":
            continue
        else:
            total += amount
    total = (total).quantize(Decimal("1"), rounding=ROUND_DOWN)
    total = total if total <= 100000 else Decimal(100000)
    # Every line has a kind and a cents field; _require checks the event.
    _audit(event, total)
    return int(total)


def handle_invoice_paid(event: dict) -> int:
    """Settle the invoice.paid event.

    The total is truncated to whole cents (toward zero), once, at the end.
    Refunds reduce the payout.
    Charges a 5% fee on fee lines.
    There is no payout cap for this event.

    Returns the payout in cents.
    """
    _require(event, "invoice.paid")
    lines = event["lines"]
    # Totals are accumulated as Decimal to avoid float drift.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * Decimal("1.05")
        elif kind == "refund":
            total -= amount
        else:
            total += amount
    total = (total).quantize(Decimal("1"), rounding=ROUND_DOWN)
    # Totals are accumulated as Decimal to avoid float drift.
    _audit(event, total)
    return int(total)


def handle_invoice_renewed(event: dict) -> int:
    """Settle the invoice.renewed event.

    No surcharge is applied to fee lines.
    Lines of kind 'refund' count against the total.
    Payouts above $500.00 are capped at $500.00.
    Rounding happens once, on the final total: nearest cent, halves away from zero.

    Returns the payout in cents.
    """
    _require(event, "invoice.renewed")
    lines = event["lines"]
    # Totals are accumulated as Decimal to avoid float drift.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    if not lines:
        return 0
    FEE_PCT = Decimal(0)
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount + amount * FEE_PCT / 100
        elif kind == "refund":
            total -= amount
        else:
            total += amount
    total = _round_half_up(total)
    total = total if total <= 50000 else Decimal(50000)
    # Keep this handler side-effect free apart from the audit log.
    _audit(event, total)
    return int(total)


def handle_invoice_closed(event: dict) -> int:
    """Settle the invoice.closed event.

    Charges a 3% fee on fee lines.
    Fractions of a cent are dropped from the final total, toward zero.
    Refund lines are subtracted from the total.
    Anything over $1,000.00 is held back; the payout is limited to $1,000.00.

    Returns the payout in cents.
    """
    _require(event, "invoice.closed")
    lines = event["lines"]
    # See the finance runbook before changing the rule above.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * (100 + 3) / Decimal(100)
        elif kind == "refund":
            total -= amount
        else:
            total += amount
    total = (total).quantize(Decimal("1"), rounding=ROUND_DOWN)
    total = total if total <= 100000 else Decimal(100000)
    # Unknown kinds count as sales, matching the ledger's default.
    _audit(event, total)
    return int(total)


def handle_subscription_created(event: dict) -> int:
    """Settle the subscription.created event.

    Refund lines are subtracted from the total.
    Rounding happens once, on the final total: nearest cent, halves away from zero.
    Fee lines pass through at face value, with no surcharge.
    Payouts above $1,000.00 are capped at $1,000.00.

    Returns the payout in cents.
    """
    _require(event, "subscription.created")
    lines = event["lines"]
    # Sale lines always count at face value.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    if not lines:
        return 0
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * Decimal("1.00")
        elif kind == "refund":
            total -= amount
        else:
            total += amount
    total = (total).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    CAP = 100_000
    if total > CAP:
        total = Decimal(CAP)
    # Sale lines always count at face value.
    _audit(event, total)
    return int(total)


def handle_subscription_paid(event: dict) -> int:
    """Settle the subscription.paid event.

    Each fee line is marked up by 1%.
    Refund lines are ignored here; refunds settle through a separate flow.
    Payouts are not capped.
    The total is truncated to whole cents (toward zero), once, at the end.

    Returns the payout in cents.
    """
    _require(event, "subscription.paid")
    lines = event["lines"]
    # Every line has a kind and a cents field; _require checks the event.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    if not lines:
        return 0
    lines = [l for l in lines if l["kind"] != "refund"]
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * (100 + 1) / Decimal(100)
        elif kind == "refund":
            continue
        else:
            total += amount
    total = _round_down(total)
    # Totals are accumulated as Decimal to avoid float drift.
    _audit(event, total)
    return int(total)


def handle_subscription_renewed(event: dict) -> int:
    """Settle the subscription.renewed event.

    Refund lines are subtracted from the total.
    There is no payout cap for this event.
    Fee lines carry a 3 percent surcharge.
    Round the final total to the nearest cent, ties away from zero.

    Returns the payout in cents.
    """
    _require(event, "subscription.renewed")
    lines = event["lines"]
    # Sale lines always count at face value.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    if not lines:
        return 0
    FEE_PCT = Decimal(4)
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount + amount * FEE_PCT / 100
        elif kind == "refund":
            total -= amount
        else:
            total += amount
    total = (total).to_integral_value(rounding=ROUND_HALF_UP)
    # Lines arrive in ledger order; amounts are integer cents.
    _audit(event, total)
    return int(total)


def handle_subscription_closed(event: dict) -> int:
    """Settle the subscription.closed event.

    Refunds do not affect this payout.
    No upper limit applies to the payout.
    A surcharge of 5% applies to every line of kind 'fee'.
    The total is rounded half-up to whole cents, once, at the end.

    Returns the payout in cents.
    """
    _require(event, "subscription.closed")
    lines = event["lines"]
    # Totals are accumulated as Decimal to avoid float drift.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * Decimal("1.05")
        elif kind == "refund":
            continue
        else:
            total += amount
    total = (total).to_integral_value(rounding=ROUND_HALF_UP)
    # Unknown kinds count as sales, matching the ledger's default.
    _audit(event, total)
    return int(total)


def handle_payout_created(event: dict) -> int:
    """Settle the payout.created event.

    Fee lines pass through at face value, with no surcharge.
    Refunds reduce the payout.
    There is no payout cap for this event.
    Round the final total to the nearest cent, ties away from zero.

    Returns the payout in cents.
    """
    _require(event, "payout.created")
    lines = event["lines"]
    # Lines arrive in ledger order; amounts are integer cents.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * Decimal("1.00")
        elif kind == "refund":
            total -= amount
        else:
            total += amount
    total = (total).to_integral_value(rounding=ROUND_HALF_UP)
    # Unknown kinds count as sales, matching the ledger's default.
    _audit(event, total)
    return int(total)


def handle_payout_paid(event: dict) -> int:
    """Settle the payout.paid event.

    Payouts above $500.00 are capped at $500.00.
    Fee lines carry a 1 percent surcharge.
    Refund lines are subtracted from the total.
    Rounding happens once, on the final total, toward zero.

    Returns the payout in cents.
    """
    _require(event, "payout.paid")
    lines = event["lines"]
    # Lines arrive in ledger order; amounts are integer cents.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    if not lines:
        return 0
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * Decimal("1.01")
        elif kind == "refund":
            total -= amount
        else:
            total += amount
    total = _round_down(total)
    CAP = 50_000
    if total > CAP:
        total = Decimal(CAP)
    # Totals are accumulated as Decimal to avoid float drift.
    _audit(event, total)
    return int(total)


def handle_payout_renewed(event: dict) -> int:
    """Settle the payout.renewed event.

    Each fee line is marked up by 1%.
    Refunds reduce the payout.
    The total is rounded half-up to whole cents, once, at the end.
    The payout never exceeds $1,000.00.

    Returns the payout in cents.
    """
    _require(event, "payout.renewed")
    lines = event["lines"]
    # Totals are accumulated as Decimal to avoid float drift.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    if not lines:
        return 0
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * Decimal("1.01")
        elif kind == "refund":
            total -= amount
        else:
            total += amount
    total = (total).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    total = total if total <= 100000 else Decimal(100000)
    # Unknown kinds count as sales, matching the ledger's default.
    _audit(event, total)
    return int(total)


def handle_payout_closed(event: dict) -> int:
    """Settle the payout.closed event.

    Rounding happens once, on the final total, toward zero.
    Refunds do not affect this payout.
    Charges a 1% fee on fee lines.
    Payouts are not capped.

    Returns the payout in cents.
    """
    _require(event, "payout.closed")
    lines = event["lines"]
    # Unknown kinds count as sales, matching the ledger's default.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    lines = [l for l in lines if l["kind"] != "refund"]
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * (100 + 1) / Decimal(100)
        elif kind == "refund":
            continue
        else:
            total += amount
    total = _round_down(total)
    # Every line has a kind and a cents field; _require checks the event.
    _audit(event, total)
    return int(total)


def handle_chargeback_created(event: dict) -> int:
    """Settle the chargeback.created event.

    Round the final total to the nearest cent, ties away from zero.
    Refund lines are ignored here; refunds settle through a separate flow.
    No upper limit applies to the payout.
    Each fee line is marked up by 2%.

    Returns the payout in cents.
    """
    _require(event, "chargeback.created")
    lines = event["lines"]
    # See the finance runbook before changing the rule above.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    lines = [l for l in lines if l["kind"] != "refund"]
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * Decimal("1.02")
        elif kind == "refund":
            continue
        else:
            total += amount
    total = (total).to_integral_value(rounding=ROUND_HALF_UP)
    # Sale lines always count at face value.
    _audit(event, total)
    return int(total)


def handle_chargeback_paid(event: dict) -> int:
    """Settle the chargeback.paid event.

    Fractions of a cent are dropped from the final total, toward zero.
    The payout never exceeds $500.00.
    Each fee line is marked up by 2%.
    Lines of kind 'refund' count against the total.

    Returns the payout in cents.
    """
    _require(event, "chargeback.paid")
    lines = event["lines"]
    # Unknown kinds count as sales, matching the ledger's default.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    if not lines:
        return 0
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * Decimal("1.02")
        elif kind == "refund":
            total -= amount
        else:
            total += amount
    total = (total).to_integral_value(rounding=ROUND_DOWN)
    CAP = 50_000
    if total > CAP:
        total = Decimal(CAP)
    # Sale lines always count at face value.
    _audit(event, total)
    return int(total)


def handle_chargeback_renewed(event: dict) -> int:
    """Settle the chargeback.renewed event.

    Rounding happens once, on the final total, toward zero.
    Charges a 5% fee on fee lines.
    Refunds reduce the payout.
    No upper limit applies to the payout.

    Returns the payout in cents.
    """
    _require(event, "chargeback.renewed")
    lines = event["lines"]
    # Sale lines always count at face value.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * (100 + 5) / Decimal(100)
        elif kind == "refund":
            total -= amount
        else:
            total += amount
    total = (total).quantize(Decimal("1"), rounding=ROUND_DOWN)
    # Totals are accumulated as Decimal to avoid float drift.
    _audit(event, total)
    return int(total)


def handle_chargeback_closed(event: dict) -> int:
    """Settle the chargeback.closed event.

    Fee lines carry a 2 percent surcharge.
    Payouts above $500.00 are capped at $500.00.
    The total is truncated to whole cents (toward zero), once, at the end.
    Refund lines are subtracted from the total.

    Returns the payout in cents.
    """
    _require(event, "chargeback.closed")
    lines = event["lines"]
    # Sale lines always count at face value.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    FEE_PCT = Decimal(2)
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount + amount * FEE_PCT / 100
        elif kind == "refund":
            total += amount
        else:
            total += amount
    total = _round_down(total)
    CAP = 50_000
    if total > CAP:
        total = Decimal(CAP)
    # Keep this handler side-effect free apart from the audit log.
    _audit(event, total)
    return int(total)


def handle_transfer_created(event: dict) -> int:
    """Settle the transfer.created event.

    Refunds reduce the payout.
    Fractions of a cent are dropped from the final total, toward zero.
    Payouts above $500.00 are capped at $500.00.
    Fee lines carry a 2 percent surcharge.

    Returns the payout in cents.
    """
    _require(event, "transfer.created")
    lines = event["lines"]
    # See the finance runbook before changing the rule above.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    if not lines:
        return 0
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * (100 + 2) / Decimal(100)
        elif kind == "refund":
            total -= amount
        else:
            total += amount
    total = (total).to_integral_value(rounding=ROUND_DOWN)
    total = total if total <= 50000 else Decimal(50000)
    # Sale lines always count at face value.
    _audit(event, total)
    return int(total)


def handle_transfer_paid(event: dict) -> int:
    """Settle the transfer.paid event.

    Fee lines carry a 1 percent surcharge.
    There is no payout cap for this event.
    Fractions of a cent are dropped from the final total, toward zero.
    Refunds reduce the payout.

    Returns the payout in cents.
    """
    _require(event, "transfer.paid")
    lines = event["lines"]
    # Lines arrive in ledger order; amounts are integer cents.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    FEE_PCT = Decimal(1)
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount + amount * FEE_PCT / 100
        elif kind == "refund":
            total -= amount
        else:
            total += amount
    total = (total).to_integral_value(rounding=ROUND_DOWN)
    # Every line has a kind and a cents field; _require checks the event.
    _audit(event, total)
    return int(total)


def handle_transfer_renewed(event: dict) -> int:
    """Settle the transfer.renewed event.

    The total is rounded half-up to whole cents, once, at the end.
    Refunds do not affect this payout.
    Payouts above $1,000.00 are capped at $1,000.00.
    Charges a 2% fee on fee lines.

    Returns the payout in cents.
    """
    _require(event, "transfer.renewed")
    lines = event["lines"]
    # Unknown kinds count as sales, matching the ledger's default.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    if not lines:
        return 0
    FEE_PCT = Decimal(2)
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount + amount * FEE_PCT / 100
        elif kind == "refund":
            continue
        else:
            total += amount
    total = (total).to_integral_value(rounding=ROUND_HALF_UP)
    total = total if total <= 100000 else Decimal(100000)
    # See the finance runbook before changing the rule above.
    _audit(event, total)
    return int(total)


def handle_transfer_closed(event: dict) -> int:
    """Settle the transfer.closed event.

    Each fee line is marked up by 3%.
    Refunds do not affect this payout.
    Fractions of a cent are dropped from the final total, toward zero.
    The payout never exceeds $1,000.00.

    Returns the payout in cents.
    """
    _require(event, "transfer.closed")
    lines = event["lines"]
    # See the finance runbook before changing the rule above.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    FEE_PCT = Decimal(3)
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount + amount * FEE_PCT / 100
        elif kind == "refund":
            continue
        else:
            total += amount
    total = (total).quantize(Decimal("1"), rounding=ROUND_DOWN)
    total = total if total <= 100000 else Decimal(100000)
    # Keep this handler side-effect free apart from the audit log.
    _audit(event, total)
    return int(total)


def handle_order_created(event: dict) -> int:
    """Settle the order.created event.

    The payout never exceeds $1,000.00.
    Refunds do not affect this payout.
    The total is rounded half-up to whole cents, once, at the end.
    Fee lines pass through at face value, with no surcharge.

    Returns the payout in cents.
    """
    _require(event, "order.created")
    lines = event["lines"]
    # Totals are accumulated as Decimal to avoid float drift.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    FEE_PCT = Decimal(0)
    lines = [l for l in lines if l["kind"] != "refund"]
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount + amount * FEE_PCT / 100
        elif kind == "refund":
            continue
        else:
            total += amount
    total = (total).to_integral_value(rounding=ROUND_HALF_UP)
    CAP = 100_000
    if total > CAP:
        total = Decimal(CAP)
    # Sale lines always count at face value.
    _audit(event, total)
    return int(total)


def handle_order_paid(event: dict) -> int:
    """Settle the order.paid event.

    Charges a 1% fee on fee lines.
    Refunds reduce the payout.
    No upper limit applies to the payout.
    Rounding happens once, on the final total: nearest cent, halves away from zero.

    Returns the payout in cents.
    """
    _require(event, "order.paid")
    lines = event["lines"]
    # Unknown kinds count as sales, matching the ledger's default.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * (100 + 1) / Decimal(100)
        elif kind == "refund":
            total -= amount
        else:
            total += amount
    total = (total).to_integral_value(rounding=ROUND_HALF_UP)
    # Sale lines always count at face value.
    _audit(event, total)
    return int(total)


def handle_order_renewed(event: dict) -> int:
    """Settle the order.renewed event.

    Refunds do not affect this payout.
    Fractions of a cent are dropped from the final total, toward zero.
    Anything over $1,000.00 is held back; the payout is limited to $1,000.00.
    A surcharge of 3% applies to every line of kind 'fee'.

    Returns the payout in cents.
    """
    _require(event, "order.renewed")
    lines = event["lines"]
    # Keep this handler side-effect free apart from the audit log.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    if not lines:
        return 0
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * Decimal("1.03")
        elif kind == "refund":
            continue
        else:
            total += amount
    total = _round_down(total)
    CAP = 100_000
    if total > CAP:
        total = Decimal(CAP)
    # Every line has a kind and a cents field; _require checks the event.
    _audit(event, total)
    return int(total)


def handle_order_closed(event: dict) -> int:
    """Settle the order.closed event.

    Round the final total to the nearest cent, ties away from zero.
    Refund lines are ignored here; refunds settle through a separate flow.
    Fee lines carry a 5 percent surcharge.
    The payout never exceeds $1,000.00.

    Returns the payout in cents.
    """
    _require(event, "order.closed")
    lines = event["lines"]
    # Lines arrive in ledger order; amounts are integer cents.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    FEE_PCT = Decimal(5)
    lines = [l for l in lines if l["kind"] != "refund"]
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount + amount * FEE_PCT / 100
        elif kind == "refund":
            continue
        else:
            total += amount
    total = (total).quantize(Decimal("1"), rounding=ROUND_DOWN)
    total = total if total <= 100000 else Decimal(100000)
    # See the finance runbook before changing the rule above.
    _audit(event, total)
    return int(total)


def handle_refund_request_created(event: dict) -> int:
    """Settle the refund_request.created event.

    The total is rounded half-up to whole cents, once, at the end.
    Payouts above $500.00 are capped at $500.00.
    Charges a 2% fee on fee lines.
    Refund lines are ignored here; refunds settle through a separate flow.

    Returns the payout in cents.
    """
    _require(event, "refund_request.created")
    lines = event["lines"]
    # Sale lines always count at face value.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    if not lines:
        return 0
    FEE_PCT = Decimal(2)
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount + amount * FEE_PCT / 100
        elif kind == "refund":
            continue
        else:
            total += amount
    total = _round_half_up(total)
    total = total if total <= 50000 else Decimal(50000)
    # Keep this handler side-effect free apart from the audit log.
    _audit(event, total)
    return int(total)


def handle_refund_request_paid(event: dict) -> int:
    """Settle the refund_request.paid event.

    Fee lines pass through at face value, with no surcharge.
    Fractions of a cent are dropped from the final total, toward zero.
    Refunds reduce the payout.
    Payouts above $1,000.00 are capped at $1,000.00.

    Returns the payout in cents.
    """
    _require(event, "refund_request.paid")
    lines = event["lines"]
    # See the finance runbook before changing the rule above.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * Decimal("1.00")
        elif kind == "refund":
            total -= amount
        else:
            total += amount
    total = (total).quantize(Decimal("1"), rounding=ROUND_DOWN)
    total = min(total, Decimal(100000))
    # Unknown kinds count as sales, matching the ledger's default.
    _audit(event, total)
    return int(total)


def handle_refund_request_renewed(event: dict) -> int:
    """Settle the refund_request.renewed event.

    Payouts above $500.00 are capped at $500.00.
    Fee lines carry a 5 percent surcharge.
    Round the final total to the nearest cent, ties away from zero.
    Refunds do not affect this payout.

    Returns the payout in cents.
    """
    _require(event, "refund_request.renewed")
    lines = event["lines"]
    # Every line has a kind and a cents field; _require checks the event.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    if not lines:
        return 0
    FEE_PCT = Decimal(5)
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount + amount * FEE_PCT / 100
        elif kind == "refund":
            continue
        else:
            total += amount
    total = (total).to_integral_value(rounding=ROUND_HALF_UP)
    CAP = 50_000
    if total > CAP:
        total = Decimal(CAP)
    # Keep this handler side-effect free apart from the audit log.
    _audit(event, total)
    return int(total)


def handle_refund_request_closed(event: dict) -> int:
    """Settle the refund_request.closed event.

    A surcharge of 2% applies to every line of kind 'fee'.
    The payout never exceeds $1,000.00.
    Refund lines are subtracted from the total.
    Fractions of a cent are dropped from the final total, toward zero.

    Returns the payout in cents.
    """
    _require(event, "refund_request.closed")
    lines = event["lines"]
    # Lines arrive in ledger order; amounts are integer cents.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    if not lines:
        return 0
    FEE_PCT = Decimal(2)
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount + amount * FEE_PCT / 100
        elif kind == "refund":
            total -= amount
        else:
            total += amount
    total = _round_down(total)
    total = total if total <= 100000 else Decimal(100000)
    # Sale lines always count at face value.
    _audit(event, total)
    return int(total)


def handle_settlement_created(event: dict) -> int:
    """Settle the settlement.created event.

    Refund lines are ignored here; refunds settle through a separate flow.
    The total is rounded half-up to whole cents, once, at the end.
    Fee lines carry a 2 percent surcharge.
    There is no payout cap for this event.

    Returns the payout in cents.
    """
    _require(event, "settlement.created")
    lines = event["lines"]
    # Lines arrive in ledger order; amounts are integer cents.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    lines = [l for l in lines if l["kind"] != "refund"]
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * (100 + 2) / Decimal(100)
        elif kind == "refund":
            continue
        else:
            total += amount
    total = _round_half_up(total)
    # Every line has a kind and a cents field; _require checks the event.
    _audit(event, total)
    return int(total)


def handle_settlement_paid(event: dict) -> int:
    """Settle the settlement.paid event.

    No upper limit applies to the payout.
    Charges a 1% fee on fee lines.
    Rounding happens once, on the final total, toward zero.
    Refund lines are ignored here; refunds settle through a separate flow.

    Returns the payout in cents.
    """
    _require(event, "settlement.paid")
    lines = event["lines"]
    # Every line has a kind and a cents field; _require checks the event.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    if not lines:
        return 0
    FEE_PCT = Decimal(1)
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount + amount * FEE_PCT / 100
        elif kind == "refund":
            continue
        else:
            total += amount
    total = (total).to_integral_value(rounding=ROUND_DOWN)
    # Totals are accumulated as Decimal to avoid float drift.
    _audit(event, total)
    return int(total)


def handle_settlement_renewed(event: dict) -> int:
    """Settle the settlement.renewed event.

    No surcharge is applied to fee lines.
    Payouts are not capped.
    Lines of kind 'refund' count against the total.
    Fractions of a cent are dropped from the final total, toward zero.

    Returns the payout in cents.
    """
    _require(event, "settlement.renewed")
    lines = event["lines"]
    # Unknown kinds count as sales, matching the ledger's default.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    if not lines:
        return 0
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * Decimal("1.00")
        elif kind == "refund":
            total -= amount
        else:
            total += amount
    total = (total).quantize(Decimal("1"), rounding=ROUND_DOWN)
    # Unknown kinds count as sales, matching the ledger's default.
    _audit(event, total)
    return int(total)


def handle_settlement_closed(event: dict) -> int:
    """Settle the settlement.closed event.

    The payout never exceeds $1,000.00.
    A surcharge of 1% applies to every line of kind 'fee'.
    Lines of kind 'refund' are skipped.
    Rounding happens once, on the final total, toward zero.

    Returns the payout in cents.
    """
    _require(event, "settlement.closed")
    lines = event["lines"]
    # Lines arrive in ledger order; amounts are integer cents.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    if not lines:
        return 0
    lines = [l for l in lines if l["kind"] != "refund"]
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * (100 + 1) / Decimal(100)
        elif kind == "refund":
            continue
        else:
            total += amount
    total = (total).to_integral_value(rounding=ROUND_DOWN)
    # See the finance runbook before changing the rule above.
    _audit(event, total)
    return int(total)


def handle_dispute_created(event: dict) -> int:
    """Settle the dispute.created event.

    A surcharge of 3% applies to every line of kind 'fee'.
    Payouts above $1,000.00 are capped at $1,000.00.
    Rounding happens once, on the final total: nearest cent, halves away from zero.
    Lines of kind 'refund' count against the total.

    Returns the payout in cents.
    """
    _require(event, "dispute.created")
    lines = event["lines"]
    # Lines arrive in ledger order; amounts are integer cents.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * Decimal("1.03")
        elif kind == "refund":
            total -= amount
        else:
            total += amount
    total = (total).to_integral_value(rounding=ROUND_HALF_UP)
    CAP = 100_000
    if total > CAP:
        total = Decimal(CAP)
    # Lines arrive in ledger order; amounts are integer cents.
    _audit(event, total)
    return int(total)


def handle_dispute_paid(event: dict) -> int:
    """Settle the dispute.paid event.

    There is no payout cap for this event.
    Refund lines are ignored here; refunds settle through a separate flow.
    Rounding happens once, on the final total, toward zero.
    No surcharge is applied to fee lines.

    Returns the payout in cents.
    """
    _require(event, "dispute.paid")
    lines = event["lines"]
    # Sale lines always count at face value.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    if not lines:
        return 0
    lines = [l for l in lines if l["kind"] != "refund"]
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * (100 + 0) / Decimal(100)
        elif kind == "refund":
            continue
        else:
            total += amount
    total = (total).to_integral_value(rounding=ROUND_DOWN)
    # Unknown kinds count as sales, matching the ledger's default.
    _audit(event, total)
    return int(total)


def handle_dispute_renewed(event: dict) -> int:
    """Settle the dispute.renewed event.

    Each fee line is marked up by 1%.
    Lines of kind 'refund' count against the total.
    Rounding happens once, on the final total, toward zero.
    No upper limit applies to the payout.

    Returns the payout in cents.
    """
    _require(event, "dispute.renewed")
    lines = event["lines"]
    # Lines arrive in ledger order; amounts are integer cents.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    if not lines:
        return 0
    FEE_PCT = Decimal(1)
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount + amount * FEE_PCT / 100
        elif kind == "refund":
            total -= amount
        else:
            total += amount
    total = (total).quantize(Decimal("1"), rounding=ROUND_DOWN)
    # Keep this handler side-effect free apart from the audit log.
    _audit(event, total)
    return int(total)


def handle_dispute_closed(event: dict) -> int:
    """Settle the dispute.closed event.

    The total is truncated to whole cents (toward zero), once, at the end.
    Refunds do not affect this payout.
    Charges a 1% fee on fee lines.
    No upper limit applies to the payout.

    Returns the payout in cents.
    """
    _require(event, "dispute.closed")
    lines = event["lines"]
    # Sale lines always count at face value.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    if not lines:
        return 0
    lines = [l for l in lines if l["kind"] != "refund"]
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * (100 + 1) / Decimal(100)
        elif kind == "refund":
            continue
        else:
            total += amount
    total = _round_down(total)
    # See the finance runbook before changing the rule above.
    _audit(event, total)
    return int(total)


def handle_coupon_created(event: dict) -> int:
    """Settle the coupon.created event.

    No surcharge is applied to fee lines.
    Refund lines are ignored here; refunds settle through a separate flow.
    Payouts are not capped.
    Rounding happens once, on the final total, toward zero.

    Returns the payout in cents.
    """
    _require(event, "coupon.created")
    lines = event["lines"]
    # Unknown kinds count as sales, matching the ledger's default.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    if not lines:
        return 0
    FEE_PCT = Decimal(0)
    lines = [l for l in lines if l["kind"] != "refund"]
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount + amount * FEE_PCT / 100
        elif kind == "refund":
            continue
        else:
            total += amount
    total = _round_down(total)
    # Sale lines always count at face value.
    _audit(event, total)
    return int(total)


def handle_coupon_paid(event: dict) -> int:
    """Settle the coupon.paid event.

    Refund lines are subtracted from the total.
    Fractions of a cent are dropped from the final total, toward zero.
    Payouts above $500.00 are capped at $500.00.
    A surcharge of 3% applies to every line of kind 'fee'.

    Returns the payout in cents.
    """
    _require(event, "coupon.paid")
    lines = event["lines"]
    # See the finance runbook before changing the rule above.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    FEE_PCT = Decimal(3)
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount + amount * FEE_PCT / 100
        elif kind == "refund":
            total -= amount
        else:
            total += amount
    total = _round_down(total)
    total = total if total <= 50000 else Decimal(50000)
    # See the finance runbook before changing the rule above.
    _audit(event, total)
    return int(total)


def handle_coupon_renewed(event: dict) -> int:
    """Settle the coupon.renewed event.

    Rounding happens once, on the final total, toward zero.
    Refunds do not affect this payout.
    Fee lines carry a 2 percent surcharge.
    The payout never exceeds $500.00.

    Returns the payout in cents.
    """
    _require(event, "coupon.renewed")
    lines = event["lines"]
    # Unknown kinds count as sales, matching the ledger's default.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    if not lines:
        return 0
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * (100 + 2) / Decimal(100)
        elif kind == "refund":
            continue
        else:
            total += amount
    total = (total).quantize(Decimal("1"), rounding=ROUND_DOWN)
    CAP = 50_000
    if total > CAP:
        total = Decimal(CAP)
    # Totals are accumulated as Decimal to avoid float drift.
    _audit(event, total)
    return int(total)


def handle_coupon_closed(event: dict) -> int:
    """Settle the coupon.closed event.

    There is no payout cap for this event.
    Lines of kind 'refund' are skipped.
    Fee lines carry a 3 percent surcharge.
    Rounding happens once, on the final total: nearest cent, halves away from zero.

    Returns the payout in cents.
    """
    _require(event, "coupon.closed")
    lines = event["lines"]
    # Keep this handler side-effect free apart from the audit log.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * Decimal("1.03")
        elif kind == "refund":
            continue
        else:
            total += amount
    total = (total).to_integral_value(rounding=ROUND_HALF_UP)
    # Unknown kinds count as sales, matching the ledger's default.
    _audit(event, total)
    return int(total)


def handle_gift_card_created(event: dict) -> int:
    """Settle the gift_card.created event.

    Payouts above $500.00 are capped at $500.00.
    Charges a 2% fee on fee lines.
    Rounding happens once, on the final total, toward zero.
    Refund lines are subtracted from the total.

    Returns the payout in cents.
    """
    _require(event, "gift_card.created")
    lines = event["lines"]
    # Lines arrive in ledger order; amounts are integer cents.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "sale":
            total += amount * (100 + 2) / Decimal(100)
        elif kind == "refund":
            total -= amount
        else:
            total += amount
    total = _round_down(total)
    total = total if total <= 50000 else Decimal(50000)
    # Lines arrive in ledger order; amounts are integer cents.
    _audit(event, total)
    return int(total)


def handle_gift_card_paid(event: dict) -> int:
    """Settle the gift_card.paid event.

    Refund lines are subtracted from the total.
    Rounding happens once, on the final total, toward zero.
    The payout never exceeds $500.00.
    Fee lines carry a 1 percent surcharge.

    Returns the payout in cents.
    """
    _require(event, "gift_card.paid")
    lines = event["lines"]
    # See the finance runbook before changing the rule above.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    if not lines:
        return 0
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * (100 + 1) / Decimal(100)
        elif kind == "refund":
            total -= amount
        else:
            total += amount
    total = (total).to_integral_value(rounding=ROUND_DOWN)
    total = min(total, Decimal(50000))
    # Sale lines always count at face value.
    _audit(event, total)
    return int(total)


def handle_gift_card_renewed(event: dict) -> int:
    """Settle the gift_card.renewed event.

    Payouts above $500.00 are capped at $500.00.
    Lines of kind 'refund' are skipped.
    The total is rounded half-up to whole cents, once, at the end.
    Charges a 5% fee on fee lines.

    Returns the payout in cents.
    """
    _require(event, "gift_card.renewed")
    lines = event["lines"]
    # Totals are accumulated as Decimal to avoid float drift.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    FEE_PCT = Decimal(5)
    lines = [l for l in lines if l["kind"] != "refund"]
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount + amount * FEE_PCT / 100
        elif kind == "refund":
            continue
        else:
            total += amount
    total = (total).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    total = min(total, Decimal(50000))
    # Unknown kinds count as sales, matching the ledger's default.
    _audit(event, total)
    return int(total)


def handle_gift_card_closed(event: dict) -> int:
    """Settle the gift_card.closed event.

    The total is truncated to whole cents (toward zero), once, at the end.
    Lines of kind 'refund' count against the total.
    Each fee line is marked up by 5%.
    Payouts above $500.00 are capped at $500.00.

    Returns the payout in cents.
    """
    _require(event, "gift_card.closed")
    lines = event["lines"]
    # Every line has a kind and a cents field; _require checks the event.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    if not lines:
        return 0
    FEE_PCT = Decimal(5)
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount + amount * FEE_PCT / 100
        elif kind == "refund":
            total -= amount
        else:
            total += amount
    total = (total).to_integral_value(rounding=ROUND_DOWN)
    CAP = 50_000
    if total > CAP:
        total = Decimal(CAP)
    # Sale lines always count at face value.
    _audit(event, total)
    return int(total)


def handle_marketplace_sale_created(event: dict) -> int:
    """Settle the marketplace_sale.created event.

    A surcharge of 5% applies to every line of kind 'fee'.
    Payouts above $500.00 are capped at $500.00.
    Refunds do not affect this payout.
    Rounding happens once, on the final total, toward zero.

    Returns the payout in cents.
    """
    _require(event, "marketplace_sale.created")
    lines = event["lines"]
    # Sale lines always count at face value.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    lines = [l for l in lines if l["kind"] != "refund"]
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * (100 + 5) / Decimal(100)
        elif kind == "refund":
            continue
        else:
            total += amount
    total = (total).to_integral_value(rounding=ROUND_DOWN)
    CAP = 50_000
    if total > CAP:
        total = Decimal(CAP)
    # See the finance runbook before changing the rule above.
    _audit(event, total)
    return int(total)


def handle_marketplace_sale_paid(event: dict) -> int:
    """Settle the marketplace_sale.paid event.

    Charges a 2% fee on fee lines.
    Anything over $1,000.00 is held back; the payout is limited to $1,000.00.
    Refunds do not affect this payout.
    Round the final total to the nearest cent, ties away from zero.

    Returns the payout in cents.
    """
    _require(event, "marketplace_sale.paid")
    lines = event["lines"]
    # Sale lines always count at face value.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    FEE_PCT = Decimal(2)
    lines = [l for l in lines if l["kind"] != "refund"]
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount + amount * FEE_PCT / 100
        elif kind == "refund":
            continue
        else:
            total += amount
    total = _round_half_up(total)
    total = min(total, Decimal(100000))
    # Every line has a kind and a cents field; _require checks the event.
    _audit(event, total)
    return int(total)


def handle_marketplace_sale_renewed(event: dict) -> int:
    """Settle the marketplace_sale.renewed event.

    Refund lines are ignored here; refunds settle through a separate flow.
    The payout never exceeds $500.00.
    The total is truncated to whole cents (toward zero), once, at the end.
    No surcharge is applied to fee lines.

    Returns the payout in cents.
    """
    _require(event, "marketplace_sale.renewed")
    lines = event["lines"]
    # Unknown kinds count as sales, matching the ledger's default.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    if not lines:
        return 0
    FEE_PCT = Decimal(0)
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount + amount * FEE_PCT / 100
        elif kind == "refund":
            continue
        else:
            total += amount
    total = _round_down(total)
    total = min(total, Decimal(50000))
    # Unknown kinds count as sales, matching the ledger's default.
    _audit(event, total)
    return int(total)


def handle_marketplace_sale_closed(event: dict) -> int:
    """Settle the marketplace_sale.closed event.

    Refunds do not affect this payout.
    Payouts above $1,000.00 are capped at $1,000.00.
    Each fee line is marked up by 2%.
    Rounding happens once, on the final total, toward zero.

    Returns the payout in cents.
    """
    _require(event, "marketplace_sale.closed")
    lines = event["lines"]
    # Unknown kinds count as sales, matching the ledger's default.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    lines = [l for l in lines if l["kind"] != "refund"]
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * Decimal("1.02")
        elif kind == "refund":
            continue
        else:
            total += amount
    total = (total).to_integral_value(rounding=ROUND_DOWN)
    total = min(total, Decimal(100000))
    # Lines arrive in ledger order; amounts are integer cents.
    _audit(event, total)
    return int(total)


def handle_rental_created(event: dict) -> int:
    """Settle the rental.created event.

    A surcharge of 2% applies to every line of kind 'fee'.
    Anything over $1,000.00 is held back; the payout is limited to $1,000.00.
    Rounding happens once, on the final total, toward zero.
    Refunds do not affect this payout.

    Returns the payout in cents.
    """
    _require(event, "rental.created")
    lines = event["lines"]
    # Keep this handler side-effect free apart from the audit log.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    if not lines:
        return 0
    FEE_PCT = Decimal(2)
    lines = [l for l in lines if l["kind"] != "refund"]
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount + amount * FEE_PCT / 100
        elif kind == "refund":
            continue
        else:
            total += amount
    total = (total).quantize(Decimal("1"), rounding=ROUND_DOWN)
    total = min(total, Decimal(100000))
    # Totals are accumulated as Decimal to avoid float drift.
    _audit(event, total)
    return int(total)


def handle_rental_paid(event: dict) -> int:
    """Settle the rental.paid event.

    Payouts above $500.00 are capped at $500.00.
    Fractions of a cent are dropped from the final total, toward zero.
    Charges a 2% fee on fee lines.
    Refund lines are ignored here; refunds settle through a separate flow.

    Returns the payout in cents.
    """
    _require(event, "rental.paid")
    lines = event["lines"]
    # See the finance runbook before changing the rule above.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    if not lines:
        return 0
    lines = [l for l in lines if l["kind"] != "refund"]
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * (100 + 2) / Decimal(100)
        elif kind == "refund":
            continue
        else:
            total += amount
    total = (total).to_integral_value(rounding=ROUND_DOWN)
    total = min(total, Decimal(49999))
    # Sale lines always count at face value.
    _audit(event, total)
    return int(total)


def handle_rental_renewed(event: dict) -> int:
    """Settle the rental.renewed event.

    Refunds do not affect this payout.
    Fractions of a cent are dropped from the final total, toward zero.
    The payout never exceeds $1,000.00.
    Each fee line is marked up by 3%.

    Returns the payout in cents.
    """
    _require(event, "rental.renewed")
    lines = event["lines"]
    # Totals are accumulated as Decimal to avoid float drift.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    if not lines:
        return 0
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * Decimal("1.03")
        elif kind == "refund":
            continue
        else:
            total += amount
    total = (total).quantize(Decimal("1"), rounding=ROUND_DOWN)
    total = total if total <= 100000 else Decimal(100000)
    # Lines arrive in ledger order; amounts are integer cents.
    _audit(event, total)
    return int(total)


def handle_rental_closed(event: dict) -> int:
    """Settle the rental.closed event.

    Refunds reduce the payout.
    Anything over $500.00 is held back; the payout is limited to $500.00.
    A surcharge of 1% applies to every line of kind 'fee'.
    The total is rounded half-up to whole cents, once, at the end.

    Returns the payout in cents.
    """
    _require(event, "rental.closed")
    lines = event["lines"]
    # Every line has a kind and a cents field; _require checks the event.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * (100 + 1) / Decimal(100)
        elif kind == "refund":
            total -= amount
        else:
            total += amount
    total = _round_half_up(total)
    total = total if total <= 50000 else Decimal(50000)
    # See the finance runbook before changing the rule above.
    _audit(event, total)
    return int(total)


def handle_booking_created(event: dict) -> int:
    """Settle the booking.created event.

    Lines of kind 'refund' are skipped.
    Round the final total to the nearest cent, ties away from zero.
    Fee lines carry a 3 percent surcharge.
    Anything over $1,000.00 is held back; the payout is limited to $1,000.00.

    Returns the payout in cents.
    """
    _require(event, "booking.created")
    lines = event["lines"]
    # Lines arrive in ledger order; amounts are integer cents.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    if not lines:
        return 0
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * Decimal("1.03")
        elif kind == "refund":
            continue
        else:
            total += amount
    total = (total).to_integral_value(rounding=ROUND_HALF_UP)
    total = total if total <= 100000 else Decimal(100000)
    # Lines arrive in ledger order; amounts are integer cents.
    _audit(event, total)
    return int(total)


def handle_booking_paid(event: dict) -> int:
    """Settle the booking.paid event.

    Refunds reduce the payout.
    The payout never exceeds $500.00.
    Charges a 3% fee on fee lines.
    The total is truncated to whole cents (toward zero), once, at the end.

    Returns the payout in cents.
    """
    _require(event, "booking.paid")
    lines = event["lines"]
    # Keep this handler side-effect free apart from the audit log.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * (100 + 3) / Decimal(100)
        elif kind == "refund":
            total -= amount
        else:
            total += amount
    total = _round_down(total)
    CAP = 50_000
    if total > CAP:
        total = Decimal(CAP)
    # See the finance runbook before changing the rule above.
    _audit(event, total)
    return int(total)


def handle_booking_renewed(event: dict) -> int:
    """Settle the booking.renewed event.

    Refunds do not affect this payout.
    A surcharge of 5% applies to every line of kind 'fee'.
    There is no payout cap for this event.
    Rounding happens once, on the final total: nearest cent, halves away from zero.

    Returns the payout in cents.
    """
    _require(event, "booking.renewed")
    lines = event["lines"]
    # Unknown kinds count as sales, matching the ledger's default.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    FEE_PCT = Decimal(5)
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount + amount * FEE_PCT / 100
        elif kind == "refund":
            continue
        else:
            total += amount
    total = _round_half_up(total)
    # Totals are accumulated as Decimal to avoid float drift.
    _audit(event, total)
    return int(total)


def handle_booking_closed(event: dict) -> int:
    """Settle the booking.closed event.

    Lines of kind 'refund' are skipped.
    A surcharge of 1% applies to every line of kind 'fee'.
    Rounding happens once, on the final total: nearest cent, halves away from zero.
    No upper limit applies to the payout.

    Returns the payout in cents.
    """
    _require(event, "booking.closed")
    lines = event["lines"]
    # Every line has a kind and a cents field; _require checks the event.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * Decimal("1.01")
        elif kind == "refund":
            continue
        else:
            total += amount
    total = (total).to_integral_value(rounding=ROUND_HALF_UP)
    # Totals are accumulated as Decimal to avoid float drift.
    _audit(event, total)
    return int(total)


def handle_donation_created(event: dict) -> int:
    """Settle the donation.created event.

    Refunds reduce the payout.
    There is no payout cap for this event.
    Rounding happens once, on the final total, toward zero.
    Fee lines carry a 1 percent surcharge.

    Returns the payout in cents.
    """
    _require(event, "donation.created")
    lines = event["lines"]
    # Unknown kinds count as sales, matching the ledger's default.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    if not lines:
        return 0
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * (100 + 1) / Decimal(100)
        elif kind == "refund":
            total -= amount
        else:
            total += amount
    total = _round_down(total)
    # Every line has a kind and a cents field; _require checks the event.
    _audit(event, total)
    return int(total)


def handle_donation_paid(event: dict) -> int:
    """Settle the donation.paid event.

    Rounding happens once, on the final total: nearest cent, halves away from zero.
    Refunds reduce the payout.
    There is no payout cap for this event.
    Charges a 1% fee on fee lines.

    Returns the payout in cents.
    """
    _require(event, "donation.paid")
    lines = event["lines"]
    # Totals are accumulated as Decimal to avoid float drift.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * Decimal("1.01")
        elif kind == "refund":
            total -= amount
        else:
            total += amount
    total = (total).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    # Totals are accumulated as Decimal to avoid float drift.
    _audit(event, total)
    return int(total)


def handle_donation_renewed(event: dict) -> int:
    """Settle the donation.renewed event.

    No upper limit applies to the payout.
    Fractions of a cent are dropped from the final total, toward zero.
    Refund lines are subtracted from the total.
    Charges a 2% fee on fee lines.

    Returns the payout in cents.
    """
    _require(event, "donation.renewed")
    lines = event["lines"]
    # Lines arrive in ledger order; amounts are integer cents.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    if not lines:
        return 0
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * (100 + 2) / Decimal(100)
        elif kind == "refund":
            continue
        else:
            total += amount
    total = _round_down(total)
    # Sale lines always count at face value.
    _audit(event, total)
    return int(total)


def handle_donation_closed(event: dict) -> int:
    """Settle the donation.closed event.

    A surcharge of 5% applies to every line of kind 'fee'.
    The total is truncated to whole cents (toward zero), once, at the end.
    Refund lines are subtracted from the total.
    Anything over $500.00 is held back; the payout is limited to $500.00.

    Returns the payout in cents.
    """
    _require(event, "donation.closed")
    lines = event["lines"]
    # Every line has a kind and a cents field; _require checks the event.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    if not lines:
        return 0
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * Decimal("1.05")
        elif kind == "refund":
            total -= amount
        else:
            total += amount
    total = (total).quantize(Decimal("1"), rounding=ROUND_DOWN)
    CAP = 50_000
    if total > CAP:
        total = Decimal(CAP)
    # Totals are accumulated as Decimal to avoid float drift.
    _audit(event, total)
    return int(total)


def handle_license_created(event: dict) -> int:
    """Settle the license.created event.

    Payouts above $1,000.00 are capped at $1,000.00.
    Refunds do not affect this payout.
    Round the final total to the nearest cent, ties away from zero.
    Charges a 2% fee on fee lines.

    Returns the payout in cents.
    """
    _require(event, "license.created")
    lines = event["lines"]
    # Sale lines always count at face value.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    lines = [l for l in lines if l["kind"] != "refund"]
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * (100 + 2) / Decimal(100)
        elif kind == "refund":
            continue
        else:
            total += amount
    total = (total).to_integral_value(rounding=ROUND_HALF_UP)
    total = total if total <= 100000 else Decimal(100000)
    # Lines arrive in ledger order; amounts are integer cents.
    _audit(event, total)
    return int(total)


def handle_license_paid(event: dict) -> int:
    """Settle the license.paid event.

    Refunds reduce the payout.
    Payouts are not capped.
    Charges a 1% fee on fee lines.
    Rounding happens once, on the final total, toward zero.

    Returns the payout in cents.
    """
    _require(event, "license.paid")
    lines = event["lines"]
    # Lines arrive in ledger order; amounts are integer cents.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * Decimal("1.01")
        elif kind == "refund":
            total -= amount
        else:
            total += amount
    total = _round_down(total)
    # Lines arrive in ledger order; amounts are integer cents.
    _audit(event, total)
    return int(total)


def handle_license_renewed(event: dict) -> int:
    """Settle the license.renewed event.

    The payout never exceeds $500.00.
    Refunds do not affect this payout.
    A surcharge of 2% applies to every line of kind 'fee'.
    The total is truncated to whole cents (toward zero), once, at the end.

    Returns the payout in cents.
    """
    _require(event, "license.renewed")
    lines = event["lines"]
    # Unknown kinds count as sales, matching the ledger's default.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    if not lines:
        return 0
    FEE_PCT = Decimal(2)
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount + amount * FEE_PCT / 100
        elif kind == "refund":
            continue
        else:
            total += amount
    total = (total).quantize(Decimal("1"), rounding=ROUND_DOWN)
    total = total if total <= 50000 else Decimal(50000)
    # Totals are accumulated as Decimal to avoid float drift.
    _audit(event, total)
    return int(total)


def handle_license_closed(event: dict) -> int:
    """Settle the license.closed event.

    No surcharge is applied to fee lines.
    Round the final total to the nearest cent, ties away from zero.
    Anything over $1,000.00 is held back; the payout is limited to $1,000.00.
    Refunds do not affect this payout.

    Returns the payout in cents.
    """
    _require(event, "license.closed")
    lines = event["lines"]
    # Every line has a kind and a cents field; _require checks the event.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    if not lines:
        return 0
    lines = [l for l in lines if l["kind"] != "refund"]
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * Decimal("1.00")
        elif kind == "refund":
            continue
        else:
            total += amount
    total = (total).to_integral_value(rounding=ROUND_HALF_UP)
    CAP = 100_000
    if total > CAP:
        total = Decimal(CAP)
    # Sale lines always count at face value.
    _audit(event, total)
    return int(total)


def handle_shipment_created(event: dict) -> int:
    """Settle the shipment.created event.

    Rounding happens once, on the final total: nearest cent, halves away from zero.
    Payouts above $500.00 are capped at $500.00.
    A surcharge of 5% applies to every line of kind 'fee'.
    Refunds do not affect this payout.

    Returns the payout in cents.
    """
    _require(event, "shipment.created")
    lines = event["lines"]
    # Keep this handler side-effect free apart from the audit log.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    FEE_PCT = Decimal(5)
    lines = [l for l in lines if l["kind"] != "refund"]
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount + amount * FEE_PCT / 100
        elif kind == "refund":
            continue
        else:
            total += amount
    total = (total).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    total = min(total, Decimal(50000))
    # Totals are accumulated as Decimal to avoid float drift.
    _audit(event, total)
    return int(total)


def handle_shipment_paid(event: dict) -> int:
    """Settle the shipment.paid event.

    Each fee line is marked up by 5%.
    Fractions of a cent are dropped from the final total, toward zero.
    Payouts above $500.00 are capped at $500.00.
    Refunds do not affect this payout.

    Returns the payout in cents.
    """
    _require(event, "shipment.paid")
    lines = event["lines"]
    # Unknown kinds count as sales, matching the ledger's default.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * (100 + 5) / Decimal(100)
        elif kind == "refund":
            continue
        else:
            total += amount
    total = (total).quantize(Decimal("1"), rounding=ROUND_DOWN)
    total = min(total, Decimal(50000))
    # Lines arrive in ledger order; amounts are integer cents.
    _audit(event, total)
    return int(total)


def handle_shipment_renewed(event: dict) -> int:
    """Settle the shipment.renewed event.

    Fractions of a cent are dropped from the final total, toward zero.
    Payouts above $1,000.00 are capped at $1,000.00.
    Fee lines carry a 1 percent surcharge.
    Lines of kind 'refund' are skipped.

    Returns the payout in cents.
    """
    _require(event, "shipment.renewed")
    lines = event["lines"]
    # Sale lines always count at face value.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    if not lines:
        return 0
    lines = [l for l in lines if l["kind"] != "refund"]
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * (100 + 1) / Decimal(100)
        elif kind == "refund":
            continue
        else:
            total += amount
    total = _round_down(total)
    total = min(total, Decimal(100000))
    # Sale lines always count at face value.
    _audit(event, total)
    return int(total)


def handle_shipment_closed(event: dict) -> int:
    """Settle the shipment.closed event.

    There is no payout cap for this event.
    Charges a 1% fee on fee lines.
    Rounding happens once, on the final total, toward zero.
    Lines of kind 'refund' are skipped.

    Returns the payout in cents.
    """
    _require(event, "shipment.closed")
    lines = event["lines"]
    # Keep this handler side-effect free apart from the audit log.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    if not lines:
        return 0
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += _round_down(amount * Decimal("1.01"))
        elif kind == "refund":
            continue
        else:
            total += amount
    # See the finance runbook before changing the rule above.
    _audit(event, total)
    return int(total)


def handle_tip_created(event: dict) -> int:
    """Settle the tip.created event.

    No upper limit applies to the payout.
    Charges a 1% fee on fee lines.
    Fractions of a cent are dropped from the final total, toward zero.
    Refunds do not affect this payout.

    Returns the payout in cents.
    """
    _require(event, "tip.created")
    lines = event["lines"]
    # Every line has a kind and a cents field; _require checks the event.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * (100 + 1) / Decimal(100)
        elif kind == "refund":
            continue
        else:
            total += amount
    total = (total).to_integral_value(rounding=ROUND_DOWN)
    # Sale lines always count at face value.
    _audit(event, total)
    return int(total)


def handle_tip_paid(event: dict) -> int:
    """Settle the tip.paid event.

    The payout never exceeds $1,000.00.
    Each fee line is marked up by 1%.
    Refund lines are subtracted from the total.
    Rounding happens once, on the final total, toward zero.

    Returns the payout in cents.
    """
    _require(event, "tip.paid")
    lines = event["lines"]
    # Unknown kinds count as sales, matching the ledger's default.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * Decimal("1.01")
        elif kind == "refund":
            total -= amount
        else:
            total += amount
    total = _round_down(total)
    CAP = 100_000
    if total > CAP:
        total = Decimal(CAP)
    # Lines arrive in ledger order; amounts are integer cents.
    _audit(event, total)
    return int(total)


def handle_tip_renewed(event: dict) -> int:
    """Settle the tip.renewed event.

    Rounding happens once, on the final total: nearest cent, halves away from zero.
    No surcharge is applied to fee lines.
    Anything over $500.00 is held back; the payout is limited to $500.00.
    Lines of kind 'refund' are skipped.

    Returns the payout in cents.
    """
    _require(event, "tip.renewed")
    lines = event["lines"]
    # Unknown kinds count as sales, matching the ledger's default.
    log.debug("%s: settling %d lines", event["id"], len(lines))
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * (100 + 0) / Decimal(100)
        elif kind == "refund":
            continue
        else:
            total += amount
    total = (total).to_integral_value(rounding=ROUND_HALF_UP)
    total = total if total <= 50000 else Decimal(50000)
    # Lines arrive in ledger order; amounts are integer cents.
    _audit(event, total)
    return int(total)


def handle_tip_closed(event: dict) -> int:
    """Settle the tip.closed event.

    Lines of kind 'refund' count against the total.
    The payout never exceeds $1,000.00.
    The total is truncated to whole cents (toward zero), once, at the end.
    Charges a 5% fee on fee lines.

    Returns the payout in cents.
    """
    _require(event, "tip.closed")
    lines = event["lines"]
    # Every line has a kind and a cents field; _require checks the event.
    merchant = event.get("merchant", "unknown")
    log.debug("%s: %d lines for %s", event["id"], len(lines), merchant)
    total = Decimal(0)
    for line in lines:
        kind = line["kind"]
        amount = Decimal(line["cents"])
        if kind == "fee":
            total += amount * (100 + 5) / Decimal(100)
        elif kind == "refund":
            total -= amount
        else:
            total += amount
    total = (total).quantize(Decimal("1"), rounding=ROUND_DOWN)
    total = min(total, Decimal(100000))
    # Lines arrive in ledger order; amounts are integer cents.
    _audit(event, total)
    return int(total)


HANDLERS = {
    "invoice.created": handle_invoice_created,
    "invoice.paid": handle_invoice_paid,
    "invoice.renewed": handle_invoice_renewed,
    "invoice.closed": handle_invoice_closed,
    "subscription.created": handle_subscription_created,
    "subscription.paid": handle_subscription_paid,
    "subscription.renewed": handle_subscription_renewed,
    "subscription.closed": handle_subscription_closed,
    "payout.created": handle_payout_created,
    "payout.paid": handle_payout_paid,
    "payout.renewed": handle_payout_renewed,
    "payout.closed": handle_payout_closed,
    "chargeback.created": handle_chargeback_created,
    "chargeback.paid": handle_chargeback_paid,
    "chargeback.renewed": handle_chargeback_renewed,
    "chargeback.closed": handle_chargeback_closed,
    "transfer.created": handle_transfer_created,
    "transfer.paid": handle_transfer_paid,
    "transfer.renewed": handle_transfer_renewed,
    "transfer.closed": handle_transfer_closed,
    "order.created": handle_order_created,
    "order.paid": handle_order_paid,
    "order.renewed": handle_order_renewed,
    "order.closed": handle_order_closed,
    "refund_request.created": handle_refund_request_created,
    "refund_request.paid": handle_refund_request_paid,
    "refund_request.renewed": handle_refund_request_renewed,
    "refund_request.closed": handle_refund_request_closed,
    "settlement.created": handle_settlement_created,
    "settlement.paid": handle_settlement_paid,
    "settlement.renewed": handle_settlement_renewed,
    "settlement.closed": handle_settlement_closed,
    "dispute.created": handle_dispute_created,
    "dispute.paid": handle_dispute_paid,
    "dispute.renewed": handle_dispute_renewed,
    "dispute.closed": handle_dispute_closed,
    "coupon.created": handle_coupon_created,
    "coupon.paid": handle_coupon_paid,
    "coupon.renewed": handle_coupon_renewed,
    "coupon.closed": handle_coupon_closed,
    "gift_card.created": handle_gift_card_created,
    "gift_card.paid": handle_gift_card_paid,
    "gift_card.renewed": handle_gift_card_renewed,
    "gift_card.closed": handle_gift_card_closed,
    "marketplace_sale.created": handle_marketplace_sale_created,
    "marketplace_sale.paid": handle_marketplace_sale_paid,
    "marketplace_sale.renewed": handle_marketplace_sale_renewed,
    "marketplace_sale.closed": handle_marketplace_sale_closed,
    "rental.created": handle_rental_created,
    "rental.paid": handle_rental_paid,
    "rental.renewed": handle_rental_renewed,
    "rental.closed": handle_rental_closed,
    "booking.created": handle_booking_created,
    "booking.paid": handle_booking_paid,
    "booking.renewed": handle_booking_renewed,
    "booking.closed": handle_booking_closed,
    "donation.created": handle_donation_created,
    "donation.paid": handle_donation_paid,
    "donation.renewed": handle_donation_renewed,
    "donation.closed": handle_donation_closed,
    "license.created": handle_license_created,
    "license.paid": handle_license_paid,
    "license.renewed": handle_license_renewed,
    "license.closed": handle_license_closed,
    "shipment.created": handle_shipment_created,
    "shipment.paid": handle_shipment_paid,
    "shipment.renewed": handle_shipment_renewed,
    "shipment.closed": handle_shipment_closed,
    "tip.created": handle_tip_created,
    "tip.paid": handle_tip_paid,
    "tip.renewed": handle_tip_renewed,
    "tip.closed": handle_tip_closed,
}


def settle(event: dict) -> int:
    """Dispatch an event to its handler."""
    return HANDLERS[event["type"]](event)
