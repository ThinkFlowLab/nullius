"""Percentage formatting and competition ranking."""
from __future__ import annotations
from decimal import ROUND_HALF_UP, Decimal


def percent(value):
    if value is None:
        return "—"
    # Match the page's toFixed(1), including binary-float values just off a tie.
    rounded = Decimal(100 * value).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return f"{rounded:f}".rstrip("0").rstrip(".") + "%" if rounded else "0%"


def level(value):
    """A score as ranks and orders compare it: two means that differ only in their last bits, by the order they
    were summed in, are the same score."""
    return round(value, 12) if isinstance(value, float) else value


def competition(rows, value):
    """Competition ranks (1, 1, 3) by a value, compared as ``level`` reads it; a row without one has no rank."""
    eligible = sorted((r for r in rows if value(r) is not None), key=lambda r: (-level(value(r)), r["name"], r["key"]))
    ranks, previous, assigned = {}, None, None
    for i, row in enumerate(eligible, 1):
        if level(value(row)) != previous:
            assigned = i
        ranks[row["key"]], previous = assigned, level(value(row))
    return ranks
